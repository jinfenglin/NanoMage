"""macOS 14+ capture and input adapters, imported only for live Mac sources."""

import os
import subprocess
import time
import threading
from concurrent.futures import Future
from functools import lru_cache

import AppKit
import Quartz as q
import ScreenCaptureKit as sc
import objc
from PIL import Image

from .actions import APPS, KEYBOARD, DRAW, path_points
from .address import Browser
from .desktop import ScreenTarget


def screens():
    error, ids, count = q.CGGetActiveDisplayList(64, None, None)
    if error:
        raise RuntimeError("Cannot enumerate active displays")
    for display in ids[:count]:
        rect = q.CGDisplayBounds(display)
        yield dict(
            id=display,
            name="Main display" if display == q.CGMainDisplayID() else "Display",
            bounds=[round(x) for x in (*rect.origin, *rect.size)],
        )


def _wait(result, timeout):
    if threading.current_thread() is threading.main_thread():
        deadline = time.monotonic() + timeout
        loop = AppKit.NSRunLoop.currentRunLoop()
        while not result.done() and time.monotonic() < deadline:
            loop.runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.05))
        timeout = 0
    return result.result(timeout=timeout)


def require_microphone():
    import AVFoundation as av

    device = av.AVCaptureDevice
    state = device.authorizationStatusForMediaType_(av.AVMediaTypeAudio)
    if state == av.AVAuthorizationStatusAuthorized:
        return
    if state == av.AVAuthorizationStatusNotDetermined:
        permission = Future()
        device.requestAccessForMediaType_completionHandler_(
            av.AVMediaTypeAudio, permission.set_result
        )
        if _wait(permission, 90):
            return
    raise PermissionError("Allow Microphone access for your terminal in System Settings.")


def require_screen():
    if not q.CGPreflightScreenCaptureAccess() and not q.CGRequestScreenCaptureAccess():
        raise PermissionError(
            "Enable Screen & System Audio Recording for the terminal in System Settings "
            "→ Privacy & Security, then reopen the terminal."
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
        "Preview and the NanoMage demo work without this permission."
    )


def escape_pressed():
    return q.CGEventSourceKeyState(q.kCGEventSourceStateCombinedSessionState, 53)


def _check_modifiers():
    if escape_pressed():
        raise InterruptedError("escape_pressed")
    if q.CGEventSourceFlagsState(q.kCGEventSourceStateCombinedSessionState) & (
        q.kCGEventFlagMaskCommand
        | q.kCGEventFlagMaskControl
        | q.kCGEventFlagMaskAlternate
        | q.kCGEventFlagMaskShift
    ):
        raise InterruptedError("modifier_held")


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


def _request(submit):
    result = Future()

    def done(value, error):
        if error is not None or value is None:
            result.set_exception(RuntimeError(f"ScreenCaptureKit failed: {error}"))
        else:
            result.set_result(value)

    submit(done)
    return _wait(result, 5)


def _rgb(image):
    width, height = q.CGImageGetWidth(image), q.CGImageGetHeight(image)
    pixels = bytearray(4 * width * height)
    ctx = q.CGBitmapContextCreate(
        pixels,
        width,
        height,
        8,
        width * 4,
        q.CGColorSpaceCreateDeviceRGB(),
        q.kCGImageAlphaNoneSkipLast | q.kCGBitmapByteOrder32Big,
    )
    q.CGContextDrawImage(ctx, ((0, 0), (width, height)), image)
    return Image.frombytes("RGB", (width, height), bytes(pixels), "raw", "RGBX")


def _content():
    # A CLI has no NSApplication by default. ScreenCaptureKit's window filter
    # queries the display server and can abort in CGS_REQUIRE_INIT without it.
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Create MacWindow on the main thread before starting capture.")
    AppKit.NSApplication.sharedApplication()
    require_screen()
    return _request(
        lambda cb: sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, True, cb
        )
    )


_BROWSERS = {
    "com.google.Chrome",
    "com.apple.Safari",
    "com.microsoft.edgemac",
    "org.mozilla.firefox",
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


@lru_cache(maxsize=1)
def _symbolic_hotkeys():
    """Cache the Carbon binding only. Users can change shortcuts at any time."""
    methods = {}
    carbon = AppKit.NSBundle.bundleWithPath_("/System/Library/Frameworks/Carbon.framework")
    if carbon:
        objc.loadBundleFunctions(
            carbon,
            methods,
            [("CopySymbolicHotKeys", b"io^@", "", {"arguments": {0: {"already_retained": True}}})],
        )
    return methods.get("CopySymbolicHotKeys")


def _system_shortcut(keys):
    # Carbon's modifier masks differ from Quartz event flags. Require an
    # exact enabled registration, never infer one from the task or app.
    modifiers = {"cmd": 1 << 8, "shift": 1 << 9, "alt": 1 << 11, "ctrl": 1 << 12}
    if len(keys) < 2 or not all(k in modifiers for k in keys[:-1]):
        return False
    code = _KEYCODES.get(keys[-1])
    flags = sum(modifiers[k] for k in keys[:-1])
    try:
        read = _symbolic_hotkeys()
        if code is None or read is None:
            return False
        error, entries = read(None)
        return not error and any(
            item.get("kHISymbolicHotKeyEnabled")
            and item.get("kHISymbolicHotKeyCode") == code
            and item.get("kHISymbolicHotKeyModifiers") == flags
            for item in entries
        )
    except (objc.error, OSError, ValueError, TypeError, AttributeError):
        return False


def dispatch_keyboard(command, post):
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
        _check_modifiers()
        down, up = _key_pair(code, chunk)
        q.CGEventSetFlags(down, sum(flags[k] for k in keys[:-1]))
        q.CGEventSetFlags(up, 0)
        post(down, characters=len(chunk) if chunk else 0)
        try:
            if chunk:
                time.sleep(0.006)
        finally:
            post(up, release=True)


def _recipient(item):
    return Browser(item["window_id"], item["pid"], tuple(item["bounds"]), item["title"])


def _read_ax(ax, element, attribute):
    if element is not None:
        error, value = ax.AXUIElementCopyAttributeValue(element, attribute, None)
        if not error:
            return value


def _ax_bounds(ax, window):
    position = _read_ax(ax, window, ax.kAXPositionAttribute)
    size = _read_ax(ax, window, ax.kAXSizeAttribute)
    if position is None or size is None:
        return None
    pos_ok, origin = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)
    size_ok, extent = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
    if pos_ok and size_ok:
        return (*origin, *extent)


def _system_text_focus():
    """Resolve the system keyboard focus without reading any field values."""
    try:
        import ApplicationServices as ax

        if not ax.AXIsProcessTrusted():
            return None
        system = ax.AXUIElementCreateSystemWide()
        ax.AXUIElementSetMessagingTimeout(system, 0.15)
        field = _read_ax(ax, system, ax.kAXFocusedUIElementAttribute)
        if field is None:
            return None
        error, pid = ax.AXUIElementGetPid(field, None)
        if error or not pid:
            return None
        ax.AXUIElementSetMessagingTimeout(field, 0.15)
        role = _read_ax(ax, field, ax.kAXRoleAttribute)
        if role not in (ax.kAXTextFieldRole, ax.kAXComboBoxRole, ax.kAXTextAreaRole):
            return None
        if _read_ax(ax, field, ax.kAXSubroleAttribute) == ax.kAXSecureTextFieldSubrole:
            return None
        window = _read_ax(ax, field, ax.kAXWindowAttribute)
        if window is None:
            app = ax.AXUIElementCreateApplication(pid)
            ax.AXUIElementSetMessagingTimeout(app, 0.15)
            window = _read_ax(ax, app, ax.kAXFocusedWindowAttribute)
        bounds = _ax_bounds(ax, window)
        if not bounds:
            return None
        return pid, bounds, field
    except (ImportError, objc.error, OSError, ValueError, TypeError, AttributeError):
        return None


def _same_bounds(left, right):
    return all(abs(a - b) <= 1 for a, b in zip(left, right, strict=True))


def _text_panel(focus):
    """An elevated panel can own keyboard focus above an ordinary app window."""
    pid, bounds, _ = focus
    matches = [
        item for item in windows(panels=True)
        if item["pid"] == pid and _same_bounds(bounds, item["bounds"])
    ]
    return _recipient(matches[0]) if len(matches) == 1 else None


def _focused_panel(pid):
    """Match an elevated input panel to the OS-focused window, without reading its text."""
    try:
        import ApplicationServices as ax
    except ImportError:
        return None
    if not ax.AXIsProcessTrusted():
        return None
    app = ax.AXUIElementCreateApplication(pid)
    ax.AXUIElementSetMessagingTimeout(app, 0.2)
    panel = _read_ax(ax, app, ax.kAXFocusedWindowAttribute)
    bounds = _ax_bounds(ax, panel)
    if not bounds:
        return None
    matches = [
        item
        for item in windows(panels=True)
        if item["pid"] == pid and all(abs(a - b) <= 1 for a, b in zip(bounds, item["bounds"]))
    ]
    return _recipient(matches[0]) if len(matches) == 1 else None


def _ax_window(ax, app, recipient):
    """Match one visible Quartz window to one Accessibility window in the same process."""
    candidates = []
    for window in _read_ax(ax, app, ax.kAXWindowsAttribute) or ():
        if _read_ax(ax, window, ax.kAXMinimizedAttribute):
            continue
        bounds = _ax_bounds(ax, window)
        if bounds and all(abs(a - b) <= 1 for a, b in zip(bounds, recipient.bounds)):
            candidates.append(window)
    if len(candidates) > 1 and recipient.title:
        # Chrome includes the app suffix in AX titles but omits it in Quartz.
        titles = (recipient.title, recipient.title + " - Google Chrome")
        candidates = [w for w in candidates if _read_ax(ax, w, ax.kAXTitleAttribute) in titles]
    return candidates[0] if len(candidates) == 1 else None


def _address_focused(browser, text):
    """Confirm the omnibox belongs to the pinned browser, even with a popup in front."""
    import ApplicationServices as ax

    if not ax.AXIsProcessTrusted():
        return False
    app = ax.AXUIElementCreateApplication(browser.pid)
    ax.AXUIElementSetMessagingTimeout(app, 0.2)
    owner = _ax_window(ax, app, browser)
    field = _read_ax(ax, app, ax.kAXFocusedUIElementAttribute)
    parent = _read_ax(ax, field, ax.kAXParentAttribute)
    toolbar = _read_ax(ax, parent, ax.kAXParentAttribute)
    return bool(
        owner is not None
        and _read_ax(ax, app, ax.kAXFocusedWindowAttribute) == owner
        and _read_ax(ax, field, ax.kAXWindowAttribute) == owner
        and _read_ax(ax, field, ax.kAXRoleAttribute) == ax.kAXTextFieldRole
        and _read_ax(ax, field, ax.kAXFocusedAttribute)
        and _read_ax(ax, toolbar, ax.kAXRoleAttribute) == ax.kAXToolbarRole
        and (
            _read_ax(ax, field, "AXDOMIdentifier") == "view_1012"
            or _read_ax(ax, field, ax.kAXTitleAttribute) == "Address and search bar"
        )
        and (text is None or _read_ax(ax, field, ax.kAXValueAttribute) == text)
    )


class MacWindow:
    def __init__(self, window_id):
        self.id = window_id
        content = _content()
        target = next((w for w in content.windows() if w.windowID() == window_id), None)
        if target is None:
            raise ValueError("Window unavailable. Run 'python -m nanomage windows' again.")
        self.pid = target.owningApplication().processID()
        self.app = str(target.owningApplication().applicationName())
        self.filter = sc.SCContentFilter.alloc().initWithDesktopIndependentWindow_(target)
        self.bounds = None

    def _bounds(self):
        for item in windows():
            if item["window_id"] == self.id and item["pid"] == self.pid:
                return item["bounds"]
        raise RuntimeError("Selected window is no longer visible")

    def __call__(self):
        with objc.autorelease_pool():
            bounds = self._bounds()
            scale = self.filter.pointPixelScale()
            config = sc.SCStreamConfiguration.alloc().init()
            config.setShowsCursor_(False)
            config.setIgnoreShadowsSingleWindow_(True)
            config.setWidth_(round(bounds[2] * scale))
            config.setHeight_(round(bounds[3] * scale))
            image = _request(
                lambda cb: sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                    self.filter, config, cb
                )
            )
            self.bounds = bounds
            return _rgb(image), dict(
                source="window", window_id=self.id, pid=self.pid, bounds=bounds, app=self.app
            )

    def focused(self):
        front = next(windows(), None)
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return bool(
            front
            and app
            and app.processIdentifier() == self.pid
            and front["window_id"] == self.id
            and front["pid"] == self.pid
            and (self.bounds is None or front["bounds"] == self.bounds)
        )

    def front_window(self):
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        front = next(windows(), None)
        if isinstance(self, ScreenTarget):
            focus = _system_text_focus()
            if focus and (
                not front or front["pid"] != focus[0] or not _same_bounds(focus[1], front["bounds"])
            ):
                # A floating text panel can leave NSWorkspace reporting the app behind it.
                # Do not fall through to that app if the actual owner is ambiguous.
                return _text_panel(focus)
        if app and front and front["pid"] == app.processIdentifier():
            return _recipient(front)
        if app and isinstance(self, ScreenTarget):
            return _focused_panel(app.processIdentifier())

    def input_stamp(self):
        # Hardware counters exclude our PID-directed events. Never read key contents.
        return tuple(
            q.CGEventSourceCounterForEventType(q.kCGEventSourceStateHIDSystemState, kind)
            for kind in (
                q.kCGEventKeyDown,
                q.kCGEventFlagsChanged,
                q.kCGEventLeftMouseDown,
                q.kCGEventRightMouseDown,
                q.kCGEventOtherMouseDown,
                q.kCGEventScrollWheel,
                q.kCGEventMouseMoved,
                q.kCGEventLeftMouseDragged,
                q.kCGEventRightMouseDragged,
            )
        )

    def request_focus(self, recipient, dashboard, *, guard=None):
        # A browser can own several windows on different displays. Raising the
        # application by name alone can leave the dashboard as its key window.
        try:
            import ApplicationServices as ax
        except ImportError:
            return False
        if not ax.AXIsProcessTrusted():
            raise PermissionError("macOS Accessibility access is required for automatic focus")
        app = ax.AXUIElementCreateApplication(recipient.pid)
        ax.AXUIElementSetMessagingTimeout(app, 0.35)
        window = _ax_window(ax, app, recipient)
        if window is None or not any(_recipient(item) == recipient for item in windows()):
            return False
        if self.front_window() != dashboard:
            return False
        if guard:
            guard()
        if ax.AXUIElementPerformAction(window, ax.kAXRaiseAction):
            return False
        if guard:
            guard()
        ax.AXUIElementSetAttributeValue(window, ax.kAXMainAttribute, True)
        if dashboard.pid != recipient.pid:
            if guard:
                guard()
            ax.AXUIElementSetAttributeValue(app, ax.kAXFrontmostAttribute, True)
        return True

    def address_matches(self, browser, text):
        """Recheck Chrome's focused omnibox at the point of keyboard dispatch."""
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(browser.pid)
        if not app:
            return False
        if app.bundleIdentifier() not in ("com.google.Chrome", "com.microsoft.edgemac"):
            return True  # Other supported browsers rely on the video and recipient checks.
        return _address_focused(browser, text)

    def dismiss_address_popup(self, browser, popup, text, guard):
        """Dismiss one confirmed Chrome suggestion list, never a general dialog."""
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(browser.pid)
        if not app or app.bundleIdentifier() not in ("com.google.Chrome", "com.microsoft.edgemac"):
            return False
        require_input(request=False)

        def post(event, *, release=False, characters=0):
            if not release:
                if not _address_focused(browser, text):
                    raise InterruptedError("browser_changed")
                current = self.front_browser()
                if not popup.same_popup(current) or not browser.toolbar_visible_above_popup(
                    self, current
                ):
                    raise InterruptedError("browser_changed")
                guard()
            q.CGEventPostToPid(browser.pid, event)

        dispatch_keyboard({"op": "key", "key": "escape"}, post)
        return True

    def front_browser(self):
        front = self.front_window()
        if front:
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(front.pid)
            if app and app.bundleIdentifier() in _BROWSERS:
                return front

    def browser_at(self, point):
        x, y = point
        for item in windows():
            bx, by, w, h = item["bounds"]
            if bx <= x < bx + w and by <= y < by + h:
                app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
                    item["pid"]
                )
                if app and app.bundleIdentifier() in _BROWSERS:
                    return _recipient(item)
                break

    def launch(self, command):
        args = ["-a", APPS[command["app"]][0]] if command["op"] == "open_app" else [command["url"]]
        try:
            result = subprocess.run(["/usr/bin/open", *args], timeout=5, check=False)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("macOS launch request timed out") from exc
        if result.returncode:
            raise RuntimeError("macOS could not open that application or URL")

    _held_point = None

    def release_mouse(self):
        if self._held_point is not None:
            self._post(
                q.CGEventCreateMouseEvent(
                    None, q.kCGEventLeftMouseUp, self._held_point, q.kCGMouseButtonLeft
                )
            )
            self._held_point = None

    def dispatch(self, command, send):
        require_input(request=False)

        def post(event, *, release=False, characters=0):
            if not release and not self.focused():
                raise InterruptedError("focus_lost")

            def commit():
                if "pid" in command:
                    q.CGEventPostToPid(command["pid"], event)
                else:
                    self._post(event)
                return characters

            send(commit, release=release)

        op = command["op"]
        if op in KEYBOARD:
            dispatch_keyboard(command, post)
            return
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

        if self._held_point is not None:
            if op not in ("move", "mouse_up"):
                raise InterruptedError()
            post(mouse(q.kCGEventLeftMouseDragged, point))
            self._held_point = point
            if op == "mouse_up":
                send(self.release_mouse, release=True)
            return
        if op == "mouse_up":
            raise InterruptedError()
        if op == "mouse_down":
            post(mouse(down, point))
            self._held_point = point
            return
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

    def _post(self, event):
        q.CGEventPostToPid(self.pid, event)


Window = MacWindow


class Screen(ScreenTarget, MacWindow):
    def system_shortcut(self, keys):
        return _system_shortcut(keys)

    def focused_text_control(self, recipient):
        focus = _system_text_focus()
        if focus and focus[0] == recipient.pid and _same_bounds(focus[1], recipient.bounds):
            return focus[2]

    def recipient_name(self, recipient):
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(recipient.pid)
        if app and app.localizedName():
            return str(app.localizedName())[:80]

    def insertion_start(self, control):
        """AX text ranges use UTF-16 offsets, including for a selection being replaced."""
        try:
            import ApplicationServices as ax

            selected = _read_ax(ax, control, ax.kAXSelectedTextRangeAttribute)
            if selected is not None:
                ok, extent = ax.AXValueGetValue(selected, ax.kAXValueCFRangeType, None)
                if ok and extent[0] >= 0:
                    return extent[0]
        except (ImportError, objc.error, OSError, ValueError, TypeError, AttributeError):
            pass

    def check_typed_text(self, recipient, control, start, text):
        """Compare only the inserted range, never returning or logging a field's value."""
        if start is None:
            return "unavailable"
        try:
            import ApplicationServices as ax

            extent = ax.AXValueCreate(ax.kAXValueCFRangeType, (start, len(text.encode("utf-16-le")) // 2))
            # Quartz posting is asynchronous. Allow the target to process the key-up.
            for delay in (0.04, 0.10):
                time.sleep(delay)
                if self.focused_text_control(recipient) != control:
                    return "unavailable"
                error, value = ax.AXUIElementCopyParameterizedAttributeValue(
                    control, ax.kAXStringForRangeParameterizedAttribute, extent, None
                )
                if not error and value == text:
                    return "matched"
            if not error and isinstance(value, str):
                return "mismatch"
        except (ImportError, objc.error, OSError, ValueError, TypeError, AttributeError):
            pass
        return "unavailable"

    def __init__(self, screen_id):
        content = _content()
        super().__init__(screen_id, screens)
        display = next((d for d in content.displays() if d.displayID() == screen_id), None)
        if display is None:
            raise ValueError("Display unavailable for capture")
        self.filter = sc.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])

    def capture(self):
        with objc.autorelease_pool():
            config = sc.SCStreamConfiguration.alloc().init()
            config.setShowsCursor_(False)
            config.setWidth_(q.CGDisplayPixelsWide(self.id))
            config.setHeight_(q.CGDisplayPixelsHigh(self.id))
            image = _request(
                lambda cb: sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                    self.filter, config, cb
                )
            )
            return _rgb(image)

    def dispatch(self, command, send):
        if command["op"] not in KEYBOARD:
            self.check_point(command)
        elif command.get("system_shortcut"):
            if command["op"] != "hotkey" or not self.system_shortcut(command["keys"]):
                raise InterruptedError("shortcut_unavailable")
        elif not command.get("pid"):
            raise InterruptedError()
        elif command["op"] == "hotkey":
            # A PID-directed event bypasses OS shortcut handling. The screen
            # executor checks the foreground recipient immediately before post.
            command = {k: v for k, v in command.items() if k != "pid"}
        _check_modifiers()
        super().dispatch(command, send)

    def _post(self, event):
        q.CGEventPost(q.kCGHIDEventTap, event)
