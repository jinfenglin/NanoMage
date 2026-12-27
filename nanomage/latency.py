"""First-click latency benchmark. Only the fixture knows the target sequence."""

import math
import random
import statistics
from collections import Counter
from concurrent.futures import wait

from .desktop import Desktop
from .video import VideoStream


GOAL = "Click the center of the only bright green square in the grid, marked with a bullseye."


class GridTest:
    def __init__(self, size, trials, timeout, seed=None):
        self.size = size
        self.trials = trials
        self.timeout_us = round(timeout * 1e6)
        self.seed = random.randrange(2**32) if seed is None else seed
        rng = random.Random(self.seed)
        # Skip the preceding cell so every new stimulus visibly changes the grid.
        self.targets = [rng.randrange(size**2)]
        for _ in range(trials):
            pick = rng.randrange(size**2 - 1)
            self.targets.append(pick + (pick >= self.targets[-1]))
        self.rows = []
        self.started = None

    @property
    def done(self):
        return len(self.rows) > self.trials

    @property
    def target(self):
        return None if self.done else self.targets[len(self.rows)]

    def present(self, now):
        self.started = now

    def expired(self, now):
        return (
            self.started is not None and bool(self.rows) and now - self.started >= self.timeout_us
        )

    def finish(self, now, cell=None, *, outcome=None, **details):
        """Close a trial once. Timestamps are microseconds on the session timeline."""
        if self.started is None or now < self.started:
            return
        if self.expired(now):
            outcome, cell = "timeout", None
        elif outcome is None:
            outcome = "hit" if cell == self.target else "miss"
        self.rows.append(
            dict(
                trial=len(self.rows),
                target=self.target,
                clicked=cell,
                outcome=outcome,
                shown_us=self.started,
                end_us=now,
                elapsed_ms=(now - self.started) / 1000,
                **details,
            )
        )
        self.started = None

    def summary(self):
        scored = self.rows[1:]  # Trial zero absorbs setup and cold model load.
        counts = Counter(row["outcome"] for row in scored)
        times = sorted(row["elapsed_ms"] for row in scored if row["outcome"] == "hit")
        return dict(
            scored=len(scored),
            hits=len(times),
            misses=counts["miss"],
            timeouts=counts["timeout"],
            outcomes=dict(counts),
            under_2s=sum(t < 2000 for t in times),
            mean_ms=round(statistics.fmean(times), 3) if times else None,
            p50_ms=statistics.median(times) if times else None,
            p95_ms=times[math.ceil(0.95 * len(times)) - 1] if times else None,
        )


def mage_trial(test, window, timeline, model, worker, pump, stream=None):
    """One pixel-only decision. Keep AppKit responsive during generation."""
    if stream is None:
        with VideoStream(window, timeline) as active:
            return mage_trial(test, window, timeline, model, worker, pump, active)

    def guard():
        pump()
        if test.expired(timeline.elapsed()):
            raise InterruptedError("timeout")

    desktop = Desktop(window, timeline, execute=True, guard=guard)
    details = {}
    try:
        guard()
        clip, raw = stream.take(guard, since=test.started)
        frame = clip.last
        desktop.bind(frame, raw)
        details["capture_ms"] = (frame.available_us - frame.source_us) / 1000
        guard()
        job = worker.submit(model.next_action, clip, GOAL, allowed={"click"})
        while not job.done():
            pump()
            wait([job], timeout=0.01)
        decision = job.result()
        ready = timeline.elapsed()
        details["decision_ms"] = (ready - frame.available_us) / 1000
        guard()  # Discard late generations before attempting any dispatch.
        if decision["op"] != "click":
            outcome = "noop" if decision["op"] == "noop" else "blocked"
        else:

            def fresh():
                latest, image = stream.take(guard, after=timeline.elapsed())
                return image, latest.last.meta

            receipt = desktop.perform(
                f"grid-{len(test.rows)}", frame, decision, model="Mage-VL", refresh=fresh
            )
            outcome = receipt.meta["status"]
            details["dispatch_ms"] = (receipt.source_us - ready) / 1000
            if window.click is not None:
                when, cell = window.click
                test.finish(when, cell, **details)
                return
    except InterruptedError:
        outcome = "interrupted"
    test.finish(timeline.elapsed(), outcome=outcome, **details)
