"""Focus handoff tests without opening windows or delivering desktop input."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from nanomage import windows
from nanomage.address import Browser
from nanomage.dashboard import Dashboard
from nanomage.desktop import ScreenTarget
from nanomage.events import Timeline
from nanomage.history import History
from nanomage.runner import run_loop
from nanomage.voice import _focus_on_send, serve
from nanomage.voice_session import VoiceSession

DISPLAY = dict(id=4, name="Main", bounds=[0, 0, 2560, 1440])
BROWSER = Browser(255, 7, (0, 30, 2560, 1310), "New Tab")
PANEL = Browser(267, 7, (2560, 30, 2560, 1410), "NanoMage · Control center")
EDITOR = Browser(28, 3, (0, 30, 550, 550), "Draft")


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.target = ScreenTarget(4, lambda: [DISPLAY])
        self.native = Mock()
        self.native.windows.return_value = [vars(PANEL), vars(BROWSER)]
        self.native.Screen.return_value = self.target
        self.front = PANEL
        self.target.front_window = self.target.front_browser = lambda: self.front
        self.target.request_focus = Mock(side_effect=self.activate)
        self.job = dict(focus_window=255, focus_pid=7, created=time.time())
        self.session = Mock()

    def activate(self, recipient, source):
        self.assertEqual(source, PANEL)
        self.front = recipient
        return True

    def focus(self, interrupted=lambda: False):
        return _focus_on_send(
            self.native, self.target, self.session, self.job, interrupted, timeout=0.02
        )

    def test_return_to_other_window_of_same_browser_only_once(self):
        self.assertEqual(self.focus(), (BROWSER, None))
        self.assertEqual(self.focus(), (BROWSER, None))
        self.target.request_focus.assert_called_once_with(BROWSER, PANEL)

    def test_does_not_steal_focus_from_editor_or_run_delayed_request(self):
        self.front = EDITOR
        self.assertEqual(self.focus(), (None, "focus_timeout"))
        self.front = PANEL
        self.job["created"] -= 10
        self.assertEqual(self.focus(), (None, "focus_timeout"))
        self.target.request_focus.assert_not_called()

    def test_os_acknowledgement_is_not_confirmation(self):
        self.target.request_focus = Mock(return_value=True)
        self.assertEqual(self.focus(), (None, "focus_timeout"))
        self.target.request_focus.assert_called_once()

    def test_permission_denial_allows_manual_switch(self):
        self.target.request_focus = Mock(side_effect=PermissionError())
        self.target.front_window = Mock(side_effect=[PANEL, PANEL, BROWSER])
        with patch("nanomage.voice.time.sleep"):
            self.assertEqual(self.focus(), (BROWSER, None))
        self.session.update.assert_any_call("acting", focus_issue="focus_permission")
        self.target.request_focus.assert_called_once()

    def test_cancel_and_manual_fallback(self):
        self.assertEqual(self.focus(lambda: True), (None, "interrupted"))
        self.target.request_focus.assert_not_called()
        self.target.request_focus = Mock(return_value=False)
        self.target.front_window = Mock(side_effect=[PANEL, PANEL, BROWSER])
        with patch("nanomage.voice.time.sleep"):
            self.assertEqual(self.focus(), (BROWSER, None))
        self.session.update.assert_called_with("acting", phase="Focus the target window")

    def test_wrong_recipient_and_display(self):
        for item in (
            PANEL,
            Browser(255, 7, (2300, 0, 800, 600), "Straddles displays"),
            Browser(255, 13, BROWSER.bounds, "Reused ID"),
        ):
            self.native.windows.return_value = [vars(item)]
            self.job["focus_window"] = item.window_id
            self.assertEqual(self.focus(), (None, "focus_unavailable"))
        self.target.request_focus.assert_not_called()

    def test_worker_handoff_precedes_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = VoiceSession(Path(tmp))
            args = SimpleNamespace(
                screen=4,
                window=None,
                demo=False,
                execute=True,
                allow_keyboard=True,
                text_only=True,
                wake="computer",
                device="auto",
                record=None,
                max_steps=3,
                timeout=10,
                planner="memory",
                listen_seconds=10,
            )
            with session.claim(args), patch(
                "nanomage.native.backend", return_value=self.native
            ), patch("nanomage.voice.VideoStream") as stream, patch(
                "nanomage.voice.run_loop"
            ) as run, patch(
                "nanomage.voice.MageVL.route_message", return_value="new"
            ):
                stream.return_value.__enter__.return_value.take.return_value = (object(), None)
                session.update("ready")
                panel = Dashboard(session)
                panel.command(
                    "submit",
                    dict(
                        goal="type hello world in the browser url",
                        focus=dict(id=255, pid=7),
                        session=session.details["session_id"],
                    ),
                )
                self.native.escape_pressed.side_effect = lambda: run.called
                run.return_value = dict(status="model_reports_done")
                serve(args, session)
                run.assert_called_once()
                self.assertEqual(run.call_args.kwargs["start_window"], BROWSER)
                self.assertEqual(run.call_args.kwargs["pinned_browser"], BROWSER)
                self.target.request_focus.assert_called_once_with(BROWSER, PANEL)
                self.assertEqual(panel.snapshot()["jobs"][0]["focus_window"], 255)

    def test_request_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = VoiceSession(Path(tmp))
            args = SimpleNamespace(window=255, demo=False, execute=True, wake="computer")
            with session.claim(args):
                session.update("ready")
                panel = Dashboard(session)

                def submit(focus):
                    return panel.command(
                        "submit",
                        dict(
                            goal="Scroll down", focus=focus, session=session.details["session_id"]
                        ),
                    )

                for focus in (
                    True,
                    dict(id=267, pid=7),
                    dict(id=255, pid=False),
                    dict(id=255, pid="7"),
                ):
                    with self.assertRaises(ValueError):
                        submit(focus)
                session.update("ready", execute=False)
                with self.assertRaises(ValueError):
                    submit(dict(id=255, pid=7))
                self.assertFalse(session.queue.snapshot()["jobs"])

    def test_switch_during_inference_cancels_first_click(self):
        self.front = BROWSER
        self.target.capture = lambda: Image.new("RGB", (100, 80))
        self.target.dispatch = Mock()

        def decide(*args, **kwargs):
            self.front = EDITOR
            return dict(op="click", x=0.3, y=0.5)

        model = Mock()
        model.summarize.return_value = "A browser"
        model.next_action.side_effect = decide
        with Timeline() as timeline, History(None, model=model, recognize=lambda _: []) as history:
            result = run_loop(
                self.target, timeline, history, "Click a button", execute=True, start_window=BROWSER
            )
        self.assertEqual(result["status"], "recipient_changed")
        self.target.dispatch.assert_not_called()
        self.target.request_focus.assert_not_called()

    def test_windows_requests_exact_handle(self):
        target = Mock()
        target.front_window.return_value = PANEL
        target._recipient.return_value = BROWSER
        with patch.object(windows.win, "api") as api:
            self.assertTrue(windows.Window.request_focus(target, BROWSER, PANEL))
            target.front_window.return_value = EDITOR
            self.assertFalse(windows.Window.request_focus(target, BROWSER, PANEL))
            api.return_value.SetForegroundWindow.assert_called_once_with(255)

    @unittest.skipUnless(sys.platform == "darwin", "macOS accessibility")
    def test_accessibility_window_selection_by_geometry_and_title(self):
        import ApplicationServices as ax
        import Quartz as q
        from nanomage.macos import _ax_window

        def read(node, key, out):
            if key == ax.kAXWindowsAttribute:
                return 0, [1, 2]
            rect = BROWSER.bounds if node == 1 else PANEL.bounds
            if key == ax.kAXPositionAttribute:
                return 0, ax.AXValueCreate(ax.kAXValueCGPointType, q.CGPoint(*rect[:2]))
            if key == ax.kAXSizeAttribute:
                return 0, ax.AXValueCreate(ax.kAXValueCGSizeType, q.CGSize(*rect[2:]))
            return 0, False

        with patch.object(ax, "AXUIElementCopyAttributeValue", side_effect=read):
            self.assertEqual(_ax_window(ax, 0, BROWSER), 1)
            self.assertIsNone(_ax_window(ax, 0, EDITOR))
        with patch.object(
            ax,
            "AXUIElementCopyAttributeValue",
            side_effect=lambda node, key, out: read(1, key, out),
        ):
            self.assertIsNone(_ax_window(ax, 0, BROWSER))
