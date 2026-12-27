"""General outcome, repair and privacy regressions. No native input or remote planner."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from nanomage.events import Timeline
from nanomage.execution import ExecutionPlan, InvalidPlan, edit_steps
from nanomage.history import History
from nanomage.mage import MageVL
from nanomage.runner import run_loop
from tests.test_execution import Window, CLICK, OTHER, TYPE

OPEN = dict(op="click", task="Open the document", expected_result="An editor is visible")
WRITE = dict(op="type", task="Write a title", expected_result="The title is visible")
DISMISS = dict(op="click", task="Dismiss obstruction", expected_result="The editor is accessible")
DRAFT = dict(success_criteria=["Document opened", "Title visible"], steps=[OPEN, WRITE])


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "run.json"
        self.window = Window()
        self.model = Mock()
        self.model.create_plan = Mock(return_value=DRAFT)
        self.model.next_action.side_effect = [CLICK, TYPE]
        self.model.assess_step.return_value = ("achieved", "The expected field is visible")
        self.model.assess_goal.return_value = ("complete", "Both objectives are visible")
        self.model.summarize.return_value = "Editor"
        self.events = []

    def run_task(
        self, *, model=None, supervisor=None, goal="Open the document and write a title", **options
    ):
        with Timeline(on_event=self.events.append) as t, History(
            None, model=model or self.model, planner=supervisor, recognize=lambda _: []
        ) as h:
            out = run_loop(
                self.window,
                t,
                h,
                goal,
                execute=True,
                allow_keyboard=True,
                plan_file=self.path,
                settle=0,
                **options
            )
        self.doc = json.loads(self.path.read_text())
        return out["status"]

    def logs(self, name):
        return [
            json.loads(l)
            for l in (self.directory / "run.json.trace" / (name + ".jsonl"))
            .read_text()
            .splitlines()
        ]

    def test_pending_then_achieved_preserves_anchor_and_does_not_repeat_input(self):
        self.model.assess_step.side_effect = [
            ("pending", "Loading"),
            ("achieved", "Editor open"),
            ("achieved", "Title visible"),
        ]
        self.assertEqual(self.run_task(), "model_reports_done")
        self.assertEqual(len(self.window.sent), 2)
        self.assertEqual(len(self.doc["completed"]), 2)
        entry = self.doc["history"][0]
        self.assertEqual((entry["step_status"], entry["goal_status"]), ("achieved", "incomplete"))
        a, b = entry["checks"]
        self.assertEqual(a["frames"][0], b["frames"][0])
        self.assertLess(max(a["frames"]), b["frames"][1])
        self.model.assess_goal.assert_called_once()
        self.model.edit_plan.assert_not_called()
        self.assertEqual(self.doc["goal_status"], "complete")
        self.assertEqual(len(self.logs("verification")), 3)
        self.assertNotIn(TYPE["text"], self.path.read_text())

    def test_missing_final_requirement_gets_additional_work(self):
        self.model.create_plan.return_value = dict(
            success_criteria=DRAFT["success_criteria"], steps=[OPEN]
        )
        self.model.assess_goal.side_effect = [
            ("incomplete", "Title missing"),
            ("complete", "Title present"),
        ]
        self.model.edit_plan.return_value = dict(operation="replan_remaining", steps=[WRITE])
        self.model.check_coverage.return_value = (DRAFT["success_criteria"], True)
        self.assertEqual(self.run_task(), "model_reports_done")
        self.assertEqual([s["id"] for s in self.doc["completed"]], [1, 2])
        self.assertEqual(self.doc["history"][0]["goal_status"], "incomplete")
        self.assertEqual(self.model.assess_goal.call_count, 2)

    def test_rejected_repair_gets_slow_advice_then_preserves_tail(self):
        def supervisor(goal, events):
            return {"context": "Check overlap", "subgoals": ["Look for obstruction"]}

        self.model.assess_step.side_effect = [
            ("failed", "Obstruction"),
            ("achieved", "Dismissed"),
            ("achieved", "Editor"),
            ("achieved", "Done"),
        ]
        self.model.edit_plan.side_effect = [
            InvalidPlan("bad proposal"),
            dict(operation="insert_before", step_id=1, steps=[DISMISS]),
        ]
        self.model.check_coverage.return_value = ([], True)
        self.model.next_action.side_effect = lambda clip, goal, summary, **kw: (
            TYPE
            if kw["plan"]["pending"][0]["op"] == "type"
            else OTHER if kw["plan"]["pending"][0]["task"] == DISMISS["task"] else CLICK
        )
        self.assertEqual(self.run_task(supervisor=supervisor, max_steps=4), "model_reports_done")
        self.assertEqual([s["id"] for s in self.doc["completed"]], [3, 1, 2])
        self.assertIn("Check overlap", self.model.edit_plan.call_args.kwargs["advice"])
        self.assertEqual(self.logs("errors")[0]["reason"], "bad proposal")

    def test_unreadable_retry_has_upper_bound_and_invalid_edits_do_not_drop_work(self):
        self.model.assess_step.return_value = ("uncertain", "The field is obscured")
        self.model.edit_plan.return_value = dict(operation="finish")
        self.assertEqual(self.run_task(), "revision_failed")
        self.assertEqual(self.model.assess_step.call_count, 3)
        self.assertEqual(self.model.edit_plan.call_count, 2)
        self.assertEqual(len(self.window.sent), 1)
        self.assertEqual(len(self.doc["pending"]), 2)
        self.assertEqual(len(self.logs("errors")), 2)
        self.assertEqual(self.doc["completed"], [])

    def test_unconfirmed_action_cannot_be_resent_on_different_pixels(self):
        self.model.assess_step.return_value = ("failed", "Unexpected change")
        self.model.edit_plan.return_value = dict(operation="replace", step_id=1, steps=[DISMISS])
        self.model.check_coverage.return_value = ([], True)
        self.model.next_action.side_effect = [CLICK, CLICK]
        self.assertEqual(self.run_task(), "repeated_action")
        self.assertEqual(len(self.window.sent), 1)

    def test_ask_user_is_text_only(self):
        self.model.assess_step.return_value = ("failed", "No target")
        self.model.edit_plan.return_value = dict(operation="ask_user", question="Which document?")
        self.assertEqual(self.run_task(), "needs_input")
        self.assertEqual(len(self.window.sent), 1)
        self.assertFalse(self.doc["completed"])

    def test_dropped_requirement_rejected_before_first_dispatch(self):
        gen = Mock(
            side_effect=[
                json.dumps({"steps": [OPEN]}),
                json.dumps({"success_criteria": DRAFT["success_criteria"], "coverage": "missing"}),
            ]
            * 2
        )
        self.assertEqual(self.run_task(model=MageVL(generate=gen)), "invalid_plan")
        self.assertFalse(self.window.sent)
        self.assertEqual(
            [r["attempt"] for r in self.logs("errors") if r["stage"] == "plan"], [1, 2]
        )
        self.assertTrue(all("response" not in e for e in self.logs("decisions")))
        self.assertFalse(list((self.directory / "run.json.trace").glob("*.jpg")))

    def test_invalid_raw_outputs_and_frames_only_when_opted_in(self):
        self.assertEqual(
            self.run_task(
                model=MageVL(generate=Mock(return_value="malformed response")),
                diagnostics=True,
                diagnostic_frames=True,
            ),
            "invalid_plan",
        )
        self.assertEqual(self.logs("decisions")[0]["response"], "malformed response")
        self.assertTrue(list((self.directory / "run.json.trace").glob("*.jpg")))
        self.assertEqual(self.logs("errors")[0]["stage"], "plan")

    def test_edit_vocabulary_is_scoped_to_existing_pending_ids(self):
        plan = ExecutionPlan("Open document", {"click", "type"}, directory=self.directory)
        self.assertTrue(plan.replace(plan.snapshot()["revision"], DRAFT))
        snap = plan.snapshot()
        for op, index in (("insert_before", 0), ("insert_after", 1), ("replace", 0)):
            result = edit_steps(snap, dict(operation=op, step_id=1, steps=[DISMISS]))
            self.assertEqual(result[index]["task"], DISMISS["task"])
        self.assertEqual(edit_steps(snap, dict(operation="remove", step_id=1)), snap["pending"][1:])
        for bad in (
            dict(operation="advance"),
            dict(operation="finish"),
            dict(operation="remove", step_id=99),
            dict(operation="remove", step_id=True),
            dict(operation="replace", step_id=2, steps=[dict(WRITE, op="open_app")]),
            dict(operation="replace", step_id=2, steps=[dict(WRITE, x=0.2)]),
        ):
            with self.assertRaises(InvalidPlan):
                edit_steps(snap, bad)
        self.assertEqual(snap, plan.snapshot())

    def test_chrome_search_is_an_achieved_step_while_navigation_is_incomplete(self):
        # Simulated image transitions. Inspect the actual prompts the fast model gets.
        goal = "Open Chrome and create a new tab"
        draft = [
            dict(op="hotkey", task="Open system search", expected_result="Search box visible"),
            dict(op="type", task="chrome", expected_result="Chrome appears in search results"),
            dict(op="key", task="Open selection", expected_result="Browser open"),
            dict(op="hotkey", task="Open a tab", expected_result="Blank tab visible"),
        ]
        commands = [
            dict(op="hotkey", keys=["ctrl", "space"]),
            dict(op="type", text="chrome"),
            dict(op="key", key="return"),
            dict(op="hotkey", keys=["ctrl", "t"]),
        ]
        answers = [
            {"steps": draft},
            {"success_criteria": ["Browser open", "Blank tab visible"], "coverage": "covered"},
        ]
        answers.append("Desktop")
        for cmd, step in zip(commands, draft):
            answers.extend(
                [
                    cmd,
                    "Changed desktop",
                    dict(step_status="achieved", evidence=step["expected_result"]),
                ]
            )
        answers.append(dict(goal_status="complete", evidence="Blank tab in the active browser"))
        gen = Mock(side_effect=[a if isinstance(a, str) else json.dumps(a) for a in answers])
        self.assertEqual(
            self.run_task(model=MageVL(generate=gen), goal=goal, max_steps=4), "model_reports_done"
        )
        second = self.doc["history"][1]
        self.assertEqual((second["step_status"], second["goal_status"]), ("achieved", "incomplete"))
        self.assertEqual([a["op"] for a in self.window.sent], ["hotkey", "type", "key", "hotkey"])
        self.assertIn(draft[1]["expected_result"], gen.call_args_list[8].args[1])

    def test_calculation_requires_the_final_numeric_result(self):
        self.model.create_plan.return_value = dict(
            success_criteria=["Calculator visible", "56088 displayed"],
            steps=[
                dict(op="click", task="Open calculator", expected_result="Calculator visible"),
                dict(op="type", task="Enter 123 times 456", expected_result="123*456 displayed"),
                dict(op="key", task="Calculate", expected_result="56088 displayed"),
            ],
        )
        self.model.next_action.side_effect = [
            CLICK,
            dict(op="type", text="123*456"),
            dict(op="key", key="return"),
        ]
        self.model.assess_goal.return_value = ("incomplete", "Only the expression is visible")
        self.assertEqual(
            self.run_task(goal="Open Calculator and calculate 123 times 456"), "goal_unconfirmed"
        )
        self.assertEqual(self.doc["goal_status"], "incomplete")
        self.assertEqual(self.doc["history"][-1]["step_status"], "achieved")
        self.assertFalse(self.doc["pending"])

    def test_interrupt_while_waiting_never_replays_input(self):
        self.model.assess_step.return_value = ("pending", "Still loading")
        self.assertEqual(
            self.run_task(stop_requested=lambda: self.model.assess_step.called), "interrupted"
        )
        self.assertEqual(len(self.window.sent), 1)
        self.model.edit_plan.assert_not_called()

    def test_revision_cannot_remove_a_needed_outcome(self):
        self.model.assess_step.return_value = ("failed", "A dialog obscures the editor")
        self.model.edit_plan.return_value = dict(operation="remove", step_id=2)
        self.model.check_coverage.return_value = ([], False)
        self.assertEqual(self.run_task(), "revision_failed")
        self.assertEqual(self.doc["pending"][1]["task"], WRITE["task"])
        self.assertEqual(len(self.window.sent), 1)
