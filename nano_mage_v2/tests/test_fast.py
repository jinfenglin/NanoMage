"""Run the real queue with synthetic video and an in-memory desktop."""

import asyncio
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chat.web import application
from fast import Decision, FastLoop, MagePolicy, Review
from fast.desktop import DisplayGuard, target
from fast.loop import ScreenChanged, ViewMismatch, similar
from fast.policy import DECISION, parse_decision, parse_review
from fast.session import AgentSession
from harness import Target
from streams import VideoClip


FIND = Decision("hotkey", action=dict(op="hotkey", keys=["cmd", "f"]))
TYPE = Decision("type", action=dict(op="type", text="apples"))


class PolicyTests(unittest.TestCase):
    def test_all_goals_use_the_same_model_and_grammar(self):
        policy = MagePolicy()
        with patch("fast.policy._infer") as infer:
            for goal in (
                "open chrome browser",
                "open the chrome broswer",
                "open browser",
                "launch the editor",
            ):
                for output in (
                    'action {"op":"click","x":0.12,"y":0.7}',
                    'action {"op":"hotkey","keys":["cmd","space"]}',
                    'wait "Which application?"',
                    'reply "Already open."',
                ):
                    infer.reset_mock()
                    infer.return_value = output
                    self.assertEqual(policy.decide(None, goal, []), parse_decision(output))
                    infer.assert_called_once()
                    self.assertEqual(infer.call_args.args[-1], DECISION)
                    self.assertIn(goal, infer.call_args.args[1])

    def test_video_only_with_real_relative_times(self):
        clip = VideoClip((Image.new("RGB", (32, 20)),) * 2, (6, 6.25))
        policy = MagePolicy()

        def model(*texts):
            return patch(
                "fast.policy.describe_video",
                side_effect=[SimpleNamespace(text=t) for t in texts],
            )

        history = [("What was open?", "A document")]
        for message, output, expected in [
            ("What is open?", 'reply "A document"', Decision("reply", "A document")),
            ("Open the", 'wait "Which app?"', Decision("wait", "Which app?")),
            ("Open Find", 'action {"op":"hotkey","keys":["cmd","f"]}', FIND),
            ("Type apples", 'action {"op":"type","text":"apples"}', TYPE),
        ]:
            with self.subTest(message=message), model(output) as infer:
                self.assertEqual(policy.decide(clip, message, [], history), expected)
                infer.assert_called_once()
                self.assertIs(infer.call_args.args[0], clip.frames)
                self.assertEqual(infer.call_args.args[1], [0, 0.25])
                self.assertIn("A document", infer.call_args.args[2])
                self.assertNotIn("expected", infer.call_args.kwargs["regex"])
                self.assertNotIn("expected", infer.call_args.args[2])

        with model('reply "Find appeared"') as infer:
            self.assertEqual(
                policy.decide(
                    clip, "What happened?", [(FIND.action, "unknown")], clarifying=True
                ).op,
                "reply",
            )
            infer.assert_called_once()
            self.assertIn("unknown", infer.call_args.args[2])

        with model('{"evidence":"Find appeared","status":"success","queue":"keep"}') as infer:
            self.assertEqual(
                policy.review(clip, "Find apples", FIND.action, [], (TYPE.action,), 5),
                Review("keep", "Find appeared"),
            )
            infer.assert_called_once()
            self.assertIn('"cmd", "f"', infer.call_args.args[2])
            self.assertIn("apples", infer.call_args.args[2])
        with model('{"evidence":"No change","status":"failed"}') as infer:
            self.assertEqual(
                policy.review(clip, "Find apples", FIND.action, [], (), 5).status, "failed"
            )
            infer.assert_called_once()

    def test_burst_and_review_are_bounded_and_atomic(self):
        key = '{"op":"key","key":"enter"}'
        invalid = '{"op":"type","text":""}'
        for items in (
            "",
            ",".join([key] * 4),
            key + "," + invalid,
            key + ',{"op":"shell","text":"code"}',
        ):
            with self.subTest(items=items), self.assertRaises(ValueError):
                parse_decision("action [" + items + "]")
        self.assertEqual(parse_decision("action [" + key + "]").action["key"], "return")
        for raw in [
            '{"evidence":"x","status":"success","queue":"keep"}',
            '{"evidence":"x","status":"failed","queue":[' + key + "]}",
            '{"evidence":"x","status":"success","queue":[' + key + "," + key + "]}",
            '{"evidence":"x","status":"success","queue":[]}',
            '{"evidence":"x","status":"success","queue":[' + invalid + "]}",
            '{"evidence":"x","status":"wait","question":"Why?","queue":"keep"}',
        ]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_review(raw, queued=False, limit=1)

    def test_bad_model_actions_rejected(self):
        for raw in [
            'action {"op":"scroll","x":0.5,"y":0.5,"dy":0}',
            'action {"op":"click","x":2,"y":0}',
            'action {"op":"click","x":0.2,"y":0,"expected":"ok"}',
            'action {"op":"key","key":"f"}',
            'action {"op":"type","text":"one","text":"two"}',
            'action {"op":"shell","text":"example"}',
            'action {"op":"reply","text":"no"}',
            'reply {"op":"click","x":0,"y":0}',
            'reply ""',
            'action {"op":"click","x":0.1,"y":0} wait "stop"',
            'wait "missing quote',
        ]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_decision(raw)

    def test_bare_operation_cannot_supply_its_own_arguments(self):
        clip = VideoClip((Image.new("RGB", (32, 20)),) * 2, (1, 1.25))
        for goal, raw in [
            ("type.", 'action {"op":"type","text":"example"}'),
            ("Click", 'action {"op":"click","x":0.5,"y":0.5}'),
        ]:
            with self.subTest(goal=goal), patch(
                "fast.policy.describe_video", return_value=SimpleNamespace(text=raw)
            ) as infer:
                decision = MagePolicy().decide(clip, goal, [])
                infer.assert_called_once()
                self.assertEqual(decision.op, "wait")
                self.assertIsNone(decision.action)

    def test_followup_decision_includes_progress_in_one_call(self):
        clip = VideoClip((Image.new("RGB", (32, 20)),) * 2, (1, 1.25))
        with patch(
            "fast.policy.describe_video",
            return_value=SimpleNamespace(text='action {"op":"type","text":"apples"}'),
        ) as infer:
            result = MagePolicy().decide(clip, "Find apples", [(FIND.action, "Find is open")])
            self.assertEqual(result, TYPE)
            infer.assert_called_once()
            self.assertIn("Find is open", infer.call_args.args[2])

    def test_reply_text_cannot_become_an_action(self):
        decision = parse_decision(r'reply "{\"op\":\"key\",\"key\":\"return\"}"')
        self.assertEqual(decision.op, "reply")
        self.assertIsNone(decision.action)

    def test_display_guard(self):
        with self.assertRaises(ValueError):
            target("live", 1, "window", (640, 360))
        a = Image.new("RGB", (640, 360), "white")
        b = a.copy()
        b.paste("black", (307, 168, 333, 192))
        self.assertTrue(similar(a, b))
        self.assertFalse(similar(a, b, dict(op="click", x=0.5, y=0.5)))
        self.assertFalse(similar(a, a.resize((320, 180))))

    def test_socket_origin_exclusivity_and_no_direct_input(self):
        origin = "http://127.0.0.1:8787"
        client = self.enterContext(TestClient(application(8787), base_url=origin))

        def connect(source=origin):
            return client.websocket_connect(
                "/agent", headers={"host": "127.0.0.1:8787", "origin": source}
            )

        with self.assertRaises(WebSocketDisconnect):
            with connect("https://example.org"):
                pass
        with connect() as socket:
            socket.send_json(dict(mode="preview", mic=False, size=[640, 360]))
            self.assertEqual(socket.receive_json()["kind"], "ready")
            with connect() as other:
                self.assertEqual(other.receive_json()["kind"], "error")
            socket.send_json(dict(op="click", x=0.5, y=0.5))
            self.assertEqual(socket.receive_json()["kind"], "error")


class Desktop:
    target = Target("screen", 1, (0, 0, 160, 90))

    def __init__(self):
        self.sent = []
        self.input = 0

    def bind(self, command):
        return self.target

    def dispatch(self, command, binding, send):
        send(lambda: self.sent.append(command["op"]))

    def close(self):
        pass

    def current(self, target):
        return self.target == target

    async def validate(self, image, action, target):
        pass


class LoopTests(unittest.IsolatedAsyncioTestCase):
    def create(self, *, live=True, freeze=False):
        self.desktop = Desktop()
        self.policy = Mock()
        self.events = []
        self.done = asyncio.Event()

        async def send(kind, **event):
            self.events.append((kind, event))
            if kind in ("wait", "reply"):
                self.done.set()
            if kind == "clock":
                t = event["id"] * 2
                loop.clock(event["id"], t)
                color = 0 if freeze else len(self.desktop.sent) * 50
                for delta in (-0.25, 0.25, 0.5):
                    loop.frame(t + delta, Image.new("RGB", (160, 90), (color, 0, 0)))

        loop = FastLoop(
            self.desktop,
            send,
            live=live,
            guard=self.desktop if live else None,
            policy=self.policy,
        )
        self.addCleanup(loop.close)
        return loop

    async def test_stalled_capture_requests_samples_without_reusing_old_video(self):
        loop = self.create(live=False)
        self.policy.decide.return_value = FIND
        original = loop.send
        requests = []

        async def send(kind, **event):
            if kind == "clock":
                loop.clock(event["id"], 10)
                loop.frame(9.99, Image.new("RGB", (160, 90)))
            elif kind == "refresh":
                requests.append(event["id"])
                loop.frame(10 + len(requests), Image.new("RGB", (160, 90)))
            else:
                await original(kind, **event)

        loop.send = send
        loop.command("Find")
        with patch("fast.loop.REFRESH_INTERVAL", 0.01):
            await asyncio.wait_for(loop._turn(loop.revision), 1)
        self.assertEqual(requests, [1, 1])
        self.policy.decide.assert_called_once()
        self.assertEqual(self.policy.decide.call_args.args[0].times, (11, 12))
        self.assertFalse(self.desktop.sent)

    async def test_missing_clock_and_incomplete_video_have_distinct_failures(self):
        loop = self.create()
        original = loop.send
        for acknowledge, expected in [(False, "acknowledge"), (True, "1 of 2 fresh frames")]:

            async def send(kind, **event):
                if kind == "clock":
                    if acknowledge:
                        loop.clock(event["id"], 4)
                        loop.frame(4.1, Image.new("RGB", (160, 90)))
                else:
                    await original(kind, **event)

            loop.send = send
            loop.command("Open Google Chrome")
            with patch("fast.loop.FRAME_TIMEOUT", 0.02), self.assertRaisesRegex(
                ViewMismatch, expected
            ):
                await loop._turn(loop.revision)
        self.policy.decide.assert_not_called()
        self.assertFalse(self.desktop.sent)

    async def test_cancel_during_capture_refresh_drops_pending_command(self):
        loop = self.create()

        async def send(kind, **event):
            if kind == "clock":
                loop.clock(event["id"], 3)
            if kind == "refresh":
                loop.cancel()

        loop.send = send
        loop.command("Find")
        with patch("fast.loop.REFRESH_INTERVAL", 0.01):
            await asyncio.wait_for(loop._turn(loop.revision), 1)
        self.policy.decide.assert_not_called()
        self.assertFalse(self.desktop.sent)

    async def test_stale_frame_after_inference_requires_a_new_matching_sample(self):
        loop = self.create()
        original = loop.send

        async def send(kind, **event):
            if kind == "clock" and event["id"] == 2:
                loop.clock(2, 4)
                loop.frame(4.1, Image.new("RGB", (160, 90), "white"))
                return
            await original(kind, **event)
            if kind == "phase" and event["text"] == "Mage-VL is deciding":
                t, frame, arrival = loop.frames[-1]
                loop.frames[-1] = (t, frame, arrival - 3)

        loop.send = send
        self.policy.decide.return_value = FIND
        loop.command("Find")
        with self.assertRaisesRegex(ViewMismatch, "changed during inference"):
            await loop._turn(loop.revision)
        self.assertEqual(loop.clock_id, 2)
        self.assertFalse(self.desktop.sent)

    async def test_model_timeout_names_stage_and_never_dispatches(self):
        loop = self.create()
        self.policy.decide.side_effect = TimeoutError()
        job = asyncio.create_task(loop.run())
        try:
            loop.command("Open Google Chrome")
            await asyncio.wait_for(self.done.wait(), 2)
            self.assertIn("Mage-VL to decide", self.events[-1][1]["text"])
            self.assertFalse(self.desktop.sent)
        finally:
            loop.close()
            await job

    async def test_compare_latest_browser_frame_before_showing_proposal(self):
        loop = self.create()
        latest = Image.new("RGB", (160, 90), (4, 0, 0))

        def decide(*args, **kwargs):
            loop.frame(2.75, latest)
            return FIND

        async def validate(image, action, target):
            self.assertIs(image, latest)
            self.assertFalse(any(k == "proposal" for k, _ in self.events))
            loop.frame(3, Image.new("RGB", latest.size, "white"))

        self.desktop.validate = validate
        self.policy.decide.side_effect = decide
        loop.command("Find")
        with self.assertRaisesRegex(ViewMismatch, "changed during inference"):
            await loop._turn(loop.revision)
        self.assertFalse(self.desktop.sent)

    async def test_explicit_retry_after_display_block_redecides_goal_on_new_video(self):
        loop = self.create()
        self.policy.decide.side_effect = [FIND, Decision("reply", "Checked again")]
        job = asyncio.create_task(loop.run())
        try:
            with patch.object(self.desktop, "validate", side_effect=ViewMismatch("Wrong display")):
                loop.command("Open Chrome")
                await asyncio.wait_for(self.done.wait(), 2)
            self.done.clear()
            loop.command("try it again")
            await asyncio.wait_for(self.done.wait(), 2)
            first, second = self.policy.decide.call_args_list
            self.assertEqual(second.args[1], "Open Chrome")
            self.assertGreater(second.args[0].times[0], first.args[0].times[-1])
            self.assertFalse(self.desktop.sent)
            self.assertIsNone(loop.retry_goal)
        finally:
            loop.close()
            await job

    async def test_results_arriving_during_review_recheck_without_retyping(self):
        loop = self.create()
        original = loop.send
        submit = {"op": "key", "key": "return"}
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action, submit)
        )
        self.policy.review.side_effect = [
            Review("keep", "Search opened"),
            Review("keep", "Query visible"),
            Review("keep", "Result selected"),
            Review("done", "Result opened"),
        ]
        results = Image.new("RGB", (160, 90), "white")

        async def send(kind, **event):
            if kind == "clock" and event["id"] == 4:
                loop.clock(4, 8)
                loop.frame(8.25, results)
                loop.frame(8.5, results)
                return
            await original(kind, **event)
            if kind == "check" and event["text"] == "Query visible":
                loop.frame(6.75, results)

        loop.send = send
        loop.command("Find apples and open the result")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey", "type", "key"])
        self.policy.decide.assert_called_once()
        before, after = self.policy.review.call_args_list[1:3]
        self.assertEqual(before.args[1:], after.args[1:])
        self.assertEqual(after.args[2], TYPE.action)
        self.assertEqual(after.args[4], (submit,))
        self.assertEqual(after.args[0].times, (4.5, 8.25, 8.5))
        self.assertIs(after.args[0].frames[-1], results)
        self.assertEqual(len(loop.effects), 3)

    async def test_native_change_can_replace_stale_proposal(self):
        loop = self.create()
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        self.policy.review.side_effect = [
            Review("keep", "Opened"),
            Review("replace", "New target", (dict(op="click", x=0.2, y=0.6),)),
            Review("done", "Selected"),
        ]
        with patch.object(
            self.desktop, "validate", side_effect=[None, ScreenChanged("Changed"), None]
        ):
            loop.command("Find apples")
            await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey", "click"])

    async def test_screen_recovery_is_bounded_per_input(self):
        loop = self.create()
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        self.policy.review.return_value = Review("keep", "Search visible")
        with patch.object(
            self.desktop,
            "validate",
            side_effect=[None, ScreenChanged("Changed"), ScreenChanged("Changed again")],
        ):
            loop.command("Find apples")
            with self.assertRaisesRegex(ScreenChanged, "Changed again"):
                await loop._turn(loop.revision)
        self.assertEqual(self.policy.review.call_count, 2)
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.assertFalse(loop.pending)

    async def test_goal_change_during_settling_invalidates_pending_step(self):
        loop = self.create()
        original = loop.send
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        self.policy.review.return_value = Review("keep", "Search visible")

        async def send(kind, **event):
            if kind == "clock" and event["id"] == 3:
                loop.command("Describe the document instead")
                return
            await original(kind, **event)

        loop.send = send
        with patch.object(self.desktop, "validate", side_effect=[None, ScreenChanged("Changed")]):
            loop.command("Find apples")
            await loop._turn(loop.revision)
        self.assertEqual(loop.goal, "Describe the document instead")
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.assertFalse(loop.pending)
        self.policy.review.assert_called_once()

    async def test_continuously_changing_screen_stops_before_any_more_input(self):
        loop = self.create()
        original = loop.send
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        self.policy.review.return_value = Review("keep", "Search visible")

        async def send(kind, **event):
            if kind == "clock" and event["id"] >= 3:
                t = event["id"] * 2
                loop.clock(event["id"], t)
                loop.frame(t + 0.25, Image.new("RGB", (160, 90), "black"))
                loop.frame(t + 0.5, Image.new("RGB", (160, 90), "white"))
                return
            await original(kind, **event)

        loop.send = send
        with patch.object(self.desktop, "validate", side_effect=[None, ScreenChanged("Changed")]):
            loop.command("Find apples")
            with self.assertRaisesRegex(ViewMismatch, "kept changing"):
                await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.policy.review.assert_called_once()
        self.assertEqual(loop.clock_id, 5)

    async def test_retry_cannot_replay_after_cancel_or_partial_progress(self):
        loop = self.create()
        loop.retry_goal = "Open Chrome"
        loop.cancel()
        self.assertFalse(loop.command("try again"))
        self.assertIsNone(loop.goal)
        self.assertFalse(loop.wake.is_set())
        loop.retry_goal = "Open Chrome"
        loop.command("New request")
        self.assertIsNone(loop.retry_goal)
        self.policy.decide.side_effect = [FIND, TYPE]
        self.policy.review.return_value = Review("replace", "Find visible", (TYPE.action,))
        job = asyncio.create_task(loop.run())
        try:
            with patch.object(
                self.desktop, "validate", side_effect=[None, ViewMismatch("Changed")]
            ):
                await asyncio.wait_for(self.done.wait(), 2)
            self.assertEqual(self.desktop.sent, ["hotkey"])
            self.assertIsNone(loop.retry_goal)
        finally:
            loop.close()
            await job

    async def test_wait_holds_until_redecision_preview_never_dispatches(self):
        loop = self.create(live=False)
        self.policy.decide.side_effect = [Decision("wait", "Which key?"), FIND]
        loop.command("Press")
        await loop._turn(loop.revision)
        self.assertTrue(loop.queue.waiting)
        loop.command("Command F")
        self.assertTrue(loop.queue.waiting)
        self.assertEqual(loop.goal, "Press\nUser clarification: Command F")
        await loop._turn(loop.revision)
        self.assertFalse(loop.queue.waiting)
        self.assertIn(("Press", "Which key?"), self.policy.decide.call_args.args[3])
        self.assertEqual(self.desktop.sent, [])
        self.assertEqual(self.events[-2][1]["status"], "preview")
        self.assertEqual(
            next(e for k, e in self.events if k == "proposal"), dict(action=FIND.action, step=1)
        )
        self.assertEqual(
            loop.history,
            [("Press", "Which key?"), ("Command F", "Preview only. No input was sent.")],
        )
        self.policy.review.assert_not_called()

    async def test_burst_keeps_then_replaces_unsent_tail_in_one_call_per_step(self):
        loop = self.create()
        loop.policy = MagePolicy()
        outputs = [
            'action [{"op":"hotkey","keys":["cmd","space"]},{"op":"type","text":"chr"},{"op":"key","key":"return"}]',
            '{"evidence":"Search visible","status":"success","queue":"keep"}',
            '{"evidence":"Application listed","status":"success","queue":[{"op":"click","x":0.32,"y":0.51}]}',
            '{"evidence":"Browser active","status":"success","queue":"done"}',
        ]
        with patch(
            "fast.policy.describe_video", side_effect=[SimpleNamespace(text=t) for t in outputs]
        ) as infer:
            loop.command("open chrome browser")
            await loop._turn(loop.revision)
        self.assertEqual(infer.call_count, 4)
        self.assertEqual(infer.call_args_list[0].kwargs["regex"], DECISION)
        for call in infer.call_args_list:
            self.assertIn("open chrome browser", call.args[2])
        self.assertIn("return", infer.call_args_list[2].args[2])
        self.assertEqual(self.desktop.sent, ["hotkey", "type", "click"])
        proposals = [e for k, e in self.events if k == "proposal"]
        self.assertEqual(proposals[0]["upcoming"][-1]["key"], "return")
        self.assertEqual(proposals[-1]["action"]["op"], "click")
        self.assertEqual(self.events[-1], ("reply", {"text": "Browser active"}))
        self.assertFalse(loop.pending)

    async def test_review_wait_never_supplies_text_to_the_keyboard(self):
        loop = self.create()
        loop.policy = MagePolicy()
        outputs = [
            'action [{"op":"hotkey","keys":["cmd","space"]},{"op":"key","key":"return"}]',
            '{"evidence":"Several results","status":"wait","question":"Which application?"}',
        ]
        with patch("fast.policy._infer", side_effect=outputs):
            loop.command("open browser")
            await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.assertTrue(loop.queue.waiting)
        self.assertFalse(loop.pending)
        self.assertEqual(self.events[-1], ("wait", {"text": "Which application?"}))

    async def test_early_completion_drops_unsent_steps(self):
        loop = self.create()
        loop.policy = MagePolicy()
        outputs = [
            'action [{"op":"click","x":0.32,"y":0.95},{"op":"key","key":"return"}]',
            '{"evidence":"Browser active","status":"success","queue":"done"}',
        ]
        with patch("fast.policy._infer", side_effect=outputs):
            loop.command("open chrome browser")
            await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["click"])
        self.assertEqual(self.events[-1][0], "reply")
        self.assertFalse(loop.pending)

    async def test_goal_change_during_review_discards_burst_and_ignores_late_replacement(self):
        loop = self.create()
        burst = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action, {"op": "key", "key": "return"})
        )
        self.policy.decide.side_effect = [burst, Decision("reply", "Updated")]
        started, release = threading.Event(), threading.Event()

        def review(*args):
            started.set()
            release.wait(3)
            return Review("replace", "Old response", (TYPE.action,))

        self.policy.review.side_effect = review
        job = asyncio.create_task(loop.run())
        try:
            loop.command("Find apples")
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            self.assertEqual(loop.pending, burst.tail)
            self.assertFalse(loop.queue.pending)  # Future steps have no native binding yet.
            loop.command("Actually, just describe the document")
            self.assertFalse(loop.pending)
            release.set()
            await asyncio.wait_for(self.done.wait(), 2)
            self.assertEqual(self.desktop.sent, ["hotkey"])
            self.assertEqual(
                self.policy.decide.call_args.args[1], "Actually, just describe the document"
            )
            context = self.policy.decide.call_args.args[3][-1]
            self.assertEqual(context["recent_inputs_and_results"], [(FIND.action, "Unverified")])
            self.assertNotIn("return", str(context))
            self.assertFalse(any(kind == "check" for kind, _ in self.events))
        finally:
            release.set()
            loop.close()
            await job

    async def test_voice_interruption_drops_queued_inputs_before_dispatch(self):
        loop = self.create()
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        original = loop.send

        async def send(kind, **event):
            await original(kind, **event)
            if kind == "proposal":
                loop.speech_started()

        loop.send = send
        loop.command("Find apples")
        await loop._turn(loop.revision)
        self.assertFalse(loop.pending)
        self.assertFalse(self.desktop.sent)
        self.policy.review.assert_not_called()

    async def test_preview_displays_whole_burst_and_never_dispatches(self):
        loop = self.create(live=False)
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        loop.command("Find apples")
        await loop._turn(loop.revision)
        self.assertEqual(
            next(e for k, e in self.events if k == "proposal")["upcoming"], (TYPE.action,)
        )
        self.assertFalse(self.desktop.sent)
        self.assertFalse(loop.pending)
        self.policy.review.assert_not_called()

    async def test_replacement_cannot_exceed_remaining_budget(self):
        loop = self.create()
        loop.max_actions = 2
        loop.policy = MagePolicy()
        outputs = [
            'action [{"op":"hotkey","keys":["cmd","f"]}]',
            '{"evidence":"Find visible","status":"success","queue":[{"op":"type","text":"abc"},{"op":"key","key":"return"}]}',
        ]
        with patch("fast.policy._infer", side_effect=outputs), self.assertRaises(ValueError):
            loop.command("Find abc")
            await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.assertFalse(loop.pending)

    async def test_failed_review_clears_queue_without_sending_tail(self):
        loop = self.create()
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        self.policy.review.return_value = Review("failed", "Dialog blocked input")
        loop.command("Find apples")
        await loop._turn(loop.revision)
        self.assertTrue(loop.queue.waiting)
        self.assertFalse(loop.pending)
        self.assertEqual(self.desktop.sent, ["hotkey"])

    async def test_failed_step_retry_replans_original_goal_and_discards_burst(self):
        loop = self.create()
        self.policy.decide.side_effect = [
            Decision("hotkey", action=FIND.action, tail=(TYPE.action,)),
            FIND,
        ]
        self.policy.review.side_effect = [
            Review("failed", "Find did not open"),
            Review("done", "Find opened"),
        ]
        loop.command("Open Find")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.assertEqual(loop.retry_step.index, 0)
        loop.command("Try again.")
        self.assertTrue(loop.queue.waiting)
        await loop._turn(loop.revision)
        first, second = self.policy.decide.call_args_list
        self.assertGreater(second.args[0].times[0], first.args[0].times[-1])
        self.assertEqual(second.args[1:3], ("Open Find", []))
        self.assertIn("Find did not open", second.args[3][-1][1])
        self.assertEqual(second.kwargs["retry"]["input"], FIND.action)
        self.assertFalse(second.kwargs["clarifying"])
        self.assertEqual(self.desktop.sent, ["hotkey", "hotkey"])
        self.assertFalse(loop.queue.waiting)
        self.assertIsNone(loop.retry_step)
        self.assertEqual(loop.outcome, "done")

    async def test_repeating_goal_after_failure_preserves_verified_prefix_and_budget(self):
        loop = self.create()
        loop.max_actions = 3
        self.policy.decide.side_effect = [
            Decision("hotkey", action=FIND.action, tail=(TYPE.action,)),
            TYPE,
        ]
        self.policy.review.side_effect = [
            Review("keep", "Find opened"),
            Review("failed", "Text missing"),
            Review("failed", "Still missing"),
        ]
        loop.command("Find apples")
        await loop._turn(loop.revision)
        self.assertEqual(loop.retry_step.index, 1)
        loop.command("Find apples")
        await loop._turn(loop.revision)
        second = self.policy.decide.call_args
        self.assertEqual(second.args[1:3], ("Find apples", [(FIND.action, "Find opened")]))
        self.assertEqual(second.kwargs["limit"], 1)
        self.assertEqual(self.policy.review.call_args.args[3], [(FIND.action, "Find opened")])
        self.assertEqual(self.desktop.sent, ["hotkey", "type", "type"])
        self.assertIsNone(loop.retry_step)
        self.assertIn("action limit", self.events[-1][1]["text"])

    async def test_retry_permission_is_one_shot_and_does_not_follow_a_different_head(self):
        loop = self.create()
        self.policy.decide.side_effect = [
            FIND,
            Decision("type", action=TYPE.action, tail=(FIND.action,)),
            Decision("hotkey", action=FIND.action, tail=(FIND.action,)),
        ]
        self.policy.review.side_effect = [
            Review("failed", "No panel"),
            Review("keep", "Text visible"),
            Review("keep", "Panel visible"),
        ]
        loop.command("Find apples")
        await loop._turn(loop.revision)
        loop.command("retry")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey", "type"])
        self.assertTrue(loop.retry_step.needs_confirmation)
        loop.command("Retry step")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey", "type", "hotkey"])
        self.assertTrue(loop.queue.waiting)
        self.assertEqual(loop.retry_step.index, 2)
        loop.cancel()
        self.assertIsNone(loop.retry_step)
        self.assertFalse(loop.effects)

    async def test_ordinary_clarification_does_not_authorize_duplicate_after_failure(self):
        loop = self.create()
        self.policy.decide.return_value = FIND
        self.policy.review.return_value = Review("failed", "Missing")
        loop.command("Open Find")
        await loop._turn(loop.revision)
        loop.command("Use the menu instead")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.assertTrue(loop.queue.waiting)
        self.assertIn("User clarification: Use the menu instead", loop.goal)
        self.assertIn("retry step", self.events[-1][1]["text"])

    async def test_pending_step_asks_about_immediate_effect_and_next_input_only(self):
        loop = self.create()
        loop.policy = MagePolicy()
        outputs = [
            'action [{"op":"hotkey","keys":["cmd","f"]},{"op":"type","text":"apples"}]',
            '{"evidence":"A new search field appeared","status":"pending"}',
            "yes",
            '{"evidence":"Query visible","status":"success","queue":"done"}',
        ]
        with patch(
            "fast.policy.describe_video", side_effect=[SimpleNamespace(text=t) for t in outputs]
        ) as infer:
            loop.command("Find apples in the annual report")
            await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey", "type"])
        self.assertFalse(loop.queue.waiting)
        retry = infer.call_args_list[2]
        self.assertEqual(retry.kwargs["regex"], "(?:yes|no)")
        self.assertEqual(retry.args[1], [0, 2, 3.75, 4])
        self.assertIn('"cmd", "f"', retry.args[2])
        self.assertIn("apples", retry.args[2])
        self.assertNotIn("annual report", retry.args[2])
        self.assertNotIn("A new search field appeared", retry.args[2])

    async def test_pending_evidence_is_never_itself_authorization(self):
        loop = self.create()
        loop.policy = MagePolicy()
        outputs = [
            'action [{"op":"hotkey","keys":["cmd","space"]},{"op":"type","text":"chrome"}]',
            '{"evidence":"Spotlight Search appeared","status":"pending"}',
            "no",
        ]
        with patch(
            "fast.policy.describe_video", side_effect=[SimpleNamespace(text=t) for t in outputs]
        ):
            loop.command("Open Chrome browser")
            await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.assertTrue(loop.queue.waiting)
        self.assertFalse(loop.pending)

    def loading_then_results(self, *, change_again=False, still_changing=False):
        loop = self.create()
        original = loop.send
        submit = dict(op="key", key="return")
        self.policy.decide.return_value = Decision("type", action=TYPE.action, tail=(submit,))
        reviews = [
            Review("pending", "Loading indicator"),
            Review("pending", "Dropdown appeared"),
        ]
        if change_again:
            reviews.append(Review("pending", "Results updated"))
        self.policy.review.side_effect = [*reviews, Review("done", "Selected")]

        async def send(kind, **event):
            if kind == "clock" and event["id"] >= 3 and len(self.desktop.sent) == 1:
                t = event["id"] * 2
                color = "blue" if change_again and event["id"] >= 4 else "white"
                if still_changing and event["id"] >= 5:
                    color = "green"
                loop.clock(event["id"], t)
                for offset in (0.25, 0.5):
                    loop.frame(t + offset, Image.new("RGB", (160, 90), color))
                return
            await original(kind, **event)

        loop.send = send
        loop.command("Search for apples and open the result")
        return loop

    async def test_two_pending_reviews_can_confirm_a_settled_queue_head(self):
        loop = self.loading_then_results()
        self.policy.check_readiness.return_value = Review("keep", "Ready")
        await loop._turn(loop.revision)
        self.policy.check_readiness.assert_called_once()
        clip, action, next_action = self.policy.check_readiness.call_args.args
        self.assertEqual(clip.times, (2.5, 6.5, 8.25, 8.5))
        self.assertEqual(action, TYPE.action)
        self.assertEqual(next_action, dict(op="key", key="return"))
        self.assertEqual(self.desktop.sent, ["type", "key"])
        self.assertEqual(
            [e["status"] for k, e in self.events if k == "check"],
            ["pending", "pending", "progress", "done"],
        )
        self.assertFalse(loop.queue.waiting)

    async def test_two_pending_reviews_never_promote_a_negative_answer(self):
        loop = self.loading_then_results()
        self.policy.check_readiness.return_value = Review("uncertain", "Still loading")
        await loop._turn(loop.revision)
        self.assertEqual(self.policy.review.call_count, 2)
        self.policy.check_readiness.assert_called_once()
        self.assertEqual(self.desktop.sent, ["type"])
        self.assertTrue(loop.queue.waiting)
        self.assertFalse(loop.pending)

    async def test_late_results_get_one_more_full_review_without_retyping(self):
        loop = self.loading_then_results(change_again=True)
        self.policy.check_readiness.return_value = Review("keep", "Ready")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["type", "key"])
        self.assertEqual(
            [e["status"] for k, e in self.events if k == "check"],
            ["pending", "pending", "pending", "progress", "done"],
        )
        self.policy.check_readiness.assert_called_once()
        clip, action, next_action = self.policy.check_readiness.call_args.args
        self.assertEqual(clip.times, (2.5, 8.5, 10.25, 10.5))
        self.assertEqual(action, TYPE.action)
        self.assertEqual(next_action, dict(op="key", key="return"))
        self.assertEqual(self.policy.review.call_args_list[2].args[0].times, (2.5, 6.5, 8.25, 8.5))
        self.assertFalse(loop.queue.waiting)

    async def test_final_check_cannot_reuse_a_queue_on_another_changed_view(self):
        loop = self.loading_then_results(change_again=True, still_changing=True)
        await loop._turn(loop.revision)
        self.policy.check_readiness.assert_not_called()
        self.assertEqual(self.policy.review.call_count, 3)
        self.assertEqual(self.desktop.sent, ["type"])
        self.assertTrue(loop.queue.waiting)

    async def test_goal_change_cancels_the_final_readiness_check(self):
        loop = self.loading_then_results(change_again=True)
        original = loop.send

        async def send(kind, **event):
            if kind == "clock" and event["id"] == 5:
                loop.command("Describe the document instead")
                return
            await original(kind, **event)

        loop.send = send
        await loop._turn(loop.revision)
        self.policy.check_readiness.assert_not_called()
        self.assertEqual(self.desktop.sent, ["type"])
        self.assertFalse(loop.pending)
        self.assertEqual(loop.goal, "Describe the document instead")

    async def test_no_pending_queue_limits_full_reviews_to_three(self):
        loop = self.create()
        self.policy.decide.return_value = TYPE
        self.policy.review.return_value = Review("pending", "Loading")
        loop.command("Type apples")
        await loop._turn(loop.revision)
        self.assertEqual(self.policy.review.call_count, 3)
        self.policy.check_readiness.assert_not_called()
        self.assertEqual(self.desktop.sent, ["type"])
        self.assertTrue(loop.queue.waiting)

    async def test_last_action_can_finish_on_third_review_without_a_queue(self):
        loop = self.create()
        self.policy.decide.return_value = TYPE
        self.policy.review.side_effect = [
            Review("pending", "Loading"),
            Review("pending", "Still loading"),
            Review("done", "Search complete"),
        ]
        loop.command("Type apples")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["type"])
        self.assertFalse(loop.queue.waiting)
        self.assertEqual(self.events[-1][1]["text"], "Search complete")
        self.policy.check_readiness.assert_not_called()

    async def test_disappearing_result_cannot_release_the_queue(self):
        loop = self.create()
        original = loop.send

        async def send(kind, **event):
            if kind == "clock" and event["id"] == 3:
                loop.clock(3, 6)
                for t in (6.25, 6.5):
                    loop.frame(t, Image.new("RGB", (160, 90), "black"))
            else:
                await original(kind, **event)

        loop.send = send
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        self.policy.review.side_effect = [
            Review("pending", "Search appeared"),
            Review("keep", "Ready"),
        ]
        loop.command("Find apples")
        await loop._turn(loop.revision)
        self.policy.check_readiness.assert_not_called()
        self.assertTrue(loop.queue.waiting)
        self.assertEqual(self.desktop.sent, ["hotkey"])

    async def test_goal_change_during_readiness_discards_the_answer(self):
        loop = self.create()
        self.policy.decide.return_value = Decision(
            "hotkey", action=FIND.action, tail=(TYPE.action,)
        )
        self.policy.review.return_value = Review("pending", "Search appeared")
        started, release = threading.Event(), threading.Event()

        def confirm(*args):
            started.set()
            release.wait(3)
            return Review("keep", "Ready")

        self.policy.check_readiness.side_effect = confirm
        loop.command("Find apples")
        task = asyncio.create_task(loop._turn(loop.revision))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            loop.command("Describe this document instead")
        finally:
            release.set()
            await task
        self.assertEqual(loop.goal, "Describe this document instead")
        self.assertFalse(loop.pending)
        self.assertEqual(self.desktop.sent, ["hotkey"])

    async def test_fresh_evidence_before_dependent_input(self):
        loop = self.create()
        self.policy.decide.return_value = FIND
        self.policy.review.side_effect = [
            Review("pending", "Loading"),
            Review("replace", "Find visible", (TYPE.action,)),
            Review("done", "Query visible"),
        ]
        loop.command("Find apples")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey", "type"])
        self.assertEqual(
            [k for k, e in self.events if k in ("check", "receipt")],
            ["receipt", "check", "check", "receipt", "check"],
        )
        self.policy.decide.assert_called_once()
        self.assertEqual(self.policy.decide.call_args.args[0].times, (2.25, 2.5))
        self.assertEqual(self.policy.review.call_args_list[0].args[0].times, (2.5, 4.25, 4.5))
        self.assertEqual(self.policy.review.call_args.args[3], [(FIND.action, "Find visible")])
        self.assertEqual(self.events[-1][1]["text"], "Query visible")
        self.assertEqual(loop.history, [("Find apples", "Task completed. Query visible")])

    async def test_reply_uses_history_without_replaying_a_preview(self):
        loop = self.create(live=False)
        self.policy.decide.side_effect = [
            FIND,
            Decision("reply", "A document"),
            Decision("reply", "Yes"),
        ]
        for message in ("Open Find", "What is visible?", "Is it open?"):
            loop.command(message)
            await loop._turn(loop.revision)
        self.assertEqual(
            self.policy.decide.call_args.args[3],
            [
                ("Open Find", "Preview only. No input was sent."),
                ("What is visible?", "A document"),
            ],
        )
        self.assertEqual(self.policy.decide.call_args.args[2], [])
        self.assertFalse(self.desktop.sent)
        self.assertEqual(self.desktop.sent, [])

    async def test_unchanged_video_blocks_false_success_and_repeat(self):
        loop = self.create(freeze=True)
        self.policy.decide.return_value = FIND
        self.policy.review.return_value = Review("done", "Found")
        loop.command("Find apples")
        await loop._turn(loop.revision)
        self.assertTrue(loop.queue.waiting)
        self.assertEqual(self.policy.review.call_count, 2)
        loop.command("try again")
        await loop._turn(loop.revision)
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.assertTrue(loop.queue.waiting)

    async def test_cancel_while_model_running(self):
        loop = self.create()
        started = threading.Event()
        release = threading.Event()

        def decide(*args, **kwargs):
            started.set()
            release.wait(3)
            return FIND

        self.policy.decide.side_effect = decide
        loop.command("Find")
        task = asyncio.create_task(loop._turn(loop.revision))
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        loop.cancel()
        release.set()
        await task
        self.assertEqual(self.desktop.sent, [])
        self.assertFalse(loop.queue.waiting)

    async def test_ordinary_activity_during_verification_continues_but_wrong_display_blocks(
        self,
    ):
        loop = self.create()
        self.desktop.escape_pressed = Mock(return_value=False)
        self.desktop.stamp = Mock(side_effect=lambda: self.desktop.input)
        self.desktop.front = Mock(return_value=SimpleNamespace(window=self.desktop.target))
        loop.guard = DisplayGuard(self.desktop)
        loop.guard.validate = self.desktop.validate
        self.policy.decide.side_effect = [FIND, FIND]

        def verify(*args):
            self.desktop.input += 1
            if self.desktop.input == 1:
                return Review("replace", "Find visible", (TYPE.action,))
            return Review("done", "Query visible")

        self.policy.review.side_effect = verify
        job = asyncio.create_task(loop.run())
        try:
            loop.command("Find apples")
            await asyncio.wait_for(self.done.wait(), 3)
            self.assertEqual(self.events[-1][1]["text"], "Query visible")
            self.assertEqual(self.desktop.sent, ["hotkey", "type"])
            self.desktop.stamp.assert_not_called()
            self.done.clear()
            with patch.object(
                loop.guard, "validate", side_effect=InterruptedError("Wrong display")
            ):
                loop.command("Type apples")
                await asyncio.wait_for(self.done.wait(), 3)
            self.assertIn("Wrong display", self.events[-1][1]["text"])
            self.assertEqual(self.desktop.sent, ["hotkey", "type"])
        finally:
            loop.close()
            await job

    async def test_escape_during_verification_cancels_before_next_input(self):
        loop = self.create()
        self.desktop.escape_pressed = Mock(return_value=False)
        self.desktop.front = Mock(return_value=SimpleNamespace(window=self.desktop.target))
        loop.guard = DisplayGuard(self.desktop)
        loop.guard.validate = self.desktop.validate
        self.policy.decide.side_effect = [FIND, TYPE]
        started, release = threading.Event(), threading.Event()

        def verify(*args):
            started.set()
            release.wait(3)
            return Review("replace", "Find visible", (TYPE.action,))

        self.policy.review.side_effect = verify
        session = AgentSession(loop.send, loop)
        loop.command("Find apples")
        turn = asyncio.create_task(loop._turn(loop.revision))
        watch = asyncio.create_task(session.escape())
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            self.desktop.escape_pressed.return_value = True
            await asyncio.wait_for(watch, 1)
            self.assertIsNone(loop.goal)
            self.assertEqual(self.events[-1][1]["text"], "Escape stopped the session.")
        finally:
            release.set()
            watch.cancel()
            await turn
        self.assertEqual(self.desktop.sent, ["hotkey"])
        self.policy.decide.assert_called_once()

    async def test_only_final_addressed_speech_can_start_a_turn(self):
        loop = self.create()
        result = asyncio.Queue()

        async def send(kind, **data):
            result.put_nowait(kind)

        session = AgentSession(send, loop, lambda phrase: phrase.text)
        task = asyncio.create_task(session.listen())
        try:
            for text, final, expected in [
                ("Computer, press F", False, "hearing"),
                ("press F", True, "heard"),
                ("Computer, find apples", True, "command"),
            ]:
                self.assertIsNone(loop.goal)
                session.pending.put_nowait(
                    (loop.revision, SimpleNamespace(final=final, text=text, speech_end=1))
                )
                self.assertEqual(await asyncio.wait_for(result.get(), 1), expected)
            self.assertEqual(loop.goal, "find apples")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
