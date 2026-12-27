"""Offline checks for latency scoring, deadlines and window-scoped clicks."""

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from nanomage import __main__ as cli
from nanomage.events import Timeline
from nanomage.latency import GridTest, mage_trial
from nanomage.sandbox import PreviewSandbox


class TestGrid(unittest.TestCase):
    def test_sequence(self):
        for size in range(2, 9):
            test = GridTest(size, 100, 3, 42)
            self.assertEqual(test.targets, GridTest(size, 100, 3, 42).targets)
            self.assertEqual(len(test.targets), 101)
            self.assertTrue(all(0 <= t < size**2 for t in test.targets))
            self.assertTrue(all(a != b for a, b in zip(test.targets, test.targets[1:])))

    def test_first_click_only_and_hit_latency(self):
        test = GridTest(4, 5, 3, 20)
        test.present(0)
        self.assertFalse(test.expired(60_000_000))
        test.finish(60_000_000, test.target)
        self.assertIsNone(test.summary()["mean_ms"])
        for n, ms in enumerate([150, 2000, 10, 3000, 2]):
            now = 61_000_000 + n * 4_000_000
            test.present(now)
            cell = test.target if n != 2 else (test.target + 1) % 16
            test.finish(now + ms * 1000, cell if n != 4 else None)
            test.finish(now + ms * 1000 + 1, cell)  # Ignore duplicate delivery.
        self.assertTrue(test.done)
        self.assertIsNone(test.target)
        stats = test.summary()
        self.assertEqual(stats["scored"], 5)
        self.assertEqual(stats["outcomes"], {"hit": 2, "miss": 2, "timeout": 1})
        self.assertEqual(stats["mean_ms"], 1075)
        self.assertEqual(stats["p50_ms"], 1075)
        self.assertEqual(stats["p95_ms"], 2000)
        self.assertEqual(stats["under_2s"], 1)

    def test_nearest_rank_and_no_hits(self):
        test = GridTest(2, 21, 1)
        for _ in range(2):
            test.present(0)
            test.finish(1, None)
        self.assertIsNone(test.summary()["p95_ms"])
        for ms in range(20, 0, -1):
            test.present(0)
            test.finish(ms * 1000, test.target)
        self.assertEqual(test.summary()["p95_ms"], 19)

    def test_model_path(self):
        test = GridTest(4, 4, 3)
        model = Mock()
        sandbox = PreviewSandbox()
        sandbox.click = None
        click = {"op": "click", "x": 0.5, "y": 0.5}
        with Timeline() as timeline, ThreadPoolExecutor(1) as worker:

            def step(action):
                model.next_action.return_value = action
                test.present(timeline.elapsed())
                mage_trial(test, sandbox, timeline, model, worker, lambda: None)
                return test.rows[-1]["outcome"]

            self.assertEqual(step({"op": "noop"}), "noop")
            self.assertEqual(step({"op": "key", "key": "space"}), "blocked")
            # Dispatch alone cannot establish a hit.
            self.assertEqual(step(click), "dispatched")
            self.assertEqual(test.summary()["hits"], 0)

            def late(*args, **kwargs):
                test.started -= test.timeout_us
                return click

            sandbox.opened = False
            model.next_action.side_effect = late
            self.assertEqual(step(click), "timeout")
            self.assertFalse(sandbox.opened)
            model.next_action.side_effect = None

            def receive(command, send):
                send(lambda: setattr(sandbox, "click", (timeline.elapsed(), test.target)))

            sandbox.dispatch = receive
            self.assertEqual(step(click), "hit")
            self.assertEqual(test.summary()["hits"], 1)

    def test_bad_args_rejected_before_opening_window(self):
        for opt, value in [("--timeout", "nan"), ("--size", "1"), ("--trials", "0")]:
            with patch("sys.argv", ["nanomage", "latency", opt, value]), patch(
                "sys.stderr"
            ), patch.object(cli, "native_backend") as mac:
                with self.assertRaises(SystemExit):
                    cli.main()
                mac.assert_not_called()

    @unittest.skipUnless(os.getenv("NANOMAGE_TEST_GRID") == "1", "requires an interactive desktop")
    def test_native_redraw_and_click_mapping(self):
        # Locate the target only from captured pixels. This catches stale AppKit
        # backing stores and coordinate errors even when the score logic is sound.
        from PIL import ImageChops

        def locate(clip, goal, **kwargs):
            image = clip.images[-1]
            red, green, _ = image.split()
            mask = ImageChops.subtract(green, red).point(lambda d: 255 if d > 90 else 0)
            # Exclude the green macOS zoom button in the title bar.
            mask.paste(0, (0, 0, image.width, image.height // 10))
            left, top, right, bottom = mask.getbbox()
            return dict(
                op="click",
                x=(left + right) / (2 * image.width),
                y=(top + bottom) / (2 * image.height),
            )

        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "results.json"
            argv = [
                "nanomage",
                "latency",
                "--mage",
                "--trials",
                "5",
                "--seed",
                "42",
                "--output",
                str(output),
            ]
            with patch("sys.argv", argv), patch(
                "nanomage.mage.MageVL.next_action", side_effect=locate
            ):
                cli.main()
            result = json.loads(output.read_text())
            self.assertTrue(result["complete"])
            self.assertEqual(result["summary"]["hits"], 5)


if __name__ == "__main__":
    unittest.main()
