"""Input receipts, macOS symbolic shortcuts and follow-up context with no OS events."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
from nanomage.address import Browser
from nanomage.conversation import feedback
from nanomage.desktop import Desktop, ScreenTarget
from nanomage.events import Event, Timeline
from nanomage.mage import MageVL
from nanomage.media import video_event
from nanomage.queue_state import CommandQueue
from nanomage.video import Clip

BOUNDS = [0, 0, 2560, 1440]
PANEL = Browser(9, 31, (2560, 30, 2560, 1410), "NanoMage · Control center")
ACTIVE = Browser(10, 32, (0, 30, 1800, 900), "App")
SHORTCUT = dict(op="hotkey", keys=["cmd" if sys.platform == "darwin" else "ctrl", "space"])


class RecipientTests(unittest.TestCase):
    def setUp(self):
        target = self.target = ScreenTarget(4, lambda: [dict(id=4, name="Main", bounds=BOUNDS)])
        target.capture = lambda: Image.new("RGB", (320, 180), "white")
        self.front = PANEL
        target.front_window = target.front_browser = lambda: self.front
        target.system_shortcut = Mock(return_value=True)
        self.posted = []
        target.dispatch = lambda command, send: send(lambda: self.posted.append(command))
        self.desktop = Desktop(
            target, self.enterContext(Timeline()), execute=True, allow_keyboard=True
        )

    def perform(self, command, **options):
        frame = self.desktop.observe()
        return self.desktop.perform(str(frame.seq), frame, command, **options).meta

    def test_system_shortcut_and_next_input_have_different_recipients(self):
        meta = self.perform(SHORTCUT)
        self.assertEqual((meta["status"], meta["scope"]), ("dispatched", "system"))
        self.assertNotIn("pid", self.posted[0])
        self.assertEqual(
            self.perform(dict(op="type", text="Example"))["reason"], "dashboard_focused"
        )
        self.assertEqual(self.perform(dict(op="key", key="return"))["reason"], "dashboard_focused")
        self.assertEqual(len(self.posted), 1)
        self.front = ACTIVE
        self.assertEqual(self.perform(dict(op="type", text="Example"))["status"], "dispatched")
        self.assertEqual(self.posted[-1]["pid"], ACTIVE.pid)

    def test_unregistered_and_unstable_shortcut_cannot_be_sent(self):
        self.target.system_shortcut.return_value = False
        self.assertEqual(self.perform(SHORTCUT)["reason"], "shortcut_unavailable")
        self.target.system_shortcut.side_effect = [True, False]
        meta = self.perform(SHORTCUT)
        self.assertEqual(meta["status"], "interrupted")
        self.assertEqual(meta["reason"], "shortcut_unavailable")
        self.assertFalse(self.posted)

    def test_focus_preconditions_are_distinct(self):
        for front, reason in [
            (None, "no_foreground_window"),
            (Browser(11, 12, PANEL.bounds, "Editor"), "outside_display"),
        ]:
            self.front = front
            meta = self.perform(SHORTCUT)
            self.assertEqual(meta["status"], "recipient_changed")
            self.assertEqual(meta["reason"], reason)
        self.front = PANEL
        self.assertEqual(
            self.perform(SHORTCUT, focus_check=lambda: False)["reason"], "starting_window_changed"
        )
        self.target.front_browser = lambda: None
        self.assertEqual(self.perform(SHORTCUT)["reason"], "dashboard_focused")
        self.assertFalse(self.posted)

    def test_dashboard_changing_during_inference_still_blocks_system_keys(self):
        frame = self.desktop.observe()
        self.front = ACTIVE
        meta = self.desktop.perform("key", frame, SHORTCUT).meta
        self.assertEqual(meta["status"], "recipient_changed")
        self.assertEqual(meta["reason"], "focus_lost")
        self.assertFalse(self.posted)

    @unittest.skipUnless(sys.platform == "darwin", "Quartz adapter")
    def test_symbolic_registration_requires_exact_enabled_key_and_modifiers(self):
        from nanomage import macos

        row = dict(
            kHISymbolicHotKeyEnabled=True, kHISymbolicHotKeyCode=49, kHISymbolicHotKeyModifiers=256
        )
        with patch.object(macos, "_symbolic_hotkeys", return_value=lambda out: (0, [row])):
            self.assertTrue(macos._system_shortcut(["cmd", "space"]))
            self.assertFalse(macos._system_shortcut(["ctrl", "space"]))
            self.assertFalse(macos._system_shortcut(["cmd", "shift", "space"]))
            self.assertFalse(macos._system_shortcut(["cmd", "t"]))
            row["kHISymbolicHotKeyEnabled"] = False
            self.assertFalse(macos._system_shortcut(["cmd", "space"]))

    @unittest.skipUnless(sys.platform == "darwin", "Quartz adapter")
    def test_dashboard_system_shortcut_uses_hid_without_pid(self):
        from nanomage import macos

        q = macos.q
        # Use a real Screen instance with only OS reads and native delivery stubbed.
        s = macos.Screen.__new__(macos.Screen)
        ScreenTarget.__init__(s, 4, lambda: [dict(id=4, name="Main", bounds=BOUNDS)])
        s.front_browser = s.front_window = self.target.front_window
        s.capture = self.target.capture
        s.system_shortcut = self.target.system_shortcut
        d = Desktop(s, self.enterContext(Timeline()), execute=True, allow_keyboard=True)
        with patch.object(macos, "require_input"), patch.object(
            macos, "_check_modifiers"
        ), patch.object(q, "CGEventPost") as hid, patch.object(q, "CGEventPostToPid") as pid:
            result = d.perform("hk", d.observe(), SHORTCUT)
        self.assertEqual(result.meta["scope"], "system")
        pid.assert_not_called()
        self.assertEqual(hid.call_count, 2)
        self.assertTrue(all(a.args[0] == q.kCGHIDEventTap for a in hid.call_args_list))


class FollowupTests(unittest.TestCase):
    def test_repeated_answer_is_replaced_by_meaning_and_next_step(self):
        frame = Image.new("RGB", (180, 100), "gray")
        clip = Clip(
            tuple(video_event(frame, t, "screen", screen_id=4, bounds=BOUNDS) for t in (0, 100000))
        )
        repeated = "The keyboard target changed."
        generator = Mock(return_value=repeated)
        model = MageVL(generate=generator)
        context = dict(
            request="Open an app",
            result="recipient_changed",
            actions=[dict(SHORTCUT, state="recipient_changed", reason="outside_display")],
            followups=[dict(user="What happened?", assistant=repeated)],
        )
        answer = model.respond(clip, "Explain it to me", turns=[context])
        self.assertIn("receives keystrokes", answer)
        self.assertIn("Focus on send", answer)
        prompt = generator.call_args.args[1]
        self.assertIn("Open an app", prompt)
        self.assertIn("What happened?", prompt)
        self.assertIn("outside the selected display", prompt)
        self.assertNotIn(repeated, prompt)

    def test_failure_remains_available_across_questions_until_the_next_task(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        q = CommandQueue(tmp / "test.sqlite")
        q.create()
        task = q.submit("Open an app")
        q.take()
        q.action(task, Event("proposal", 1, dict(action_id="a", action=SHORTCUT)))
        q.action(
            task,
            Event(
                "receipt",
                2,
                dict(action_id="a", status="recipient_changed", reason="outside_display"),
            ),
        )
        q.finish(task, "recipient_changed")
        q.pause(True)
        for msg in (
            "what was the issue",
            "what do you mean the keyboard target changed",
            "explain it to me",
            "why",
            "how can I fix it",
        ):
            job = q.submit(msg)
            self.assertEqual(q.take()["id"], job)
            context = q.previous_turn(job)
            self.assertEqual(context["request"], "Open an app")
            self.assertEqual(context["result"], "recipient_changed")
            self.assertEqual(context["actions"][0]["reason"], "outside_display")
            self.assertLessEqual(len(context.get("followups", [])), 3)
            q.finish(job, "answered", "A reply")
        self.assertEqual(context["followups"][-1]["user"], "why")
        self.assertTrue(q.snapshot()["paused"])
        q.pause(False)
        new = q.submit("Scroll down")
        q.take()
        q.finish(new, "model_reports_done")
        self.assertEqual(q.previous_turn(q.submit("What happened?"))["request"], "Scroll down")

    def test_feedback_names_step_and_what_to_do(self):
        result = feedback("recipient_changed", [dict(SHORTCUT, reason="outside_display")])
        self.assertIn("SPACE", result)
        self.assertIn("outside", result)
        self.assertIn("Focus on send", result)
