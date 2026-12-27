"""Session dialogue, command isolation and answering a paused job without OS input."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from nanomage.conversation import user_goal
from nanomage.dashboard import Dashboard
from nanomage.events import Event, Timeline
from nanomage.history import History
from nanomage.mage import parse_action
from nanomage.queue_state import CommandQueue
from nanomage.runner import run_loop
from nanomage.voice import serve
from nanomage.voice_session import VoiceSession


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.queue = CommandQueue(Path(temp) / "queue.sqlite")
        self.queue.create()

    def test_one_answer_per_question_preserves_order_and_focus(self):
        q = self.queue
        first = q.submit("Open it", focus_window=255, focus_pid=7)
        second = q.submit("Scroll")
        self.assertEqual(q.take()["id"], first)
        key = q.ask(first, "Which app?")
        self.assertIsNone(q.take())
        with self.assertRaises(ValueError):
            q.answer(second, key, "Calendar")
        with self.assertRaises(ValueError):
            q.submit("Next")
        with self.assertRaises(ValueError):
            q.answer(first, key, "  ")
        q.answer(first, key, "Calculator")
        with self.assertRaises(ValueError):
            q.answer(first, key, "Safari")
        resumed = q.take()
        self.assertEqual(resumed["focus_window"], 255)
        self.assertEqual(resumed["id"], first)
        self.assertIn("Calculator", user_goal(resumed))
        self.assertNotIn("Which app", user_goal(resumed))
        key2 = q.ask(first, "Which window?")
        with self.assertRaises(ValueError):
            q.answer(first, key, "Old reply")
        q.cancel(first)
        with self.assertRaises(ValueError):
            q.answer(first, key2, "Canceled reply")
        self.assertEqual(q.take()["id"], second)

    def test_question_is_not_a_clarification(self):
        q = self.queue
        job = q.submit("Open it")
        q.take()
        token = q.ask(job, "What app?")
        q.answer(job, token, "Why do you need to know?")
        request = q.take()
        self.assertTrue(request["read_only"])
        self.assertEqual(user_goal(request), "Why do you need to know?")
        token = q.ask(job, "I need a target. What app?")
        q.answer(job, token, "Calculator", source="voice")
        resumed = q.take()
        self.assertFalse(resumed["read_only"])
        self.assertEqual(resumed["source"], "voice")
        self.assertNotIn("Why do you", user_goal(resumed))

    def test_clarifying_address_keeps_original_typing_policy(self):
        q = self.queue
        job = q.submit("Type in the browser URL")
        q.take()
        token = q.ask(job, "What would you like me to type?")
        q.answer(job, token, "hello world")
        resumed = q.take()
        self.assertEqual(user_goal(resumed), 'Type "hello world" in the browser address bar')

    def test_question_when_paused_never_unpauses_actions(self):
        q = self.queue
        job = q.submit("Type hello")
        q.take()
        q.finish(job, "focus_lost")
        q.pause(True)
        action = q.submit("Open mail")
        msg = q.submit("Why did that fail?")
        self.assertEqual(q.take()["id"], msg)
        self.assertEqual(q.previous_turn(msg)["result"], "focus_lost")
        q.finish(msg, "answered", "The target lost focus.")
        self.assertIsNone(q.take())
        q.pause(False)
        self.assertEqual(q.take()["id"], action)

    def test_paused_retry_retains_user_goal_and_excludes_the_failed_click(self):
        q = self.queue
        job = q.submit("Select a label")
        q.take()
        click = dict(op="click", x=0.2, y=0.5)
        q.action(job, Event("proposal", 0, dict(action_id="first", action=click)))
        q.action(job, Event("receipt", 1, dict(action_id="first", status="dispatched")))
        q.action(job, Event("verification", 2, dict(action_id="first", verdict="unchanged")))
        q.finish(job, "no_visible_change")
        q.pause(True)
        retry = q.submit("Try again")
        q.take(route=True)
        context = q.previous_turn(retry, retry=True)
        self.assertEqual(context, dict(request="Select a label", actions=[click]))
        self.assertFalse(q.route_task(retry, retry=context))
        self.assertIsNone(q.take(route=True))
        q.pause(False)
        resumed = q.take()
        self.assertEqual(user_goal(resumed), "Select a label")
        self.assertEqual(resumed["retry"]["actions"], [click])
        self.assertEqual(resumed["actions"], [])

    def test_retry_cannot_replay_a_submission_or_completed_task(self):
        q = self.queue
        job = q.submit("Activate selection")
        q.take()
        action = dict(op="key", key="return")
        q.action(job, Event("proposal", 0, dict(action_id="first", action=action)))
        q.action(job, Event("receipt", 1, dict(action_id="first", status="dispatched")))
        q.finish(job, "goal_unconfirmed")
        retry = q.submit("Retry")
        self.assertIsNone(q.previous_turn(retry, retry=True))
        q.take()
        q.finish(retry, "model_reports_done")
        self.assertIsNone(q.previous_turn(q.submit("Retry"), retry=True))


class ConversationTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.session = VoiceSession(Path(tmp))
        self.panel = Dashboard(self.session)
        self.args = SimpleNamespace(
            demo=False,
            window=267,
            screen=None,
            execute=True,
            allow_keyboard=True,
            text_only=True,
            device="auto",
            max_steps=3,
            record=None,
            timeout=5,
            planner="memory",
            listen_seconds=6,
            wake="computer",
        )
        self.enterContext(self.session.claim(self.args))
        self.session.update("ready")
        self.sid = self.session.details["session_id"]
        self.q = self.session.queue
        self.target = Mock(
            spec=["focused", "dispatch"],
            side_effect=lambda: (
                Image.new("RGB", (300, 190), "white"),
                dict(source="window", pid=4, window_id=267, bounds=[0, 0, 300, 190]),
            ),
        )
        self.target.focused.return_value = True
        self.native = self.enterContext(patch("nanomage.native.backend")).return_value
        self.native.Window.return_value = self.target
        self.native.escape_pressed.side_effect = lambda: self.session.details.get("last") not in (
            None,
            "needs_input",
        )
        self.model = self.enterContext(patch("nanomage.voice.MageVL")).return_value
        self.model.summarize.return_value = "Browser"
        self.enterContext(patch.object(History, "_hints", return_value=None))

    def command(self, op, **payload):
        return self.panel.command(op, dict(session=self.sid, **payload))

    def test_live_main_default_and_optional_preview(self):
        with patch(
            "nanomage.dashboard.screen_list",
            return_value=[dict(id=3, primary=False), dict(id=4, primary=True)],
        ), patch.object(self.session, "start_background") as spawn:
            self.panel.command("start", {})
            argv = spawn.call_args.args[0]
            self.assertEqual(argv[argv.index("--screen") + 1], "4")
            for flag in ("--allow-keyboard", "--execute", "--text-only"):
                self.assertIn(flag, argv)
            self.assertNotIn("--allow-launch", argv)
            self.panel.command(
                "start", dict(mode="preview", target="screen:4", execute=True, allow_keyboard=True)
            )
            argv = spawn.call_args.args[0]
            self.assertNotIn("--execute", argv)
            self.assertNotIn("--allow-keyboard", argv)
            self.panel.command("start", dict(mode="live", target=267))
            self.assertIn("--allow-keyboard", spawn.call_args.args[0])
            self.assertNotIn("--allow-launch", spawn.call_args.args[0])

    def test_paused_clarification_can_be_explained_without_resuming(self):
        job_id = self.command("submit", goal="Pick a document")["id"]
        self.q.take()
        token = self.q.ask(job_id, "Which document?")
        self.q.pause(True)
        self.command("answer", id=job_id, question_id=token, text="Why are you asking?")
        self.model.respond.return_value = "I can see two documents."
        self.native.escape_pressed.side_effect = (
            lambda: self.session.details.get("last") == "needs_input"
        )
        serve(self.args, self.session)
        data = self.panel.snapshot()
        self.assertTrue(data["paused"])
        job = data["jobs"][0]
        self.assertEqual(job["state"], "waiting")
        self.assertNotEqual(token, job["question_id"])
        self.assertIn("two documents", job["turns"][-1]["text"])
        self.target.dispatch.assert_not_called()

    def test_real_worker_questions_are_read_only_and_informed_by_failure(self):
        job = self.q.submit("Click save")
        self.q.take()
        self.q.finish(job, "focus_lost")
        self.q.pause(True)
        self.command("submit", goal="Why did that fail?", focus=dict(id=267, pid=8))
        self.model.respond.return_value = "The window lost focus."
        serve(self.args, self.session)
        self.model.next_action.assert_not_called()
        self.target.dispatch.assert_not_called()
        self.model.respond.assert_called_once()
        self.assertEqual(self.model.respond.call_args.kwargs["turns"][0]["result"], "focus_lost")
        self.assertGreaterEqual(len(self.model.respond.call_args.args[0].events), 2)
        data = self.panel.snapshot()
        self.assertTrue(data["paused"])
        self.assertEqual(data["jobs"][-1]["turns"][-1]["text"], "The window lost focus.")

    def test_worker_question_answer_and_resume_same_task(self):
        job_id = self.command("submit", goal="Open it")["id"]
        self.model.respond.return_value = "Which app should I open?"
        self.model.next_action.return_value = dict(op="reply", text="I see Calculator.")

        def on_state():
            if self.session.details.get("last") == "needs_input" and self.q.waiting():
                pending = self.panel.snapshot()["jobs"][0]
                self.assertEqual(pending["state"], "waiting")
                self.assertEqual(pending["turns"][-1]["text"], "Which app should I open?")
                self.command(
                    "answer", id=job_id, question_id=pending["question_id"], text="Calculator"
                )
            return self.session.details.get("last") == "answered"

        self.native.escape_pressed.side_effect = on_state
        serve(self.args, self.session)
        job = self.panel.snapshot()["jobs"][0]
        self.assertEqual((job["state"], job["result"]), ("finished", "answered"))
        self.assertEqual([msg["role"] for msg in job["turns"]], ["assistant", "user", "assistant"])
        self.assertIn("Calculator", self.model.next_action.call_args.args[1])
        self.assertIn("Which app", str(self.model.next_action.call_args.kwargs["context"]))
        self.target.dispatch.assert_not_called()

    def test_unusable_action_gets_grounded_question(self):
        self.command("submit", goal="Find the export button")
        self.model.next_action.return_value = dict(op="noop")
        self.model.respond.return_value = "Which application contains Export?"
        self.native.escape_pressed.side_effect = (
            lambda: self.session.details.get("last") == "needs_input"
        )
        serve(self.args, self.session)
        job = self.panel.snapshot()["jobs"][0]
        self.assertEqual(job["state"], "waiting")
        self.assertIn("couldn't identify", job["turns"][0]["text"])
        self.assertTrue(job["turns"][0]["text"].endswith("Export?"))
        self.target.dispatch.assert_not_called()

    def test_model_can_ask_instead_of_dispatch(self):
        self.model.next_action.return_value = {"op": "ask", "text": "Which file should I open?"}
        with History(None, model=self.model, recognize=lambda _: []) as h, Timeline() as t:
            result = run_loop(self.target, t, h, "Open the report", execute=True, dialogue=[])
        self.assertEqual(
            result, {"status": "needs_input", "steps": 0, "message": "Which file should I open?"}
        )
        self.target.dispatch.assert_not_called()

    def test_invalid_assistant_action_fields(self):
        for item in [
            dict(op="ask", text="Which?", x=0.2),
            dict(op="reply", text=""),
            dict(op="ask", text="a\nb"),
        ]:
            with self.assertRaises(ValueError):
                parse_action(json.dumps(item))
