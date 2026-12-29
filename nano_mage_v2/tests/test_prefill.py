"""Cache safety and cold-path equivalence using synthetic video only."""

import asyncio
import os
import threading
import time
import unittest
from collections import deque
from unittest.mock import Mock, patch

from PIL import Image

from fast import FastLoop, MagePolicy
from fast.prefill import VisualPrefill
from grid.server import Board
from inference import VideoResult
from streams import VideoClip


def image(color="white"):
    return Image.new("RGB", (100, 80), color)


def pair():
    return VideoClip((image(), image()), (12, 12.26))


class PrefillTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.prepare = Mock()
        self.cache = VisualPrefill(self.prepare)
        self.frames = deque(maxlen=16)

    def frame(self, im, *, idle=True):
        t = (self.frames[-1][0] if self.frames else 0) + 0.25
        self.frames.append((t, im, time.monotonic()))
        self.cache.observe(self.frames, idle=idle)

    async def test_only_once_per_stable_scene_and_never_on_a_moving_screen(self):
        for i in range(8):
            self.frame(image((i, 0, 0)))
        self.assertIsNone(self.cache.job)
        self.frame(image())
        self.frame(image(), idle=False)
        self.assertIsNone(self.cache.job)
        self.frame(image())
        await self.cache.job
        for _ in range(10):
            self.frame(image())
        self.prepare.assert_called_once()
        self.assertIs(self.cache.for_decision(pair()), self.prepare.call_args.args[0])

    async def test_even_one_pixel_or_a_resize_discards_the_old_candidate(self):
        self.frame(image())
        self.frame(image())
        await self.cache.job
        changed = image()
        changed.putpixel((55, 40), (255, 254, 255))
        fresh = VideoClip((changed, image()), (3, 3.2))
        self.assertIs(self.cache.for_decision(fresh), fresh)
        self.frame(changed)
        self.frame(image())
        self.frame(image())
        self.assertIsNone(self.cache.candidate)
        self.prepare.assert_called_once()  # rate limited after a change
        self.cache.next_start = 0
        self.frame(image())
        await self.cache.job
        self.assertEqual(self.prepare.call_count, 2)
        self.frame(image().resize((120, 80)))
        self.assertIsNone(self.cache.candidate)

    async def test_failed_prefill_cannot_block_a_normal_decision(self):
        self.prepare.side_effect = RuntimeError("busy")
        self.frame(image())
        self.frame(image())
        await self.cache.job
        fresh = pair()
        self.assertIs(self.cache.for_decision(fresh), fresh)

    async def test_late_worker_cannot_republish_or_queue_more_work(self):
        entered, release = threading.Event(), threading.Event()

        def slow(clip):
            entered.set()
            release.wait(4)

        self.prepare.side_effect = slow
        self.frame(image())
        self.frame(image())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            # A short command can arrive before the prefill finishes. Its
            # matching request uses the same prefix without waiting on it.
            self.assertIs(self.cache.for_decision(pair()), self.prepare.call_args.args[0])
            self.cache.next_start = 0
            for _ in range(10):
                self.frame(image("red"))
            other = VisualPrefill(self.prepare)
            other.observe(self.frames, idle=True)
            self.assertIsNone(other.job)
            self.cache.invalidate()
        finally:
            release.set()
            await self.cache.job
        self.prepare.assert_called_once()
        self.assertIsNone(self.cache.candidate)

    async def test_decision_waits_for_post_command_frames_and_verifies_real_action(self):
        board = Board(100, 80)
        clocks = []
        calls = []
        waiting = asyncio.Event()

        async def send(kind, **data):
            if kind == "clock":
                clocks.append(data["id"])
                if len(clocks) == 1:
                    waiting.set()
                else:
                    loop.clock(data["id"], 4)
                    loop.frame(4.1, image("blue"))
                    loop.frame(4.4, image("blue"))

        def generate(frames, times, prompt, **options):
            calls.append((frames, times, prompt, options))
            texts = [
                "",
                'action {"op":"click","x":0.5,"y":0.5}',
                '{"evidence":"Blue","status":"success","queue":"done"}',
            ]
            return VideoResult(texts[len(calls) - 1], 100, 0, int(options["max_tokens"] != 0))

        guard = Board(100, 80)
        loop = FastLoop(board, send, guard=guard, live=True)
        self.addCleanup(loop.close)
        with patch("fast.policy.describe_video", side_effect=generate):
            loop.frame(1, image())
            loop.speech_started()
            loop.frame(1.25, image())
            await loop.prefill.job
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][3], {"max_tokens": 0})
            self.assertIsNone(board.point)
            loop.command("Click the center")
            turn = asyncio.create_task(loop._turn(loop.revision))
            await asyncio.wait_for(waiting.wait(), 1)
            loop.clock(clocks[0], 3)
            loop.frame(3.1, image())
            await asyncio.sleep(0)
            self.assertEqual(len(calls), 1)
            self.assertIsNone(board.point)
            loop.frame(3.4, image())
            await asyncio.wait_for(turn, 2)

        self.assertEqual(board.point, (50, 40))
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1][1], [0, 0.25])  # actual stable prefix interval
        self.assertTrue(calls[1][2].startswith(calls[0][2]))
        self.assertNotIn("Click the center", calls[0][2])
        self.assertIn("Click the center", calls[1][2])
        self.assertEqual(len(clocks), 2)
        self.assertAlmostEqual(calls[2][1][1], 4.1 - 3.4)  # fresh anchor, not 1.25
        self.assertEqual(calls[2][0][-1].getpixel((0, 0)), (0, 0, 255))
        self.assertIsNone(loop.prefill.candidate)

    async def test_prefilled_native_view_still_requires_fresh_capture(self):
        clocked = asyncio.Event()

        async def send(kind, **data):
            self.assertNotEqual(kind, "clock")
            if kind == "phase" and data["text"] == "Collecting video":
                clocked.set()

        loop = FastLoop(Board(100, 80), send, native=True)
        self.addCleanup(loop.close)
        with patch(
            "fast.policy.describe_video",
            side_effect=[VideoResult("", 100, 0, 0), VideoResult('reply "White"', 110, 95, 2)],
        ) as infer:
            start = time.monotonic()
            loop.frame(start - 1, image())
            loop.frame(start - 0.75, image())
            await loop.prefill.job
            loop.command("What color?")
            turn = asyncio.create_task(loop._turn(loop.revision))
            await asyncio.wait_for(clocked.wait(), 1)
            loop.frame(time.monotonic(), image())
            await asyncio.sleep(0)
            self.assertEqual(infer.call_count, 1)
            loop.frame(time.monotonic(), image())
            await asyncio.wait_for(turn, 1)
            self.assertEqual(infer.call_count, 2)
            self.assertEqual(infer.call_args.args[1], [0, 0.25])

    async def test_change_while_listening_forces_fresh_times(self):
        async def send(kind, **data):
            if kind == "clock":
                loop.clock(data["id"], 2)
                loop.frame(2.1, image("red"))
                loop.frame(2.45, image("red"))

        loop = FastLoop(Board(100, 80), send)
        self.addCleanup(loop.close)
        with patch(
            "fast.policy.describe_video",
            side_effect=[VideoResult("", 100, 0, 0), VideoResult('reply "Red"', 106, 0, 3)],
        ) as infer:
            loop.frame(1, image())
            loop.frame(1.25, image())
            await loop.prefill.job
            loop.command("What is visible?")
            await loop._turn(loop.revision)
        self.assertEqual(infer.call_count, 2)
        self.assertAlmostEqual(infer.call_args.args[1][-1], 0.35)
        self.assertEqual(infer.call_args.args[0][-1].getpixel((0, 0)), (255, 0, 0))

    async def test_preview_without_an_effect_keeps_the_stable_prefix(self):
        async def send(kind, **data):
            if kind == "clock":
                loop.clock(data["id"], 2)
                loop.frame(2.1, image())
                loop.frame(2.45, image())

        board = Board(100, 80)
        loop = FastLoop(board, send)
        self.addCleanup(loop.close)
        with patch(
            "fast.policy.describe_video",
            side_effect=[
                VideoResult("", 100, 0, 0),
                VideoResult('action {"op":"click","x":0.5,"y":0.5}', 106, 95, 20),
            ],
        ) as infer:
            loop.frame(1, image())
            loop.frame(1.25, image())
            await loop.prefill.job
            warmed = loop.prefill.candidate
            loop.command("Click the center.")
            await loop._turn(loop.revision)
            self.assertIsNotNone(warmed)
            self.assertIs(loop.prefill.candidate, warmed)
            self.assertIsNone(board.point)
            self.assertEqual(infer.call_count, 2)

    async def test_close_cancels_queued_work_and_disabled_mode_never_starts(self):
        with patch("fast.policy.describe_video") as infer:
            for enabled in (True, False):
                loop = FastLoop(Board(100, 80), None, prefill=enabled)
                loop.frame(1, image())
                loop.frame(1.25, image())
                loop.close()
                if enabled:
                    await loop.prefill.job
                    self.assertIsNone(loop.prefill.candidate)
                else:
                    self.assertIsNone(loop.prefill)
            infer.assert_not_called()


@unittest.skipUnless(os.getenv("NANOMAGE_LIVE") == "1", "requires local Mage-VL")
class CacheIntegrationTests(unittest.TestCase):
    def test_zero_token_prefill_reuses_the_actual_video_prefix(self):
        from inference import describe_video

        im = image("green")
        clip = VideoClip((im, im.copy()), (0, 0.2 + time.monotonic() % 1 / 10))
        results = []

        def instrument(*a, **k):
            result = describe_video(*a, **k)
            results.append(result)
            return result

        policy = MagePolicy()
        with patch("fast.policy.describe_video", side_effect=instrument):
            policy.prefill(clip)
            policy.decide(clip, "What color fills the screen?", [])
        warm, decision = results
        self.assertEqual(warm.completion_tokens, 0)
        self.assertGreater(decision.cached_tokens, 0.85 * warm.prompt_tokens)
        self.assertGreater(decision.completion_tokens, 0)
