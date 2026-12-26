"""macOS 14+ capture and input adapters, imported only for live Mac sources."""

import time
import threading
from concurrent.futures import Future

import AppKit
import Quartz as q
import ScreenCaptureKit as sc
import objc
from PIL import Image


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


def require_input():
    if not q.CGPreflightPostEventAccess():
        raise PermissionError(
            "Enable the terminal or its host editor in System Settings → Privacy & Security "
            "→ Accessibility, then reopen it. You can run --demo without cross-app input."
        )


def escape_pressed():
    return q.CGEventSourceKeyState(q.kCGEventSourceStateCombinedSessionState, 53)


def windows():
    """Return front-to-back top-level windows in global logical points."""
    options = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
    for item in q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or ():
        if item[q.kCGWindowLayer] != 0:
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


class MacWindow:
    def __init__(self, window_id):
        # A CLI has no NSApplication by default. ScreenCaptureKit's window filter
        # queries the display server and can abort in CGS_REQUIRE_INIT without it.
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Create MacWindow on the main thread before starting capture.")
        AppKit.NSApplication.sharedApplication()
        require_screen()
        self.id = window_id
        content = _request(
            lambda cb: sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                True, True, cb
            )
        )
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

    def dispatch(self, command, send):
        require_input()

        def post(event, *, release=False):
            if not release and not self.focused():
                raise InterruptedError()
            send(lambda: q.CGEventPostToPid(self.pid, event), release=release)

        op = command["op"]
        if op in ("key", "type"):
            codes = {
                "return": 36,
                "tab": 48,
                "space": 49,
                "backspace": 51,
                "escape": 53,
                "left": 123,
                "right": 124,
                "down": 125,
                "up": 126,
            }
            code = codes[command["key"]] if op == "key" else 0
            for char in command.get("text", [None]):
                down, up = [
                    q.CGEventCreateKeyboardEvent(None, code, pressed) for pressed in (True, False)
                ]
                if char is not None:
                    q.CGEventKeyboardSetUnicodeString(
                        down, len(char.encode("utf-16-le")) // 2, char
                    )
                post(down)
                post(up, release=True)
            return

        point = command["point"]
        if op == "scroll":
            event = q.CGEventCreateScrollWheelEvent(
                None, q.kCGScrollEventUnitLine, 1, command["lines"]
            )
            q.CGEventSetLocation(event, point)
            post(event)
            return
        right = op == "right_click"
        button = q.kCGMouseButtonRight if right else q.kCGMouseButtonLeft

        def mouse(kind, pos, count=1):
            event = q.CGEventCreateMouseEvent(None, kind, pos, button)
            q.CGEventSetIntegerValueField(event, q.kCGMouseEventClickState, count)
            return event

        if op == "move":
            post(mouse(q.kCGEventMouseMoved, point, 0))
            return
        down = q.kCGEventRightMouseDown if right else q.kCGEventLeftMouseDown
        up = q.kCGEventRightMouseUp if right else q.kCGEventLeftMouseUp
        for count in range(1, 3 if op == "double_click" else 2):
            post(mouse(down, point, count))
            last = point
            try:
                if op == "drag":
                    for step in range(1, 13):
                        pos = tuple(a + (b - a) * step / 12 for a, b in zip(point, command["end"]))
                        post(mouse(q.kCGEventLeftMouseDragged, pos))
                        last = pos
                        time.sleep(0.015)
            finally:
                post(mouse(up, last, count), release=True)


Window = MacWindow
