"""Programmatic focus changes, omnibox suggestions and physical takeover."""

import sys
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from PIL import Image

from nanomage.address import Browser
from nanomage.desktop import ScreenTarget, possible_caret
from nanomage.events import Timeline
from nanomage.focus import FocusRecovery
from nanomage.history import History
from nanomage.media import video_event
from nanomage.runner import run_loop
from nanomage.video import Clip


OWNER = Browser(10, 1, (90, 100, 1280, 830), "Test")
POPUP = Browser(11, 1, (189, 125, 1154, 89), "")
OTHER = Browser(20, 2, (0, 0, 600, 400), "Another app")
SHORTCUT = dict(op="hotkey", keys=["cmd" if sys.platform == "darwin" else "ctrl", "l"])
TYPE = dict(op="type", text="youtube.com")
GOAL = "Type youtube.com in the browser address bar"


class Target:
    id, pid = OWNER.window_id, OWNER.pid
    front = OWNER
    activity = 0

    def __init__(self):
        self.sent = []
        self.restored = []
        self.dismissed = []

    def input_stamp(self):
        return self.activity

    def focused(self):
        return self.front == OWNER

    def front_window(self):
        return self.front

    front_browser = front_window

    def browser_at(self, point):
        return OWNER

    def __call__(self):
        image = Image.new("RGB", (240, 150), ("white", "blue", "green")[len(self.sent)])
        return image, dict(
            source="window", window_id=self.id, pid=self.pid, bounds=list(OWNER.bounds)
        )

    def dispatch(self, command, send):
        def post():
            self.sent.append(command["op"])
            if command["op"] == "type":
                self.front = POPUP

        send(post)

    def dismiss_address_popup(self, owner, popup, text, guard):
        guard()
        self.dismissed.append((owner, popup, text))
        self.front = OWNER
        return True

    def request_focus(self, owner, source, *, guard):
        guard()
        self.restored.append((owner, source))
        self.front = owner
        return True


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.target = Target()
        self.events = []
        self.model = Mock()
        self.model.summarize.return_value = "Browser"
        self.model.next_action.side_effect = [SHORTCUT, TYPE]
        self.model.verify_result.return_value = "complete"

    def run_goal(self, target=None, **options):
        with (
            Timeline(on_event=self.events.append) as timeline,
            History(None, model=self.model, recognize=lambda _: []) as history,
        ):
            return run_loop(
                target or self.target,
                timeline,
                history,
                GOAL,
                max_steps=2,
                execute=True,
                allow_address=True,
                settle=0,
                **options,
            )

    def test_suggestions_dismissed_once_and_verification_uses_fresh_frames(self):
        self.assertEqual(self.run_goal(), {"steps": 2, "status": "model_reports_done"})
        self.assertEqual(self.target.sent, ["hotkey", "type"])
        self.assertEqual(self.target.dismissed, [(OWNER, POPUP, TYPE["text"])])
        self.assertEqual(self.target.restored, [])
        (recovery,) = [e for e in self.events if e.kind == "focus"]
        clip = self.model.verify_result.call_args.args[0]
        self.assertLess(clip.events[0].source_us, recovery.source_us)
        self.assertTrue(all(e.source_us >= recovery.source_us for e in clip.events[1:]))

    def test_screen_recovers_only_pinned_browser(self):
        t = self.target
        screen = ScreenTarget(1, lambda: [dict(id=1, name="test", bounds=[0, 0, 1500, 1000])])
        screen.capture = lambda: t()[0]
        for name in (
            "dispatch",
            "front_window",
            "front_browser",
            "input_stamp",
            "browser_at",
            "dismiss_address_popup",
            "request_focus",
        ):
            setattr(screen, name, getattr(t, name))
        self.assertEqual(self.run_goal(screen)["status"], "model_reports_done")
        self.assertEqual(t.dismissed, [(OWNER, POPUP, TYPE["text"])])

    def test_other_application_during_inference_discards_the_old_proposal(self):
        def decide(*args, **kwargs):
            if self.model.next_action.call_count == 1:
                self.target.front = OTHER
                return {"op": "noop"}
            return SHORTCUT if not self.target.sent else TYPE

        self.model.next_action.side_effect = decide
        self.assertEqual(self.run_goal()["status"], "model_reports_done")
        self.assertEqual(self.target.restored, [(OWNER, OTHER)])
        self.assertEqual(self.target.sent, ["hotkey", "type"])
        self.assertEqual(self.model.next_action.call_count, 3)

    def test_user_switch_during_inference_never_reactivates(self):
        def decide(*args, **kwargs):
            self.target.front = OTHER
            self.target.activity += 1
            return SHORTCUT

        self.model.next_action.side_effect = decide
        self.assertEqual(self.run_goal()["status"], "user_intervened")
        self.assertEqual(self.target.restored, [])
        self.assertEqual(self.target.sent, [])

    def test_stop_and_user_input_win_even_during_popup_checks(self):
        def changed(owner, popup, text, guard):
            self.target.activity += 1
            guard()
            self.fail("Should not send Escape")

        self.target.dismiss_address_popup = changed
        self.assertEqual(self.run_goal()["status"], "user_intervened")
        self.assertEqual(self.target.sent, ["hotkey", "type"])

    def test_speech_cancellation_precedes_popup_recovery(self):
        result = self.run_goal(stop_requested=lambda: self.target.front == POPUP)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(self.target.dismissed, [])

    def test_no_escape_for_unrelated_dialog_or_ambiguous_window(self):
        for front in (
            replace(POPUP, title="Save as"),
            replace(POPUP, bounds=OWNER.bounds),
            replace(POPUP, bounds=(100, 300, 300, 100)),
            None,
        ):
            with self.subTest(front=front):
                recovery = FocusRecovery(self.target, OWNER, False)
                recovery.dispatched(OWNER, TYPE)
                self.target.front = front
                with self.assertRaises(InterruptedError):
                    recovery.check(lambda: None)
        self.assertFalse(self.target.dismissed)
        self.assertFalse(self.target.restored)

    def test_bounded_refocus_and_reconfirmation(self):
        recovery = FocusRecovery(self.target, OWNER, False)
        self.target.front = OTHER
        self.assertTrue(recovery.check(lambda: None))
        self.target.front = OTHER
        with self.assertRaises(InterruptedError):
            recovery.check(lambda: None)
        self.assertEqual(len(self.target.restored), 1)
        self.target.request_focus = Mock(return_value=True)
        with patch("nanomage.focus.time.monotonic", side_effect=[0, 1]):
            with self.assertRaises(InterruptedError):
                FocusRecovery(self.target, OWNER, False).check(lambda: None)
        self.target.request_focus.assert_called_once()

    def test_growing_popup_must_preserve_identity_and_anchor(self):
        self.assertTrue(POPUP.same_popup(replace(POPUP, bounds=(189, 125, 1154, 178))))
        for change in (
            dict(window_id=12),
            dict(pid=2),
            dict(title="Modal"),
            dict(bounds=(190, 125, 1154, 178)),
        ):
            self.assertFalse(POPUP.same_popup(replace(POPUP, **change)))

    def test_does_not_repeat_escape_or_recover_an_unrelated_click(self):
        recovery = FocusRecovery(self.target, OWNER, False)
        recovery.dispatched(None, {"op": "click", "x": 0.4, "y": 0.5})
        self.target.front = POPUP
        with self.assertRaises(InterruptedError):
            recovery.check(lambda: None)
        self.assertFalse(self.target.dismissed)
        recovery.dispatched(OWNER, TYPE)
        self.assertTrue(recovery.check(lambda: None))
        self.target.front = POPUP
        with self.assertRaises(InterruptedError):
            recovery.check(lambda: None)
        self.assertEqual(len(self.target.dismissed), 1)

    def test_activity_after_recovery_stops_next_decision(self):
        recovery = FocusRecovery(self.target, OWNER, False)
        self.target.front = OTHER
        self.assertTrue(recovery.check(lambda: None))
        self.target.activity += 1
        with self.assertRaisesRegex(InterruptedError, "user_intervened"):
            recovery.check(lambda: None)

    def test_no_recovery_in_the_middle_of_a_native_event_sequence(self):
        def partial(action, send):
            send(lambda: setattr(self.target, "front", OTHER))
            send(lambda: self.fail("continued dispatch after losing focus"))

        self.target.dispatch = partial
        self.assertEqual(self.run_goal()["status"], "partial")
        self.assertFalse(self.target.restored)

    def test_caret_wait_requires_identical_pixels_before_dispatch(self):
        # Present one narrow change followed by a wider edit. The controller
        # must wait, then reject the edit rather than treating it as a blink.
        blank = Image.new("RGB", (1280, 830), "white")
        caret = blank.copy()
        caret.paste("black", (208, 60, 209, 77))
        edited = blank.copy()
        edited.paste("black", (208, 60, 242, 77))
        self.assertTrue(possible_caret(blank, caret, OWNER.bounds))
        self.assertFalse(possible_caret(blank, edited, OWNER.bounds))

        def try_input(last):
            frames = iter([blank, caret, last, edited])
            self.model.next_action.side_effect = [SHORTCUT, {"op": "noop"}]

            def take(guard, **kwargs):
                guard()
                image = next(frames)
                t = kwargs["after"] + 100
                events = tuple(
                    video_event(
                        image, stamp, "window", window_id=10, pid=1, bounds=list(OWNER.bounds)
                    )
                    for stamp in (t, t + 1)
                )
                return Clip(events, 1 if kwargs.get("anchor") else 0), image

            self.run_goal(stream=Mock(take=take))

        try_input(edited)
        self.assertFalse(self.target.sent)
        try_input(blank)
        self.assertEqual(self.target.sent, ["hotkey"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS Accessibility and Quartz")
    def test_native_escape_requires_rechecked_address_and_owner(self):
        from nanomage import macos

        self.target.front = POPUP
        guard = Mock()
        q = macos.q
        with (
            patch.object(macos, "AppKit") as ui,
            patch.object(macos, "require_input"),
            patch.object(macos, "_check_modifiers"),
            patch.object(macos, "_address_focused", return_value=False) as address,
            patch.object(q, "CGEventPostToPid") as post,
        ):
            app = ui.NSRunningApplication.runningApplicationWithProcessIdentifier_.return_value
            app.bundleIdentifier.return_value = "com.google.Chrome"

            def dismiss():
                return macos.MacWindow.dismiss_address_popup(
                    self.target, OWNER, POPUP, TYPE["text"], guard
                )

            with self.assertRaises(InterruptedError):
                dismiss()
            address.assert_called_once_with(OWNER, TYPE["text"])
            address.return_value = True
            self.target.front = replace(POPUP, window_id=91)
            with self.assertRaises(InterruptedError):
                dismiss()
            post.assert_not_called()
            self.target.front = replace(POPUP, bounds=(189, 125, 1154, 178))
            self.assertTrue(dismiss())
            guard.assert_called_once()
            self.assertEqual(
                [
                    (
                        pid,
                        q.CGEventGetType(event),
                        q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventKeycode),
                    )
                    for (pid, event), _ in post.call_args_list
                ],
                [(OWNER.pid, q.kCGEventKeyDown, 53), (OWNER.pid, q.kCGEventKeyUp, 53)],
            )
