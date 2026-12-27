"""Exercise the real queue, runner, plan and desktop boundary without native input."""

import json
import queue
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nanomage.conversation import feedback, intent_label
from nanomage.address import Browser
from nanomage.dashboard import Dashboard
from nanomage.mage import MageVL
from nanomage.execution import IncompletePlan, InvalidPlan
from nanomage.voice import serve
from nanomage.voice_session import VoiceSession

from .test_execution import Window, CLICK, OTHER, FIRST, NEXT, TYPE


class RoutingTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = VoiceSession(root)
        self.args = SimpleNamespace(
            window=2,
            screen=None,
            demo=False,
            wake="computer",
            execute=True,
            allow_keyboard=True,
            device="auto",
            text_only=True,
            record=None,
            planner="memory",
            listen_seconds=8,
            max_steps=3,
            timeout=5,
            plan_dir=root / "plans",
        )
        self.enterContext(self.session.claim(self.args))
        self.session.update("ready")
        self.q = self.session.queue
        self.panel = Dashboard(self.session)
        self.window = Window()
        self.native = self.enterContext(patch("nanomage.native.backend")).return_value
        self.native.Window.return_value = self.window
        self.native.escape_pressed.side_effect = lambda: self.session.details.get("last") not in (
            None,
            "needs_input",
        )
        self.model = self.enterContext(patch("nanomage.voice.MageVL")).return_value
        self.enterContext(patch("nanomage.history.History._hints", return_value=[]))
        self.model.route_message = Mock(return_value="new")
        self.model.create_plan = Mock(return_value=[FIRST])
        self.model.summarize.return_value = "A document"
        self.model.next_action.return_value = CLICK
        self.model.verify_result.return_value = "complete"
        self.model.respond.return_value = "The first step is pending."

    def submit(self, goal):
        return self.panel.command(
            "submit", dict(session=self.session.details["session_id"], goal=goal)
        )["id"]

    def run_job(self, goal="Select an item"):
        self.submit(goal)
        serve(self.args, self.session)
        return self.panel.snapshot()["jobs"][0]

    def plan(self):
        return json.loads(Path(self.session.details["plan_file"]).read_text())

    def test_idle_chat_without_punctuation_is_read_only(self):
        self.model.route_message.return_value = "reply"
        job = self.run_job("Thanks")
        self.assertEqual(job["result"], "answered")
        self.model.create_plan.assert_not_called()
        self.assertFalse(self.window.sent)
        self.assertIsNone(job["plan"])

    def test_incomplete_initial_draft_waits_for_correction_without_pausing_queue(self):
        self.model.create_plan.side_effect = IncompletePlan("Missing outcome")
        self.model.route_message.side_effect = ["new", "update"]
        self.model.revise_plan.return_value = dict(
            success_criteria=["Label selected"],
            steps=[dict(FIRST, expected_result="Label selected")],
        )
        self.model.assess_step.return_value = ("achieved", "Highlight visible")
        self.model.assess_goal.return_value = ("complete", "Label selected")
        waiting = []

        def tick():
            token = self.q.waiting()
            if token:
                self.assertFalse(self.window.sent)
                self.model.next_action.assert_not_called()
                self.assertFalse(self.q.snapshot()["paused"])
                self.assertEqual(self.plan()["pending"], [])
                self.assertEqual(self.plan()["state"], "planning")
                waiting.append(self.plan()["run_id"])
                self.q.answer(*token, "Select the label on the left")
            return self.session.details.get("last") == "model_reports_done"

        self.native.escape_pressed.side_effect = tick
        job = self.run_job("Select a label")
        self.assertEqual(waiting, [self.plan()["run_id"]])
        self.assertEqual(job["result"], "model_reports_done")
        self.assertIn("I sent no input", job["turns"][0]["text"])
        self.assertIn("Select the label on the left", self.plan()["goal"])
        self.assertEqual(len(self.window.sent), 1)
        self.assertFalse(self.q.snapshot()["paused"])

    def test_polite_task_is_classified_even_with_question_mark(self):
        self.assertEqual(self.run_job("Could you select an item?")["result"], "model_reports_done")
        self.assertEqual(len(self.window.sent), 1)

    def test_question_preserves_plan_but_discards_stale_proposal(self):
        self.model.route_message.side_effect = ["new", "reply"]
        versions = []

        def decide(clip, goal, summary, **kwargs):
            versions.append(kwargs["plan"]["revision"])
            if len(versions) == 1:
                self.submit("What are you doing?")
                return CLICK
            return OTHER

        self.model.next_action.side_effect = decide
        job = self.run_job()
        self.assertEqual(versions, [2, 2])
        self.assertEqual(self.window.sent[0]["point"], (89, 20))
        self.assertEqual(len(self.window.sent), 1)
        self.assertEqual(job["conversation_revision"], 2)
        self.assertEqual(self.model.respond.call_args.kwargs["turns"][0]["pending"], [FIRST])
        self.model.revise_plan.assert_not_called()
        self.assertEqual(len(self.q.snapshot()["jobs"]), 1)
        self.assertEqual(job["turns"][0]["text"], "What are you doing?")
        first, second = self.model.next_action.call_args_list
        self.assertNotIn("What are you doing?", str(first.kwargs["context"]))
        self.assertIn("What are you doing?", str(second.kwargs["context"]))
        self.assertIn("The first step is pending.", str(second.kwargs["context"]))

    def test_correction_at_commit_keeps_effects_and_replaces_tail(self):
        self.model.route_message.side_effect = ["new", "update"]
        self.model.create_plan.return_value = [FIRST, NEXT]
        self.model.revise_plan.return_value = [dict(op="click", task="Select the other item")]
        self.model.next_action.side_effect = [CLICK, TYPE, OTHER]
        initial = []

        def on_commit():
            if self.window.sent and not initial:
                initial.append(self.plan())
                self.submit("Could you skip the typing and click the other one?")

        self.window.before_send = on_commit
        job = self.run_job()
        plan = self.plan()
        self.assertEqual([a["op"] for a in self.window.sent], ["click", "click"])
        self.assertEqual(job["result"], "model_reports_done")
        self.assertEqual(initial[0]["run_id"], plan["run_id"])
        self.assertEqual(plan["completed"][0], FIRST)
        self.assertIn("skip the typing", plan["goal"])
        self.assertEqual([r["status"] for r in plan["history"]], ["dispatched", "dispatched"])
        self.assertEqual(len(list(self.args.plan_dir.glob("*/plan.json"))), 1)
        self.assertIn("skip the typing", self.model.next_action.call_args.args[1])

    def test_empty_revision_does_not_send(self):
        self.model.route_message.side_effect = ["new", "update"]
        self.model.create_plan.return_value = [FIRST, NEXT]
        self.model.revise_plan.return_value = []

        def decide(*args, **kwargs):
            if self.window.sent:
                self.submit("Just leave it as a draft.")
            return TYPE if self.window.sent else CLICK

        self.model.next_action.side_effect = decide
        job = self.run_job()
        self.assertEqual(job["result"], "no_remaining_work")
        self.assertEqual(self.plan()["completed"], [FIRST])
        self.assertEqual(self.plan()["pending"], [])
        self.assertEqual(len(self.window.sent), 1)

    def test_live_answer_does_not_repeat_a_failed_click(self):
        self.model.route_message.side_effect = ["new", "update", "update"]
        initial = dict(FIRST, expected_result="The label is selected")
        self.model.create_plan.return_value = dict(steps=[initial], success_criteria=["Selected"])
        self.model.assess_step.side_effect = [
            ("failed", "The label is still unselected"),
            ("failed", "The label remains unselected on recheck"),
            ("achieved", "The label is selected"),
        ]
        self.model.assess_goal.return_value = ("complete", "The label is selected")
        self.model.edit_plan.return_value = dict(
            operation="ask_user", question="Is it on the left?"
        )
        self.model.revise_plan.side_effect = [
            dict(steps=[initial], success_criteria=["Selected"]),
            dict(
                steps=[dict(initial, task="Select the right label")], success_criteria=["Selected"]
            ),
        ]
        self.model.next_action.side_effect = [CLICK, dict(CLICK, x=0.26), OTHER]
        questions = []

        def tick():
            token = self.q.waiting()
            if token:
                self.assertEqual(len(self.window.sent), 1)
                questions.append(self.q.snapshot()["jobs"][0]["turns"][-1]["text"])
                self.q.answer(*token, "yes" if len(questions) == 1 else "Use the right label")
            return self.session.details.get("last") == "model_reports_done"

        self.native.escape_pressed.side_effect = tick
        job = self.run_job()
        self.assertEqual(job["result"], "model_reports_done")
        self.assertIn("blocked the repeat", questions[1])
        self.assertEqual(job["turns"][-1]["text"], "The label is selected.")
        self.assertEqual([a["point"] for a in self.window.sent], [(30, 20), (89, 20)])
        self.assertEqual([a["step_id"] for a in job["actions"]], [1, 3])
        self.assertEqual([a["step_status"] for a in job["actions"]], ["failed", "achieved"])
        self.model.verify_result.assert_not_called()

    def test_explicit_retry_replans_with_the_previous_user_correction(self):
        old = self.submit("Find a label")
        self.q.take()
        correction = self.submit("Use the keyboard instead")
        self.q.consume(old, correction, "update", "Assistant text must stay out of the goal")
        self.q.finish(old, "noop")
        self.model.route_message.return_value = "retry"
        self.submit("Another attempt please")
        serve(self.args, self.session)
        goal = self.model.create_plan.call_args.args[1]
        self.assertEqual(goal, "Find a label\nUser correction: Use the keyboard instead")
        self.assertEqual(self.plan()["goal"], goal)
        self.assertEqual(len(self.window.sent), 1)

    def test_explanation_counts_dispatched_clicks_and_does_not_deny_repeats(self):
        actions = [dict(CLICK, state="dispatched", verdict="unchanged")] * 2
        message = feedback("revision_failed", actions)
        self.assertIn("2 clicks", message)
        self.assertNotIn("without repeating", message)

    def test_new_task_is_queued_once_and_not_executed_in_current_plan(self):
        self.model.route_message.side_effect = ["new", "new"]

        def decide(*args, **kwargs):
            if self.model.next_action.call_count == 1:
                self.submit("Open the calendar")
            return CLICK

        self.model.next_action.side_effect = decide
        self.run_job()
        self.assertEqual(len(self.window.sent), 1)
        next_job = self.q.take()
        self.assertEqual(next_job["goal"], "Open the calendar")
        self.assertTrue(next_job["routed"])
        self.assertIsNone(next_job["parent"])

    def test_invalid_classification_and_bad_edit_hold_for_clarification(self):
        self.model.route_message.side_effect = ["new", "unexpected", "update", "update"]
        self.model.revise_plan.side_effect = [InvalidPlan("unsafe"), []]
        self.model.respond.return_value = "Which item?"

        def decide(*args, **kwargs):
            self.submit("Try that one")
            return CLICK

        self.model.next_action.side_effect = decide
        tokens = []

        def tick():
            key = self.q.waiting()
            if key and key not in tokens:
                tokens.append(key)
                self.assertFalse(self.window.sent)
                self.q.answer(*key, "Leave that step out")
            return self.session.details.get("last") == "no_remaining_work"

        self.native.escape_pressed.side_effect = tick
        self.assertEqual(self.run_job()["result"], "no_remaining_work")
        self.assertEqual(len(tokens), 2)
        self.assertFalse(self.window.sent)

    def test_pause_ask_and_resume_does_not_repeat_initial_plan(self):
        self.model.route_message.side_effect = ["new", "pause", "reply", "continue"]

        def decide(*args, **kwargs):
            if self.model.next_action.call_count == 1:
                self.submit("Hold on a moment")
            return CLICK

        self.model.next_action.side_effect = decide
        answers = iter(["What step are you on?", "Please continue"])

        def tick():
            if key := self.q.waiting():
                self.assertFalse(self.window.sent)
                self.q.answer(*key, next(answers))
            return self.session.details.get("last") == "model_reports_done"

        self.native.escape_pressed.side_effect = tick
        job = self.run_job()
        self.assertEqual(job["result"], "model_reports_done")
        self.assertEqual(len(self.window.sent), 1)
        self.model.create_plan.assert_called_once()
        self.model.revise_plan.assert_not_called()

    def test_spoken_correction_changes_running_job(self):
        self.args.text_only = False
        mic = SimpleNamespace(active=True)
        import threading

        listener = SimpleNamespace(
            epoch=0,
            resolved_epoch=0,
            cancel_epoch=-1,
            closed=threading.Event(),
            error=None,
            commands=queue.Queue(),
            buffer=None,
            decoding=False,
            overlong=False,
        )
        self.enterContext(patch("nanomage.voice._start_mic", return_value=(listener, mic)))
        self.model.route_message.side_effect = ["new", "update"]
        self.model.revise_plan.return_value = []

        def speak(*args, **kwargs):
            listener.epoch = 1
            listener.commands.put((1, time.monotonic(), ("goal", "Do not click")))
            listener.resolved_epoch = 1
            return CLICK

        self.model.next_action.side_effect = speak
        job = self.run_job()
        self.assertEqual(job["result"], "no_remaining_work")
        self.assertEqual(job["turns"][0]["source"], "voice")
        self.assertFalse(self.window.sent)

    def test_explicit_stop_bypasses_classifier(self):
        def stop(*args, **kwargs):
            self.submit("Stop!")
            return CLICK

        self.model.next_action.side_effect = stop
        self.assertEqual(self.run_job()["state"], "cancelled")
        self.model.route_message.assert_called_once()
        self.assertFalse(self.window.sent)

    def test_explicit_stop_before_worker_takes_task(self):
        first = self.submit("Select an item")
        self.submit("Stop")
        self.assertTrue(self.q.cancelled(first))
        self.assertIsNone(self.q.take(route=True))

    def test_rapid_correction_before_initial_claim(self):
        self.model.route_message.side_effect = ["new", "update"]
        self.model.revise_plan.return_value = []
        self.submit("Select an item")
        self.submit("Actually, leave everything alone")
        serve(self.args, self.session)
        self.assertEqual(self.plan()["result"], "no_remaining_work")
        self.model.next_action.assert_not_called()
        self.assertFalse(self.window.sent)

    def test_router_does_not_accept_action_json(self):
        self.assertEqual(intent_label('{"op":"click"}'), "clarify")
        model = MageVL(generate=Mock(return_value='{"steps":[{"op":"shell","task":"oops"}]}'))
        with patch.object(
            model, "_run", return_value='{"steps":[{"op":"shell","task":"oops"}]}'
        ), self.assertRaises(InvalidPlan):
            model.revise_plan(
                None,
                "new instruction",
                plan=dict(
                    goal="test", allowed=["click"], completed=[], pending=[FIRST], context=""
                ),
            )

    def test_chat_focus_is_not_reclaimed_before_question_is_answered(self):
        owner = Browser(2, 1, (0, 0, 120, 80), "Editor")
        panel = Browser(19, 25, (0, 0, 120, 80), "NanoMage · Control center")
        self.window.id, self.window.pid = 2, 1
        self.window.front = owner
        self.window.front_window = lambda: self.window.front
        self.window.focused = lambda: self.window.front == owner
        self.window.input_stamp = lambda: 0
        self.window.request_focus = Mock(return_value=False)
        self.model.route_message.side_effect = ["new", "reply"]

        def decide(*args, **kwargs):
            if self.model.next_action.call_count == 1:
                self.window.front = panel
                self.submit("Why this one?")
            return CLICK

        def tick():
            if self.session.details.get("phase") == "Waiting for target focus":
                self.assertFalse(self.window.sent)
                self.model.respond.assert_called_once()
                self.window.front = owner
            return self.session.details.get("last") is not None

        self.model.next_action.side_effect = decide
        self.native.escape_pressed.side_effect = tick
        self.assertEqual(self.run_job()["result"], "model_reports_done")
        self.window.request_focus.assert_not_called()

    def test_paused_queue_routes_chat_without_executing_an_action_request(self):
        self.q.pause(True)
        self.model.route_message.side_effect = ["new", "reply"]
        self.submit("Could you select this?")
        self.submit("Thanks")
        serve(self.args, self.session)
        pending, chat = self.q.snapshot()["jobs"]
        self.assertEqual((pending["state"], chat["result"]), ("queued", "answered"))
        self.assertTrue(self.q.snapshot()["paused"])
        self.model.create_plan.assert_not_called()
        self.assertFalse(self.window.sent)

    def test_newer_correction_supersedes_slow_context(self):
        self.model.route_message.side_effect = ["new", "update", "update"]
        self.model.revise_plan.side_effect = [[NEXT], []]

        def decide(*args, **kwargs):
            self.submit("Type a summary instead")
            self.submit("Actually, skip it entirely")
            return CLICK

        self.model.next_action.side_effect = decide
        self.assertEqual(self.run_job()["result"], "no_remaining_work")
        self.assertEqual(self.model.revise_plan.call_args.kwargs["plan"]["pending"], [NEXT])
        self.assertFalse(self.window.sent)
