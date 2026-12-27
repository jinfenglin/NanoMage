"""Voice commands, interruptions and listener lifecycle without hardware."""

import io
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nanomage.voice import Listener, parse_command, serve
from nanomage.voice_session import VoiceSession, voice_command
from nanomage.runner import DEMO_GOAL


class SpeechTests(unittest.TestCase):
    def test_wake_and_stop(self):
        for phrase in ("hello", "my computer, click", "Computer", "Computer, cancel"):
            self.assertNotEqual((parse_command(phrase) or (None,))[0], "goal")
        self.assertEqual(
            parse_command("Computer, select the Files tab."), ("goal", "select the Files tab")
        )
        self.assertEqual(
            parse_command("Hello mage, scroll down", "hello mage"), ("goal", "scroll down")
        )
        self.assertEqual(parse_command("Stop!"), ("cancel", None))
        self.assertEqual(parse_command("computer STOP listening."), ("quit", None))
        self.assertEqual(parse_command("Computer run the demo.", demo=True), ("goal", DEMO_GOAL))
        self.assertIsNone(parse_command("Computer click send", demo=True))

    def test_detect_speech_before_transcription_and_cancel_old_work(self):
        transcribe = Mock(return_value=[(0, "Computer, select Details")])
        listener = Listener(transcribe, "computer", False)
        listener.vad = Mock()
        listener.worker.start()
        self.addCleanup(listener.close)

        def blocks(voice, n):
            listener.vad.is_speech.return_value = voice
            for _ in range(n):
                listener.feed(bytes(640))

        blocks(True, 3)
        self.assertEqual(listener.epoch, 1)
        transcribe.assert_not_called()
        blocks(False, 25)
        epoch, _, cmd = listener.commands.get(timeout=2)
        self.assertEqual(cmd, ("goal", "select Details"))
        blocks(True, 3)
        self.assertNotEqual(epoch, listener.epoch)

    def test_overlong_and_dropped_input(self):
        listener = Listener(Mock(), "computer", False)
        listener.vad = Mock()
        listener.vad.is_speech.return_value = True
        for _ in range(700):
            listener.feed(bytes(640))
        self.assertTrue(listener.utterances.empty())
        self.assertLessEqual(len(listener.buffer or b""), 384000)
        listener.callback(bytes(640), 320, None, "overflow")
        self.assertIsInstance(listener.error, RuntimeError)

    def test_spoken_exit(self):
        listener = Listener(lambda pcm: [(0, "Computer stop listening")], "computer", False)
        listener.worker.start()
        self.addCleanup(listener.close)
        listener.utterances.put((0, time.monotonic(), bytes(16000)))
        self.assertTrue(listener.closed.wait(2))
        self.assertTrue(listener.commands.empty())


class VoiceServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = VoiceSession(self.root)
        self.args = SimpleNamespace(
            window=77,
            demo=False,
            wake="computer",
            execute=True,
            device="auto",
            record=None,
            planner="memory",
            listen_seconds=2,
            max_steps=2,
            timeout=20,
            control=None,
            background=False,
        )
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def test_singleton_and_cleanup(self):
        other = VoiceSession(self.root)
        with self.session.claim(self.args):
            self.assertEqual(other.status()["state"], "starting")
            with self.assertRaises(RuntimeError):
                with other.claim(self.args):
                    self.fail()
            self.session.update("listening")
            self.assertEqual(other.status()["target"], 77)
            other.stop.touch()
            self.assertTrue(self.session.stopping())
        self.assertEqual(other.status(), {"state": "off"})

    def test_background_start_status_and_stop(self):
        # A detached test process uses an isolated lock and never opens a microphone.
        original = subprocess.Popen
        children = []

        def spawn(cmd, **kwargs):
            worker = """
import time, sys
from pathlib import Path
from types import SimpleNamespace
from nanomage.voice_session import VoiceSession
s=VoiceSession(Path(sys.argv[1]))
with s.claim(SimpleNamespace(demo=True, window=None, wake='computer',execute=False)):
    s.update('listening')
    deadline=time.monotonic()+5
    while not s.stopping() and time.monotonic()<deadline:
        time.sleep(.03)
"""
            child = original([sys.executable, "-c", worker, str(self.root)], **kwargs)
            children.append(child)
            return child

        with patch("subprocess.Popen", side_effect=spawn):
            self.session.start_background()
        self.addCleanup(children[0].wait, 7)
        self.assertEqual(self.session.status()["state"], "listening")
        with patch("nanomage.voice_session.VoiceSession", return_value=self.session):
            self.args.control = "stop"
            voice_command(self.args)
        self.assertEqual(self.session.status(), {"state": "off"})
        self.assertEqual(children[0].wait(timeout=2), 0)

    def test_new_speech_while_acting_freezes_dispatch_until_routed(self):
        mic = Mock(active=True)
        stream = Mock()

        def start(**options):
            listener = options["callback"].__self__
            listener.utterances.put((0, time.monotonic(), bytes(16000)))
            stream.listener = listener
            mic.close.side_effect = lambda: setattr(mic, "active", False)
            return closing(mic)

        commands = []

        def act(window, timeline, history, goal, **kwargs):
            commands.append(goal)
            self.assertTrue(kwargs["execute"])
            self.assertFalse(kwargs["stop_requested"]())
            if len(commands) == 1:
                stream.listener.epoch += 1
                self.assertTrue(kwargs["inbox"].pending())
                self.assertFalse(kwargs["stop_requested"]())
                stream.listener.utterances.put((1, time.monotonic(), bytes(16000)))
                return {"status": "interrupted"}
            stream.listener.closed.set()
            return {"status": "model_reports_done"}

        backend = Mock()
        backend.escape_pressed.return_value = False

        recognize = Mock(side_effect=[[(0, "Computer scroll down")], [(0, "Computer scroll up")]])
        with patch("nanomage.voice.MageVL.route_message", return_value="new"), patch(
            "nanomage.voice.VideoStream"
        ) as video, patch("nanomage.native.backend", return_value=backend), patch(
            "sounddevice.RawInputStream", side_effect=start
        ), patch(
            "nanomage.voice.load_transcriber", return_value=recognize
        ), patch(
            "nanomage.voice.run_loop", side_effect=act
        ), self.session.claim(
            self.args
        ):
            video.return_value.__enter__.return_value.take.return_value = (object(), None)
            video.return_value.__enter__.return_value.snapshot.return_value = None
            serve(self.args, self.session)
        self.assertEqual(commands, ["scroll down", "scroll up"])
        self.assertFalse(mic.active)
