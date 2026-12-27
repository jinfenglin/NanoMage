"""Offline Phase 1 tests. No camera, microphone or real desktop actions."""

import sys
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from nanomage.desktop import Desktop, resolve
from nanomage.events import Timeline, read_events
from nanomage.media import live, replay
from nanomage.sandbox import PreviewSandbox


def fixture(path):
    """One second of 10 fps video and 48 kHz PCM with matching start times."""
    import av

    with av.open(str(path), "w") as mux:
        video = mux.add_stream("ffv1", rate=10)
        video.cctx.width, video.cctx.height, video.cctx.pix_fmt = 64, 32, "yuv420p"
        audio = mux.add_stream("pcm_s16le", rate=48000)
        audio.cctx.layout = "mono"
        for i in range(10):
            image = np.full((32, 64, 3), i * 20, np.uint8)
            frame = av.VideoFrame.from_ndarray(image, format="rgb24")
            frame.pts = i
            mux.mux(video.encode(frame))
            pcm = np.full((1, 4800), 1000, np.int16)
            samples = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
            samples.sample_rate = 48000
            samples.time_base = Fraction(1, 48000)
            samples.pts = i * 4800
            mux.mux(audio.encode(samples))
        mux.mux(video.encode())
        mux.mux(audio.encode())


class MediaTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_timestamped_av_roundtrip(self):
        path = self.root / "recording with spaces.mkv"
        fixture(path)
        db = self.root / "run.sqlite"
        with Timeline(db) as timeline:
            events = list(replay(timeline, path, fps=5))
        self.assertEqual(events, list(read_events(db)))
        self.assertEqual([e.seq for e in events], list(range(1, 56)))
        self.assertEqual([e.available_us for e in events], sorted(e.available_us for e in events))
        video = [e for e in events if e.kind == "video"]
        self.assertEqual([e.source_us for e in video], list(range(0, 1_000_000, 200_000)))
        self.assertEqual(video[0].image().size, (64, 32))
        audio = [e for e in events if e.kind == "audio"]
        self.assertEqual([e.available_us for e in audio], list(range(20_000, 1_000_001, 20_000)))
        self.assertTrue(all(e.meta["samples"] == 320 and len(e.data) == 640 for e in audio))
        self.assertTrue(any(audio[0].data))
        with self.assertRaises(FileExistsError):
            Timeline(db)

    def test_sidecar_replaces_audio_and_clips_last_chunk(self):
        path = self.root / "test.mkv"
        fixture(path)
        sidecar = self.root / "test.wav"
        with wave.open(str(sidecar), "wb") as wav:
            wav.setparams((2, 2, 44100, 0, "NONE", "NONE"))
            wav.writeframes(bytes(4 * 44100))
        events = list(replay(Timeline(), path, audio=sidecar, duration=0.105))
        pcm = b"".join(e.data for e in events if e.kind == "audio")
        self.assertEqual(pcm, bytes(1680 * 2))
        self.assertEqual(events[-1].available_us, 105000)

    def test_live_receives_mic_and_screen_and_releases_input(self):
        mock = MagicMock()
        stream = mock.RawInputStream.return_value

        def open_mic(*args):
            callback = mock.RawInputStream.call_args.kwargs["callback"]
            timing = SimpleNamespace(currentTime=1.02, inputBufferAdcTime=1.0)
            callback(bytes(640), 320, timing, None)
            return SimpleNamespace(active=True)

        stream.__enter__.side_effect = open_mic
        with patch.dict(sys.modules, {"sounddevice": mock}):
            with closing(live(Timeline(), PreviewSandbox(), mic=True, duration=2)) as events:
                self.assertEqual(next(events).kind, "audio")
                self.assertEqual(next(events).meta["source"], "sandbox")
        stream.__exit__.assert_called_once()

    def test_video_disconnect_propagates(self):
        def disconnected():
            raise RuntimeError("camera disconnected")

        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            next(live(Timeline(), disconnected))


@unittest.skipUnless(sys.platform == "darwin", "ScreenCaptureKit startup")
class MacWindowStartupTest(unittest.TestCase):
    def test_input_permission_pane_and_host(self):
        from nanomage import macos

        for version, name in [
            ((26, 4), "Accessibility"),
            ((27, 2), "Device Control and Data Access"),
            ((27, 3), "System & App Protection Override"),
        ]:
            self.assertEqual(macos._input_pane(version), name)
        with (
            patch.object(macos.q, "CGPreflightPostEventAccess", return_value=False),
            patch.object(macos.q, "CGRequestPostEventAccess", return_value=False) as request,
            patch.object(macos, "_host_name", return_value="Example Editor"),
        ):
            with self.assertRaisesRegex(PermissionError, "Example Editor"):
                macos.require_input()
            request.assert_called_once_with()

    def test_input_permission_rechecked_after_request(self):
        from nanomage import macos

        with (
            patch.object(macos.q, "CGPreflightPostEventAccess", side_effect=[False, True, True]),
            patch.object(macos.q, "CGRequestPostEventAccess") as request,
        ):
            macos.require_input()
            macos.require_input()
            request.assert_called_once_with()

    def test_revoked_input_permission_never_prompts_or_dispatches(self):
        from nanomage import macos

        with (
            patch.object(macos.q, "CGPreflightPostEventAccess", return_value=False),
            patch.object(macos.q, "CGRequestPostEventAccess") as request,
            patch.object(macos.q, "CGEventPostToPid") as post,
            self.assertRaises(PermissionError),
        ):
            window = macos.MacWindow.__new__(macos.MacWindow)
            window.dispatch({"op": "click", "point": (4, 2)}, lambda fn: fn())
        request.assert_not_called()
        post.assert_not_called()

    def test_appkit_initialized_before_window_filter(self):
        from nanomage import macos

        target = MagicMock()
        target.windowID.return_value = 1327
        content = MagicMock()
        content.windows.return_value = [target]
        with (
            patch.object(macos, "AppKit") as appkit,
            patch.object(macos, "require_screen"),
            patch.object(macos, "_request", return_value=content),
            patch.object(macos, "sc") as capture,
        ):
            initialize = appkit.NSApplication.sharedApplication
            make_filter = (
                capture.SCContentFilter.alloc.return_value.initWithDesktopIndependentWindow_
            )
            make_filter.side_effect = lambda window: initialize.assert_called_once_with()
            macos.MacWindow(1327)
            make_filter.assert_called_once_with(target)

    def test_worker_cannot_initialize_appkit(self):
        from nanomage import macos

        with (
            patch.object(macos, "AppKit") as appkit,
            patch.object(macos, "require_screen") as permission,
            ThreadPoolExecutor(max_workers=1) as worker,
        ):
            with self.assertRaisesRegex(RuntimeError, "main thread"):
                worker.submit(macos.MacWindow, 1327).result()
            appkit.NSApplication.sharedApplication.assert_not_called()
            permission.assert_not_called()


class DesktopTest(unittest.TestCase):
    click = {"op": "click", "x": 0.5, "y": 0.5}

    def setUp(self):
        self.app = PreviewSandbox()
        self.desktop = Desktop(self.app, Timeline(), execute=True)

    def test_normalized_coordinates_and_validation(self):
        bounds = (-100, 300, 400, 600)
        command = resolve(dict(op="drag", x=0, y=1, to_x=1, to_y=0), bounds)
        self.assertEqual(command["point"], (-100, 899))
        self.assertEqual(command["end"], (299, 300))
        for bad in [
            dict(self.click, x=True),
            dict(self.click, y=-1),
            dict(self.click, x=float("nan")),
            dict(op="shell", text="hello"),
            dict(op="type", text="a\nb"),
            dict(op="scroll", x=0, y=0, lines=200),
            dict(self.click, extra=0),
        ]:
            with self.assertRaises(ValueError):
                resolve(bad, bounds)

    def test_dry_run_never_clicks(self):
        desktop = Desktop(self.app, Timeline())
        result = desktop.perform("a", desktop.observe(), self.click)
        self.assertEqual(result.meta["status"], "dry_run")
        self.assertFalse(self.app.opened)

    def test_interrupt_then_new_click_and_deduplication(self):
        previous = self.desktop.observe()
        self.desktop.interrupt()
        result = self.desktop.perform("a", previous, self.click)
        self.assertEqual(result.meta["status"], "interrupted")
        self.assertFalse(self.app.opened)
        result = self.desktop.perform("b", self.desktop.observe(), self.click)
        self.assertEqual(result.meta["status"], "dispatched")
        self.assertTrue(self.app.opened)
        result = self.desktop.perform("b", self.desktop.observe(), self.click)
        self.assertEqual(result.meta["status"], "duplicate")

    def test_focus_change_or_moved_target(self):
        self.app.focused = lambda: False
        result = self.desktop.perform("a", self.desktop.observe(), self.click)
        self.assertEqual(result.meta["status"], "unfocused")
        self.app.focused = lambda: True
        frame = self.desktop.observe()
        self.app.button = (0, 0, 100, 50)
        result = self.desktop.perform("b", frame, self.click)
        self.assertEqual(result.meta["status"], "screen_changed")
        self.assertFalse(self.app.opened)

    def test_interruption_during_dispatch_releases_button(self):
        posted = []

        def drag(command, send):
            send(lambda: posted.append("down"))
            self.desktop.interrupt()
            try:
                send(lambda: posted.append("move"))
            finally:
                send(lambda: posted.append("up"), release=True)

        self.app.dispatch = drag
        result = self.desktop.perform(
            "a", self.desktop.observe(), dict(op="drag", x=0, y=0, to_x=1, to_y=1)
        )
        self.assertEqual(posted, ["down", "up"])
        self.assertEqual(result.meta["status"], "partial")

    @unittest.skipUnless(sys.platform == "darwin", "Quartz adapter")
    def test_native_events_with_posting_mocked(self):
        from nanomage.macos import MacWindow, q

        window = MacWindow.__new__(MacWindow)
        window.pid = 0
        window.focused = lambda: True
        with (
            patch.object(q, "CGEventPostToPid") as post,
            patch.object(q, "CGPreflightPostEventAccess", return_value=True),
        ):
            for cmd in [
                self.click,
                dict(op="right_click", x=0, y=1),
                dict(op="double_click", x=0, y=1),
                dict(op="scroll", x=1, y=1, lines=2),
                dict(op="key", key="tab"),
                dict(op="type", text="Hi"),
            ]:
                window.dispatch(resolve(cmd, (0, 0, 200, 100)), lambda send, release=False: send())
            self.assertEqual(post.call_count, 13)  # "Hi" uses one Unicode event pair.


if __name__ == "__main__":
    unittest.main()
