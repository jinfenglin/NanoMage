"""The fast model owns the plan and each input. File edits invalidate stale decisions."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image
import regex

from nanomage.events import Timeline
from nanomage.execution import ExecutionPlan, InvalidPlan
from nanomage.history import History
from nanomage.mage import MageVL
from nanomage.media import video_event
from nanomage.runner import run_loop
from nanomage.video import Clip


FIRST = {"op": "click", "task": "Select a label"}
NEXT = {"op": "type", "task": "Write a title"}
CLICK = {"op": "click", "x": 0.25, "y": 0.25}
OTHER = dict(CLICK, x=0.75)
TYPE = {"op": "type", "text": "A fresh title"}


class Window:
    def __init__(self):
        self.sent = []
        self.before_send = lambda: None

    def focused(self):
        return True

    def __call__(self):
        return Image.new("RGB", (120, 80), (len(self.sent) * 20, 20, 40)), dict(
            source="window", pid=1, window_id=2, bounds=[0, 0, 120, 80]
        )

    def dispatch(self, cmd, send):
        self.before_send()
        send(lambda: self.sent.append(cmd))


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "plan.json"
        self.model = Mock()
        self.model.create_plan = Mock(return_value=[FIRST, NEXT])
        self.model.summarize.return_value = "Labels"
        self.model.next_action.side_effect = [CLICK, TYPE]
        self.model.verify_result.return_value = "complete"
        self.window = Window()
        self.events = []

    def run_goal(self, *, slow=None, execute=True, **opts):
        with Timeline(on_event=self.events.append) as timeline, History(
            None, model=self.model, planner=slow, recognize=lambda _: []
        ) as h:
            return run_loop(
                self.window,
                timeline,
                h,
                "Select a label and write a title",
                execute=execute,
                allow_keyboard=True,
                settle=0,
                plan_file=self.path,
                **opts
            )

    def read(self):
        return json.loads(self.path.read_text())

    def edit(self, **updates):
        doc = self.read()
        doc.update(updates)
        tmp = self.path.with_suffix(".edit")
        tmp.write_text(json.dumps(doc))
        tmp.replace(self.path)

    def test_plan_first_and_fresh_grounding_and_causal_review(self):
        def action(clip, goal, summary, **options):
            doc = self.read()
            self.assertEqual(doc, options["plan"])
            self.assertEqual(doc["state"], "ready")
            self.assertGreater(
                clip.events[0].source_us, self.model.create_plan.call_args.args[0].last.source_us
            )
            if not self.window.sent:
                self.assertEqual(doc["pending"], [FIRST, NEXT])
                return CLICK
            self.assertEqual(doc["completed"], [FIRST])
            self.assertEqual(doc["pending"], [NEXT])
            return TYPE

        def verify(clip, goal, action, *, plan):
            self.assertEqual(plan["state"], "verifying")
            self.assertEqual(plan["history"][-1]["status"], "dispatched")
            self.assertGreaterEqual(len(clip.events), 3)
            self.assertEqual(clip.before, 1)
            self.assertEqual(len(plan["completed"]), len(self.window.sent) - 1)
            return "complete"

        self.model.next_action.side_effect = action
        self.model.verify_result.side_effect = verify
        self.assertEqual(self.run_goal(), dict(steps=2, status="model_reports_done"))
        data = self.read()
        self.assertEqual(data["state"], "finished")
        self.assertEqual(data["pending"], [])
        self.assertEqual(data["completed"], [FIRST, NEXT])
        self.assertEqual(self.window.sent[1], TYPE)
        self.assertNotIn(TYPE["text"], self.path.read_text())
        self.assertTrue(all(item["verdict"] == "complete" for item in data["history"]))
        self.assertTrue(any(e.kind == "plan" for e in self.events))

    def test_preview_and_cancellation_cannot_advance(self):
        self.assertEqual(self.run_goal(execute=False)["status"], "dry_run")
        self.assertFalse(self.window.sent)
        self.assertEqual(self.read()["completed"], [])
        self.assertEqual(self.read()["history"][-1]["status"], "dry_run")
        self.model.verify_result.assert_not_called()

    def test_interrupted_after_dispatch_keeps_unverified_receipt(self):
        result = self.run_goal(stop_requested=lambda: bool(self.window.sent))
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(self.read()["history"][0]["status"], "dispatched")
        self.assertEqual(self.read()["completed"], [])
        self.model.verify_result.assert_not_called()

    def test_nonterminal_result_replans_using_post_action_video(self):
        alt = {"op": "click", "task": "Choose another control"}
        self.model.create_plan.side_effect = [[FIRST, NEXT], [alt]]
        self.model.next_action.side_effect = [CLICK, OTHER]
        self.model.verify_result.side_effect = ["progress", "complete"]
        self.assertEqual(self.run_goal()["status"], "model_reports_done")
        replan = self.model.create_plan.call_args
        self.assertTrue(replan.args[0].before)
        self.assertEqual(replan.kwargs["feedback"]["verdict"], "progress")
        self.assertEqual(self.read()["completed"], [alt])
        self.assertEqual(len(self.read()["history"]), 2)

    def test_external_step_replacement_discards_inference(self):
        def next_action(clip, goal, summary, **kwargs):
            if self.model.next_action.call_count == 1:
                self.edit(pending=[NEXT], context="Use the active field")
                return CLICK
            self.assertEqual(kwargs["plan"]["context"], "Use the active field")
            return TYPE

        self.model.next_action.side_effect = next_action
        self.assertEqual(self.run_goal()["steps"], 1)
        self.assertEqual(self.window.sent, [TYPE])
        self.assertEqual(self.read()["completed"], [NEXT])

    def test_edit_at_native_boundary_discards_before_first_post(self):
        self.model.create_plan.return_value = [FIRST]
        self.model.next_action.side_effect = [CLICK, OTHER]

        def edit():
            self.window.before_send = lambda: None
            self.edit(context="Use the right-hand item")

        self.window.before_send = edit
        self.assertEqual(self.run_goal()["status"], "model_reports_done")
        self.assertEqual([a["point"] for a in self.window.sent], [(89, 20)])
        self.assertEqual(
            [h["status"] for h in self.read()["history"]], ["plan_changed", "dispatched"]
        )

    def test_slow_context_arrives_while_deciding(self):
        release = threading.Event()
        started = threading.Event()

        def slow(goal, events):
            self.assertIn("Select a label", events[-1])
            started.set()
            release.wait(3)
            return {"context": "Right panel", "subgoals": ["Look at the blue item"]}

        def decide(clip, goal, summary, **kwargs):
            if self.model.next_action.call_count == 1:
                self.assertTrue(started.wait(1))
                release.set()
                with self.h.context.cv:
                    self.assertTrue(
                        self.h.context.cv.wait_for(
                            lambda: "Right panel" in self.read()["context"], 1
                        )
                    )
                return CLICK
            self.assertIn("Right panel", kwargs["plan"]["context"])
            return OTHER

        self.model.create_plan.return_value = [FIRST]
        self.model.next_action.side_effect = decide
        with Timeline() as t, History(
            None, model=self.model, planner=slow, recognize=lambda _: []
        ) as self.h:
            result = run_loop(
                self.window,
                t,
                self.h,
                "Choose and select",
                execute=True,
                settle=0,
                plan_file=self.path,
            )
        self.assertEqual(result["status"], "model_reports_done")
        self.assertEqual([a["point"] for a in self.window.sent], [(89, 20)])

    def test_invalid_editor_changes_stop_input(self):
        def change(*args, **kwargs):
            self.edit(allowed=["open_app"], goal="Different request")
            return CLICK

        self.model.next_action.side_effect = change
        self.assertEqual(self.run_goal()["status"], "invalid_plan")
        self.assertFalse(self.window.sent)

    def test_late_slow_result_rejected_and_files_do_not_get_reused(self):
        p = ExecutionPlan("Run", {"click"}, path=self.path)
        version = p.snapshot()["revision"]
        self.assertTrue(p.replace(version, [FIRST]))
        self.assertFalse(p.advise(version, ["stale"]))
        p.finish("interrupted")
        self.assertFalse(p.advise(p.snapshot()["revision"], ["late"]))
        with self.assertRaises(FileExistsError):
            ExecutionPlan("New run", {"click"}, path=self.path)
        self.assertEqual(self.read()["context"], "")

    def test_reject_malformed_plan_and_no_direct_action_injection(self):
        c = Clip(
            tuple(
                video_event(Image.new("RGB", (10, 10)), t, "sandbox", window_id=1) for t in (1, 2)
            )
        )
        for bad in (
            "bad",
            '{"steps":[]}',
            '{"steps":[{"op":"click","task":"x","x":1}]}',
            '{"steps":[{"op":"click","task":"x","task":"other"}]}',
            '{"steps":[{"op":"type","task":"x"}]}',
            '{"steps":[{"op":"click","task":"x"}],"permissions":true}',
        ):
            with self.subTest(bad=bad), self.assertRaises(InvalidPlan):
                MageVL(generate=Mock(return_value=bad)).create_plan(c, "test", allowed={"click"})

    def test_correction_uses_structured_steps_coverage_and_new_ids(self):
        clip = Clip(
            tuple(
                video_event(Image.new("RGB", (10, 10)), t, "sandbox", window_id=1) for t in (1, 2)
            )
        )
        plan = ExecutionPlan("Find the title", {"click", "hotkey", "key", "type"}, path=self.path)
        plan.replace(
            plan.snapshot()["revision"],
            {
                "steps": [dict(FIRST, expected_result="Label is selected")],
                "success_criteria": ["Found the title"],
            },
        )
        snapshot = plan.snapshot()
        combined = dict(op="type", task="Focus the field and type title", expected_result="Found")
        separate = [
            dict(op="hotkey", task="Focus Find", expected_result="Find field is visible"),
            dict(op="type", task="Type title", expected_result="Matching title highlighted"),
        ]
        criteria = ["Matching title highlighted"]
        generate = Mock(
            side_effect=[
                json.dumps({"method": "keyboard", "steps": [combined]}),
                json.dumps(dict(success_criteria=criteria, coverage="missing")),
                json.dumps({"method": "keyboard", "steps": separate}),
                json.dumps(dict(success_criteria=criteria, coverage="covered")),
            ]
        )
        generate.supports_schema = True
        result = MageVL(generate=generate).revise_plan(
            clip, "Use the keyboard", plan=snapshot, clarification=["Which control?"]
        )
        self.assertTrue(all(call.kwargs["schema"] for call in generate.call_args_list))
        grammar = generate.call_args_list[0].kwargs["schema"]
        click = dict(FIRST, expected_result="Label is selected")
        self.assertIsNotNone(
            regex.fullmatch(grammar, json.dumps(dict(method="keyboard", steps=separate)))
        )
        self.assertIsNone(
            regex.fullmatch(grammar, json.dumps(dict(method="keyboard", steps=[click])))
        )
        self.assertIsNotNone(
            regex.fullmatch(grammar, json.dumps(dict(method="general", steps=[click])))
        )
        self.assertIn("Which control?", generate.call_args_list[0].args[1])
        self.assertIn("Use the keyboard", generate.call_args_list[1].args[1])
        with self.assertRaises(InvalidPlan):
            plan.amend(snapshot["revision"], "New goal", [FIRST])
        self.assertTrue(plan.amend(snapshot["revision"], "New goal", result))
        self.assertEqual(self.read()["success_criteria"], criteria)
        self.assertEqual(self.read()["pending"], [dict(s, id=i) for i, s in enumerate(separate, 2)])

    def test_planned_shortcut_cannot_be_replaced_by_unplanned_typing(self):
        self.model.create_plan.return_value = dict(
            steps=[dict(op="hotkey", task="Focus Find", expected_result="Find field is visible")],
            success_criteria=["Find field is visible"],
        )
        self.model.next_action.side_effect = [TYPE]
        self.assertEqual(self.run_goal()["status"], "operation_blocked")
        self.assertFalse(self.window.sent)

    def test_recheck_describes_only_fresh_video_before_judging(self):
        clip = Clip(
            tuple(
                video_event(Image.new("RGB", (10, 10)), t, "sandbox", window_id=1)
                for t in (10, 500000, 650000)
            ),
            before=1,
        )
        generate = Mock(
            side_effect=[
                '{"step_status":"pending","evidence":"Opening"}',
                '{"evidence":"List still visible","step_status":"failed"}',
            ]
        )
        generate.supports_schema = True
        model = MageVL(generate=generate)
        step = dict(FIRST, expected_result="The detail view is visible")
        self.assertEqual(model.assess_step(clip, step, CLICK)[0], "pending")
        self.assertEqual(model.assess_step(clip, step, CLICK, attempt=2)[0], "failed")
        initial, later = generate.call_args_list
        self.assertEqual(len(initial.args[0]), 3)
        self.assertEqual(later.kwargs["timestamps"], [0.0, 0.15])
        self.assertTrue(later.kwargs["video"])
        schema = later.kwargs["schema"]
        self.assertLess(schema.index("evidence"), schema.index("step_status"))

    def test_changed_final_screen_is_rechecked_before_repair_without_repeating_input(self):
        self.model.create_plan.return_value = dict(
            success_criteria=["Detail visible"],
            steps=[dict(FIRST, expected_result="Detail visible")],
        )
        self.model.assess_step.side_effect = [
            ("failed", "The detail view has not appeared"),
            ("achieved", "The detail view is now visible"),
        ]
        self.model.assess_goal.return_value = ("complete", "Detail visible")
        self.assertEqual(self.run_goal()["status"], "model_reports_done")
        self.assertEqual(len(self.window.sent), 1)
        self.model.edit_plan.assert_not_called()
        initial, later = self.read()["history"][0]["checks"]
        self.assertEqual(initial["step_status"], "failed")
        self.assertEqual(later["step_status"], "achieved")
        self.assertGreater(later["frames"][1], initial["frames"][-1])

    def test_final_check_keeps_all_outcomes_except_already_verified_occurrences(self):
        clip = Clip(
            tuple(
                video_event(Image.new("RGB", (10, 10)), t, "sandbox", window_id=1)
                for t in (10, 500000, 650000)
            ),
            before=1,
        )
        first = "Dialog is visible"
        plan = dict(
            goal="Open, edit, then reopen the dialog",
            completed=[dict(FIRST, expected_result=first)],
            success_criteria=[first, "Changes are visible", first],
        )
        generate = Mock(return_value='{"evidence":"Missing changes","goal_status":"incomplete"}')
        result = MageVL(generate=generate).assess_goal(clip, plan, "Prior step claim")
        self.assertEqual(result[0], "incomplete")
        prompt = generate.call_args.args[1]
        self.assertIn("Changes are visible", prompt)
        self.assertEqual(prompt.count(first), 1)
        self.assertNotIn("Prior step claim", prompt)
        self.assertEqual(len(generate.call_args.args[0]), 2)
        self.assertEqual(len(plan["success_criteria"]), 3)
