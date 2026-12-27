"""General desktop interaction uses model-selected inputs, never launch APIs."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
from nanomage.actions import LAUNCH, KEYBOARD, keyboard_reference, input_format
from nanomage.address import Browser
from nanomage.desktop import ScreenTarget
from nanomage.events import Timeline
from nanomage.history import History
from nanomage.runner import run_loop


class ModelInputs(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "steps.json"
        self.target = ScreenTarget(4, lambda: [dict(id=4, name="Main", bounds=[0, 0, 1280, 720])])
        self.target.launch = Mock(side_effect=AssertionError("Direct launch"))
        self.target.input_stamp = lambda: 0
        self.browser = Browser(1, 100, (0, 24, 1280, 690), "First")
        self.panel = Browser(2, 200, (180, 100, 850, 400), "Selection")
        self.active = self.browser
        self.target.front_browser = lambda: self.browser if self.active == self.browser else None
        self.target.front_window = lambda: self.active
        self.target.request_focus = Mock(side_effect=AssertionError("Unexpected refocus"))
        self.actions = []
        self.target.capture = lambda: Image.new("RGB", (320, 180), (30 * len(self.actions), 0, 0))

        def send(cmd, post):
            def commit():
                self.actions.append(cmd)
                if len(self.actions) == 1:
                    self.active = self.panel

            post(commit)

        self.target.dispatch = send
        self.model = Mock()
        self.model.create_plan = Mock()
        self.model.summarize.return_value = "Desktop"
        self.model.verify_result.return_value = "complete"

    def run_gui(self, goal, ops, *, execute=True):
        self.model.create_plan.return_value = [
            dict(op=cmd["op"], task="Perform the requested step") for cmd in ops
        ]
        self.model.next_action.side_effect = ops
        with (
            History(None, model=self.model, recognize=lambda _: []) as history,
            Timeline() as timeline,
        ):
            return run_loop(
                self.target,
                timeline,
                history,
                goal,
                execute=execute,
                allow_keyboard=True,
                allow_launch=True,
                plan_file=self.path,
                settle=0,
            )

    def test_model_owns_input_and_can_change_focused_app(self):
        actions = [
            dict(op="hotkey", keys=["cmd", "space"] if sys.platform == "darwin" else ["win", "s"]),
            dict(op="type", text="Calculator"),
            dict(op="key", key="return"),
        ]
        result = self.run_gui("Open Calculator", actions)
        self.assertEqual(result, {"steps": 3, "status": "model_reports_done"})
        self.assertEqual([c["pid"] for c in self.actions], [100, 200, 200])
        self.assertEqual(
            [{k: v for k, v in c.items() if k != "pid"} for c in self.actions], actions
        )
        self.assertEqual(self.model.verify_result.call_count, 3)
        for call in [self.model.create_plan.call_args, *self.model.next_action.call_args_list]:
            self.assertFalse(LAUNCH & call.kwargs["allowed"])
            self.assertTrue(KEYBOARD <= call.kwargs["allowed"])
        self.target.launch.assert_not_called()

    def test_model_can_choose_a_visible_control_instead(self):
        click = dict(op="click", x=0.6, y=0.2)
        result = self.run_gui("打开chrome浏览器", [click])
        self.assertEqual(result["status"], "model_reports_done")
        self.assertEqual(self.actions, [dict(op="click", point=(767, 144))])
        self.target.launch.assert_not_called()

    def test_preview_excludes_direct_launch(self):
        self.assertEqual(
            self.run_gui("Open the app", [dict(op="open_app", app="chrome")], execute=False)[
                "status"
            ],
            "invalid_plan",
        )
        self.target.launch.assert_not_called()
        self.model.next_action.assert_not_called()

    def test_user_switch_between_shortcut_and_typing_stops_input(self):
        self.target.input_stamp = lambda: len(self.actions)
        shortcut = dict(op="hotkey", keys=["ctrl", "f"])
        result = self.run_gui("Find an item", [shortcut, dict(op="type", text="example")])
        self.assertEqual(result["status"], "user_intervened")
        self.assertEqual(len(self.actions), 1)

    @unittest.skipUnless(sys.platform == "darwin", "Quartz panel matching")
    def test_floating_panel_requires_exactly_one_native_match(self):
        from nanomage import macos
        import ApplicationServices as ax

        with (
            patch.object(ax, "AXIsProcessTrusted", return_value=True),
            patch.object(ax, "AXUIElementCreateApplication"),
            patch.object(ax, "AXUIElementSetMessagingTimeout"),
            patch.object(macos, "_read_ax"),
            patch.object(macos, "_ax_bounds", return_value=self.panel.bounds),
            patch.object(macos, "windows", return_value=[vars(self.panel)]) as windows,
        ):
            self.assertEqual(macos._focused_panel(self.panel.pid), self.panel)
            self.assertIsNone(macos._focused_panel(self.browser.pid))
            windows.return_value = [vars(self.panel), dict(vars(self.panel), window_id=4)]
            self.assertIsNone(macos._focused_panel(self.panel.pid))

    def test_no_application_examples_in_keyboard_guidance(self):
        for input_text in (keyboard_reference(), input_format(KEYBOARD | LAUNCH)):
            self.assertNotIn("chrome", input_text.lower())
            self.assertNotIn("open_app", input_text)
            self.assertNotIn("open_url", input_text)

    @unittest.skipUnless(sys.platform == "darwin", "Quartz keyboard routing")
    def test_system_shortcuts_use_the_screen_event_tap_only_for_screen_targets(self):
        from nanomage import macos

        q = macos.q
        s = macos.Screen.__new__(macos.Screen)
        s.focused = lambda: True
        w = macos.MacWindow.__new__(macos.MacWindow)
        w.pid = 11
        w.focused = lambda: True
        action = dict(op="hotkey", keys=["cmd", "space"])
        with (
            patch.object(macos, "require_input"),
            patch.object(macos, "_check_modifiers"),
            patch.object(q, "CGEventPost") as hid,
            patch.object(q, "CGEventPostToPid") as pid,
        ):

            def send(post, **kwargs):
                post()

            with self.assertRaises(InterruptedError):
                s.dispatch(action, send)
            s.dispatch(dict(action, pid=11), send)
            self.assertEqual(hid.call_count, 2)
            self.assertEqual(hid.call_args_list[0].args[0], q.kCGHIDEventTap)
            self.assertEqual(
                q.CGEventGetIntegerValueField(
                    hid.call_args_list[0].args[1], q.kCGKeyboardEventKeycode
                ),
                49,
            )
            pid.assert_not_called()
            w.dispatch(action, send)
            self.assertEqual(pid.call_count, 2)
            self.assertEqual(hid.call_count, 2)
