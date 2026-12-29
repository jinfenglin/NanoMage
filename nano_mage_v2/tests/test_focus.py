"""Focus policy tests independent of OS permissions and real time."""

import unittest
from unittest.mock import Mock

from harness import Target
from harness.focus import FocusManager, Recipient, TextState


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.owner = Target("window", 1, (0, 0, 400, 200), 50)
        self.field = Recipient(self.owner, "private title", object())
        self.other = Recipient(Target("window", 2, self.owner.bounds, 60), "other")
        self.now = 0
        self.backend = Mock()
        self.backend.escape_pressed.return_value = False
        self.backend.front.return_value = self.field
        self.focus = FocusManager(self.backend, clock=lambda: self.now, sleep=self.sleep)
        self.ctx = self.focus.plan()

    def sleep(self, seconds):
        self.now += seconds

    def acquire(self):
        return self.focus.acquire(self.ctx, typing=True, send=lambda _: None)

    def verify_edit(self):
        state = TextState("hello", (5, 0))
        self.backend.read.return_value = state
        self.focus.verify(self.ctx, state, lambda _: None)

    def test_new_field_then_recent_verified_field(self):
        self.assertEqual(self.acquire(), self.field)
        self.assertAlmostEqual(self.now, 0.04)
        self.verify_edit()
        self.backend.front.reset_mock()
        self.assertEqual(self.acquire(), self.field)
        self.backend.front.assert_called_once()
        self.assertAlmostEqual(self.now, 0.04)
        # Reuse is consumed, even when the next acquisition is immediate.
        self.assertEqual(self.acquire(), self.field)
        self.assertAlmostEqual(self.now, 0.08)

    def test_verified_focus_expires_during_a_hold(self):
        self.verify_edit()
        self.now = 0.25
        self.assertEqual(self.acquire(), self.field)
        self.assertAlmostEqual(self.now, 0.29)

    def test_loss_invalidates_recent_verification_even_if_field_returns(self):
        self.verify_edit()
        self.backend.front.side_effect = lambda _: self.other if self.now < 0.02 else self.field
        self.assertEqual(self.acquire(), self.field)
        self.assertGreaterEqual(self.now, 0.12)
        self.backend.restore.assert_not_called()

    def test_recent_verification_cannot_override_escape(self):
        self.verify_edit()
        self.backend.escape_pressed.return_value = True
        with self.assertRaisesRegex(InterruptedError, "escape_pressed"):
            self.acquire()

    def test_transient_loss_settles_without_restoration(self):
        self.backend.front.side_effect = lambda _: self.other if self.now < 0.08 else self.field
        self.assertEqual(self.acquire(), self.field)
        self.assertGreaterEqual(self.now, 0.18)
        self.backend.restore.assert_not_called()

    def test_other_app_only_restored_once_and_rechecked(self):
        self.backend.front.return_value = self.other
        with self.assertRaisesRegex(InterruptedError, "recipient_changed"):
            self.acquire()
        self.backend.restore.assert_called_once()
        self.assertEqual(self.ctx.expected, self.field)
        self.assertLessEqual(self.now, 1)

    def test_activation_accepted_only_after_focus_returns(self):
        self.backend.front.return_value = self.other

        def activate(expected, observed, send):
            self.assertEqual((expected, observed), (self.field, self.other))
            self.backend.front.return_value = self.field

        self.backend.restore.side_effect = activate
        self.assertEqual(self.acquire(), self.field)
        self.backend.restore.assert_called_once()
        self.assertGreaterEqual(self.now, 0.2)

    def test_selection_is_in_utf16_units_and_never_in_repr(self):
        original = TextState("😺private!", (2, 7))
        self.assertEqual(original.insert("😀"), TextState("😺😀!", (4, 0)))
        self.assertIsNone(TextState("😺", (1, 0)).insert("x"))
        self.assertIsNone(TextState("abc", (-1, 2)).insert("x"))
        self.assertIsNone(TextState("abc", None).insert("x"))
        self.assertEqual(TextState("", None).insert("x"), TextState("x", (1, 0)))
        self.assertNotIn("private", repr((original, self.ctx, self.field)))

    def test_automatic_recovery_does_not_reverse_intentional_app_switch(self):
        self.focus.keyboard(
            {"op": "hotkey", "keys": ["cmd", "tab"]}, self.ctx, lambda _: None, lambda _: None
        )
        self.backend.front.return_value = self.other
        with self.assertRaisesRegex(InterruptedError, "recipient_changed"):
            self.acquire()
        self.backend.restore.assert_not_called()
