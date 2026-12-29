"""A bounded window of real frames, independent of display capture and model speed."""

import math
from collections import deque
from dataclasses import dataclass

from PIL import Image, ImageChops


@dataclass(frozen=True)
class VideoClip:
    frames: tuple[Image.Image, ...]
    times: tuple[float, ...]


@dataclass(frozen=True)
class _Frame:
    time: float
    image: Image.Image
    thumbnail: Image.Image


def changed(a, b):
    # Difference before grayscale conversion also catches equal-luminance changes.
    diff = ImageChops.difference(a.thumbnail, b.thumbnail).convert("L")
    # Suppress compression jitter and tiny animations such as a blinking caret.
    return sum(diff.histogram()[14:]) >= 10


class FrameBuffer:
    """Sample at most four frames per call, coalescing work when inference is busy."""

    def __init__(self, *, interval=1.0):
        self.interval = interval
        self.frames = deque(maxlen=24)
        self.initial = True

    def push(self, time, image):
        if not math.isfinite(time) or time < 0 or (self.frames and time <= self.frames[-1].time):
            raise ValueError("Screen timestamps must increase")
        if self.frames and self.frames[-1].image.size != image.size:
            self.frames.clear()
            self.initial = True
        thumb = image.convert("RGB").resize((192, 108))
        self.frames.append(_Frame(time, image, thumb))

    def take(self, *, final=False):
        if len(self.frames) < 2:
            return None
        first, last = self.frames[0], self.frames[-1]
        if not final and last.time - first.time < self.interval:
            return None
        # Preserve a transition even if the final frame returned to the starting state.
        different = [i for i, f in enumerate(self.frames) if i and changed(first, f)]
        indices = {0, len(self.frames) - 1}
        if different:
            indices.update((different[0], different[-1]))
        if len(indices) < 4 and len(self.frames) > 2:
            indices.add(len(self.frames) // 2)
        chosen = [self.frames[i] for i in sorted(indices)]
        self.frames.clear()
        self.frames.append(last)
        if not different and not self.initial:
            return None
        self.initial = False
        return VideoClip(tuple(f.image for f in chosen), tuple(f.time for f in chosen))
