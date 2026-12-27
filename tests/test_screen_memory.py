"""Screen and memory contracts, without capturing a personal screen or sending input."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from nanomage import __main__ as cli, windows
from nanomage.dashboard import Dashboard
from nanomage.desktop import Desktop, ScreenTarget
from nanomage.events import Timeline
from nanomage.mage import MageVL
from nanomage.memory import MemoryStore
from nanomage.media import video_event
from nanomage.video import Clip
from nanomage.voice_session import VoiceSession
from nanomage.voice import serve


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.screens = [dict(id=7, name="External", bounds=[-800, 60, 800, 500])]
        self.screen = ScreenTarget(7, lambda: self.screens)
        self.image = Image.new("RGB", (1600, 1000), "white")
        self.screen.capture = self.image.copy
        self.sent = []
        self.screen.dispatch = lambda cmd, send: send(lambda: self.sent.append(cmd))
        self.desktop = Desktop(self.screen, Timeline(), execute=True)
        self.frame = self.desktop.observe()

    def click(self):
        return self.desktop.perform("test", self.frame, dict(op="click", x=0.5, y=0.5)).meta[
            "status"
        ]

    def test_negative_origin_retina_and_distant_clock(self):
        self.image.putpixel((10, 10), (0, 0, 0))
        self.assertEqual(self.click(), "dispatched")
        self.assertEqual(self.sent[0]["point"], (-400, 310))
        self.assertEqual(self.frame.meta["screen_id"], 7)
        self.assertNotIn("window_id", self.frame.meta)

    def test_target_change_blocks_click(self):
        self.image.putpixel((800, 500), (0, 0, 0))
        self.assertEqual(self.click(), "screen_changed")
        self.assertFalse(self.sent)

    def test_large_change_away_from_target(self):
        self.image.paste("black", (0, 0, 400, 200))
        self.assertEqual(self.click(), "screen_changed")

    def test_disconnect_and_reposition(self):
        self.screens[0]["bounds"] = [0, 0, 800, 500]
        self.assertFalse(self.screen.focused())
        with self.assertRaises(RuntimeError):
            self.screen()
        self.screens.clear()
        with self.assertRaises(InterruptedError):
            self.screen.check_point(dict(op="click", point=(-20, 100)))

    def test_input_limits(self):
        with self.assertRaises(InterruptedError):
            self.screen.check_point(dict(op="scroll", point=(0, 50)))
        with self.assertRaises(ValueError):
            self.desktop.perform("typing", self.frame, dict(op="type", text="abc"))
        self.assertFalse(self.sent)

    def test_windows_monitor_coordinates(self):
        api = Mock()
        api.GetAsyncKeyState.return_value = 0
        api.SetCursorPos.return_value = True
        api.SendInput.return_value = 1

        def cursor(p):
            p._obj.x, p._obj.y = -750, 85
            return True

        api.GetCursorPos.side_effect = cursor
        with patch.object(windows, "screens", return_value=self.screens), patch.object(
            windows.win, "api", return_value=api
        ), patch.object(windows.win, "capture", return_value=self.image) as capture:
            target = windows.Screen(7)
            target()
            capture.assert_called_once_with(None, 800, 500, origin=(-800, 60))
            target.dispatch(dict(op="click", point=(-750, 85)), lambda fn, release=False: fn())
            self.assertEqual(api.SendInput.call_count, 2)
            api.GetForegroundWindow.assert_not_called()

    def test_cli_and_dashboard(self):
        backend = Mock()
        with patch.object(cli, "native_backend", return_value=backend), patch(
            "sys.argv",
            ["nanomage", "gui", "--screen", "7", "--action", '{"op":"click","x":0,"y":1}'],
        ):
            backend.Screen.return_value = self.screen
            cli.main()
            backend.Screen.assert_called_once_with(7)
            self.assertFalse(self.sent)
        session = Mock()
        Dashboard(session).command("start", {"target": "screen:7", "steps": 2, "duration": 0})
        argv = session.start_background.call_args.args[0]
        self.assertIn("--screen", argv)
        self.assertEqual(argv[argv.index("--listen-seconds") + 1], "0")
        self.assertNotIn("--execute", argv)
        self.assertIn("--text-only", argv)

    def test_exit_reason_available_after_shutdown(self):
        with tempfile.TemporaryDirectory() as temp:
            session = VoiceSession(Path(temp))
            with session.claim(
                SimpleNamespace(demo=False, screen=7, execute=False, wake="computer")
            ):
                sid = session.details["session_id"]
                self.assertEqual(session.details["target"], "screen:7")
                session.end_reason = "expired"
            self.assertEqual(
                Dashboard(session).snapshot()["ended"], dict(session_id=sid, reason="expired")
            )

    def test_screen_keeps_session_on_failed_task(self):
        args = SimpleNamespace(
            demo=False,
            screen=7,
            window=None,
            execute=True,
            text_only=True,
            device="auto",
            record=None,
            planner="memory",
            listen_seconds=0,
            wake="computer",
            max_steps=1,
            timeout=5,
        )
        with tempfile.TemporaryDirectory() as temp:
            session = VoiceSession(Path(temp))
            with session.claim(args), patch("nanomage.native.backend") as backend, patch(
                "nanomage.voice.MageVL.route_message", return_value="new"
            ), patch("nanomage.voice.run_loop") as loop:
                backend.return_value.Screen.return_value = self.screen
                backend.return_value.escape_pressed.side_effect = (
                    lambda: session.details.get("last") == "task_failed"
                )
                session.queue.submit("Scroll down", "voice")
                loop.side_effect = RuntimeError("Display temporarily unavailable")
                serve(args, session)
                backend.return_value.Window.assert_not_called()
                self.assertIs(loop.call_args.args[0], self.screen)
                self.assertEqual(session.status()["state"], "ready")
                self.assertIsNone(session.status()["expires"])
                self.assertTrue(session.queue.snapshot()["paused"])


class MemoryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.memory = MemoryStore(root / "memory.sqlite")
        self.panel = Dashboard(VoiceSession(root / "voice"), self.memory)

    def save(self, **kwargs):
        data = dict(kind="knowledge", title="Editor", body="Prefer VS Code", enabled=True)
        return self.panel.command("memory/save", {**data, **kwargs})["id"]

    def test_crud_versioning_and_model_prompt(self):
        self.save()
        model = MageVL(generate=Mock(return_value='{"op":"noop"}'), memory=self.memory)

        def prompt():
            clip = Clip(
                tuple(video_event(Image.new("RGB", (64, 64)), t, "test") for t in (0, 125000))
            )
            model.next_action(
                clip, "Find a document", context=self.memory.context("Find a document")
            )
            return model.generate.call_args.args[1]

        self.assertIn("Prefer VS Code", prompt())
        old = MemoryStore(self.memory.path).entries()[0]
        self.save(**{**old, "enabled": False})
        self.assertNotIn("Prefer VS Code", prompt())
        with self.assertRaises(ValueError):
            self.save(**old)
        self.panel.command("memory/delete", self.memory.entries()[0])
        self.assertEqual(self.memory.entries(), [])

    def test_task_matching_and_limits(self):
        for kind in ("event", "skill"):
            self.save(kind=kind, title="Export preview", body="Check the filename")
        self.assertFalse(self.memory.context("Scroll down"))
        self.assertEqual(len(self.memory.context("Show export")), 2)
        for i in range(9):
            self.save(title=f"Export {i}", body="x" * 500)
        notes = self.memory.context("Show export")
        self.assertLessEqual(sum(map(len, notes)), 2400)
        self.assertLessEqual(len(notes), 6)

    def test_invalid_entry(self):
        for bad in (dict(kind="secret"), dict(title="  "), dict(body="x" * 3001)):
            with self.assertRaises(ValueError):
                self.save(**bad)
