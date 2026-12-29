"""Prepare one stable view in SGLang while the agent is waiting for the user."""

import asyncio
import logging
import threading
import time

from streams import VideoClip

# SGLang has a single request slot. Never queue speculative work behind another
# prefill, even when two browser tabs share this process.
_slot = threading.Lock()
_log = logging.getLogger(__name__)
MIN_INTERVAL = 3.0


class VisualPrefill:
    """Event-loop owned. The worker can populate a prefix, never issue an input."""

    def __init__(self, prepare):
        self.prepare = prepare
        self.candidate = None
        self.job = None
        self.next_start = 0.0

    def invalidate(self):
        # Cancelling a to_thread task cannot recall a request already sent to
        # SGLang. Drop its eligibility and let it release the shared slot.
        self.candidate = None

    def observe(self, frames, *, idle):
        """Consider two consecutive actual captures. Any pixel change invalidates reuse."""
        t, image, _ = frames[-1]
        if self.candidate is not None:
            if image == self.candidate.frames[-1]:
                return
            self.invalidate()
        if not idle or len(frames) < 2 or (self.job and not self.job.done()):
            return
        if time.monotonic() < self.next_start or _slot.locked():
            return
        earlier, first, _ = frames[-2]
        if t - earlier > 2.5 or first != image:
            return
        clip = VideoClip((first, image), (earlier, t))
        self.candidate = clip
        self.next_start = time.monotonic() + MIN_INTERVAL
        self.job = asyncio.create_task(self._warm(clip))

    def _try_prepare(self, clip):
        if not _slot.acquire(blocking=False):
            return False
        try:
            # The executor might have been busy when the task was submitted.
            if self.candidate is not clip:
                return False
            self.prepare(clip)
            return True
        finally:
            _slot.release()

    async def _warm(self, clip):
        if self.candidate is not clip:
            return
        try:
            if await asyncio.to_thread(self._try_prepare, clip):
                return
        except Exception:
            # A speculative failure must not end the session or silence a command.
            _log.debug("Visual prefill unavailable", exc_info=True)
        if self.candidate is clip:
            self.invalidate()

    def for_decision(self, fresh):
        """Only substitute a static representation after independent fresh capture.

        Keep the original pair and its real time delta intact. The caller still
        uses the fresh frames for freshness checks, dispatch and verification.
        """
        clip = self.candidate
        # An in-flight request can also populate this prefix before SGLang
        # schedules the decision. Never await it or rely on a cache hit.
        if clip is None or self.job.cancelled():
            return fresh
        if not all(image == clip.frames[-1] for image in fresh.frames):
            return fresh
        return clip
