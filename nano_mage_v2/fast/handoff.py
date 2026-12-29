"""Per-session macOS window handoff between the controller and the controlled app."""

import asyncio
import time

from .loop import ViewMismatch

FOCUS_TIMEOUT = 0.45
SELECT_TIMEOUT = 12.0
RESTORE_TIMEOUT = 1.5
CONTROLLER_TITLES = {
    "nanomage · chat",
    "nanomage · desktop",
    "nanomage · chat monitor",
    "nanomage · desktop controller",
}


def controller(title):
    return any(name in title.casefold() for name in ("nanomage · chat", "nanomage · desktop"))


async def read_front(adapter):
    """AX, NSWorkspace and Quartz may settle on different ticks during activation."""
    deadline = time.monotonic() + FOCUS_TIMEOUT
    while True:
        try:
            return adapter.front(False)
        except InterruptedError as error:
            if str(error) != "focus_unconfirmed":
                raise
            if time.monotonic() >= deadline:
                raise ViewMismatch(
                    "macOS could not confirm the foreground window. Focus the target and retry."
                ) from error
            adapter.refresh_focus()
            await asyncio.sleep(0.03)


class WindowHandoff:
    """Only verified window owners are eligible. Never retain a text-field handle."""

    def __init__(self, adapter, controllers):
        self.adapter = adapter
        self.controllers = frozenset(controllers)
        self.forget()

    def forget(self):
        self.owner = self.context = self.sent_at = self.observed = None

    def before_input(self):
        # A new input can intentionally switch apps. Never fall back to an
        # older owner if the new result cannot be verified.
        self.forget()
        self.sent_at = self.adapter.activation_stamp()

    def observe_result(self, recipient):
        # A user may return to the controller while the model is evaluating
        # these pixels. Attribute the observation at capture, not decode time.
        self.observed = None
        if (
            recipient is None
            or controller(recipient.title)
            or not recipient.title
            or self.sent_at is None
            or self.adapter.activation_stamp() != self.sent_at
        ):
            return
        owner = recipient.owner()
        try:
            self.adapter.check_target(owner)
            if not self.adapter.normal_window(owner):
                return
        except InterruptedError:
            return
        self.observed = owner

    def remember(self, goal, review):
        if self.observed is None or review.status not in ("done", "keep", "replace", "limit"):
            return
        self.owner = self.observed
        if review.status == "done":
            self.context = {
                "completed_request": goal[:400],
                "verified_result": review.evidence[:400],
            }

    async def acquire(self, current, send, changed):
        """Proceed on confirmed focus, or wait on capture/cancellation notifications."""
        display = self.adapter.target.id
        deadline = time.monotonic() + SELECT_TIMEOUT
        waiting = False
        restoring = False
        source = None
        stamp = None

        def still_current():
            return current() and self.adapter.activation_stamp() == stamp

        while current():
            changed.clear()
            front = (await read_front(self.adapter)).owner()
            if not current():
                return None
            if restoring and (not still_current() or front not in (source, self.owner)):
                self.forget()
                raise ViewMismatch("Focus changed during handoff. No input was sent.")
            if not controller(front.title):
                if self.owner and self.owner != front:
                    self.forget()
                    raise ViewMismatch(
                        "A different window has focus. Confirm the target and retry."
                    )
                try:
                    self.adapter.check_target(front)
                except InterruptedError as error:
                    if str(error) != "outside_display":
                        raise
                else:
                    return front
            elif not waiting and self.owner:
                key = (front.window.pid, front.window.id)
                if (
                    key in self.controllers
                    and front.title.casefold() in CONTROLLER_TITLES
                    and front.window.id != self.owner.window.id
                    and self.adapter.normal_window(self.owner)
                ):
                    source = front
                    stamp = self.adapter.activation_stamp()
                    await send(
                        "phase",
                        text=f"Returning to the last window on Display {display}",
                        handoff="restore",
                    )
                    if not current():
                        return None
                    if not still_current():
                        self.forget()
                        raise ViewMismatch("Physical input interrupted focus handoff.")
                    try:
                        await asyncio.to_thread(
                            self.adapter.return_to_window, self.owner, source, still_current
                        )
                    except InterruptedError as error:
                        self.forget()
                        raise ViewMismatch(
                            f"Could not restore focus. Select the window on Display {display} and retry."
                        ) from error
                    restoring = True
                    waiting = True
                    deadline = time.monotonic() + RESTORE_TIMEOUT
                    continue
                # A tab inside the same window cannot be raised independently.
                # Missing, renamed, moved and unrecognized windows need a manual choice.
                self.forget()
            if not waiting:
                waiting = True
                await send(
                    "phase",
                    text=f"Focus the target window on Display {display} to continue",
                    handoff="select",
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.forget()
                raise ViewMismatch(f"Focus a window on Display {display} and retry.")
            try:
                async with asyncio.timeout(min(remaining, 0.25)):
                    await changed.wait()
            except TimeoutError:
                pass
        return None
