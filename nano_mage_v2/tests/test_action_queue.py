"""Exercise the sequential consumer without posting any operating system events."""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from harness import ActionQueue, Target
from harness.__main__ import _sequence, main


ACTIONS = [dict(op="click", x=x, y=0.5) for x in (0, 0.5, 1)]
IDS = ("A1", "A2", "A3")


class Sink:
    target = Target("screen", 1, (0, 0, 101, 101))

    def __init__(self):
        self.points = []

    def bind(self, command):
        return None

    def dispatch(self, command, binding, send):
        send(lambda: self.points.append(command["point"]))

    def close(self):
        pass


class ActionQueueTests(unittest.TestCase):
    def setUp(self):
        self.sink = Sink()
        self.q = self.enterContext(ActionQueue(self.sink, execute=True))

    def submit(self):
        return self.q.submit_many(ACTIONS, action_ids=IDS)

    def test_batch_rejection_is_atomic_and_does_not_burn_ids(self):
        with self.assertRaises(ValueError):
            self.q.submit_many([ACTIONS[0], {"op": "bad"}], action_ids=IDS[:2])
        with self.assertRaises(ValueError):
            self.q.submit_many(ACTIONS, action_ids=["x", "x", "z"])
        with self.assertRaises(ValueError):
            self.q.submit_many(ACTIONS, action_ids=["a"])
        with self.assertRaises(OverflowError):
            self.q.submit_many([ACTIONS[0]] * 129)
        self.assertEqual(self.q.pending, ())
        self.assertEqual(self.submit(), IDS)
        with self.assertRaises(ValueError):
            self.q.submit_many([ACTIONS[1], ACTIONS[2]], action_ids=["A4", "A3"])
        self.assertEqual(self.q.pending, IDS)

    def test_ordered_verification_before_next_operation(self):
        self.submit()
        order = []

        def verify(r):
            order.append("check " + r.action_id)
            self.assertEqual(self.q.active, r.action_id)
            return len(self.sink.points) == IDS.index(r.action_id) + 1

        receipts = self.q.run(
            verify=verify, on_receipt=lambda r: order.append("receipt " + r.action_id)
        )
        self.assertEqual(order, [f"{step} {i}" for i in IDS for step in ("check", "receipt")])
        self.assertEqual(self.sink.points, [(0, 50), (50, 50), (100, 50)])
        self.assertTrue(all(r.verified for r in receipts))
        self.assertTrue(
            all(a.finished_ns <= b.started_ns for a, b in zip(receipts, receipts[1:]))
        )
        self.assertIsNone(self.q.active)
        self.assertEqual(self.q.run(), [])

    def test_no_next_input_after_failed_check(self):
        self.submit()
        results = self.q.run(verify=lambda r: r.action_id != "A2")
        self.assertEqual([r.verified for r in results], [True, False])
        self.assertEqual(results[-1].status, "dispatched")
        self.assertEqual(results[-1].reason, "verification_failed")
        self.assertTrue(self.q.paused)
        self.assertEqual(self.q.pending, ("A3",))
        self.assertIsNone(self.q.step())
        self.assertEqual(len(self.sink.points), 2)

    def test_verifier_error_pauses_without_leaking_text(self):
        self.submit()

        def check(r):
            raise RuntimeError("sensitive")

        (result,) = self.q.run(verify=check)
        self.assertFalse(result.verified)
        self.assertNotIn("sensitive", repr(result))
        self.assertTrue(self.q.paused)
        self.assertEqual(self.q.pending, IDS[1:])

    def test_resume_requires_both_gates_and_one_consumer(self):
        self.submit()
        gate = threading.Event()

        def hold(r):
            if r.action_id == "A1":
                self.q.pause()
                self.q.set_wait(5, True)
                gate.set()

        with ThreadPoolExecutor(1) as pool:
            work = pool.submit(self.q.run, on_receipt=hold)
            try:
                self.assertTrue(gate.wait(2))
                self.assertFalse(self.q.set_wait(4, False))
                self.assertTrue(self.q.set_wait(6, False))
                self.assertTrue(self.q.paused)
                self.assertEqual(self.q.pending, IDS[1:])
                with self.assertRaises(RuntimeError):
                    self.q.step()
            finally:
                self.q.resume()
                self.q.set_wait(7, False)
            results = work.result(timeout=2)
        self.assertEqual([r.action_id for r in results], list(IDS))

    def test_cancel_wakes_waiter_without_consuming_new_batch(self):
        self.submit()
        held = threading.Event()

        def hold(r):
            self.q.set_wait(2, True)
            held.set()

        with ThreadPoolExecutor(1) as pool:
            work = pool.submit(self.q.run, on_receipt=hold)
            try:
                self.assertTrue(held.wait(2))
            finally:
                cancelled = self.q.cancel()
            self.q.submit(ACTIONS[2], action_id="next")
            self.q.set_wait(3, False)
            self.assertEqual([r.action_id for r in work.result(timeout=2)], ["A1"])
        self.assertEqual([r.action_id for r in cancelled], ["A2", "A3"])
        self.assertEqual(self.q.pending, ("next",))
        self.assertEqual(len(self.sink.points), 1)

    def test_preview_does_not_claim_verification(self):
        with ActionQueue(self.sink) as preview:
            preview.submit_many(ACTIONS)
            receipts = preview.run(verify=lambda _: self.fail("Preview should not verify"))
        self.assertTrue(all(r.status == "preview" and r.verified is None for r in receipts))
        self.assertFalse(self.sink.points)

    def test_blocked_head_stops_the_batch_without_repeating_input(self):
        self.q.submit_many(ACTIONS, action_ids=IDS, is_current=lambda: not self.sink.points)
        receipts = self.q.run()
        self.assertEqual([r.status for r in receipts], ["dispatched", "blocked"])
        self.assertEqual(receipts[1].reason, "stale")
        self.assertTrue(self.q.paused)
        self.assertEqual(self.q.pending, ("A3",))
        self.assertEqual(self.sink.points, [(0, 50)])

    def test_sequence_file_rejects_duplicate_fields_and_wrong_shape(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "actions.json"
            for text in ("{}", "[]", '[{"op":"type","op":"click"}]'):
                path.write_text(text)
                with self.assertRaises(ValueError):
                    _sequence(path)
            path.write_text(json.dumps(ACTIONS))
            self.assertEqual(_sequence(path), ACTIONS)

    @unittest.skipUnless(
        sys.platform == "darwin" and os.getenv("NANOMAGE_QUEUE_DEMO") == "1",
        "opt-in Cocoa window",
    )
    def test_native_focus_recovery_and_utf16_selection(self):
        from harness.demo import Demo

        demo = Demo()
        with ActionQueue(demo, execute=True, allow_keyboard=True) as queue:
            queue.submit_many([dict(op="click", x=0.35, y=0.38), dict(op="type", text="hi")])
            self.assertEqual(queue.step().status, "dispatched")
            demo.window.makeFirstResponder_(None)
            self.assertIsNone(demo.form.field.currentEditor())
            result = queue.step()
            self.assertTrue(result.verified, result)
            editor = demo.form.field.currentEditor()
            self.assertEqual(editor.string(), "hi")
            editor.setSelectedRange_((0, 1))
            queue.submit(dict(op="type", text="😀"))
            self.assertTrue(queue.step().verified)
            self.assertEqual(editor.string(), "😀i")
            editor.setSelectedRange_((0, 2))
            queue.submit(dict(op="type", text="H"))
            self.assertTrue(queue.step().verified)
            self.assertEqual(editor.string(), "Hi")

    @unittest.skipUnless(
        sys.platform in ("darwin", "win32") and os.getenv("NANOMAGE_QUEUE_DEMO") == "1",
        "opt-in native window",
    )
    def test_native_demo(self):
        with patch.object(sys, "argv", ["harness", "demo", "--execute"]), redirect_stdout(
            io.StringIO()
        ) as out:
            self.assertIsNone(main())
        results = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["action_id"] for r in results], ["A1", "A2", "A3", "A4"])
        self.assertTrue(all(r["verified"] for r in results))
