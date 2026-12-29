"""Capture timing without opening a display or invoking the model."""

import asyncio
import time
import unittest

from PIL import Image

from streams.cadence import CaptureRate


class CaptureRateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rate = CaptureRate()
        self.image = Image.new("RGB", (128, 80), "blue")

    def test_only_an_uninterrupted_second_of_stillness_slows_capture(self):
        rate = self.rate
        self.assertEqual(rate.fps, 4)
        self.assertFalse(rate.observe(0, self.image))
        self.assertFalse(rate.observe(0.95, self.image.copy()))
        self.assertTrue(rate.observe(1, self.image.copy()))
        self.assertEqual(rate.fps, 2)
        self.assertFalse(rate.observe(1.5, self.image))
        change = self.image.copy()
        change.putpixel((0, 0), (0, 0, 254))
        self.assertTrue(rate.observe(2, change))
        self.assertEqual(rate.fps, 4)
        self.assertFalse(rate.observe(2.75, self.image))
        self.assertFalse(rate.observe(3, self.image))
        self.assertTrue(rate.observe(3.75, self.image))
        self.assertTrue(rate.observe(4.25, self.image.resize((64, 40))))
        self.assertEqual(rate.fps, 4)

    def test_activity_overrides_stillness_and_idle_restarts_the_timer(self):
        rate = self.rate
        rate.observe(0, self.image)
        rate.observe(1, self.image)
        for kind, fps in [
            ("hearing", 8),
            ("hearing", 8),
            ("command", 10),
            ("check", 10),
            ("retry_unavailable", 10),
            ("paused", 4),
            ("retry_unavailable", 4),
            ("resumed", 10),
            ("hearing", 8),
            ("heard", 4),
            ("hearing", 8),
            ("retry_unavailable", 4),
            ("command", 10),
            ("wait", 4),
            ("command", 10),
            ("cancelled", 4),
            ("hearing", 8),
            ("continuous", 4),
            ("quiet", 4),
            ("command", 10),
            ("reply", 4),
        ]:
            with self.subTest(kind=kind):
                previous = rate.fps
                self.assertEqual(rate.event(kind), previous != fps)
                self.assertEqual(rate.fps, fps)
                if fps > 4:
                    self.assertFalse(rate.observe(20, self.image))
        self.assertFalse(rate.observe(30, self.image))
        self.assertTrue(rate.observe(31, self.image))

    async def test_command_wakes_native_capture_during_slow_interval(self):
        rate = self.rate
        rate.observe(0, self.image)
        rate.observe(1, self.image)
        task = asyncio.create_task(rate.wait_for_sample(time.monotonic() - 0.15))
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        rate.event("command")
        await asyncio.wait_for(task, 0.2)
