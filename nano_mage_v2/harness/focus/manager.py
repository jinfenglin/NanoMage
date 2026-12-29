"""Platform-independent policy for an uninterrupted sequence of desktop inputs."""

from dataclasses import dataclass, field
import time
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ..core import Target

from .verification import TextState


@dataclass(frozen=True)
class Recipient:
    window: "Target"
    title: str = field(repr=False)
    control: object = field(default=None, repr=False)

    def owner(self):
        return Recipient(self.window, self.title)


class FocusBackend(Protocol):
    def escape_pressed(self) -> bool: ...
    def front(self, typing: bool) -> Recipient: ...
    def check_target(self, recipient: Recipient) -> None: ...
    def contains(self, control, point) -> bool: ...
    def restore(self, expected: Recipient, observed: Recipient, send) -> None: ...
    def read(self, control) -> TextState | None: ...


@dataclass(repr=False)
class FocusContext:
    """Shared only by adjacent queued inputs. No field values survive dispatch."""

    expected: Recipient | None = None
    point: tuple | None = None
    error: str | None = None
    verified: bool | None = None
    recovered: bool = False
    confirmed: int | None = None
    confirmed_at: float | None = None
    after_shortcut: bool = False

    @property
    def window(self):
        return self.expected.window if self.expected else None


class FocusManager:
    def __init__(
        self,
        backend: FocusBackend,
        *,
        settle=0.04,
        recovery_settle=0.1,
        reuse_for=0.25,
        timeout=1.0,
        clock=time.monotonic,
        sleep=time.sleep
    ):
        self.backend = backend
        self.settle = settle
        self.recovery_settle = recovery_settle
        self.reuse_for = reuse_for
        self.timeout = timeout
        self.clock = clock
        self.sleep = sleep

    def plan(self, *, click=False):
        context = FocusContext()
        if not click:
            # Preserve the user's intent across queue holds. A prior queued click
            # supersedes this snapshot when the entries are linked.
            try:
                context.expected = self.backend.front(False)
            except InterruptedError as exc:
                context.error = str(exc)
        return context

    def guard(self):
        """Only Escape signals an input-driven stop. Validate focus separately."""
        if self.backend.escape_pressed():
            raise InterruptedError("escape_pressed")

    def check(self, ctx, *, typing):
        self.guard()
        expected = ctx.expected
        current = self.backend.front(typing or expected.control is not None)
        if current != expected:
            raise InterruptedError("recipient_changed")
        self.backend.check_target(current)
        if ctx.confirmed is not None:
            state = self.backend.read(current.control)
            if state is None or hash(state.value) != ctx.confirmed:
                raise InterruptedError("text_changed")
        self.guard()

    def acquire(self, ctx, *, typing, send, recovering=False):
        """Reuse a recent verified edit only if the first live observation still matches."""
        if ctx.error:
            raise InterruptedError(ctx.error)
        expected = ctx.expected
        if expected is None:
            raise InterruptedError("focus_unconfirmed")
        self.backend.check_target(expected)
        need_field = typing or expected.control is not None
        start = self.clock()
        deadline = start + self.timeout
        settle = self.recovery_settle if recovering or ctx.after_shortcut else self.settle
        # Only the immediately following action can reuse this observation.
        # The adapter still checks the field and confirmed value at key-down.
        confirmed_at, ctx.confirmed_at = ctx.confirmed_at, None
        first = None
        reason = "text_focus_unconfirmed" if need_field else "focus_unconfirmed"
        while True:
            send(None)
            self.guard()
            try:
                current = self.backend.front(False)
            except InterruptedError as exc:
                if str(exc) != "focus_unconfirmed":
                    raise
                current = None
            now = self.clock()
            if now >= deadline:
                raise InterruptedError(reason)
            if (
                current is not None
                and current.window == expected.window
                and current.title != expected.title
            ):
                raise InterruptedError("recipient_changed")
            same = current is not None and current.owner() == expected.owner()
            field_ok = same and (not need_field or current.control is not None)
            if (
                field_ok
                and expected.control is not None
                and current.control != expected.control
            ):
                if ctx.point is None:
                    raise InterruptedError("recipient_changed")
                field_ok = False
            if field_ok and typing and ctx.point is not None:
                field_ok = self.backend.contains(current.control, ctx.point)
            if field_ok:
                if (
                    confirmed_at is not None
                    and ctx.confirmed is not None
                    and not recovering
                    and current == expected
                    and 0 <= now - confirmed_at < self.reuse_for
                ):
                    self.guard()
                    return current
                if first is None:
                    first = current, now
                elif current != first[0]:
                    raise InterruptedError("recipient_changed")
                elif now >= first[1] + settle:
                    self.guard()
                    ctx.expected = current
                    return current
            else:
                confirmed_at = None
                settle = self.recovery_settle
                first = None
                if current is not None and not same:
                    reason = "recipient_changed"
                if (
                    current is not None
                    and not ctx.recovered
                    and not ctx.after_shortcut
                    and now - start >= self.recovery_settle
                    and (not same or (expected.control is not None and current.control is None))
                ):
                    ctx.recovered = True
                    self.backend.restore(expected, current, send)
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise InterruptedError(reason)
            self.sleep(min(0.02, remaining))

    def verify(self, ctx, expected, send):
        deadline = self.clock() + self.timeout
        checked_again = False
        while True:
            send(None)
            try:
                self.check(ctx, typing=True)
            except InterruptedError as exc:
                if checked_again or str(exc) not in (
                    "recipient_changed",
                    "text_focus_unconfirmed",
                ):
                    raise
                checked_again = True
                self.acquire(ctx, typing=True, send=send, recovering=True)
            state = self.backend.read(ctx.expected.control)
            if state is not None and state.value == expected.value:
                # A pending Return must still see the acknowledged value. Keep
                # only a process-local change detector between queue entries.
                ctx.confirmed = hash(expected.value)
                self.check(ctx, typing=True)
                ctx.confirmed_at = self.clock()
                ctx.verified = True
                return
            if self.clock() >= deadline:
                raise InterruptedError("text_unverified")
            self.sleep(0.02)

    def keyboard(self, command, ctx, dispatch, send):
        """Dispatch through the adapter with per-event checks and bounded recovery."""
        typing = command["op"] == "type"
        ctx.verified = None
        recipient = self.acquire(ctx, typing=typing, send=send)
        if not typing:
            dispatch(command)
            # A shortcut may intentionally move focus. Never try to undo an app switch.
            ctx.expected = recipient.owner()
            ctx.after_shortcut = True
            ctx.confirmed = ctx.point = None
            return

        self.check(ctx, typing=True)
        ctx.confirmed = None
        ctx.after_shortcut = False
        before = self.backend.read(recipient.control)
        text = command["text"]
        expected = before.insert(text) if before is not None else None
        if expected is None:
            raise InterruptedError("text_unverifiable")
        ctx.verified = False
        sent = 0

        def progress(characters):
            nonlocal sent
            sent += characters

        try:
            dispatch(command, progress)
        except InterruptedError as exc:
            # Resume only the unposted suffix, and only after verifying the exact
            # prefix AND caret. No replay of an event that may still be in flight.
            if (
                str(exc) not in ("recipient_changed", "text_focus_unconfirmed")
                or not 0 < sent < len(text)
                or ctx.recovered
            ):
                raise
            self.acquire(ctx, typing=True, send=send, recovering=True)
            if self.backend.read(recipient.control) != before.insert(text[:sent]):
                raise InterruptedError("text_partial_unconfirmed") from exc
            dispatch(dict(command, text=text[sent:]))
        self.verify(ctx, expected, send)
        ctx.point = None
