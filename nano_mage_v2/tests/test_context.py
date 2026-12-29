"""Dialogue across desktop, text chat, questions, retries and interruptions."""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient
from PIL import Image

from chat.web import application
from fast import Decision, FastLoop, MagePolicy, Review
from fast.context import ConversationWindow, MAX_BYTES, MAX_TURNS
from fast.loop import ViewMismatch
from fast.questions import Questions
from fast.session import AgentSession
from harness import Target
from streams import VideoClip


class ContextTests(unittest.TestCase):
    def test_recent_exchanges_in_request_order_including_overlapping_questions(self):
        context = ConversationWindow()
        first = context.begin("Open a page")
        question = context.begin("What are you doing?")
        context.finish(question, "Opening the page")
        self.assertEqual(context.pairs(), [("What are you doing?", "Opening the page")])
        context.finish(first, "Opened")
        context.finish(first, "Late reply")
        self.assertEqual(
            context.pairs(),
            [("Open a page", "Opened"), ("What are you doing?", "Opening the page")],
        )
        for i in range(15):
            context.finish(context.begin(str(i)), f"turn {i}")
        self.assertEqual(len(context.pairs()), MAX_TURNS)
        self.assertEqual(context.pairs()[0], ("3", "turn 3"))
        self.assertEqual(context.pairs()[-1], ("14", "turn 14"))
        self.assertEqual(len(context.turns), 12)

    def test_bound_utf8_size_and_validate_seed(self):
        context = ConversationWindow([("one", "two"), ("Short question", "界" * 5000)])
        self.assertLessEqual(
            len(json.dumps(context.pairs(), ensure_ascii=False).encode()), MAX_BYTES
        )
        self.assertEqual(context.pairs()[-1][0], "Short question")
        self.assertTrue(context.pairs()[-1][1].endswith("…"))
        for seed in ("text", [["one"]], [("test", 1)], [{"op": "click"}], [("a", "b")] * 13):
            with self.assertRaises(ValueError):
                ConversationWindow(seed)

    def test_decision_and_review_receive_prior_references(self):
        image = Image.new("RGB", (160, 90))
        clip = VideoClip((image, image.copy()), (0, 0.25))
        dialogue = [("Remember Tidepool", "I'll remember Tidepool.")]
        policy = MagePolicy()
        outputs = [
            'action [{"op":"type","text":"Tidepool"}]',
            '{"evidence":"visible","status":"success","queue":"done"}',
        ]
        with patch(
            "fast.policy.describe_video", side_effect=[SimpleNamespace(text=o) for o in outputs]
        ) as infer:
            plan = policy.decide(clip, "Type it", [], dialogue)
            policy.review(clip, "Type it", plan.action, [], (), 4, dialogue=dialogue)
            for call in infer.call_args_list:
                self.assertIn("Remember Tidepool", call.args[2])
                self.assertIn("Type it", call.args[2])

    def test_history_survives_reconnect_but_cannot_restore_retry_permission(self):
        url = "http://127.0.0.1:8792"
        headers = {"host": "127.0.0.1:8792", "origin": url}
        with TestClient(application(8792, workspace=True), base_url=url) as client:
            history = [["Remember Tidepool", "Okay"]]
            with patch("fast.questions.stream_chat", return_value=["Tidepool"]) as model:
                for i in range(2):
                    with client.websocket_connect("/agent", headers=headers) as socket:
                        socket.send_json(
                            dict(
                                mode="preview",
                                size=[160, 90],
                                mic=False,
                                workspace=True,
                                history=history,
                            )
                        )
                        self.assertEqual(socket.receive_json()["kind"], "ready")
                        socket.send_json(dict(op="command", text="retry."))
                        self.assertEqual(socket.receive_json()["kind"], "retry_unavailable")
                        socket.send_json(dict(op="ask", text=f"Name {i}?"))
                        self.assertEqual(socket.receive_json()["kind"], "question")
                        answer = socket.receive_json()
                        self.assertEqual(answer["kind"], "answer")
                        history = answer["history"]
                        self.assertEqual(history[-1], [f"Name {i}?", "Tidepool"])
                        self.assertEqual(len(history), 2 + i)
                        self.assertIn("Remember Tidepool", model.call_args.args[1][0]["content"])
                        socket.send_json(dict(op="stop"))
                        self.assertEqual(socket.receive()["type"], "websocket.close")
                self.assertIn("Name 0?", model.call_args.args[1][0]["content"])


class RetryContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sent = []
        self.events = []
        self.done = asyncio.Event()
        self.adapter = Mock(target=Target("screen", 4, (0, 0, 160, 90)))
        self.adapter.dispatch.side_effect = lambda action, binding, commit: commit(
            lambda: self.sent.append(action)
        )
        self.adapter.validate = AsyncMock()
        self.adapter.current.return_value = True
        self.adapter.observe_ready = AsyncMock()
        self.policy = Mock()
        self.loop = FastLoop(
            self.adapter, self.send, live=True, guard=self.adapter, policy=self.policy
        )
        self.addCleanup(self.loop.close)
        self.session = AgentSession(self.send, self.loop, desktop=True)

    async def send(self, kind, **data):
        self.events.append((kind, data))
        if kind == "clock":
            t = data["id"] * 2
            self.loop.clock(data["id"], t)
            for dt in (0.1, 0.4):
                self.loop.frame(t + dt, Image.new("RGB", (160, 90), (len(self.sent) * 20, 0, 0)))
        if kind in ("wait", "reply", "answer", "retry_unavailable"):
            self.done.set()

    async def say(self, text):
        self.done.clear()
        self.loop.speech_started()
        await self.session.text(text, "voice")
        await asyncio.wait_for(self.done.wait(), 3)

    async def test_retry_survives_focus_timeout_after_step_three(self):
        goal = "open Chrome, brother."
        search = {"op": "hotkey", "keys": ["cmd", "space"]}
        typing = {"op": "type", "text": "Chrome"}
        enter = {"op": "key", "key": "return"}
        self.loop.handoff = Mock(context=None)
        self.loop.handoff.acquire = AsyncMock(
            side_effect=[
                True,
                ViewMismatch("Focus a window on Display 4 and retry."),
                ViewMismatch("Focus a window on Display 4 and retry."),
                True,
            ]
        )
        self.policy.decide.side_effect = [
            Decision("hotkey", action=search, tail=(typing, enter)),
            Decision("key", action=enter),
        ]
        self.policy.review.side_effect = [
            Review("keep", "Search opened"),
            Review("keep", "Chrome selected"),
            Review("failed", "No browser visible"),
            Review("done", "Chrome visible"),
        ]
        job = asyncio.create_task(self.loop.run())
        try:
            await self.say(goal)
            for request in ("retry.", "Retry step"):
                rev = self.loop.wait_revision
                await self.say(request)
                self.assertTrue(self.loop.queue.waiting)
                self.assertGreater(self.loop.wait_revision, rev)
                self.assertEqual(self.loop.retry_step.index, 2)
                self.assertEqual(self.loop.goal, goal)
                self.assertEqual(self.sent, [search, typing, enter])
                self.assertEqual(self.policy.decide.call_count, 1)
                self.assertIn("Step 3", self.events[-1][1]["text"])
            await self.say("retry.")
            decision = self.policy.decide.call_args
            self.assertEqual(decision.args[1], goal)
            self.assertEqual(
                decision.args[2], [(search, "Search opened"), (typing, "Chrome selected")]
            )
            self.assertEqual([x[0] for x in decision.args[3]], [goal, "retry.", "Retry step"])
            self.assertEqual(decision.kwargs["retry"]["observation"], "No browser visible")
            self.assertIn("Display 4", decision.kwargs["retry"]["blocked_before_redispatch"])
            self.assertEqual(self.sent, [search, typing, enter, enter])
            self.assertEqual(self.loop.outcome, "done")
            self.assertIsNone(self.loop.retry_step)
            await self.session.cancel()
            await self.say("retry.")
            self.assertEqual(self.events[-1][0], "retry_unavailable")
            self.assertEqual(self.policy.decide.call_count, 2)
        finally:
            self.loop.close()
            await job

    async def test_questions_and_action_planning_share_history_without_reusing_actions(self):
        self.loop.context = ConversationWindow([("Remember Tidepool", "OK")])
        questions = Questions(self.loop, self.send)
        self.policy.decide.side_effect = [
            Decision("reply", "A document"),
            Decision("reply", "Understood"),
        ]
        self.loop.command("What is on screen?")
        await self.loop._turn(self.loop.revision)
        self.done.clear()
        job = asyncio.create_task(questions.run())
        try:
            with patch(
                "fast.questions.describe_video", return_value=SimpleNamespace(text="Tidepool")
            ) as infer:
                await questions.ask("What name did we pick?")
                await asyncio.wait_for(self.done.wait(), 2)
                prompt = infer.call_args.args[2]
                self.assertIn("Remember Tidepool", prompt)
                self.assertIn("A document", prompt)
            self.loop.command("Use that name")
            await self.loop._turn(self.loop.revision)
            self.assertEqual(
                self.policy.decide.call_args.args[3][-1], ("What name did we pick?", "Tidepool")
            )
            self.assertFalse(self.sent)
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
