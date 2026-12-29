"""Per-session capture pacing. Model clip lengths are independent of capture FPS."""

import asyncio
import time

STILL_FPS = 2
IDLE_FPS = 4
SPEECH_FPS = 8
TASK_FPS = 10
STILL_SECONDS = 1.0


class CaptureRate:
    """Drive native capture and notify browser producers on transitions only."""

    def __init__(self, *, task_fps=TASK_FPS):
        self.task_fps = task_fps
        self._hearing = False
        self.fps = IDLE_FPS
        self._previous = None
        self._unchanged_since = None
        self._changed = asyncio.Event()

    def _set(self, fps):
        if self.fps == fps:
            return False
        if fps > IDLE_FPS:
            self._previous = self._unchanged_since = None
        self.fps = fps
        self._changed.set()
        return True

    def event(self, kind):
        """Use protocol events, independent of UI wording or ASR partials."""
        if kind == "hearing":
            self._hearing = True
            return self._set(SPEECH_FPS)
        if kind in ("command", "resumed"):
            self._hearing = False
            return self._set(self.task_fps)
        # A rejected retry ends an utterance but leaves a typed task or pause intact.
        if kind == "retry_unavailable":
            if self._hearing:
                self._hearing = False
                return self._set(IDLE_FPS)
            return False
        if self.fps > IDLE_FPS and kind in (
            "paused",
            "cancelled",
            "reply",
            "wait",
            "heard",
            "continuous",
            "quiet",
            "error",
        ):
            self._hearing = False
            return self._set(IDLE_FPS)
        return False

    def observe(self, stamp, image):
        """Back off on identical idle frames. Any change resumes normal sampling."""
        if self.fps > IDLE_FPS:
            return False
        if self._previous is None or image != self._previous:
            self._previous = image
            self._unchanged_since = stamp
            return self._set(IDLE_FPS)
        if stamp - self._unchanged_since >= STILL_SECONDS:
            return self._set(STILL_FPS)
        return False

    async def wait_for_sample(self, last):
        """Reschedule from the last real capture start when activity changes."""
        while True:
            self._changed.clear()
            remaining = last + 1 / self.fps - time.monotonic()
            if remaining <= 0:
                return
            try:
                async with asyncio.timeout(remaining):
                    await self._changed.wait()
            except TimeoutError:
                return
