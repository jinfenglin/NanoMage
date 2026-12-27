"""Intercept native input and exercise keyboard handoff without touching a live desktop."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from nanomage.address import Browser
from nanomage.desktop import Desktop, ScreenTarget
from nanomage.events import Timeline
from nanomage.history import History
from nanomage.queue_state import CommandQueue
from nanomage.runner import run_loop


EDITOR = Browser(11, 20, (0, 0, 800, 600), "Private document")
PANEL = Browser(33, 42, (125, 60, 510, 90), "")
SHORTCUT = dict(op="hotkey", keys=["cmd" if sys.platform == "darwin" else "ctrl", "space"])
TYPE = dict(op="type", text="sample")


class SystemTextTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.timeline = self.enterContext(Timeline())
        target = self.target = ScreenTarget(
            1, lambda: [dict(id=1, name="Main", bounds=[0, 0, 800, 600])]
        )
        self.front = EDITOR
        self.control = object()
        self.sent = []
        self.after_shortcut = PANEL
        target.capture = lambda: Image.new("RGB", (320, 240), (60 * len(self.sent), 0, 0))
        target.front_window = lambda: self.front
        target.front_browser = lambda: None
        target.system_shortcut = lambda keys: keys == SHORTCUT["keys"]
        target.focused_text_control = lambda owner: self.control
        target.recipient_name = lambda owner: "Search panel"
        target.insertion_start = lambda control: 0
        target.check_typed_text = Mock(return_value="matched")
        target.dispatch = self.dispatch
        self.desktop = Desktop(target, self.timeline, execute=True, allow_keyboard=True)

    def dispatch(self, command, send):
        def post():
            self.sent.append(command)
            if command["op"] == "hotkey":
                self.front = self.after_shortcut
            return len(command.get("text", ""))

        send(post)

    def perform(self, action):
        frame = self.desktop.observe()
        return self.desktop.perform(str(frame.seq), frame, action).meta

    def test_shortcut_from_editor_cannot_type_into_the_same_window(self):
        self.after_shortcut = EDITOR
        self.assertEqual(self.perform(SHORTCUT)["scope"], "system")
        self.assertEqual(self.perform(TYPE)["reason"], "focus_not_transferred")
        self.assertEqual(len(self.sent), 1)
        self.target.check_typed_text.assert_not_called()

    def test_missing_or_changed_control_blocks_even_when_the_window_is_stable(self):
        self.perform(SHORTCUT)
        self.control = None
        self.assertEqual(self.perform(TYPE)["reason"], "text_focus_unconfirmed")
        self.control = object()
        frame = self.desktop.observe()
        self.control = object()
        receipt = self.desktop.perform("changed", frame, TYPE)
        self.assertEqual(receipt.meta["reason"], "text_control_changed")
        self.assertEqual(len(self.sent), 1)

    def test_receipt_keeps_destination_and_readback_separate_from_count(self):
        self.perform(SHORTCUT)
        result = self.perform(TYPE)
        self.assertEqual(self.sent[-1]["pid"], PANEL.pid)
        self.assertEqual(result["characters_sent"], 6)
        self.assertEqual(result["field_check"], "matched")
        self.assertEqual(result["recipient_app"], "Search panel")
        self.assertEqual(result["recipient_window"], PANEL.window_id)
        self.target.check_typed_text.assert_called_once_with(PANEL, self.control, 0, TYPE["text"])
        self.assertNotIn(TYPE["text"], json.dumps(result))
        self.assertNotIn(EDITOR.title, json.dumps(result))

    def run_goal(self):
        model = Mock()
        model.create_plan = Mock(
            return_value=dict(
                steps=[
                    dict(op="hotkey", task="Open search", expected_result="Search field visible"),
                    dict(op="type", task="Enter query", expected_result="Results visible"),
                    dict(op="key", task="Activate result", expected_result="Item opens"),
                ],
                success_criteria=["Item opens"],
            )
        )
        model.summarize.return_value = "Screen changed"
        model.next_action.side_effect = [SHORTCUT, TYPE, dict(op="key", key="return")]
        model.assess_step.return_value = ("achieved", "Expected change visible")
        model.assess_goal.return_value = ("complete", "Item open")
        path = self.root / "test.json"
        queue = CommandQueue(self.root / "test.sqlite")
        queue.create()
        job = queue.submit("Open the item")
        queue.take()

        def observe(event):
            if event.kind in ("proposal", "receipt") or (
                event.kind == "verification" and event.meta.get("action_id")
            ):
                queue.action(job, event)

        with (
            Timeline(on_event=observe) as timeline,
            History(None, model=model, recognize=lambda _: []) as history,
        ):
            result = run_loop(
                self.target,
                timeline,
                history,
                "Open the item",
                execute=True,
                allow_keyboard=True,
                plan_file=path,
                settle=0,
            )
        self.log = json.loads(path.read_text())
        self.actions = queue.snapshot()["jobs"][0]["actions"]
        return result

    def test_model_success_cannot_override_missing_focus(self):
        self.after_shortcut = EDITOR
        self.assertEqual(self.run_goal(), dict(steps=1, status="text_focus_unconfirmed"))
        self.assertEqual(self.log["completed"], [])
        self.assertEqual(len(self.sent), 1)

    def test_mismatched_field_stops_before_return_despite_positive_video_assessment(self):
        self.target.check_typed_text.return_value = "mismatch"
        self.assertEqual(self.run_goal(), dict(steps=2, status="text_mismatch"))
        self.assertEqual([c["op"] for c in self.sent], ["hotkey", "type"])
        for receipt in (self.log["history"][-1], self.actions[-1]):
            self.assertEqual(receipt["field_check"], "mismatch")
            self.assertEqual(receipt["step_status"], "failed")
            self.assertEqual(receipt["recipient_pid"], PANEL.pid)
            self.assertNotIn(TYPE["text"], json.dumps(receipt))

    def test_confirmed_handoff_still_allows_following_key(self):
        self.assertEqual(self.run_goal(), dict(steps=3, status="model_reports_done"))
        self.assertEqual(self.actions[1]["field_check"], "matched")
        self.assertEqual(self.sent[-1]["key"], "return")


@unittest.skipUnless(sys.platform == "darwin", "macOS Accessibility")
class MacTextFocusTests(unittest.TestCase):
    def test_keyboard_panel_wins_over_an_ordinary_window_behind_it(self):
        from nanomage import macos

        screen = macos.Screen.__new__(macos.Screen)

        def windows(*, panels=False):
            yield vars(PANEL if panels else EDITOR)

        with (
            patch.object(macos, "windows", windows),
            patch.object(
                macos, "_system_text_focus", return_value=(PANEL.pid, PANEL.bounds, object())
            ),
            patch.object(macos.AppKit, "NSWorkspace") as workspace,
        ):
            workspace.sharedWorkspace.return_value.frontmostApplication.return_value.processIdentifier.return_value = (
                EDITOR.pid
            )
            self.assertEqual(screen.front_window(), PANEL)

    def test_readback_uses_only_inserted_range_and_never_a_different_control(self):
        import ApplicationServices as ax
        from nanomage import macos

        screen = macos.Screen.__new__(macos.Screen)
        control = object()
        screen.focused_text_control = Mock(return_value=control)
        with (
            patch.object(macos.time, "sleep"),
            patch.object(
                ax, "AXUIElementCopyParameterizedAttributeValue", return_value=(0, "a🍎")
            ) as read,
        ):
            self.assertEqual(screen.check_typed_text(PANEL, control, 5, "a🍎"), "matched")
            extent = read.call_args.args[2]
            self.assertEqual(ax.AXValueGetValue(extent, ax.kAXValueCFRangeType, None)[1], (5, 3))
            screen.focused_text_control.return_value = object()
            self.assertEqual(screen.check_typed_text(PANEL, control, 5, "a🍎"), "unavailable")
            self.assertEqual(read.call_count, 1)
