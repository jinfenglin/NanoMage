"""Run with python -m tests.benchmark_focus on macOS. All Quartz posts are intercepted."""

import math
from statistics import median
import time

from harness.focus import TextState
from .test_macos_harness import CLICK, OWNER, MacTests

TRIALS = 30
TEXT = "youtube.com"
ACTIONS = [CLICK, {"op": "type", "text": TEXT}, {"op": "key", "key": "return"}]


def measure(fixture):
    fixture.ax.return_value = (OWNER.pid, OWNER.bounds, object())
    fixture.read.side_effect = lambda _: TextState(
        TEXT if fixture.post_pid.called else "", (0, 0)
    )
    focus = fixture.adapter.focus
    focus.clock = time.monotonic
    modes = {
        "Adaptive": (focus.settle, focus.reuse_for, time.sleep),
        "Fixed 100 ms": (0.1, 0, time.sleep),
        "No wait": (0, 0, lambda _: None),
    }

    def trial(mode):
        fixture.post_pid.reset_mock()
        focus.settle, focus.reuse_for, focus.sleep = modes[mode]
        start = time.perf_counter()
        fixture.h.submit_many(ACTIONS)
        results = fixture.h.run()
        elapsed = (time.perf_counter() - start) * 1000
        fixture.assertEqual([r.status for r in results], ["dispatched"] * 3)
        fixture.assertTrue(results[1].verified)
        fixture.assertEqual(fixture.post_pid.call_count, 4)
        return elapsed

    trial("Adaptive")  # Warm up the Quartz bridge before measuring.
    samples = {name: [] for name in modes}
    for i in range(TRIALS):
        for mode in reversed(modes) if i % 2 else modes:
            samples[mode].append(trial(mode))
    return samples


def main():
    if getattr(MacTests, "__unittest_skip__", False):
        raise SystemExit("Requires macOS and the packages in requirements-harness.txt")
    fixture = MacTests()
    try:
        fixture.setUp()
        samples = measure(fixture)
    finally:
        fixture.doCleanups()

    print(f"Click → type → Return, {TRIALS} trials per mode, simulated focus and delivery")
    print(f"{'Mode':<16} {'Median (ms)':>12} {'P95 (ms)':>12} {'Added wait (ms)':>16}")
    for name, times in samples.items():
        p95 = sorted(times)[math.ceil(0.95 * len(times)) - 1]
        added = median(t - base for t, base in zip(times, samples["No wait"], strict=True))
        print(f"{name:<16} {median(times):12.2f} {p95:12.2f} {added:16.2f}")


if __name__ == "__main__":
    main()
