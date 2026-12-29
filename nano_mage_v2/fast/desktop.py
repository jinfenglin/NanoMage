"""Bind execution to an actual macOS display, never to browser-supplied IDs alone."""

from dataclasses import dataclass
import sys
import time

from harness import Target
from harness.actions import KEYBOARD
from streams.macos import DisplayCapture
from .handoff import CONTROLLER_TITLES, WindowHandoff, controller as _controller, read_front
from .loop import ScreenChanged, ViewMismatch, similar


def _controller_windows():
    from harness.macos import windows

    return (w for panel in (True, False) for w in windows(panels=panel) if _controller(w["title"]))


def _controller_ids():
    return frozenset(w["window_id"] for w in _controller_windows())


def _check_pointer(action, target):
    """A window omitted from the video may still receive a physical click."""
    from harness.macos import windows

    left, top, width, height = target.bounds
    for prefix in ("", "to_"):
        if prefix + "x" not in action:
            return
        x = left + round(action[prefix + "x"] * (width - 1))
        y = top + round(action[prefix + "y"] * (height - 1))
        for panel in (True, False):
            for item in windows(panels=panel):
                l, t, w, h = item["bounds"]
                if l <= x < l + w and t <= y < t + h:
                    if _controller(item["title"]):
                        raise ViewMismatch(
                            "Move the NanoMage window away from the target and retry."
                        )
                    if not panel:
                        break


@dataclass
class Preview:
    target: Target

    def bind(self, command):
        raise AssertionError("Preview must not bind a keyboard target")

    def dispatch(self, *args):
        raise AssertionError("Preview must not send desktop input")

    def close(self):
        pass


def capabilities():
    if sys.platform != "darwin":
        return dict(displays=[], issue="Live control currently requires macOS.")
    try:
        from harness.macos import screens, permissions
        import ScreenCaptureKit
    except ImportError:
        return dict(displays=[], issue="Install requirements-harness.txt for live control.")
    perm = permissions()
    missing = []
    if not perm["input"]:
        missing.append(perm["input_pane"])
    if not perm["accessibility"] and "Accessibility" not in missing:
        missing.append("Accessibility")
    if not perm["screen_recording"]:
        missing.append("Screen Recording")
    issue = ""
    if missing:
        issue = (
            f"Enable {', '.join(missing)} for {perm['host']} under Privacy & Security. "
            "Then restart the host and NanoMage."
        )
    return dict(displays=list(screens()), issue=issue)


class DisplayGuard:
    """Recheck the same native display the model observed before sending each input."""

    def __init__(self, adapter):
        self.adapter = adapter
        self.capture = DisplayCapture(adapter.target)
        self.recipient = None
        self.handoff = None
        self._escaped = False

    @staticmethod
    def _same_recipient(before, after):
        # A results panel may resize around the very same text field. Only
        # permit that between observations, never within a dispatch.
        return (
            before is not None
            and after is not None
            and (
                before == after
                or (
                    before.control is not None
                    and before.control == after.control
                    and before.window.id == after.window.id
                    and before.window.pid == after.window.pid
                    and before.title == after.title
                )
            )
        )

    def observe(self, *, preserve=False):
        # Compare keyboard ownership before and after inference. An app may
        # legitimately have changed focus as a result of the previous step.
        try:
            recipient = self.adapter.front(False)
        except InterruptedError:
            recipient = None
        self._pin(recipient, preserve)

    async def observe_ready(self, *, preserve=False, expected=None):
        recipient = await read_front(self.adapter)
        if expected is not None and recipient.owner() != expected:
            raise ViewMismatch("The active window changed before inference. Check focus and retry.")
        self._pin(recipient, preserve)

    def _pin(self, recipient, preserve):
        if preserve:
            if not self._same_recipient(self.recipient, recipient):
                raise InterruptedError("Focus changed during the screen update. Input blocked.")
            self.adapter.check_target(recipient)
        self.recipient = recipient

    def escape_pressed(self):
        # Latch a press observed during dispatch until the session task can
        # cancel pending work, even if the key has since been released.
        if self.adapter.escape_pressed():
            self._escaped = True
        return self._escaped

    def current(self, target):
        if self.escape_pressed():
            raise InterruptedError("Escape pressed. Input stopped.")
        return target == self.adapter.target == self.capture.target

    def check_edit(self, *, submitting=False):
        """Confirm the native receipt is still valid without exporting field contents."""
        edit = self.adapter.last_edit
        recipient = self.adapter.front(True)
        self.adapter.check_target(recipient)
        blocked = "Return blocked." if submitting else "Further input blocked."
        if (
            edit is None
            or not self._same_recipient(edit[0], recipient)
            or not self._same_recipient(self.recipient, recipient)
        ):
            raise InterruptedError("The edited field changed. " + blocked)
        state = self.adapter.read(recipient.control)
        if state is None or hash(state.value) != edit[1]:
            raise InterruptedError("The verified text changed. " + blocked)
        return edit[1]

    def new_text_destination(self, text, previous_controls):
        """Allow a corrected edit only in a different, positively identified field."""
        recipient = self.recipient
        if not recipient or recipient.control is None or not previous_controls:
            return False
        if any(old is None or old == recipient.control for old in previous_controls):
            return False
        if self.adapter.front(True) != recipient:
            return False
        self.adapter.check_target(recipient)
        state = self.adapter.read(recipient.control)
        if state is None or state.value == text:
            return False
        # A new empty field or a fully selected value can receive the text
        # without appending it to unrelated contents.
        result = state.insert(text)
        return result is not None and result.value == text

    def keyboard_check(self, action, *, after_edit):
        """Keep the observed keyboard recipient pinned through the native commit."""
        submitting = after_edit and action.get("key") == "return"
        typing = action["op"] == "type" or submitting
        recipient = self.adapter.front(typing)
        if recipient != self.recipient:
            raise InterruptedError("Keyboard focus changed while deciding. Input blocked.")
        self.adapter.check_target(recipient)
        # The adapter clears last_edit at the start of the next dispatch.
        verified_value = self.check_edit(submitting=True) if submitting else None

        def current():
            if self.adapter.front(typing) != recipient:
                return False
            if submitting:
                state = self.adapter.read(recipient.control)
                return state is not None and hash(state.value) == verified_value
            return True

        return current

    async def validate(self, image, action, target):
        if not self.current(target):
            raise InterruptedError("The selected display changed. Input blocked.")
        front = await read_front(self.adapter)
        if _controller(front.title):
            raise ViewMismatch(
                f"NanoMage regained focus. Select the target on Display {target.id} and retry."
            )
        started, actual = await self.capture.sample()
        if not self.current(target):
            raise InterruptedError("The selected display changed. Input blocked.")
        if time.monotonic() - started > 2.5:
            raise ViewMismatch("The native display check took too long. Input blocked.")
        if image.size != actual.size:
            raise ViewMismatch("Native capture dimensions changed. Input blocked.")
        if not similar(image, actual, action):
            if "x" in action and similar(image, actual):
                raise ScreenChanged("The pointer target changed. Check the target and retry.")
            raise ScreenChanged(
                f"Display {target.id} changed before input. Let the view settle and retry."
            )
        front = await read_front(self.adapter)
        if action["op"] in KEYBOARD and self.recipient != front:
            raise InterruptedError("Keyboard focus changed while deciding. Input blocked.")
        if _controller(front.title):
            raise ViewMismatch("Switch away from NanoMage to the target app before control begins.")
        if self.handoff and (self.recipient is None or self.recipient.owner() != front.owner()):
            raise ViewMismatch("The target window changed while deciding. Input blocked.")
        if self.capture.exclusions and "x" in action:
            _check_pointer(action, target)


def target(mode, screen, surface=None, size=None):
    if mode == "preview":
        if not (
            isinstance(size, list)
            and len(size) == 2
            and all(type(v) is int and 0 < v < 32768 for v in size)
        ):
            raise ValueError("Invalid shared screen size")
        return Preview(Target("screen", 1, (0, 0, *size))), None
    if mode != "live" or type(screen) is not int or screen <= 0:
        raise ValueError("Select a display for live control.")
    if surface is not None or size is not None:
        raise ValueError("Reload NanoMage. Live control uses native display capture.")
    info = capabilities()
    if info["issue"]:
        raise RuntimeError(info["issue"])
    from harness.macos import MacOS

    adapter = MacOS(screen=screen)
    guard = DisplayGuard(adapter)
    guard.handoff = WindowHandoff(
        adapter,
        (
            (w["pid"], w["window_id"])
            for w in _controller_windows()
            if w["title"].casefold() in CONTROLLER_TITLES
        ),
    )
    guard.capture.exclusions = _controller_ids
    return adapter, guard
