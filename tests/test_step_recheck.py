"""A later visual check can verify a pending objective without replaying input."""

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

from PIL import Image

from nanomage.events import Timeline
from nanomage.execution import InvalidPlan
from nanomage.history import History
from nanomage.runner import run_loop


class StepRecheckTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "run.json"
        self.events = []
        self.sent = []
        self.steps = [
            {"op": "hotkey", "task": "Focus the search field"},
            {"op": "type", "task": "Enter the query"},
        ]
        self.model = Mock()
        self.model.create_plan = Mock(return_value=self.steps)
        self.model.summarize.return_value = "A search field"
        self.model.next_action.side_effect = [
            dict(op="hotkey", keys=["ctrl", "f"]),
            dict(op="type", text="example"),
        ]
        self.model.verify_result.side_effect = ["progress", "complete"]
        self.model.confirm_step = Mock(return_value=True)
        self.static = False

    def capture(self):
        level = 0 if self.static else len(self.sent)
        return Image.new("RGB", (120, 80), (level * 60, 0, 0)), dict(
            source="window", window_id=2, pid=1, bounds=[0, 0, 120, 80]
        )

    def dispatch(self, command, send):
        send(lambda: self.sent.append(command))

    def run_goal(self, **options):
        with Timeline(on_event=self.events.append) as timeline, History(
            None, model=self.model, recognize=lambda _: []
        ) as history:
            target = Mock(spec=["dispatch", "focused"], side_effect=self.capture)
            target.dispatch.side_effect = self.dispatch
            target.focused.return_value = True
            return run_loop(
                target,
                timeline,
                history,
                "Search for example",
                execute=True,
                allow_keyboard=True,
                settle=0,
                plan_file=self.path,
                **options
            )

    def read(self):
        return json.loads(self.path.read_text())

    def test_progress_rechecked_with_fresh_evidence_advances_once(self):
        result = self.run_goal()
        self.assertEqual(result, dict(status="model_reports_done", steps=2))
        self.model.create_plan.assert_called_once()
        self.model.confirm_step.assert_called_once()
        first = self.model.verify_result.call_args_list[0].args[0]
        second, objective = self.model.confirm_step.call_args.args
        self.assertEqual(objective, self.steps[0]["task"])
        self.assertEqual(first.events[0].seq, second.events[0].seq)
        self.assertGreaterEqual(len(second.events), 3)
        self.assertGreater(second.events[1].source_us, first.last.source_us)
        self.assertEqual([cmd["op"] for cmd in self.sent], ["hotkey", "type"])
        doc = self.read()
        self.assertEqual(doc["completed"], self.steps)
        self.assertEqual(len(doc["history"]), 2)
        self.assertEqual(doc["history"][0]["first_check"]["verdict"], "progress")
        self.assertEqual(doc["history"][0]["verdict"], "complete")
        self.assertEqual(self.model.next_action.call_args.kwargs["plan"]["pending"], self.steps[1:])

    def test_unconfirmed_and_bad_replacement_keep_original_tail(self):
        self.model.confirm_step.return_value = False
        self.model.create_plan.side_effect = [self.steps, InvalidPlan("bad model response")]
        self.assertEqual(self.run_goal(), dict(status="revision_failed", steps=1))
        self.assertEqual(self.model.create_plan.call_count, 2)
        self.assertEqual(self.model.create_plan.call_args.kwargs["feedback"]["verdict"], "progress")
        self.model.confirm_step.assert_called_once()
        self.assertEqual(len(self.sent), 1)
        doc = self.read()
        self.assertEqual(doc["pending"], self.steps)
        self.assertFalse(doc["completed"])
        self.assertEqual(doc["result"], "revision_failed")

    def test_unchanged_video_cannot_be_overridden_by_recheck(self):
        self.static = True
        self.assertEqual(self.run_goal(max_steps=1)["status"], "no_visible_change")
        self.assertFalse(self.read()["completed"])
        self.assertEqual(len(self.sent), 1)

    def test_rejected_recheck_cannot_toggle_the_same_shortcut_again(self):
        self.model.confirm_step.return_value = False
        self.model.next_action.side_effect = [dict(op="hotkey", keys=["ctrl", "f"])] * 2
        self.assertEqual(self.run_goal()["status"], "repeated_action")
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.read()["completed"])

    def test_failed_second_check_can_still_use_a_different_valid_plan(self):
        self.model.confirm_step.return_value = False
        alt = {"op": "click", "task": "Select the search field by pointer"}
        self.model.create_plan.side_effect = [self.steps, [alt]]
        self.model.next_action.side_effect = [
            dict(op="hotkey", keys=["ctrl", "f"]),
            dict(op="click", x=0.5, y=0.2),
        ]
        self.assertEqual(self.run_goal()["status"], "model_reports_done")
        self.assertEqual([a["op"] for a in self.sent], ["hotkey", "click"])
        self.assertEqual(self.read()["completed"], [alt])

    def test_final_step_never_uses_intermediate_confirmation(self):
        self.model.create_plan.return_value = self.steps[:1]
        self.model.verify_result.side_effect = ["uncertain"]
        self.assertEqual(self.run_goal(max_steps=1)["status"], "goal_unconfirmed")
        self.model.confirm_step.assert_not_called()
        self.assertEqual(len(self.sent), 1)

    def test_cancel_during_second_check_cannot_start_another_step(self):
        started = threading.Event()
        cancelled = threading.Event()

        def confirm(*args, **kwargs):
            started.set()
            self.assertTrue(cancelled.wait(2))
            return True

        def cancel():
            if started.is_set():
                cancelled.set()
                return True
            return False

        self.model.confirm_step.side_effect = confirm
        result = self.run_goal(stop_requested=cancel)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(len(self.sent), 1)
        self.model.next_action.assert_called_once()

    def test_initial_malformed_plan_is_still_rejected(self):
        self.model.create_plan.side_effect = InvalidPlan("invalid initial plan")
        self.assertEqual(self.run_goal()["status"], "invalid_plan")
        self.assertFalse(self.sent)
