"""Queue and action contract tests use only a synthetic target."""

import json
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from harness import Harness, Target, resolve


CLICK = {"op": "click", "x": 0.5, "y": 0.25}
BOUNDS = (-1200, 50, 1001, 801)


class Fake:
    target = Target("screen", 5, BOUNDS)

    def __init__(self):
        self.posts = []
        self.closed = False
        self.before = lambda: None

    def bind(self, command):
        return None

    def dispatch(self, command, binding, send):
        self.before()
        send(lambda: self.posts.append(command))

    def close(self):
        self.closed = True


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.adapter = Fake()
        self.h = self.enterContext(Harness(self.adapter, execute=True))

    def test_wait_blocks_existing_and_new_work_and_cannot_undo_pause(self):
        h = self.h
        h.submit(CLICK, action_id="A")
        self.assertTrue(h.set_wait(1, True))
        self.assertTrue(h.set_wait(1, True))
        h.submit(CLICK, action_id="B")
        h.set_wait(3, True)
        self.assertFalse(h.set_wait(2, False))
        self.assertFalse(h.set_wait(3, False))
        self.assertIsNone(h.step())
        h.pause()
        self.assertTrue(h.set_wait(4, False))
        self.assertIsNone(h.step())
        self.assertEqual(h.pending, ("A", "B"))
        h.resume()
        self.assertEqual([h.step().action_id, h.step().action_id], ["A", "B"])
        self.assertFalse(h.set_wait(2, True))
        self.assertIsNone(h.step())

    def test_cancel_removes_work_even_while_held(self):
        h = self.h
        h.set_wait(5, True)
        h.submit(CLICK, action_id="first")
        receipts = h.cancel()
        self.assertEqual([r.status for r in receipts], ["cancelled"])
        self.assertIsNone(receipts[0].started_ns)
        self.assertTrue(h.waiting)
        h.resume()
        self.assertIsNone(h.step())
        h.set_wait(6, False)
        self.assertIsNone(h.step())
        self.assertFalse(self.adapter.posts)
        with self.assertRaises(ValueError):
            h.submit(CLICK, action_id="first")

    def test_pause_race_requeues_unsent_head_and_rejects_concurrent_consumer(self):
        entered, release = threading.Event(), threading.Event()

        def before():
            entered.set()
            self.assertTrue(release.wait(2))

        self.adapter.before = before
        self.h.submit(CLICK, action_id="first")
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(self.h.step)
            try:
                self.assertTrue(entered.wait(1))
                self.h.submit(CLICK, action_id="second")
                with self.assertRaises(RuntimeError):
                    self.h.step()
                self.h.set_wait(11, True)
            finally:
                release.set()
            self.assertIsNone(task.result(timeout=2))
        self.assertFalse(self.adapter.posts)
        self.assertEqual(self.h.pending, ("first", "second"))
        self.h.set_wait(12, False)
        self.assertEqual(self.h.step().action_id, "first")

    def test_cancel_during_preflight(self):
        self.h.submit(CLICK)
        self.adapter.before = self.h.cancel
        self.assertEqual(self.h.step().status, "cancelled")
        self.assertFalse(self.adapter.posts)

    def test_partial_action_gets_release_and_never_replays(self):
        def gesture(command, binding, send):
            send(lambda: self.adapter.posts.append("down"))
            self.h.set_wait(1, True)
            try:
                send(lambda: self.adapter.posts.append("drag"))
            finally:
                send(lambda: self.adapter.posts.append("up"), release=True)

        self.adapter.dispatch = gesture
        self.h.submit(CLICK)
        self.h.submit(CLICK, action_id="next")
        r = self.h.step()
        self.assertEqual((r.status, r.events_sent), ("partial", 2))
        self.assertEqual(self.adapter.posts, ["down", "up"])
        self.h.set_wait(2, False)
        self.assertTrue(self.h.paused)
        self.assertEqual(self.h.pending, ("next",))
        self.assertIsNone(self.h.step())

    def test_stale_observation_stops_following_actions(self):
        self.h.submit(CLICK, is_current=lambda: False)
        self.h.submit(CLICK)
        receipt = self.h.step()
        self.assertEqual((receipt.status, receipt.reason), ("blocked", "stale"))
        self.assertIsNone(self.h.step())
        self.assertFalse(self.adapter.posts)

    def test_preview_and_redaction(self):
        with Harness(self.adapter) as h:
            h.submit({"op": "type", "text": "sensitive"})
            r = h.step()
            self.assertEqual(r.operation, {"op": "type", "characters": 9})
            self.assertEqual(r.status, "preview")
            self.assertLessEqual(r.queued_ns, r.started_ns)
            self.assertLessEqual(r.started_ns, r.finished_ns)
            self.assertNotIn("sensitive", json.dumps(asdict(r)))
            self.assertEqual(r.events_sent, 0)
        self.assertTrue(self.adapter.closed)
        self.assertFalse(self.adapter.posts)
        with self.assertRaises(RuntimeError):
            h.submit(CLICK)

    def test_keyboard_opt_in_and_idempotency(self):
        self.h.submit({"op": "key", "key": "return"}, action_id="once")
        self.assertEqual(self.h.step().reason, "keyboard_disabled")
        with self.assertRaises(ValueError):
            self.h.submit(CLICK, action_id="once")
        self.assertFalse(self.adapter.posts)
        with self.assertRaises(ValueError):
            Harness(self.adapter, execute="false")

    def test_arguments_are_detached_at_enqueue(self):
        a = {"op": "stroke", "points": [[0, 0], [1, 1]]}
        self.h.submit(a)
        a["points"][0][0] = 1
        r = self.h.step()
        self.assertEqual(r.operation["path"], [(-1200, 50), (-200, 850)])
        self.assertEqual(r.status, "dispatched")

    def test_adapter_error_is_safe_and_stops_queue(self):
        def broken():
            raise OSError("private details")

        self.adapter.before = broken
        self.h.submit(CLICK)
        receipt = self.h.step()
        self.assertEqual((receipt.status, receipt.reason), ("failed", "OSError"))
        self.assertNotIn("private", str(receipt))
        self.assertTrue(self.h.paused)


class ActionTests(unittest.TestCase):
    def test_coordinate_and_key_aliases(self):
        self.assertEqual(resolve(CLICK, BOUNDS), dict(op="click", point=(-700, 250)))
        self.assertEqual(resolve(dict(CLICK, button="right"), BOUNDS)["op"], "right_click")
        self.assertEqual(
            resolve(dict(op="hotkey", keys="primary+Shift+t"), BOUNDS)["keys"],
            ["ctrl" if sys.platform == "win32" else "cmd", "shift", "t"],
        )
        self.assertEqual(resolve(dict(op="press", key="enter"), BOUNDS)["key"], "return")
        self.assertEqual(resolve(dict(op="scroll", x=0, y=1, dy=3), BOUNDS)["dx"], 0)
        circle = resolve(dict(op="circle", x=0.5, y=0.5, radius=0.1), BOUNDS)["path"]
        self.assertEqual(circle[0], circle[-1])
        self.assertEqual(circle[0], (-620, 450))

    def test_reject_malformed_actions_and_scope_escalation(self):
        for action in [
            None,
            {},
            dict(CLICK, x=True),
            dict(CLICK, x=float("nan")),
            dict(CLICK, y=-0.1),
            dict(CLICK, pid=7),
            dict(op="waitOp"),
            dict(op="wait", ms=100),
            dict(op="open_app", app="Terminal"),
            dict(op="shell", text="date"),
            dict(op="hotkey", keys=["cmd", "cmd", "r"]),
            dict(op="hotkey", keys=["meta" if sys.platform == "win32" else "win", "t"]),
            dict(op="key", key="cmd"),
            dict(op="type", text="a\nb"),
            dict(op="scroll", x=0, y=0, dx=0, dy=0),
            dict(op="scroll", x=0, y=0, dy=24),
            dict(op="stroke", points=[[0, 0], [2, 1]]),
            dict(op="drag", x=0.3, y=0.2, to_x=1.1, to_y=0.8),
            dict(op="circle", x=0, y=0, radius=0.25),
        ]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                resolve(action, BOUNDS)

    def test_window_cannot_annotate_an_entire_screen(self):
        fake = Fake()
        fake.target = Target("window", 1, BOUNDS, 22)
        with Harness(fake) as harness, self.assertRaises(ValueError):
            harness.submit(dict(op="caption", text="Hello"))
