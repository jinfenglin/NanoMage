"""Offline tests for the default planner. All HTTP calls use synthetic responses."""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from nanomage import __main__ as cli
from nanomage.astra import ENDPOINT, MODEL
from nanomage.context import ContextManager, PlannerUnavailable
from nanomage.dashboard import ASSETS, Dashboard
from nanomage.execution import IncompletePlan
from nanomage.mage import MageVL
from nanomage.planning import planner_for
from nanomage.voice_session import VoiceSession

ADVICE = {"context": "Look for a new visible window.", "subgoals": ["Check the menu is open."]}


def response(advice=ADVICE):
    return {
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": []},
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": json.dumps(advice)}],
            },
        ],
    }


class AstraTests(unittest.TestCase):
    def setUp(self):
        self.key = "synthetic-test-credential"
        self.enterContext(patch.dict(os.environ, {"OPENAI_API_KEY": self.key}, clear=True))
        self.post = self.enterContext(patch("requests.post"))
        self.post.return_value.status_code = 200
        self.post.return_value.json.return_value = response()
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))

    def test_default_profile_and_request(self):
        planner = planner_for()
        self.assertEqual(planner("Check the app", ("Window visible",)), ADVICE)
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args, (ENDPOINT,))
        call = self.post.call_args.kwargs
        self.assertFalse(call["allow_redirects"])
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + self.key)
        body = call["json"]
        self.assertEqual(body["model"], "gpt-6.3-astra")
        self.assertFalse(body["store"])
        self.assertEqual(body["reasoning"], {"effort": "low"})
        self.assertTrue(body["text"]["format"]["strict"])
        self.assertEqual(
            json.loads(body["input"]),
            {"goal": "Check the app", "recent_events": ["Window visible"]},
        )
        self.assertNotIn(self.key, json.dumps(body) + self.stderr.getvalue())
        self.assertNotIn("tools", body)

    def test_cli_and_dashboard_default_and_opt_out(self):
        for command in [
            ["run", "--screen", "1", "--goal", "Test"],
            ["voice", "--window", "10"],
            ["live", "--screen", "1"],
            ["replay", "sample.mp4"],
        ]:
            with patch.object(cli, "run") as run, patch.object(
                sys, "argv", ["nanomage", *command]
            ):
                cli.main()
                self.assertEqual(run.call_args.args[0].planner, "astra")
        session = Mock()
        panel = Dashboard(session)
        for payload, expected in [({}, "astra"), ({"planner": "memory"}, "memory")]:
            panel.command("start", dict(target=1, **payload))
            args = session.start_background.call_args.args[0]
            self.assertEqual(args[args.index("--planner") + 1], expected)
        self.assertIn(
            'value="astra" selected', (ASSETS / "index.html").read_text(encoding="utf-8")
        )
        self.assertIsNone(planner_for("memory"))
        self.post.assert_not_called()

    def test_cli_check_sends_only_example(self):
        with patch.object(sys, "argv", ["nanomage", "planner-check"]), redirect_stdout(
            io.StringIO()
        ) as out:
            cli.main()
        self.assertIn(MODEL, out.getvalue())
        self.assertIn("Open a new browser window", self.post.call_args.kwargs["json"]["input"])

    def test_rejection_disables_further_calls_and_exposes_no_secret(self):
        planner = planner_for()
        self.post.return_value.status_code = 401
        self.post.return_value.text = self.key
        for _ in range(2):
            with self.assertRaisesRegex(PlannerUnavailable, "401"):
                planner("private", ())
        self.post.assert_called_once()
        self.assertTrue(planner.disabled)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        session = VoiceSession(root)
        session.planner = planner
        with session.claim(SimpleNamespace(demo=True, execute=False, wake="test")):
            self.assertIn("401", session.status()["planner_status"])
            self.assertNotIn(self.key, session.info.read_text() + self.stderr.getvalue())

    def test_missing_credentials_stays_local(self):
        os.environ.pop("OPENAI_API_KEY")
        planner = planner_for()
        self.assertTrue(planner.disabled)
        manager = ContextManager(planner=planner)
        self.addCleanup(manager.close)
        manager.update("Open and inspect", complex_task=True)
        self.assertIsNone(manager.thread)
        with self.assertRaisesRegex(PlannerUnavailable, "OPENAI_API_KEY"):
            planner("anything", ())
        self.post.assert_not_called()

    def test_custom_endpoint_never_receives_openai_key(self):
        os.environ.update(
            ASTRA_API_URL="https://planner.example.com/chat", ASTRA_MODEL_ID="custom"
        )
        self.post.return_value.json.return_value = {
            "choices": [{"message": {"content": json.dumps(ADVICE)}}]
        }
        self.assertEqual(planner_for("astra")("Test", ()), ADVICE)
        self.assertNotIn("Authorization", self.post.call_args.kwargs["headers"])
        self.assertEqual(self.post.call_args.kwargs["json"]["model"], "custom")

    def test_invalid_response_or_refusal_cannot_be_advice(self):
        planner = planner_for()
        refused = response()
        refused["output"][1]["content"] = [dict(type="refusal", refusal="no")]
        for obj in [
            refused,
            dict(response(), status="incomplete"),
            response(dict(ADVICE, op="click")),
            response(dict(context=1, subgoals=[])),
            {"output": []},
        ]:
            self.post.return_value.json.return_value = obj
            with self.assertRaises(PlannerUnavailable):
                planner("Test", ())
        self.post.side_effect = requests.Timeout(self.key)
        with self.assertRaises(PlannerUnavailable) as failure:
            planner("Test", ())
        self.assertNotIn(self.key, str(failure.exception))
        self.assertFalse(planner.disabled)

    def test_correction_review_informs_retry_but_cannot_approve_it(self):
        draft = [
            dict(op="right_click", task="Show menu", expected_result="Menu visible"),
            dict(op="click", task="Choose new window", expected_result="Window visible"),
        ]
        reviewer = ContextManager(planner=planner_for())
        self.addCleanup(reviewer.close)
        model = MageVL()
        model._object = Mock(side_effect=[{"steps": draft}, {"steps": draft}])
        model.check_coverage = Mock(return_value=(["Window visible"], False))
        with self.assertRaises(IncompletePlan):
            model.revise_plan(
                None,
                "Use New Window",
                plan=dict(
                    goal="Open browser",
                    allowed=["click", "right_click"],
                    completed=[],
                    history=[{"action": {"op": "click", "text": "PRIVATE_INPUT"}}],
                ),
                reviewer=reviewer,
            )
        self.assertEqual(model.check_coverage.call_count, 2)
        self.assertIn(ADVICE["context"], model._object.call_args.args[1])
        self.assertFalse(reviewer.fast().entries)
        request = self.post.call_args.kwargs["json"]["input"]
        self.assertIn("Use New Window", request)
        self.assertIn("Show menu", request)
        self.assertNotIn("PRIVATE_INPUT", request)

    def test_superseded_correction_isolated_from_next_goal(self):
        entered, release = threading.Event(), threading.Event()

        def send(*args, **kwargs):
            entered.set()
            release.wait(3)
            return self.post.return_value

        self.post.side_effect = send
        reviewer = ContextManager(planner=planner_for())
        self.addCleanup(reviewer.close)
        self.addCleanup(release.set)
        version = reviewer.review_draft("First", [], [])
        self.assertTrue(entered.wait(1))
        reviewer.update("Next", new_task=True)
        release.set()
        self.assertEqual(reviewer.recovery_advice(version), ())
        self.assertFalse(reviewer.fast().entries)
