"""macOS desktop input. Quartz helpers adapted from NanoMage v1."""

import os
import threading
import time

import AppKit
import Quartz as q
import objc

from .actions import DRAW, KEYBOARD, OVERLAY, POINTER, path_points
from .core import Target
from .focus import FocusManager, Recipient as _Recipient
from .focus import macos as native_focus
from .focus.macos import system_text_focus as _system_text_focus


def screens():
    error, ids, count = q.CGGetActiveDisplayList(64, None, None)
    if error:
        raise RuntimeError("Cannot enumerate active displays")
    for display in ids[:count]:
        rect = q.CGDisplayBounds(display)
        yield dict(
            id=display,
            name="Main display" if display == q.CGMainDisplayID() else "Display",
            primary=display == q.CGMainDisplayID(),
            bounds=[round(x) for x in (*rect.origin, *rect.size)],
        )


def _input_pane(version):
    if version >= (27, 3):
        return "System & App Protection Override"
    if version >= (27, 0):
        return "Device Control and Data Access"
    return "Accessibility"


def _host_name():
    # A terminal may inherit its editor's bundle ID. The OS prompt is authoritative.
    bundle = os.environ.get("__CFBundleIdentifier")
    if bundle:
        apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle)
        if apps and apps[0].localizedName():
            return str(apps[0].localizedName())
    return "the terminal or editor that launched NanoMage"


def require_input(*, request=True):
    if q.CGPreflightPostEventAccess():
        return
    # Prompt only when starting explicitly requested cross-app execution.
    # A permission dialog during dispatch would invalidate the checked frame.
    if request:
        q.CGRequestPostEventAccess()
        if q.CGPreflightPostEventAccess():
            return
    version = tuple(AppKit.NSProcessInfo.processInfo().operatingSystemVersion())[:2]
    raise PermissionError(
        f"macOS blocked cross-app input. In System Settings → Privacy & Security → "
        f"{_input_pane(version)}, check {_host_name()} or the app named in the macOS prompt. "
        "After allowing control, quit and reopen that app and restart NanoMage. "
        "Preview works without this permission."
    )


def escape_pressed():
    # Check just the physical Escape key, independent of generated key events.
    return q.CGEventSourceKeyState(q.kCGEventSourceStateHIDSystemState, 53)


def _text_chunks(text):
    """Bound each Quartz event to 16 UTF-16 units without splitting a surrogate pair."""
    start = units = 0
    for index, char in enumerate(text):
        width = 2 if ord(char) > 0xFFFF else 1
        if units + width > 16:
            yield text[start:index]
            start, units = index, 0
        units += width
    if start < len(text):
        yield text[start:]


def _key_pair(code, text=None):
    down, up = [q.CGEventCreateKeyboardEvent(None, code, pressed) for pressed in (True, False)]
    if text is not None:
        units = len(text.encode("utf-16-le")) // 2
        for event in (down, up):
            q.CGEventKeyboardSetUnicodeString(event, units, text)
    return down, up


def windows(*, panels=False):
    """Return normal windows or floating panels, in front-to-back order."""
    options = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
    for item in q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or ():
        layer = item[q.kCGWindowLayer]
        if layer < 0 or (layer > 0) != panels:
            continue
        rect = item[q.kCGWindowBounds]
        bounds = [int(rect[k]) for k in ("X", "Y", "Width", "Height")]
        if min(bounds[2:]) > 0:
            yield {
                "window_id": int(item[q.kCGWindowNumber]),
                "pid": int(item[q.kCGWindowOwnerPID]),
                "bounds": bounds,
                "owner": str(item.get(q.kCGWindowOwnerName, "")),
                "title": str(item.get(q.kCGWindowName, "")),
            }


_KEYCODES = {
    **dict(zip("asdfhgzxcv", range(10))),
    **dict(zip("bqweryt", range(11, 18))),  # kVK_ANSI_Y = 16, kVK_ANSI_T = 17
    **dict(zip("123465=97-80]ou[i", range(18, 35))),
    "p": 35,
    "return": 36,
    "l": 37,
    "j": 38,
    "'": 39,
    "k": 40,
    ";": 41,
    "\\": 42,
    ",": 43,
    "/": 44,
    "n": 45,
    "m": 46,
    ".": 47,
    "tab": 48,
    "space": 49,
    "`": 50,
    "backspace": 51,
    "escape": 53,
    "home": 115,
    "end": 119,
    "pageup": 116,
    "pagedown": 121,
    "delete": 117,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
    **{
        f"f{i}": code
        for i, code in enumerate([122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111], 1)
    },
}


def dispatch_keyboard(command, post, progress=None):
    """Build Quartz key pairs. The native adapter owns the recipient and commit checks."""
    op = command["op"]
    if op not in KEYBOARD:
        raise ValueError("Expected a keyboard command")
    keys = command.get("keys", [command.get("key")])
    code = _KEYCODES[keys[-1]] if op != "type" else 0
    flags = {
        "cmd": q.kCGEventFlagMaskCommand,
        "ctrl": q.kCGEventFlagMaskControl,
        "alt": q.kCGEventFlagMaskAlternate,
        "shift": q.kCGEventFlagMaskShift,
    }
    chunks = _text_chunks(command["text"]) if op == "type" else [None]
    for index, chunk in enumerate(chunks):
        if index:
            time.sleep(0.01)
        down, up = _key_pair(code, chunk)
        q.CGEventSetFlags(down, sum(flags[k] for k in keys[:-1]))
        q.CGEventSetFlags(up, 0)
        post(down, characters=len(chunk) if chunk else 0)
        try:
            if chunk:
                if progress:
                    progress(len(chunk))
                time.sleep(0.006)
        finally:
            post(up, release=True)


def permissions():
    """Read only. No permission dialogs or screen captures."""
    import ApplicationServices as ax

    return {
        "host": _host_name(),
        "input": bool(q.CGPreflightPostEventAccess()),
        "accessibility": bool(ax.AXIsProcessTrusted()),
        "screen_recording": bool(q.CGPreflightScreenCaptureAccess()),
        "input_pane": _input_pane(
            tuple(AppKit.NSProcessInfo.processInfo().operatingSystemVersion())[:2]
        ),
    }


def _window(item):
    return Target("window", item["window_id"], tuple(item["bounds"]), item["pid"])


def _front(*, typing=False):
    # Floating text panels (including Spotlight) can own the keyboard while
    # NSWorkspace still reports the app underneath. Match by PID and AX geometry.
    focus = _system_text_focus()
    if focus:
        pid, bounds, control = focus
        matches = [
            w
            for panels in (False, True)
            for w in windows(panels=panels)
            if w["pid"] == pid and native_focus.same_bounds(bounds, w["bounds"])
        ]
        if len(matches) != 1:
            raise InterruptedError("ambiguous_focus")
        item = matches[0]
        return _Recipient(_window(item), item["title"], control)
    if typing:
        raise InterruptedError("text_focus_unconfirmed")
    app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    item = next(windows(), None)
    if not item or not app or app.processIdentifier() != item["pid"]:
        raise InterruptedError("focus_unconfirmed")
    return _Recipient(_window(item), item["title"])


def _inside(inner, outer):
    x, y, w, h = inner
    a, b, width, height = outer
    return a <= x and b <= y and x + w <= a + width and y + h <= b + height


def _pointer(command, post):
    op = command["op"]
    point = command["point"]
    if op == "scroll":
        dx = command.get("dx", 0)
        dy = command["lines"] if "lines" in command else -command["dy"]
        event = q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitLine, 2, dy, -dx)
        q.CGEventSetLocation(event, point)
        post(event)
        return
    button, down, up = {
        "right_click": (
            q.kCGMouseButtonRight,
            q.kCGEventRightMouseDown,
            q.kCGEventRightMouseUp,
        ),
        "middle_click": (
            q.kCGMouseButtonCenter,
            q.kCGEventOtherMouseDown,
            q.kCGEventOtherMouseUp,
        ),
    }.get(op, (q.kCGMouseButtonLeft, q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp))

    def mouse(kind, pos, count=1):
        event = q.CGEventCreateMouseEvent(None, kind, pos, button)
        q.CGEventSetIntegerValueField(event, q.kCGMouseEventClickState, count)
        return event

    if op == "move":
        post(mouse(q.kCGEventMouseMoved, point, 0))
        return
    for count in range(1, 3 if op == "double_click" else 2):
        post(mouse(down, point, count))
        last = point
        try:
            if op in DRAW | {"drag"}:
                for pos in path_points(command):
                    post(mouse(q.kCGEventLeftMouseDragged, pos))
                    last = pos
                    time.sleep(0.015 if op == "drag" else 0.005)
        finally:
            post(mouse(up, last, count), release=True)


class MacOS:
    """Bind one window or display. No capture, inference or implicit permission requests."""

    def __init__(self, *, screen=None, window=None):
        if (screen is None) == (window is None):
            raise ValueError("Select exactly one screen or window")
        selected = screen if screen is not None else window
        if type(selected) is not int or selected <= 0:
            raise ValueError("Select a positive integer ID")
        self._overlay = None
        self.focus = FocusManager(self)
        self.last_edit = None
        self.target = self._lookup(screen, window)
        if self.target is None:
            raise ValueError("Target unavailable. List screens or windows again.")

    @staticmethod
    def _lookup(screen, window):
        if screen is not None:
            return next(
                (
                    Target("screen", screen, tuple(s["bounds"]))
                    for s in screens()
                    if s["id"] == screen
                ),
                None,
            )
        return next((_window(w) for w in windows() if w["window_id"] == window), None)

    def bind(self, command):
        if (
            command["op"] in KEYBOARD | {"click", "double_click"}
            and q.CGPreflightPostEventAccess()
        ):
            with objc.autorelease_pool():
                return self.focus.plan(click=command["op"] not in KEYBOARD)

    def front(self, typing):
        return _front(typing=typing)

    def refresh_focus(self):
        # NSWorkspace activation notifications need a Cocoa run-loop turn.
        # asyncio.sleep alone can leave the old process cached indefinitely.
        # Only the main-thread handoff/observation path calls this on conflict.
        if threading.current_thread() is threading.main_thread():
            until = AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.002)
            AppKit.NSRunLoop.currentRunLoop().runUntilDate_(until)

    def escape_pressed(self):
        return escape_pressed()

    def read(self, control):
        return native_focus.read_text(control)

    def contains(self, control, point):
        return native_focus.contains(control, point)

    def check_target(self, recipient):
        if self.target.kind == "window":
            if recipient.window != self.target:
                raise InterruptedError("focus_lost")
        elif not _inside(recipient.window.bounds, self.target.bounds):
            raise InterruptedError("outside_display")

    def normal_window(self, owner):
        """Check ID, PID, bounds and title against on-screen, non-panel windows."""
        return any(
            _window(w) == owner.window and w["title"] == owner.title for w in windows()
        )

    def activation_stamp(self):
        # Used only to decide whether a focus transfer is ours. No key contents.
        state = q.kCGEventSourceStateHIDSystemState
        return tuple(
            q.CGEventSourceCounterForEventType(state, kind)
            for kind in (
                q.kCGEventKeyDown,
                q.kCGEventLeftMouseDown,
                q.kCGEventRightMouseDown,
                q.kCGEventOtherMouseDown,
            )
        )

    def return_to_window(self, owner, controller, current):
        """Raise one pinned window only while the controller owns focus."""
        with objc.autorelease_pool():
            def check():
                self._check_access()
                self.check_target(owner)
                if not self.normal_window(owner) or self.front(False).owner() not in (
                    controller, owner
                ):
                    raise InterruptedError("The target changed during focus handoff.")
                if not current():
                    raise InterruptedError("Focus handoff interrupted.")

            if owner.window.id == controller.window.id or self.front(False).owner() != controller:
                raise InterruptedError("Select the target window manually.")
            native_focus.raise_window(owner.window, check)

    def restore(self, expected, observed, send):
        def restore_checked(change):
            def guard():
                self._check_access()
                if (
                    not any(
                        _window(w) == expected.window and w["title"] == expected.title
                        for w in windows()
                    )
                    or _front() != observed
                ):
                    raise InterruptedError("recipient_changed")

            send(change, preflight=guard)

        native_focus.restore(expected, observed, restore_checked)

    def _check_access(self):
        target = self.target
        if (
            self._lookup(
                None if target.kind == "window" else target.id,
                target.id if target.kind == "window" else None,
            )
            != target
        ):
            raise InterruptedError("target_changed")
        if not q.CGPreflightPostEventAccess():
            raise InterruptedError("permission_denied")
        self.focus.guard()

    def _check(self, command, binding):
        target = self.target
        window = target.kind == "window"
        if command["op"] in OVERLAY:
            if window or threading.current_thread() is not threading.main_thread():
                raise InterruptedError("overlay_requires_main_thread_and_screen")
            if self._lookup(target.id, None) != target:
                raise InterruptedError("target_changed")
            return
        self._check_access()
        if command["op"] in KEYBOARD:
            self.focus.check(binding, typing=command["op"] == "type")
        elif window:
            front = next(windows(), None)
            app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            if (
                not front
                or _window(front) != target
                or not app
                or app.processIdentifier() != target.pid
            ):
                raise InterruptedError("focus_lost")

        if command["op"] in {"click", "double_click"} and binding is not None:
            # Pin the owner under the intended click before it can change focus.
            point = binding.point = command["point"]
            binding.expected = None
            for w in windows():
                if _inside((*point, 1, 1), w["bounds"]):
                    if not window or _window(w) == target:
                        binding.expected = _Recipient(_window(w), w["title"])
                    break

    def _keyboard(self, command, ctx, post, send):
        self._check_access()
        if ctx is None:
            raise InterruptedError("focus_unconfirmed")
        if (
            command["op"] == "type"
            and ctx.point is not None
            and ctx.expected is not None
            and ctx.expected.control is None
            and not ctx.error
        ):
            owner = ctx.expected
            self.check_target(owner)
            control = native_focus.control_at(owner.window, ctx.point)
            if control is not None:
                ctx.expected = _Recipient(owner.window, owner.title, control)

        def guarded(change, *, preflight=None):
            def check():
                if preflight:
                    preflight()
                self.focus.guard()

            send(change, preflight=check)

        def dispatch(action, progress=None):
            dispatch_keyboard(action, post, progress)

        self.focus.keyboard(command, ctx, dispatch, guarded)
        if ctx.verified:
            # The controller submits one input at a time. Preserve the focus
            # manager's receipt for a subsequent submit key without field text.
            self.last_edit = (ctx.expected, ctx.confirmed)

    def dispatch(self, command, binding, send):
        self.last_edit = None
        op = command["op"]
        if op in OVERLAY:
            self._check(command, binding)
            if self._overlay is None:
                from .overlay import Overlay

                self._overlay = Overlay(self.target.bounds)
            send(lambda: self._overlay.show(command))
            return

        # Window actions stay PID-directed. Display hotkeys require the system
        # event tap so registered shortcuts can open OS panels such as Spotlight.
        def post(event, *, release=False, characters=0):
            if event is None:
                raise RuntimeError("Quartz could not construct an input event")

            # Quartz can copy held modifiers into new pointer events. Keyboard
            # events already carry exactly the requested chord flags.
            if op in POINTER:
                q.CGEventSetFlags(event, 0)
            pid = self.target.pid
            if pid is None and op in ("key", "type"):
                pid = binding.window.pid

            def commit():
                if pid is not None:
                    q.CGEventPostToPid(pid, event)
                else:
                    q.CGEventPost(q.kCGHIDEventTap, event)

            send(
                commit,
                release=release,
                characters=characters,
                preflight=lambda: self._check(command, binding),
            )

        with objc.autorelease_pool():
            if op in KEYBOARD:
                self._keyboard(command, binding, post, send)
            elif op in POINTER:
                _pointer(command, post)
            else:
                raise ValueError("Unsupported native operation")

    def close(self):
        if self._overlay:
            self._overlay.close()
            self._overlay = None


Desktop = MacOS
