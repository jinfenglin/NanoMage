"""Exercise the live connection with an in-memory display and no OS events."""

import asyncio
import base64
from io import BytesIO
import json
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from fast import Decision, FastLoop, MagePolicy, Review
from fast.desktop import target
from fast.loop import ViewMismatch
from fast.session import AgentSession, serve_agent
from harness import Target
from harness.focus import FocusContext
from streams import VideoClip
from streams.cadence import CaptureRate
from streams.wire import HEADER, SCREEN


def frame(color="white"):
    return Image.new("RGB", (160, 90), color)


class NativeSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.adapter = Mock(target=Target("screen", 4, (0, 0, 160, 90)))
        self.guard = Mock()
        self.guard.validate = AsyncMock()
        self.guard.current.return_value = True
        self.policy = Mock()
        self.events = []
        self.commands = asyncio.Queue()

    async def send(self, kind, **data):
        self.events.append((kind, data))

    def create(self):
        loop = FastLoop(
            self.adapter,
            self.send,
            live=True,
            native=True,
            guard=self.guard,
            policy=self.policy,
        )
        self.addCleanup(loop.close)
        return loop

    async def test_capture_started_before_boundary_cannot_count_as_new(self):
        loop = self.create()
        loop.command("Find")
        old = time.monotonic()
        pending = asyncio.create_task(loop._clip(loop.revision))
        await asyncio.sleep(0)
        loop.frame(old, frame("black"))
        loop.frame(time.monotonic(), frame())
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        loop.frame(time.monotonic(), frame())
        clip = await asyncio.wait_for(pending, 1)
        self.assertGreater(clip.times[0], old)
        self.assertEqual(len(clip.frames), 2)
        self.assertFalse(self.events)

    def edit_session(self, verified=True):
        loop = self.create()
        action = {"op": "type", "text": "abc"}
        self.policy.decide.return_value = Decision(
            "type", action=action, tail=({"op": "key", "key": "return"},)
        )
        self.adapter.bind.side_effect = lambda _: FocusContext()
        sent = []

        def dispatch(command, binding, send):
            send(lambda: sent.append(command["op"]), characters=len(command.get("text", "")))
            if command["op"] == "type":
                binding.verified = verified

        self.adapter.dispatch.side_effect = dispatch
        self.guard.keyboard_check.return_value = lambda: True

        async def clip(rev, anchor=None):
            # The edit is too small to see in the sampled frames. Return
            # produces a visible change in the next pair.
            image = frame("blue" if "key" in sent else "white")
            for _ in range(2):
                loop.frame(time.monotonic(), image)
            recent = [(t, im) for t, im, _ in list(loop.frames)[-2:]]
            frames = ([anchor] if anchor else []) + recent
            return VideoClip(tuple(im for _, im in frames), tuple(t for t, _ in frames))

        loop._clip = clip
        loop.command("Open abc")
        return loop, sent

    async def test_native_confirmation_is_distinct_from_visual_readiness(self):
        loop, sent = self.edit_session()
        self.policy.review_edit.return_value = Review("keep", "Matching target")
        self.policy.review.return_value = Review("done", "Opened")
        await loop._turn(loop.revision)
        self.assertEqual(sent, ["type", "key"])
        self.policy.review_edit.assert_called_once()
        self.policy.review.assert_called_once()
        self.assertEqual(self.guard.check_edit.call_count, 2)
        self.assertTrue(next(e for k, e in self.events if k == "receipt")["text_verified"])
        self.assertEqual(loop.outcome, "done")

    async def test_no_change_cannot_trigger_retyping_a_verified_edit(self):
        loop, sent = self.edit_session()
        self.policy.review_edit.return_value = Review("failed", "no change")
        await loop._turn(loop.revision)
        self.assertEqual(sent, ["type"])
        self.assertEqual(loop.outcome, "wait")
        self.assertIsNone(loop.retry_step)
        self.assertIn("macOS confirmed", self.events[-1][1]["text"])
        self.assertFalse(loop.pending)

    async def test_missing_receipt_keeps_ordinary_visual_guard(self):
        loop, sent = self.edit_session(verified=None)
        self.policy.review.return_value = Review("keep", "Ready")
        await loop._turn(loop.revision)
        self.assertEqual(sent, ["type"])
        self.policy.review_edit.assert_not_called()
        self.guard.check_edit.assert_not_called()
        self.assertEqual(loop.outcome, "wait")

    async def test_changed_field_after_inference_blocks_return(self):
        loop, sent = self.edit_session()
        self.policy.review_edit.return_value = Review("keep", "Matching target")
        self.guard.check_edit.side_effect = [None, InterruptedError("Field changed")]
        with self.assertRaisesRegex(InterruptedError, "Field changed"):
            await loop._turn(loop.revision)
        self.assertEqual(sent, ["type"])

    def test_model_must_independently_identify_and_confirm_activation(self):
        clip = VideoClip((frame(), frame()), (0.1, 0.4))
        for answers, outcome in [
            (["Document", "yes"], "keep"),
            (["Another item", "no"], "uncertain"),
            (["NONE"], "uncertain"),
            (["PRIVATE QUERY", "no"], "uncertain"),
            (["private query", "yes", "yes"], "keep"),
        ]:
            with self.subTest(answers=answers), patch(
                "fast.policy.describe_video", side_effect=[Mock(text=v) for v in answers]
            ) as model:
                result = MagePolicy().review_edit(
                    clip,
                    "Open Document",
                    dict(op="type", text="private query"),
                    [],
                    [dict(op="key", key="return")],
                    3,
                )
                self.assertEqual(result.status, outcome)
                self.assertEqual(model.call_count, len(answers))
                prompt = model.call_args_list[0].args[2]
                self.assertNotIn("private query", prompt)
                self.assertNotIn("Open Document", prompt)

    async def test_live_rejects_browser_video_and_clock(self):
        loop = self.create()
        session = AgentSession(self.send, loop, desktop=True)
        with self.assertRaisesRegex(ValueError, "only from macOS"):
            await session.packet(HEADER.pack(SCREEN, 1) + b"ignored")
        with self.assertRaisesRegex(ValueError, "timing"):
            loop.clock(0, 1)
        self.assertFalse(loop.frames)
        with self.assertRaises(ValueError):
            target("live", 4, "monitor", [2560, 1440])
        for invalid in (None, 0, True, "4"):
            with self.assertRaises(ValueError):
                target("live", invalid)

    async def test_stalled_native_capture_never_requests_browser_frames(self):
        loop = self.create()
        loop.command("Find")
        with patch("fast.loop.FRAME_TIMEOUT", 0.02), self.assertRaisesRegex(
            ViewMismatch, "Native"
        ):
            await loop._turn(loop.revision)
        self.assertEqual([k for k, _ in self.events], ["phase"])
        self.policy.decide.assert_not_called()
        self.adapter.dispatch.assert_not_called()

    async def test_monitor_only_encodes_on_request_and_keeps_original_frame(self):
        loop = self.create()
        source = Image.new("RGB", (768, 432), "blue")
        self.guard.capture.sample = AsyncMock(side_effect=lambda: (time.monotonic(), source))
        received = []

        async def send(kind, **data):
            received.append((kind, data))
            if len(received) == 1:
                session.show_display = True
            else:
                loop.close()

        session = AgentSession(send, loop, desktop=True)
        await asyncio.wait_for(session.capture_display(0), 2)
        self.assertEqual(received[0], ("frame", {}))
        with Image.open(BytesIO(base64.b64decode(received[1][1]["jpeg"]))) as thumbnail:
            self.assertEqual(thumbnail.size, (384, 216))
        self.assertEqual(source.size, (768, 432))

    async def test_connection_to_verified_action_and_disconnect(self):
        sent = []
        rate = CaptureRate()
        self.enterContext(patch("fast.session.CaptureRate", return_value=rate))
        rates = {}

        async def sample():
            return time.monotonic(), frame("black" if sent else "white")

        async def send(kind, **data):
            rates[kind] = rate.fps
            await self.send(kind, **data)
            if kind == "ready":
                self.commands.put_nowait(
                    dict(
                        type="websocket.receive",
                        text=json.dumps(dict(op="command", text="Click the control")),
                    )
                )
            if kind == "reply":
                self.commands.put_nowait(dict(type="websocket.disconnect"))

        def dispatch(command, binding, commit):
            commit(lambda: sent.append(command["point"]))

        def make_loop(*args, **kwargs):
            self.loop = FastLoop(*args, policy=self.policy, **kwargs)
            return self.loop

        self.adapter.dispatch.side_effect = dispatch
        self.guard.capture.sample = AsyncMock(side_effect=sample)
        self.policy.decide.return_value = Decision(
            "click", action=dict(op="click", x=0.5, y=0.5)
        )
        self.policy.review.return_value = Review("done", "Control changed")
        with patch(
            "fast.session.target", return_value=(self.adapter, self.guard)
        ) as bind, patch("fast.session.FastLoop", side_effect=make_loop), patch.object(
            AgentSession, "escape", new=lambda self: asyncio.Event().wait()
        ):
            await asyncio.wait_for(
                serve_agent(
                    Mock(receive=self.commands.get),
                    dict(mode="live", screen=4, mic=False),
                    send,
                ),
                4,
            )
        bind.assert_called_once_with("live", 4, None, None)
        self.assertEqual(sent, [(80, 44)])
        self.assertEqual(rates["ready"], 4)
        for kind in ("command", "proposal", "receipt", "check"):
            self.assertEqual(rates[kind], 10, kind)
        self.assertEqual(rates["reply"], 4)
        self.guard.validate.assert_awaited_once()
        self.assertTrue(self.loop.closed)
        self.assertFalse(self.loop.frames)
        self.adapter.close.assert_called_once()
        kinds = [k for k, _ in self.events]
        self.assertIn("frame", kinds)
        self.assertNotIn("clock", kinds)
        self.assertNotIn("refresh", kinds)
        self.assertEqual(self.policy.decide.call_args.args[0].frames[-1], frame())
        evidence = self.policy.review.call_args.args[0]
        self.assertEqual(evidence.frames[0], frame())
        self.assertEqual(evidence.frames[-1], frame("black"))

    async def test_capture_failure_prevents_ready(self):
        self.guard.capture.sample = AsyncMock(side_effect=RuntimeError("No screen access"))
        with patch(
            "fast.session.target", return_value=(self.adapter, self.guard)
        ), self.assertRaisesRegex(RuntimeError, "No screen access"):
            await serve_agent(Mock(), dict(mode="live", screen=4, mic=False), self.send)
        self.adapter.close.assert_called_once()
        self.assertFalse(self.events)
