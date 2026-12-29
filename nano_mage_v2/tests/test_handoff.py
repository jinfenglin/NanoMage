"""Window handoff tests with synthetic recipients and no desktop input."""

import asyncio
import time
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from fast import Decision, FastLoop, Review
from fast.desktop import DisplayGuard
from fast.handoff import WindowHandoff, read_front
from fast.loop import ViewMismatch
from harness import Target
from harness.focus import Recipient

SCREEN = Target("screen", 4, (0, 0, 640, 480))
CHAT = Recipient(Target("window", 1, (-700, 0, 600, 400), 22), "NanoMage · Chat")
APP = Recipient(Target("window", 2, (20, 0, 600, 400), 22), "Document", object())
OTHER = Recipient(Target("window", 3, (10, 0, 500, 300), 33), "Another app")


class HandoffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.front = CHAT
        self.active = True
        self.changed = asyncio.Event()
        self.send = AsyncMock()
        self.adapter = Mock(target=SCREEN)
        self.adapter.front.side_effect = lambda typing: self.front
        self.adapter.normal_window.return_value = True
        self.adapter.escape_pressed.return_value = False
        self.adapter.activation_stamp.return_value = (1, 2)
        self.focus = WindowHandoff(self.adapter, [(22, 1)])

    def confirmed(self, recipient=APP, status="done"):
        self.focus.before_input()
        self.focus.observe_result(recipient)
        self.focus.remember("Open my document", Review(status, "Document is visible."))

    async def acquire(self):
        return await self.focus.acquire(lambda: self.active, self.send, self.changed)

    async def test_ready_window_never_waits_or_raises(self):
        self.front = APP
        self.assertEqual(await self.acquire(), APP.owner())
        self.adapter.return_to_window.assert_not_called()
        self.send.assert_not_called()

    async def test_manual_first_target_wakes_on_capture_and_ignores_other_displays(self):
        def target(recipient):
            if recipient.window.bounds[0] < 0:
                raise InterruptedError("outside_display")

        self.adapter.check_target.side_effect = target
        self.front = replace(CHAT, title="Other")
        started = asyncio.Event()
        self.send.side_effect = lambda *args, **kwargs: started.set()
        task = asyncio.create_task(self.acquire())
        await asyncio.wait_for(started.wait(), 1)
        self.assertFalse(task.done())
        self.front = APP
        self.changed.set()
        self.assertEqual(await asyncio.wait_for(task, 0.15), APP.owner())
        self.adapter.return_to_window.assert_not_called()

    async def test_same_pid_different_windows_restore_once(self):
        self.confirmed()

        def restore(owner, source, current):
            self.assertTrue(current())
            self.assertEqual(source, CHAT)
            self.assertEqual(owner, APP.owner())
            self.assertIsNone(owner.control)
            self.front = APP

        self.adapter.return_to_window.side_effect = restore
        self.assertEqual(await self.acquire(), APP.owner())
        self.adapter.return_to_window.assert_called_once()
        self.assertEqual(self.send.call_args.kwargs["handoff"], "restore")

    async def test_missing_ambiguous_unknown_or_same_window_cannot_be_raised(self):
        for src, exists in [
            (CHAT, False),
            (replace(CHAT, window=APP.window), True),
            (replace(CHAT, window=replace(CHAT.window, pid=80)), True),
            (replace(CHAT, title="Report on NanoMage · Chat"), True),
        ]:
            with self.subTest(src=src), patch("fast.handoff.SELECT_TIMEOUT", 0):
                self.front = src
                self.adapter.normal_window.return_value = True
                self.confirmed()
                self.adapter.normal_window.return_value = exists
                with self.assertRaises(ViewMismatch):
                    await self.acquire()
                self.assertIsNone(self.focus.owner)
                self.adapter.return_to_window.assert_not_called()

    async def test_takeover_never_raises_or_targets_the_new_app(self):
        self.confirmed()
        self.front = OTHER
        with self.assertRaisesRegex(ViewMismatch, "different window"):
            await self.acquire()
        self.adapter.return_to_window.assert_not_called()
        self.assertIsNone(self.focus.context)

    async def test_switch_during_restoration_never_chases_another_window(self):
        self.confirmed()
        self.adapter.return_to_window.side_effect = lambda *args: setattr(self, "front", OTHER)
        with self.assertRaisesRegex(ViewMismatch, "Focus changed"):
            await self.acquire()
        self.adapter.return_to_window.assert_called_once()

    async def test_human_input_or_cancel_during_return_prevents_activation(self):
        self.confirmed()
        self.send.side_effect = lambda *a, **kw: setattr(
            self.adapter.activation_stamp, "return_value", (2, 2)
        )
        with self.assertRaisesRegex(ViewMismatch, "interrupted"):
            await self.acquire()
        self.confirmed()
        self.send.side_effect = lambda *a, **kw: setattr(self, "active", False)
        self.assertIsNone(await self.acquire())
        self.adapter.return_to_window.assert_not_called()

    async def test_cancel_wakes_manual_selection(self):
        started = asyncio.Event()
        self.send.side_effect = lambda *a, **kw: started.set()
        task = asyncio.create_task(self.acquire())
        await asyncio.wait_for(started.wait(), 1)
        self.active = False
        self.changed.set()
        self.assertIsNone(await asyncio.wait_for(task, 0.15))
        self.adapter.return_to_window.assert_not_called()

    async def test_retry_transient_focus_only(self):
        self.adapter.front.side_effect = [InterruptedError("focus_unconfirmed"), APP]
        self.assertEqual(await read_front(self.adapter), APP)
        self.adapter.refresh_focus.assert_called_once()
        self.adapter.front.side_effect = InterruptedError("secure_field")
        with self.assertRaisesRegex(InterruptedError, "secure_field"):
            await read_front(self.adapter)
        self.adapter.refresh_focus.assert_called_once()
        self.adapter.front.side_effect = InterruptedError("focus_unconfirmed")
        with patch("fast.handoff.FOCUS_TIMEOUT", 0), self.assertRaisesRegex(
            ViewMismatch, "foreground"
        ):
            await read_front(self.adapter)

    async def test_no_recall_for_unverified_panel_controller_or_manual_change(self):
        self.confirmed(status="pending")
        self.assertIsNone(self.focus.owner)
        self.confirmed(CHAT)
        self.assertIsNone(self.focus.owner)
        self.adapter.normal_window.return_value = False
        self.confirmed()
        self.assertIsNone(self.focus.owner)
        self.adapter.normal_window.return_value = True
        self.focus.before_input()
        self.adapter.activation_stamp.return_value = (2, 2)
        self.focus.observe_result(OTHER)
        self.focus.remember("Test", Review("done", "Done"))
        self.assertIsNone(self.focus.owner)
        self.adapter.check_target.side_effect = InterruptedError("outside_display")
        self.confirmed()
        self.assertIsNone(self.focus.owner)

    async def test_return_to_controller_during_decode_preserves_observed_owner(self):
        self.focus.before_input()
        self.focus.observe_result(APP)
        self.adapter.activation_stamp.return_value = (3, 2)
        self.focus.remember("Open document", Review("done", "Document open"))
        self.assertEqual(self.focus.owner, APP.owner())
        self.assertIsNone(self.focus.owner.control)

    async def test_switch_during_initial_capture_invalidates_decision(self):
        self.front = OTHER
        guard = DisplayGuard(self.adapter)
        with self.assertRaisesRegex(ViewMismatch, "changed before inference"):
            await guard.observe_ready(expected=APP.owner())

    async def test_handler_waits_for_confirmation_after_raise(self):
        self.confirmed()
        raised = asyncio.Event()
        loop = asyncio.get_running_loop()
        self.adapter.return_to_window.side_effect = lambda *_: loop.call_soon_threadsafe(raised.set)
        task = asyncio.create_task(self.acquire())
        await asyncio.wait_for(raised.wait(), 1)
        self.assertFalse(task.done())
        self.front = APP
        self.changed.set()
        self.assertEqual(await asyncio.wait_for(task, 1), APP.owner())
        self.adapter.return_to_window.assert_called_once()

    async def test_live_followup_keeps_verified_result_but_no_previous_actions(self):
        guard = DisplayGuard(self.adapter)
        guard.handoff = self.focus
        self.front = OTHER
        paper = Image.new("RGB", (160, 90), "white")
        home = Image.new("RGB", (160, 90), "black")

        def dispatch(command, binding, commit):
            commit(lambda: setattr(self, "front", APP))

        self.adapter.dispatch.side_effect = dispatch
        guard.capture.sample = AsyncMock(side_effect=lambda: (time.monotonic(), home))
        policy = Mock()
        policy.decide.side_effect = [
            Decision("click", action=dict(op="click", x=0.5, y=0.5)),
            Decision("wait", "Which page?"),
            Decision("reply", "A document"),
        ]
        policy.review.return_value = Review("done", "The document opened.")

        def activate(*_):
            self.front = APP

        self.adapter.return_to_window.side_effect = activate
        loop = FastLoop(
            self.adapter,
            self.send,
            guard=guard,
            policy=policy,
            native=True,
            live=True,
            handoff=self.focus,
        )
        self.addCleanup(loop.close)

        async def stream():
            while True:
                loop.frame(time.monotonic(), (home if self.front == OTHER else paper).copy())
                await asyncio.sleep(0.01)

        capture = asyncio.create_task(stream())
        try:
            for goal in ["Open a document", "Go to the next page", "Open page 2 instead"]:
                loop.command(goal)
                await asyncio.wait_for(loop._turn(loop.revision), 2)
                self.front = CHAT
            self.assertEqual(self.adapter.dispatch.call_count, 1)
            self.assertEqual(self.adapter.return_to_window.call_count, 2)
            call = policy.decide.call_args
            self.assertEqual(
                call.args[1], "Go to the next page\nUser clarification: Open page 2 instead"
            )
            self.assertEqual(call.args[2], [])
            self.assertEqual(
                call.args[3][0],
                dict(completed_request="Open a document", verified_result="The document opened."),
            )
            self.assertEqual(call.args[3][-1], ("Go to the next page", "Which page?"))
            self.assertTrue(call.kwargs["clarifying"])
            self.assertEqual(call.args[0].frames[-1], paper)
            loop.cancel()
            self.assertIsNone(self.focus.owner)
            self.assertIsNone(self.focus.context)
        finally:
            capture.cancel()
            await asyncio.gather(capture, return_exceptions=True)
