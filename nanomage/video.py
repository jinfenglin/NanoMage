"""Bounded, causal video input shared by the agent, history and replay."""

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from io import BytesIO

from PIL import Image

from .desktop import same_target
from .media import video_event


@dataclass(frozen=True)
class Clip:
    events: tuple
    before: int = 0
    region: Callable | None = None

    def __post_init__(self):
        if len(self.events) < 2 or not 0 <= self.before < len(self.events):
            raise ValueError("A clip needs at least two real frames.")
        if any(
            a.source_us >= b.source_us or not same_target(a.meta, b.meta)
            for a, b in zip(self.events, self.events[1:])
        ):
            raise ValueError("Frames must be chronological and from one target.")

    @property
    def last(self):
        return self.events[-1]

    @property
    def times(self):
        return [(e.source_us - self.events[0].source_us) / 1e6 for e in self.events]

    @cached_property
    def images(self):
        frames = []
        for event in self.events:
            if self.region:
                frames.append(self.region(event))
                continue
            with Image.open(BytesIO(event.data)) as im:
                im.thumbnail((704, 704), reducing_gap=1)
                frames.append(im.convert("RGB"))
        if len({f.size for f in frames}) != 1:
            raise ValueError("Video geometry changed during capture")
        return frames


class RollingVideo:
    """Retain compressed frames only. Never invent frames at startup or across gaps."""

    def __init__(self):
        self.frames = deque(maxlen=32)

    def append(self, event):
        frames = self.frames
        if frames:
            last = frames[-1]
            if (
                not same_target(last.meta, event.meta)
                or (last.meta["width"], last.meta["height"])
                != (event.meta["width"], event.meta["height"])
                or not 0 < event.source_us - last.source_us <= 2_000_000
            ):
                frames.clear()
        frames.append(event)
        while event.source_us - frames[0].source_us > 3_000_000:
            frames.popleft()

    def clip(self, *, since=0, anchor=None):
        frames = [e for e in self.frames if e.source_us >= since]
        if len(frames) < 2:
            return None
        count = min(len(frames), 3 if anchor else 4)
        chosen = tuple(frames[round(i * (len(frames) - 1) / (count - 1))] for i in range(count))
        return Clip((anchor, *chosen), 1) if anchor else Clip(chosen)


class VideoStream:
    """Capture continuously, including while the VLM or a planner is busy."""

    def __init__(self, target, timeline, fps=8):
        self.target = target
        self.timeline = timeline
        self.period = 1 / fps
        self.video = RollingVideo()
        self.condition = threading.Condition()
        self.stop = threading.Event()
        self.image = self.error = None
        self.thread = threading.Thread(target=self._capture, daemon=True, name="nanomage-capture")

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=6)

    def _capture(self):
        while not self.stop.is_set():
            start = time.monotonic()
            try:
                stamp = self.timeline.elapsed()
                image, meta = self.target()
                if self.stop.is_set():
                    return
                event = self.timeline.publish(video_event(image, stamp, **meta))
                with self.condition:
                    self.video.append(event)
                    self.image = image
                    self.error = None
                    self.condition.notify_all()
            except Exception as exc:
                with self.condition:
                    self.error = exc
                    self.video.frames.clear()
                    self.image = None
                    self.condition.notify_all()
                self.stop.wait(0.5)
            self.stop.wait(max(0, self.period - (time.monotonic() - start)))

    def snapshot(self):
        with self.condition:
            return self.video.clip()

    def take(self, guard, *, since=0, anchor=None, after=-1):
        """Return a frozen clip plus its last full-resolution image for dispatch validation."""
        deadline = time.monotonic() + 8
        while True:
            guard()
            with self.condition:
                if self.error:
                    raise RuntimeError(f"Video capture failed: {self.error}") from self.error
                if self.video.frames and self.video.frames[-1].source_us > after:
                    if anchor and not same_target(anchor.meta, self.video.frames[-1].meta):
                        raise InterruptedError("Target changed during action")
                    clip = self.video.clip(since=since, anchor=anchor)
                    if clip:
                        return clip, self.image
                if time.monotonic() >= deadline:
                    raise RuntimeError("No fresh video frames arrived")
                self.condition.wait(0.025)
