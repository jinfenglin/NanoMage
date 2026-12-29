"""Platform-independent validation and one-shot dispatch to a bound desktop target."""

import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .actions import KEYBOARD, OVERLAY, resolve
from .focus import FocusContext


@dataclass(frozen=True)
class Target:
    kind: str
    id: int
    bounds: tuple[int, int, int, int]
    pid: int | None = None

    def __post_init__(self):
        if self.kind not in ("screen", "window") or type(self.id) is not int or self.id <= 0:
            raise ValueError("Choose a valid screen or window ID")
        if self.kind == "window" and (type(self.pid) is not int or self.pid <= 0):
            raise ValueError("A window requires its owner PID")
        if (
            not isinstance(self.bounds, tuple)
            or len(self.bounds) != 4
            or any(type(n) is not int for n in self.bounds)
            or min(self.bounds[2:]) <= 0
        ):
            raise ValueError("Expected a positive target size in logical desktop points")


class Adapter(Protocol):
    target: Target

    def bind(self, command: dict) -> object:
        """Capture target intent. Resolve the actual keyboard recipient at dispatch."""
        ...

    def dispatch(self, command: dict, binding: object, send: Callable) -> None:
        """Commit each native event through send. Always release pressed buttons/keys."""
        ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class Receipt:
    action_id: str
    target: Target
    operation: dict
    status: str
    reason: str | None
    queued_ns: int
    started_ns: int | None
    finished_ns: int
    events_sent: int = 0
    characters_sent: int = 0
    recipient: Target | None = None
    verified: bool | None = None


@dataclass(frozen=True)
class _Entry:
    id: str
    command: dict = field(repr=False)
    binding: object = field(repr=False)
    current: Callable[[], bool] | None = field(repr=False)
    blocked: str | None = None
    queued_ns: int = field(default_factory=time.monotonic_ns)


class Dispatcher:
    """Prepare target-relative inputs, then deliver one action through the queue's commit gate."""

    def __init__(self, adapter: Adapter, *, execute=False, allow_keyboard=False):
        if type(execute) is not bool or type(allow_keyboard) is not bool:
            raise ValueError("Execution and keyboard permissions must be booleans")
        self._adapter = adapter
        self._target = adapter.target
        self._execute = execute
        self._keyboard = allow_keyboard

    def prepare(self, action_id, action, is_current, previous=None):
        command = resolve(action, self._target.bounds)
        if command["op"] in OVERLAY and self._target.kind != "screen":
            raise ValueError("Annotations require a screen target")
        binding = blocked = None
        if self._execute:
            if command["op"] in KEYBOARD and not self._keyboard:
                blocked = "keyboard_disabled"
            elif command["op"] in KEYBOARD and isinstance(previous, FocusContext):
                binding = previous
            else:
                try:
                    binding = self._adapter.bind(command)
                except InterruptedError as exc:
                    blocked = str(exc) or "target_unavailable"
        return _Entry(action_id, command, binding, is_current, blocked)

    def receipt(self, item, status, reason=None, start=None, count=0, chars=0):
        public = item.command.copy()
        if "text" in public:
            public["characters"] = len(public.pop("text"))
        # Never serialize a native focus handle, window title or field contents.
        recipient = getattr(item.binding, "window", None)
        return Receipt(
            item.id,
            self._target,
            public,
            status,
            reason,
            item.queued_ns,
            start,
            time.monotonic_ns(),
            count,
            chars,
            recipient if isinstance(recipient, Target) and public["op"] in KEYBOARD else None,
            (
                item.binding.verified
                if isinstance(item.binding, FocusContext) and public["op"] == "type" and count
                else None
            ),
        )

    def perform(self, item, commit):
        start = time.monotonic_ns()
        count = chars = 0

        def send(post, *, release=False, characters=0, preflight=None):
            nonlocal count, chars
            if not release:
                if preflight is not None:
                    preflight()
                if item.current is not None and not item.current():
                    raise InterruptedError("stale")
                if self._adapter.target != self._target:
                    raise InterruptedError("target_changed")
            commit(post, release=release)
            if post is None:
                return  # Interruptible focus observation without posting input.
            count += 1
            chars += characters

        if not self._execute:
            return self.receipt(item, "preview", start=start)
        if item.blocked:
            return self.receipt(item, "blocked", item.blocked, start)
        try:
            self._adapter.dispatch(item.command, item.binding, send)
        except InterruptedError as exc:
            return self.receipt(
                item,
                "partial" if count else "blocked",
                str(exc) or "interrupted",
                start,
                count,
                chars,
            )
        except Exception as exc:
            return self.receipt(
                item, "partial" if count else "failed", type(exc).__name__, start, count, chars
            )
        if not count:
            return self.receipt(item, "failed", "no_events", start)
        return self.receipt(item, "dispatched", None, start, count, chars)

    def close(self):
        self._adapter.close()
