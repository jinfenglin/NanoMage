"""One action stream per target, with a single consumer and interruptible commit gates."""

from collections import deque
from dataclasses import replace
from itertools import islice
import threading
from uuid import uuid4

from .actions import KEYBOARD
from .core import Adapter, Dispatcher
from .focus import FocusContext

MAX_PENDING = 128


class ActionQueue:
    """Submit concurrently. Run step() or run() on one consumer, on the main thread for UI."""

    def __init__(self, adapter: Adapter, *, execute=False, allow_keyboard=False):
        self._dispatcher = Dispatcher(adapter, execute=execute, allow_keyboard=allow_keyboard)
        self._changed = threading.Condition()
        self._pending = deque()
        self._issued = set()
        self._active = None
        self._tail_focus = None
        self._busy = self._closed = self._paused = self._waiting = False
        self._revision = -1
        self._interrupt = self._cancelled = 0

    @property
    def pending(self):
        with self._changed:
            return tuple(item.id for item in self._pending)

    @property
    def active(self):
        with self._changed:
            return self._active

    @property
    def waiting(self):
        with self._changed:
            return self._waiting

    @property
    def paused(self):
        with self._changed:
            return self._paused

    def submit(self, action, *, action_id=None, is_current=None):
        ids = None if action_id is None else [action_id]
        return self.submit_many([action], action_ids=ids, is_current=is_current)[0]

    def submit_many(self, actions, *, action_ids=None, is_current=None):
        """Validate and detach the whole sequence before publishing any part of it."""
        with self._changed:
            if self._closed:
                raise RuntimeError("Queue is closed")
            epoch = self._cancelled
        if is_current is not None and not callable(is_current):
            raise ValueError("is_current must be callable")
        batch = list(islice(actions, MAX_PENDING + 1))
        if not batch:
            raise ValueError("An action sequence cannot be empty")
        if len(batch) > MAX_PENDING:
            raise OverflowError("Action queue full")
        ids = (
            tuple(uuid4().hex for _ in batch)
            if action_ids is None
            else tuple(islice(action_ids, len(batch) + 1))
        )
        if len(ids) != len(batch) or any(not isinstance(i, str) or not i.strip() for i in ids):
            raise ValueError("Provide one nonempty ID per action")
        # Focus queries can take time. Cancellation stays responsive while binding.
        entries = []
        for i, action in zip(ids, batch, strict=True):
            previous = entries[-1].binding if entries else None
            entries.append(self._dispatcher.prepare(i, action, is_current, previous))
        with self._changed:
            if self._closed or self._cancelled != epoch:
                raise InterruptedError("cancelled")
            if len(set(ids)) != len(ids) or self._issued.intersection(ids):
                raise ValueError("Duplicate action ID")
            if len(self._pending) + len(batch) + int(self._active is not None) > MAX_PENDING:
                raise OverflowError("Action queue full")
            # A separate submit() may follow an in-flight click. Link at the
            # publication point so concurrent producers follow actual FIFO order.
            if (
                self._tail_focus is not None
                and isinstance(entries[0].binding, FocusContext)
                and entries[0].command["op"] in KEYBOARD
            ):
                first = entries[0].binding
                entries = [
                    replace(e, binding=self._tail_focus) if e.binding is first else e
                    for e in entries
                ]
            last = entries[-1].binding
            self._tail_focus = last if isinstance(last, FocusContext) else None
            self._issued.update(ids)
            self._pending.extend(entries)
            self._changed.notify_all()
        return ids

    def set_wait(self, revision, waiting):
        """Apply waitOp decisions by observation revision, not model completion time."""
        if type(revision) is not int or revision < 0 or type(waiting) is not bool:
            raise ValueError("Expected a nonnegative revision and a boolean wait state")
        with self._changed:
            if revision <= self._revision:
                return revision == self._revision and waiting == self._waiting
            self._revision = revision
            if waiting and not self._waiting:
                self._interrupt += 1
            self._waiting = waiting
            self._changed.notify_all()
            return True

    def pause(self):
        with self._changed:
            self._paused = True
            self._interrupt += 1

    def resume(self):
        with self._changed:
            self._paused = False
            self._changed.notify_all()

    def cancel(self):
        """Cancel pending work and invalidate the next non-release event of active work."""
        with self._changed:
            self._cancelled += 1
            self._tail_focus = None
            pending, self._pending = self._pending, deque()
            self._changed.notify_all()
        return [self._dispatcher.receipt(item, "cancelled") for item in pending]

    def _next(self, epoch, block, verify):
        with self._changed:
            while self._pending and not self._closed and epoch == self._cancelled:
                if not self._waiting and not self._paused:
                    break
                if not block:
                    return None
                self._changed.wait()
            else:
                return None
            item = self._pending.popleft()
            self._active = item.id
            interrupt = self._interrupt

        def commit(post, *, release):
            # Each irreversible native event is serialized with cancellation.
            # A down event must always have a corresponding release.
            with self._changed:
                if not release:
                    if self._closed or epoch != self._cancelled:
                        raise InterruptedError("cancelled")
                    if interrupt != self._interrupt:
                        raise InterruptedError("held")
                if post is not None:
                    post()

        result = self._dispatcher.perform(item, commit)
        if (
            verify is not None
            and result.status == "dispatched"
            and result.verified is not False
        ):
            try:
                ok = verify(result) is True
                reason = None if ok else "verification_failed"
            except Exception as exc:
                ok, reason = False, "verification_error:" + type(exc).__name__
            result = replace(result, verified=ok, reason=reason)

        with self._changed:
            self._active = None
            if not result.events_sent and (self._closed or epoch != self._cancelled):
                return self._dispatcher.receipt(item, "cancelled", start=result.started_ns)
            if (
                result.reason == "held"
                and interrupt != self._interrupt
                and not result.events_sent
            ):
                self._pending.appendleft(item)
                return None
            if not self._pending:
                self._tail_focus = None
            if result.reason and epoch == self._cancelled:
                if isinstance(item.binding, FocusContext):
                    item.binding.error = "focus_dependency_failed"
                self._paused = True
        return result

    def _consume(self, *, single, verify, on_receipt):
        with self._changed:
            if self._busy:
                raise RuntimeError("Only one consumer may dispatch at a time")
            self._busy = True
            epoch = self._cancelled
        results = []
        try:
            while True:
                result = self._next(epoch, not single, verify)
                if result is None:
                    with self._changed:
                        if (
                            single
                            or self._closed
                            or epoch != self._cancelled
                            or not self._pending
                        ):
                            break
                    continue  # An unsent head was held while being prepared.
                results.append(result)
                if on_receipt:
                    on_receipt(result)
                if (
                    single
                    or result.status not in ("dispatched", "preview")
                    or result.verified is False
                ):
                    break
            return results
        except BaseException:
            self.pause()
            raise
        finally:
            with self._changed:
                self._busy = False
                self._active = None
                if not self._pending:
                    self._tail_focus = None

    def step(self):
        """Nonblocking when paused, held or empty. Submit at most one action."""
        results = self._consume(single=True, verify=None, on_receipt=None)
        return results[0] if results else None

    def run(self, *, verify=None, on_receipt=None):
        """Drain in FIFO order. Wait on holds and stop on failure, cancellation or empty."""
        if verify is not None and not callable(verify):
            raise ValueError("verify must be callable")
        if on_receipt is not None and not callable(on_receipt):
            raise ValueError("on_receipt must be callable")
        return self._consume(single=False, verify=verify, on_receipt=on_receipt)

    def close(self):
        with self._changed:
            if self._closed:
                return
            self._closed = True
        self.cancel()
        self._dispatcher.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
