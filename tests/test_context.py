"""Budget, isolation and freshness tests with no desktop, endpoint or model weights."""

import json
import threading
import tempfile
from pathlib import Path
import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import Mock

from PIL import Image

from nanomage.context import ContextLimits, ContextManager, slow_snapshot
from nanomage.diagnostics import Diagnostics
from nanomage.history import History
from nanomage.mage import MageVL
from nanomage.media import video_event
from nanomage.video import Clip


def example_plan():
    return dict(
        revision=9,
        state="ready",
        pending=[
            dict(id=1, op="click", task="Open the report", expected_result="Report visible")
        ],
        completed=[],
        history=[{"verdict": "complete", "action": {"text": "PRIVATE_RECEIPT"}}],
        context="Prefer the current document",
        success_criteria=["The report is visible"],
        goal_status="incomplete",
        recovery="",
    )


class ContextTests(unittest.TestCase):
    def manager(self, *args, **kwargs):
        manager = ContextManager(*args, **kwargs)
        self.addCleanup(manager.close)
        return manager

    def assert_budget(self, view):
        size = len(json.dumps(view.entries, ensure_ascii=False).replace("<|", "< |").encode())
        self.assertEqual(size, view.used)
        self.assertLessEqual(view.used, view.budget)

    def test_fast_views_are_frozen_and_adaptive(self):
        manager = self.manager()
        manager.update("Open the report")
        manager.observe("First window")
        manager.observe("First window")
        manager.observe("Current window")
        doc = example_plan()
        turns = [dict(role="user", text="Use December", source="PRIVATE_SOURCE")]
        view = manager.fast(
            plan=doc, turns=turns, previous=[dict(op="type", text="PRIVATE_TEXT")]
        )
        self.assert_budget(view)
        self.assertEqual(view.budget, manager.limits.simple)
        self.assertNotIn("PRIVATE", str(view.entries))
        self.assertNotIn("First window", str(view.entries))
        self.assertIn("Use December", str(view.entries))
        self.assertEqual(view.revision, 9)
        with self.assertRaises(FrozenInstanceError):
            view.used = 0
        turns[0]["text"] = "Use January"
        doc["pending"].append(dict(op="click", task="Review document"))
        richer = manager.fast(plan=doc, turns=turns, summary="Current window")
        self.assertIn("Use January", str(richer.entries))
        self.assertNotIn("Use January", str(view.entries))
        self.assertEqual(str(richer.entries).count("First window"), 1)
        self.assertNotIn("Current window", str(richer.entries))
        self.assertIn("Review document", str(richer.entries))
        self.assertEqual(richer.budget, manager.limits.complex)
        self.assert_budget(richer)
        repair = manager.fast(plan=doc, recovery=True, review=("Inspect field",))
        self.assertIn("Inspect field", repair.entries)
        self.assertEqual(repair.budget, manager.limits.recovery)
        self.assert_budget(repair)

    def test_unicode_whole_entries_and_priority(self):
        with self.assertRaises(ValueError):
            ContextLimits(simple=-1)
        manager = self.manager(limits=ContextLimits(simple=145))
        turns = [
            dict(role="user", text="很长" * 100),
            dict(role="user", text="改为“草稿” <|test|>"),
        ]
        view = manager.fast(turns=turns, previous=[{"op": "click", "x": 0.4}])
        self.assert_budget(view)
        self.assertIn("草稿", str(view.entries))
        self.assertIn("Last sent", str(view.entries))
        self.assertNotIn("很长", str(view.entries))
        self.assertGreater(view.omitted, 0)

    def test_slow_keeps_valid_plan_and_omits_private_fields(self):
        doc = example_plan()
        doc["pending"][0]["private"] = "PRIVATE_BLOB"
        doc["pending"].extend(dict(op="click", task="其它" * 60) for _ in range(10))
        doc["completed"] = [dict(op="click", task="OLD" * 200)]
        view = slow_snapshot(("earlier", "latest", "latest"), plan=doc, version=16, budget=610)
        self.assert_budget(view)
        self.assertEqual((view.version, view.revision), (16, 9))
        payload = json.loads(view.entries[-1])
        self.assertTrue(payload["partial"])
        self.assertEqual(payload["pending"][0]["task"], "Open the report")
        self.assertEqual(payload["success_criteria"], doc["success_criteria"])
        self.assertNotIn("PRIVATE", str(view.entries))
        self.assertEqual(view.entries.count("latest"), 1)
        self.assertEqual(len(doc["pending"]), 11)
        with self.assertRaises(ValueError):
            slow_snapshot([], plan=doc, budget=60)

    def test_actions_keep_exact_goal_and_step_even_when_optional_budget_is_empty(self):
        model = MageVL(generate=Mock(return_value='{"op":"noop"}'))
        manager = self.manager(limits=ContextLimits(simple=2))
        doc = example_plan()
        doc["completed"] = [dict(task="Very old history" * 30, op="click")]
        clip = Clip(
            tuple(video_event(Image.new("RGB", (64, 64)), stamp, "test") for stamp in (0, 100))
        )
        goal = "Original goal. User correction: only the draft"
        view = manager.fast(plan=doc)
        model.next_action(
            clip, goal, "Latest video", allowed={"click"}, plan=doc, context=view.entries
        )
        prompt = model.generate.call_args.args[1]
        for required in (goal, "Open the report", "Report visible", "Latest video"):
            self.assertIn(required, prompt)
        self.assertNotIn("Very old history", prompt)
        self.assertNotIn(doc["context"], prompt)
        self.assertEqual(len(doc["completed"]), 1)

    def test_local_memory_is_not_blocked_by_planner_or_exported(self):
        started, release = threading.Event(), threading.Event()
        received = []

        def slow(goal, events):
            received.append((goal, events))
            started.set()
            release.wait(4)
            return {"context": "superseded", "subgoals": []}

        memory = Mock()
        memory.context.side_effect = lambda goal: ["local " + goal]
        manager = self.manager(memory, slow)
        self.addCleanup(release.set)
        manager.update("first", complex_task=True, defer_planner=True)
        manager.observe("old window")
        manager.update("first", complex_task=True)
        self.assertTrue(started.wait(1))
        manager.update("second", complex_task=True, defer_planner=True)
        with manager.cv:
            self.assertTrue(manager.cv.wait_for(lambda: manager.notes == ("local second",), 1))
        self.assertFalse(release.is_set())
        self.assertEqual(manager.fast().entries, ("local second",))
        self.assertEqual(received, [("first", ("old window",))])
        release.set()
        manager.close()
        manager.thread.join(1)
        self.assertFalse(manager.fast().entries)

    def test_same_task_name_cannot_leak_a_previous_runs_summaries(self):
        with History(None) as history:
            history.start_goal("Open and review")
            history.context.observe("old document")
            self.assertIn("old document", str(history.context.fast().entries))
            history.start_goal("Open and review")
            self.assertNotIn("old document", str(history.context.fast().entries))

    def test_slow_result_rejected_if_plan_changes_during_review(self):
        start, release = threading.Event(), threading.Event()

        def slow(goal, events):
            start.set()
            release.wait(3)
            return {"context": "stale", "subgoals": []}

        plan = Mock()
        plan.snapshot.return_value = example_plan()
        plan.advise.return_value = False
        manager = self.manager(planner=slow)
        version = manager.update("compound task", plan=plan, complex_task=True)
        self.assertTrue(start.wait(1))
        release.set()
        self.assertEqual(manager.recovery_advice(version), ())
        plan.advise.assert_called_once_with(9, ("stale",))
        self.assertFalse(manager.fast().entries)

    def test_long_plans_do_not_fill_action_prompt(self):
        doc = example_plan()
        doc["completed"] = [dict(task="Step " + str(i) + "." * 160) for i in range(12)]
        manager = self.manager(limits=ContextLimits(complex=480))
        manager.update("Review and report", complex_task=True)
        view = manager.fast(plan=doc, previous=[{"op": "click"}])
        self.assert_budget(view)
        self.assertIn("Step 11.", str(view.entries))
        self.assertNotIn("Step 0.", str(view.entries))
        self.assertGreater(view.omitted, 0)
        self.assertEqual(len(doc["completed"]), 12)

    def test_diagnostics_measure_cost_without_recording_prompt(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        model = MageVL(generate=Mock(return_value='{"op":"noop"}'))
        model.diagnostics = Diagnostics(root / "trace")
        clip = Clip(
            tuple(video_event(Image.new("RGB", (64, 64)), t, "test") for t in (0, 125000))
        )
        model.next_action(clip, "PRIVATE_REQUEST", context=("PRIVATE_CONTEXT",))
        row = json.loads((root / "trace" / "decisions.jsonl").read_text())
        self.assertNotIn("PRIVATE", str(row))
        self.assertEqual(row["prompt_bytes"], len(model.generate.call_args.args[1].encode()))
        self.assertGreaterEqual(row["elapsed_ms"], 0)

    def test_planner_gets_frozen_task_data_and_only_text(self):
        ready, release = threading.Event(), threading.Event()

        def planner(goal, events):
            ready.set()
            release.wait(3)
            return {"context": "Check the panel", "subgoals": []}

        remote = Mock(side_effect=planner)
        mem = Mock()
        mem.context.return_value = ["PRIVATE_NOTE"]
        cm = self.manager(mem, remote)
        self.addCleanup(release.set)
        cm.update("review", new_task=True, complex_task=True, defer_planner=True)
        cm.observe("One window")
        cm.observe("One window")
        plan = Mock()
        plan.snapshot.return_value = example_plan()
        version = cm.update("review", plan=plan, complex_task=True)
        self.assertTrue(ready.wait(1))
        cm.observe("later event")
        goal, events = remote.call_args.args
        self.assertEqual(goal, "review")
        self.assertEqual(events[:-1], ("One window",))
        self.assertNotIn("PRIVATE", str(events))
        self.assertTrue(all(isinstance(e, str) for e in events))
        self.assertIn("Open the report", events[-1])
        release.set()
        self.assertEqual(cm.recovery_advice(version), ("Check the panel",))
        plan.advise.assert_called_once_with(9, ("Check the panel",))

    def test_memory_and_planner_errors_do_not_contaminate_the_next_goal(self):
        mem = Mock()
        mem.context.return_value = ["enabled memory"]
        remote = Mock(return_value={"context": "untrusted", "subgoals": [], "op": "click"})
        cm = self.manager(mem, remote)
        version = cm.update("first", complex_task=True)
        self.assertEqual(cm.recovery_advice(version), ())
        with cm.cv:
            self.assertTrue(cm.cv.wait_for(lambda: cm.notes == ("enabled memory",), 1))
        self.assertNotIn("untrusted", str(cm.fast().entries))
        cm.invalidate()
        self.assertFalse(cm.fast().entries)
        self.assertFalse(cm.recovery_advice(version))

    def test_recent_positions_never_reused_and_only_current_unique_label_guides_click(self):
        labels = [
            ("Report 7", 0.10, 0.5, 0.12, 0.04),
            ("Report 70", 0.10, 0.7, 0.12, 0.04),
            ("password secret", 0.10, 0.8, 0.12, 0.04),
        ]
        read = Mock(return_value=labels)
        image = Image.new("RGB", (320, 240))
        first, second = [video_event(image, t, "test") for t in (0, 125000)]
        doc = example_plan()
        doc["pending"][0]["task"] = "Select Report 7"
        with History(None, recognize=read) as history:
            history._hints(first)
            self.assertFalse(history.label_centers(second))
            current = history.label_centers(first)
            self.assertNotIn("secret", str(current))
            old = [dict(op="click", x=0.888, y=0.999)]
            view = history.context.fast(plan=doc, labels=current, previous=old)
            self.assertIn("x=0.1600, y=0.5200", view.entries[0])
            self.assertNotIn("0.888", str(view.entries))
            self.assertNotIn("0.999", str(view.entries))
            self.assertNotIn("Report 70", str(view.entries))
            multiple = history.context.fast(plan=doc, labels=[*current, ("Report 7", 0.3, 0.9)])
            self.assertNotIn("OCR", str(multiple.entries))
            doc["pending"][0]["op"] = "type"
            self.assertNotIn("OCR", str(history.context.fast(plan=doc, labels=current).entries))
            self.assert_budget(view)
            read.assert_called_once()
