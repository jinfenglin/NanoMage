"""Construct real Quartz events, intercept both posting functions, and inspect their fields."""

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from dataclasses import replace
from unittest.mock import Mock, patch

from harness import Harness, Target
from harness.__main__ import main
from harness.actions import KEYS
from harness.focus.verification import TextState

SCREEN = {"id": 4, "bounds": [-1200, 10, 1001, 801]}
OWNER = Target("window", 17, (-1100, 30, 700, 400), 50)
ITEM = dict(window_id=17, pid=50, bounds=list(OWNER.bounds), title="Example")
CLICK = {"op": "click", "x": 0.1, "y": 0.2}


@unittest.skipUnless(
    sys.platform == "darwin" and find_spec("Quartz") and find_spec("ApplicationServices"),
    "requires macOS and requirements-harness.txt",
)
class MacTests(unittest.TestCase):
    def setUp(self):
        from harness import macos as m

        self.m = m
        self.q = q = m.q
        self.global_post = self.enterContext(patch.object(q, "CGEventPost"))
        self.post_pid = self.enterContext(patch.object(q, "CGEventPostToPid"))
        self.permitted = self.enterContext(
            patch.object(q, "CGPreflightPostEventAccess", return_value=True)
        )
        self.request = self.enterContext(
            patch.object(q, "CGRequestPostEventAccess", return_value=False)
        )
        self.escape = self.enterContext(patch.object(m, "escape_pressed", return_value=False))
        self.modifiers = self.enterContext(
            patch.object(q, "CGEventSourceFlagsState", return_value=0)
        )
        self.displays = self.enterContext(
            patch.object(m, "screens", side_effect=lambda: iter([SCREEN]))
        )
        self.windows = self.enterContext(
            patch.object(
                m, "windows", side_effect=lambda **kw: iter([] if kw.get("panels") else [ITEM])
            )
        )
        self.ax = self.enterContext(patch.object(m, "_system_text_focus", return_value=None))
        self.workspace = self.enterContext(patch.object(m.AppKit, "NSWorkspace"))
        self.workspace.sharedWorkspace.return_value.frontmostApplication.return_value.processIdentifier.return_value = (
            50
        )
        self.counters = self.enterContext(
            patch.object(
                q,
                "CGEventSourceCounterForEventType",
                side_effect=AssertionError("Ordinary input must not be monitored"),
            )
        )
        self.read = self.enterContext(
            patch.object(m.native_focus, "read_text", return_value=None)
        )
        self.contains = self.enterContext(
            patch.object(m.native_focus, "contains", return_value=True)
        )
        self.hit = self.enterContext(
            patch.object(m.native_focus, "control_at", return_value=None)
        )
        self.restore = self.enterContext(patch.object(m.native_focus, "restore"))
        self.adapter = m.MacOS(screen=4)
        self.now = 0.0
        self.adapter.focus.clock = lambda: self.now
        self.adapter.focus.sleep = self.advance
        self.h = self.enterContext(Harness(self.adapter, execute=True, allow_keyboard=True))

    def advance(self, delay):
        self.now += delay

    def run_one(self, command):
        self.h.submit(command)
        return self.h.step()

    def types(self, post):
        return [self.q.CGEventGetType(call.args[1]) for call in post.call_args_list]

    def test_mouse_kinds_positions_and_scroll(self):
        q = self.q
        for op, down, up in [
            ("click", q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp),
            ("right_click", q.kCGEventRightMouseDown, q.kCGEventRightMouseUp),
            ("middle_click", q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp),
        ]:
            with self.subTest(op=op):
                self.global_post.reset_mock()
                r = self.run_one(dict(CLICK, op=op))
                self.assertEqual(r.status, "dispatched")
                self.assertEqual(self.types(self.global_post), [down, up])
                self.assertEqual(
                    tuple(q.CGEventGetLocation(self.global_post.call_args.args[1])),
                    (-1100, 170),
                )
        self.global_post.reset_mock()
        self.assertEqual(self.run_one(dict(CLICK, op="double_click")).events_sent, 4)
        counts = [
            q.CGEventGetIntegerValueField(c.args[1], q.kCGMouseEventClickState)
            for c in self.global_post.call_args_list
        ]
        self.assertEqual(counts, [1, 1, 2, 2])
        self.assertEqual(self.run_one(dict(CLICK, op="scroll", dx=2, dy=-3)).events_sent, 1)
        event = self.global_post.call_args.args[1]
        self.assertEqual(
            q.CGEventGetIntegerValueField(event, q.kCGScrollWheelEventDeltaAxis1), 3
        )
        self.assertEqual(
            q.CGEventGetIntegerValueField(event, q.kCGScrollWheelEventDeltaAxis2), -2
        )
        self.post_pid.assert_not_called()

    def test_escape_during_drag_sends_mouse_up_at_last_point(self):
        q = self.q
        self.escape.side_effect = [False, False, True]
        result = self.run_one(dict(CLICK, op="drag", to_x=0.8, to_y=0.6))
        self.assertEqual((result.status, result.reason), ("partial", "escape_pressed"))
        self.assertEqual(
            self.types(self.global_post),
            [q.kCGEventLeftMouseDown, q.kCGEventLeftMouseDragged, q.kCGEventLeftMouseUp],
        )
        _, drag, up = self.global_post.call_args_list
        self.assertEqual(q.CGEventGetLocation(drag.args[1]), q.CGEventGetLocation(up.args[1]))

    def test_window_is_pid_scoped_and_refuses_focus_loss(self):
        with Harness(self.m.MacOS(window=17), execute=True) as h:
            h.submit(CLICK)
            self.assertEqual(h.step().status, "dispatched")
            self.assertEqual([call.args[0] for call in self.post_pid.call_args_list], [50, 50])
            self.global_post.assert_not_called()
            h.submit(CLICK)
            self.workspace.sharedWorkspace.return_value.frontmostApplication.return_value.processIdentifier.return_value = (
                99
            )
            self.assertEqual(h.step().reason, "focus_lost")
            self.assertEqual(self.post_pid.call_count, 2)

    def test_target_geometry_and_pid_are_pinned(self):
        with Harness(self.m.MacOS(window=17), execute=True) as h:
            h.submit(CLICK)
            self.windows.side_effect = lambda **kw: iter([dict(ITEM, pid=88)])
            self.assertEqual(h.step().reason, "target_changed")
        self.displays.side_effect = lambda: iter([dict(SCREEN, bounds=[0, 0, 800, 600])])
        self.assertEqual(self.run_one(CLICK).reason, "target_changed")
        self.post_pid.assert_not_called()
        self.global_post.assert_not_called()

    def test_lost_permission_does_not_prompt_during_dispatch(self):
        self.permitted.return_value = False
        self.assertEqual(self.run_one(CLICK).reason, "permission_denied")
        self.request.assert_not_called()
        self.global_post.assert_not_called()
        with self.assertRaises(PermissionError):
            self.m.require_input()
        self.request.assert_called_once()

    def test_held_modifiers_do_not_stop_or_change_generated_events(self):
        q = self.q
        self.modifiers.return_value = q.kCGEventFlagMaskControl
        self.assertFalse(KEYS - set(self.m._KEYCODES))
        self.assertEqual(
            self.run_one({"op": "hotkey", "keys": "primary+shift+t"}).events_sent, 2
        )
        self.assertEqual(self.types(self.global_post), [q.kCGEventKeyDown, q.kCGEventKeyUp])
        event = self.global_post.call_args_list[0].args[1]
        self.assertEqual(q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventKeycode), 17)
        self.assertEqual(
            q.CGEventGetFlags(event), q.kCGEventFlagMaskCommand | q.kCGEventFlagMaskShift
        )
        self.assertEqual(self.run_one({"op": "key", "key": "return"}).status, "dispatched")
        self.assertEqual(q.CGEventGetFlags(self.post_pid.call_args_list[0].args[1]), 0)
        self.global_post.reset_mock()
        self.assertEqual(self.run_one(CLICK).status, "dispatched")
        for call in self.global_post.call_args_list:
            self.assertEqual(q.CGEventGetFlags(call.args[1]), 0)
        self.modifiers.assert_not_called()
        self.counters.assert_not_called()

    def test_keyboard_rejects_other_display_and_replaced_window(self):
        recipient = self.m._Recipient(OWNER, "Document")
        with patch.object(
            self.m, "_front", side_effect=[recipient, replace(recipient, title="Another tab")]
        ):
            self.assertEqual(
                self.run_one({"op": "key", "key": "space"}).reason, "recipient_changed"
            )
        self.h.resume()
        other = replace(OWNER, bounds=(-400, 100, 600, 300))
        with patch.object(self.m, "_front", return_value=self.m._Recipient(other, "Other")):
            self.assertEqual(
                self.run_one({"op": "key", "key": "space"}).reason, "outside_display"
            )
        self.post_pid.assert_not_called()

    def test_missing_or_changed_text_focus_never_types(self):
        command = dict(op="type", text="private")
        self.assertEqual(self.run_one(command).reason, "text_focus_unconfirmed")
        self.h.resume()
        self.ax.side_effect = [(50, OWNER.bounds, object()), (50, OWNER.bounds, object())]
        self.assertEqual(self.run_one(command).reason, "recipient_changed")
        self.post_pid.assert_not_called()

    def test_unicode_chunking_and_release_after_focus_change(self):
        q = self.q
        text = "a" * 15 + "😀中文"
        self.assertEqual(list(self.m._text_chunks(text)), ["a" * 15, "😀中文"])
        ctl = object()
        self.ax.return_value = (50, OWNER.bounds, ctl)
        self.read.side_effect = lambda _: TextState(
            text if self.post_pid.call_count else "", (0, 0)
        )
        result = self.run_one(dict(op="type", text=text))
        self.assertEqual(result.status, "dispatched")
        self.assertTrue(result.verified)
        self.assertEqual(result.recipient, OWNER)
        self.assertNotIn(ITEM["title"], repr(result))
        self.assertEqual(result.characters_sent, len(text))
        self.assertEqual(self.types(self.post_pid), [q.kCGEventKeyDown, q.kCGEventKeyUp] * 2)
        self.assertEqual(
            [
                q.CGEventKeyboardGetUnicodeString(call.args[1], 32, None, None)
                for call in self.post_pid.call_args_list[::2]
            ],
            [(15, "a" * 15), (4, "😀中文")],
        )
        self.assertNotIn(text, repr(result))
        self.post_pid.reset_mock()
        self.ax.side_effect = lambda: (
            None if self.post_pid.call_count else (50, OWNER.bounds, ctl)
        )
        result = self.run_one(dict(op="type", text=text))
        self.assertEqual((result.status, result.characters_sent), ("partial", 15))
        self.assertEqual(self.types(self.post_pid), [q.kCGEventKeyDown, q.kCGEventKeyUp])

    def test_click_delayed_field_type_verify_then_enter(self):
        old, new = object(), object()
        self.ax.side_effect = lambda: (50, OWNER.bounds, old if self.now < 0.08 else new)
        self.contains.side_effect = lambda control, point: control is new and point == (
            -1100,
            170,
        )

        def read(control):
            self.assertIs(control, new)
            return TextState("hello" if self.post_pid.call_count else "", (0, 0))

        self.read.side_effect = read
        self.h.submit_many([CLICK, dict(op="type", text="hello"), dict(op="key", key="return")])
        self.ax.assert_not_called()
        results = self.h.run()
        self.assertEqual([r.status for r in results], ["dispatched"] * 3)
        self.assertEqual([r.verified for r in results], [None, True, None])
        # The delayed field still needs 100 ms of stability. Return reuses the
        # verified edit without another sleep.
        self.assertGreaterEqual(self.now, 0.18)
        self.assertLess(self.now, 0.21)
        self.assertEqual(self.post_pid.call_count, 4)
        self.assertNotIn("hello", repr(results))

    def test_return_in_separate_decision_checks_the_previous_verified_field(self):
        from fast.desktop import DisplayGuard

        self.ax.return_value = (50, OWNER.bounds, object())
        self.read.side_effect = lambda _: TextState(
            "abc" if self.post_pid.called else "", (0, 0)
        )
        self.assertTrue(self.run_one(dict(op="type", text="abc")).verified)
        guard = DisplayGuard(self.adapter)
        guard.observe()
        guard.check_edit()
        action = dict(op="key", key="return")
        valid = guard.keyboard_check(action, after_edit=True)
        self.h.submit(action, is_current=valid)
        self.read.side_effect = None
        self.read.return_value = TextState("changed", (7, 0))
        with self.assertRaisesRegex(InterruptedError, "verified text changed"):
            guard.check_edit()
        self.assertEqual(self.h.step().reason, "stale")
        self.assertEqual(self.post_pid.call_count, 2)

    def test_stable_click_type_return_waits_only_once(self):
        self.ax.return_value = (50, OWNER.bounds, object())
        self.read.side_effect = lambda _: TextState(
            "hi" if self.post_pid.called else "", (0, 0)
        )
        self.h.submit_many([CLICK, dict(op="type", text="hi"), dict(op="key", key="return")])
        click, typed, enter = self.h.run()
        self.assertTrue(typed.verified)
        self.assertEqual(enter.status, "dispatched")
        self.assertAlmostEqual(self.now, 0.04)
        self.assertEqual(self.post_pid.call_count, 4)

    def test_separate_submissions_refuse_unrelated_field_after_click(self):
        self.ax.return_value = (50, OWNER.bounds, object())
        self.contains.return_value = False
        self.h.submit(CLICK)
        self.h.submit(dict(op="type", text="private"))
        self.assertEqual(self.h.run()[-1].reason, "text_focus_unconfirmed")
        self.read.assert_not_called()
        self.post_pid.assert_not_called()

    def test_unacknowledged_text_blocks_enter_even_after_resume(self):
        self.ax.return_value = (50, OWNER.bounds, object())
        self.read.return_value = TextState("old", (0, 3))
        self.h.submit_many([dict(op="type", text="new"), dict(op="key", key="return")])
        (result,) = self.h.run(verify=lambda r: True)
        self.assertEqual(
            (result.status, result.reason, result.verified),
            ("partial", "text_unverified", False),
        )
        self.assertTrue(self.h.paused)
        self.assertEqual(len(self.h.pending), 1)
        self.h.resume()
        self.assertEqual(self.h.step().reason, "focus_dependency_failed")
        self.assertEqual(self.post_pid.call_count, 2)

    def test_focus_changes_after_typing_before_enter(self):
        self.ax.return_value = (50, OWNER.bounds, object())
        self.read.side_effect = lambda _: TextState(
            "test" if self.post_pid.called else "", (0, 0)
        )
        self.h.submit_many([dict(op="type", text="test"), dict(op="key", key="return")])
        self.assertTrue(self.h.step().verified)
        self.ax.return_value = (50, OWNER.bounds, object())
        self.assertEqual(self.h.step().reason, "recipient_changed")
        self.assertEqual(self.post_pid.call_count, 2)

    def test_escape_during_focus_wait(self):
        self.h.submit(dict(op="type", text="test"))
        self.escape.side_effect = lambda: self.now >= 0.06
        self.assertEqual(self.h.step().reason, "escape_pressed")
        self.restore.assert_not_called()
        self.post_pid.assert_not_called()

    def test_cancel_during_stabilization(self):
        self.ax.return_value = (50, OWNER.bounds, object())
        self.adapter.focus.sleep = lambda _: self.h.cancel()
        self.assertEqual(self.run_one(dict(op="type", text="test")).status, "cancelled")
        self.post_pid.assert_not_called()

    def test_restore_field_once_and_send_only_confirmed_remainder(self):
        ctl = object()
        text = "a" * 16 + "b"
        self.ax.side_effect = lambda: (
            None
            if self.post_pid.call_count == 2 and not self.restore.called
            else (50, OWNER.bounds, ctl)
        )

        def read(control):
            n = min(len(text), 16 * (self.post_pid.call_count // 2))
            return TextState(text[:n], (n, 0))

        self.read.side_effect = read
        result = self.run_one(dict(op="type", text=text))
        self.assertTrue(result.verified)
        self.assertEqual(result.characters_sent, len(text))
        self.restore.assert_called_once()
        self.assertEqual(self.post_pid.call_count, 4)
        self.assertEqual(
            self.q.CGEventKeyboardGetUnicodeString(
                self.post_pid.call_args_list[2].args[1], 32, None, None
            ),
            (1, "b"),
        )

    def test_uncertain_partial_prefix_is_never_replayed(self):
        ctl = object()
        self.ax.side_effect = lambda: (
            None
            if self.post_pid.call_count == 2 and not self.restore.called
            else (50, OWNER.bounds, ctl)
        )
        self.read.return_value = TextState("", (0, 0))
        result = self.run_one(dict(op="type", text="a" * 20))
        self.assertEqual(result.reason, "text_partial_unconfirmed")
        self.assertEqual(self.post_pid.call_count, 2)

    def test_unreadable_and_secure_fields(self):
        self.ax.return_value = (50, OWNER.bounds, object())
        self.assertEqual(self.run_one(dict(op="type", text="test")).reason, "text_unverifiable")
        self.h.resume()
        self.ax.side_effect = InterruptedError("secure_field")
        self.assertEqual(self.run_one(dict(op="type", text="test")).reason, "secure_field")
        self.post_pid.assert_not_called()

    def test_click_restore_after_lost_focus_and_recheck(self):
        ctl = self.hit.return_value = object()
        self.read.side_effect = lambda _: TextState(
            "hi" if self.post_pid.called else "", (0, 0)
        )

        def recover(expected, observed, send):
            self.assertIs(expected.control, ctl)
            send(lambda: setattr(self.ax, "return_value", (50, OWNER.bounds, ctl)))

        self.restore.side_effect = recover
        self.h.submit_many([CLICK, dict(op="type", text="hi")])
        click, typed = self.h.run()
        self.assertTrue(typed.verified, typed)
        self.restore.assert_called_once()
        self.hit.assert_called_once_with(OWNER, (-1100, 170))

    def test_escape_during_recovery_blocks_focus_write(self):
        self.ax.return_value = (50, OWNER.bounds, object())
        self.h.submit(dict(op="type", text="hi"))
        self.ax.return_value = None
        change = Mock()

        def recover(expected, observed, send):
            self.escape.return_value = True
            send(change)

        self.restore.side_effect = recover
        self.assertEqual(self.h.step().reason, "escape_pressed")
        change.assert_not_called()
        self.post_pid.assert_not_called()

    def test_confirmed_value_changed_before_return(self):
        self.ax.return_value = (50, OWNER.bounds, object())
        self.read.side_effect = lambda _: TextState(
            "hi" if self.post_pid.called else "", (0, 0)
        )
        self.h.submit_many([dict(op="type", text="hi"), dict(op="key", key="return")])
        self.assertTrue(self.h.step().verified)
        self.read.side_effect = None
        self.read.return_value = TextState("other", (5, 0))
        self.assertEqual(self.h.step().reason, "text_changed")
        self.assertEqual(self.post_pid.call_count, 2)

    def test_focus_lost_after_final_event_rechecks_without_retyping(self):
        field = object()

        def focused():
            if self.post_pid.called and not self.restore.called:
                return None
            return (50, OWNER.bounds, field)

        self.ax.side_effect = focused
        self.read.side_effect = lambda _: TextState(
            "hi" if self.post_pid.called else "", (0, 0)
        )
        result = self.run_one(dict(op="type", text="hi"))
        self.assertTrue(result.verified)
        self.assertEqual(self.post_pid.call_count, 2)
        self.restore.assert_called_once()

    def test_wait_during_focus_settling_requeues_unsent_action(self):
        ctl = object()
        self.ax.return_value = (50, OWNER.bounds, ctl)
        self.read.side_effect = lambda _: TextState(
            "hi" if self.post_pid.called else "", (0, 0)
        )
        self.adapter.focus.sleep = lambda _: self.h.set_wait(1, True)
        self.h.submit(dict(op="type", text="hi"), action_id="type")
        self.assertIsNone(self.h.step())
        self.assertEqual(self.h.pending, ("type",))
        self.post_pid.assert_not_called()
        self.adapter.focus.sleep = self.advance
        self.h.set_wait(2, False)
        self.assertTrue(self.h.step().verified)

    def test_overlay_clear_releases_image(self):
        from harness.overlay import Overlay

        with patch.object(Overlay, "_mac"):
            self.assertEqual(
                self.run_one(dict(op="marker", points=[[0, 0], [1, 1]])).status, "dispatched"
            )
            self.assertIsNotNone(self.adapter._overlay.image.getbbox())
            self.assertEqual(self.run_one(dict(op="clear")).status, "dispatched")
            self.assertIsNone(self.adapter._overlay.image.getbbox())
        self.global_post.assert_not_called()

    def test_cli_preview_never_requests_access_and_rejects_invalid_batches(self):
        argv = ["harness", "run", "--screen", "4", "--action", json.dumps(CLICK)]
        with patch("sys.argv", argv), redirect_stdout(io.StringIO()) as out:
            main()
        self.assertEqual(json.loads(out.getvalue())["status"], "preview")
        self.permitted.return_value = False
        with patch(
            "sys.argv", argv + ["--execute", "--action", '{"op":"click","x":0,"x":1,"y":0}']
        ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main()
        self.request.assert_not_called()
        self.global_post.assert_not_called()


@unittest.skipUnless(
    sys.platform == "darwin" and find_spec("Quartz") and find_spec("ApplicationServices"),
    "requires macOS and requirements-harness.txt",
)
class AccessibilityTests(unittest.TestCase):
    def setUp(self):
        from harness.focus import macos as native
        from harness.focus import Recipient

        self.native = native
        self.ax = ax = native.ax
        self.win, self.app, self.control = object(), object(), object()
        self.expected = Recipient(OWNER, "Window", self.control)
        self.other = Recipient(replace(OWNER, pid=60, id=20), "Other")
        self.values = {
            (self.app, ax.kAXWindowsAttribute): [self.win],
            (self.app, ax.kAXFocusedWindowAttribute): self.win,
            (self.control, ax.kAXWindowAttribute): self.win,
        }
        self.enterContext(patch.object(ax, "AXIsProcessTrusted", return_value=True))
        self.enterContext(
            patch.object(ax, "AXUIElementCreateApplication", return_value=self.app)
        )
        self.enterContext(patch.object(ax, "AXUIElementSetMessagingTimeout"))
        self.enterContext(patch.object(native, "ax_bounds", return_value=OWNER.bounds))
        self.enterContext(
            patch.object(native, "read_ax", side_effect=lambda o, k: self.values.get((o, k)))
        )
        self.write = self.enterContext(
            patch.object(ax, "AXUIElementSetAttributeValue", return_value=0)
        )

    def test_controller_handoff_can_raise_a_separate_window_in_the_same_app(self):
        self.values[self.app, self.ax.kAXFrontmostAttribute] = True
        guard = Mock()
        with patch.object(self.ax, "AXUIElementPerformAction", return_value=0) as raise_ax:
            self.native.raise_window(OWNER, guard)
            guard.assert_called_once()
            raise_ax.assert_called_once_with(self.win, self.ax.kAXRaiseAction)
        self.write.assert_not_called()

    def test_cancel_or_modal_sheet_prevents_controller_activation(self):
        with patch.object(self.ax, "AXUIElementPerformAction") as raise_ax:
            with self.assertRaises(InterruptedError):
                self.native.raise_window(OWNER, Mock(side_effect=InterruptedError("cancel")))
            self.values[self.win, self.ax.kAXMinimizedAttribute] = True
            with self.assertRaises(InterruptedError):
                self.native.raise_window(OWNER, Mock())
            raise_ax.assert_not_called()
        self.write.assert_not_called()

    def test_only_restore_verified_window_or_field(self):
        self.native.restore(self.expected, self.other, lambda change: change())
        self.write.assert_called_once_with(self.app, self.ax.kAXFrontmostAttribute, True)
        self.write.reset_mock()
        self.native.restore(self.expected, self.expected.owner(), lambda change: change())
        self.write.assert_called_once_with(self.control, self.ax.kAXFocusedAttribute, True)

    def test_ambiguous_and_modal_windows_cannot_be_raised(self):
        self.values[self.win, self.ax.kAXModalAttribute] = True
        with self.assertRaisesRegex(InterruptedError, "focus_lost"):
            self.native.restore(self.expected, self.other, lambda change: change())
        self.values[self.app, self.ax.kAXWindowsAttribute].append(object())
        with self.assertRaisesRegex(InterruptedError, "ambiguous_focus"):
            self.native.restore(self.expected, self.other, lambda change: change())
        self.write.assert_not_called()

    def test_real_ax_range_and_secure_field_exclusion(self):
        ax = self.ax
        self.values[self.control, ax.kAXValueAttribute] = "😀"
        self.values[self.control, ax.kAXSelectedTextRangeAttribute] = ax.AXValueCreate(
            ax.kAXValueCFRangeType, (0, 2)
        )
        self.assertEqual(self.native.read_text(self.control), TextState("😀", (0, 2)))
        self.values[self.control, ax.kAXSubroleAttribute] = ax.kAXSecureTextFieldSubrole
        with self.assertRaisesRegex(InterruptedError, "secure_field"):
            self.native.read_text(self.control)
