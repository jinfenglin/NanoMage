"""Opt-in native delivery for the voice grid. No browser-supplied desktop points."""

import asyncio
import math
import secrets
import sys
import threading
from typing import NamedTuple

from PIL import Image, ImageChops, ImageStat

from harness import Target
from streams.macos import _call


def locate_board(window, reference):
    """Find the real-mode outline in a browser window capture."""
    # Keep this color in sync with canvas.realMouse in grid.css. The outline is
    # outside the canvas, so it never changes the pixels supplied to Mage-VL.
    mask = None
    for channel, center in zip(window.split(), (0, 192, 139), strict=True):
        band = channel.point([255 if abs(i - center) <= 20 else 0 for i in range(256)])
        mask = band if mask is None else ImageChops.darker(mask, band)
    bounds = mask.getbbox()
    if not bounds:
        raise ValueError("Grid border not visible. Keep the full board in front.")
    x, y, right, bottom = bounds
    w, h = right - x, bottom - y
    if min(w, h) < 20:
        raise ValueError("The grid is too small or clipped. Enlarge the browser window.")
    # Measure the outline rather than assuming a particular browser zoom level.
    sides = []
    for start, delta in (
        ((x, y + h // 2), (1, 0)),
        ((right - 1, y + h // 2), (-1, 0)),
        ((x + w // 2, y), (0, 1)),
        ((x + w // 2, bottom - 1), (0, -1)),
    ):
        for n in range(min(24, w, h)):
            if not mask.getpixel((start[0] + n * delta[0], start[1] + n * delta[1])):
                break
        sides.append(n)
    if min(sides) < 2 or max(sides) - min(sides) > 2:
        raise ValueError("Grid border is obscured or clipped. Show the entire board.")
    for line in (
        (x + 1, y + 1, right - 1, y + 2),
        (x + 1, bottom - 2, right - 1, bottom - 1),
        (x + 1, y + 1, x + 2, bottom - 1),
        (right - 2, y + 1, right - 1, bottom - 1),
    ):
        if mask.crop(line).getextrema() != (255, 255):
            raise ValueError("The full grid border must be visible.")
    left, end, top, base = sides
    rect = (x + left, y + top, right - end, bottom - base)
    width, height = rect[2] - rect[0], rect[3] - rect[1]
    if min(width, height) < 16 or abs(
        width * reference.height - height * reference.width
    ) > 3 * max(reference.size):
        raise ValueError("Grid dimensions changed. Keep the full board visible.")
    observed = window.crop(rect)
    expected = reference.resize(observed.size, Image.Resampling.LANCZOS)
    diff = ImageChops.difference(observed, expected)
    if (
        max(ImageStat.Stat(diff).mean) > 10
        or max(ch.getextrema()[1] for ch in diff.resize((24, 24), Image.Resampling.BOX).split())
        > 85
    ):
        raise ValueError("The visible board differs from the agent's view.")
    return rect


def desktop_point(rect, origin, size, point):
    """Map centers of source pixels into the canvas, excluding its outline."""
    x, y = point
    width, height = size
    if not (0 <= x < width and 0 <= y < height):
        raise InterruptedError("outside_board")
    left, top, right, bottom = rect
    return (
        origin[0] + left + math.floor((x + 0.5) * (right - left) / width),
        origin[1] + top + math.floor((y + 0.5) * (bottom - top) / height),
    )


async def capture_window(owner):
    import AppKit
    import Quartz as q
    import ScreenCaptureKit as sc

    AppKit.NSApplication.sharedApplication()
    content = await _call(
        lambda cb: sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, True, cb
        ),
        "locating the grid window",
    )
    win = next(
        (
            w
            for w in content.windows()
            if w.windowID() == owner.id and w.owningApplication().processID() == owner.pid
        ),
        None,
    )
    if win is None:
        raise InterruptedError("The grid window closed.")
    width, height = owner.bounds[2:]
    config = sc.SCStreamConfiguration.alloc().init()
    config.setShowsCursor_(False)
    config.setIgnoreShadowsSingleWindow_(True)
    config.setWidth_(width)
    config.setHeight_(height)
    config.setColorSpaceName_(q.kCGColorSpaceSRGB)
    target = sc.SCContentFilter.alloc().initWithDesktopIndependentWindow_(win)
    image = await _call(
        lambda cb: sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
            target, config, cb
        ),
        "checking the grid window",
    )
    if (q.CGImageGetWidth(image), q.CGImageGetHeight(image)) != (width, height):
        raise InterruptedError("The grid window changed size.")
    pixels = bytearray(4 * width * height)
    ctx = q.CGBitmapContextCreate(
        pixels,
        width,
        height,
        8,
        width * 4,
        q.CGColorSpaceCreateWithName(q.kCGColorSpaceSRGB),
        q.kCGImageAlphaNoneSkipLast | q.kCGBitmapByteOrder32Big,
    )
    q.CGContextDrawImage(ctx, ((0, 0), (width, height)), image)
    return Image.frombytes("RGB", (width, height), bytes(pixels), "raw", "RGBX")


def front_window(title):
    import AppKit
    from harness.macos import windows

    front = next(windows(), None)
    if not front or front["title"] != title:
        raise InterruptedError("Keep this grid tab in the foreground in Google Chrome.")
    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(front["pid"])
    if not app or app.bundleIdentifier() != "com.google.Chrome":
        raise InterruptedError("Open the real mouse test in Google Chrome.")
    if not app.isActive():
        raise InterruptedError("Chrome is not the active application. Mouse stopped.")
    return Target("window", front["window_id"], tuple(front["bounds"]), front["pid"])


def check_point(owner, xy):
    """Reject another app, sheet, popup or overlay covering the proposed point."""
    import ApplicationServices as ax
    from harness.focus.macos import ax_bounds, read_ax, same_bounds

    system = ax.AXUIElementCreateSystemWide()
    ax.AXUIElementSetMessagingTimeout(system, 0.15)
    error, element = ax.AXUIElementCopyElementAtPosition(system, *xy, None)
    if not error and element:
        error, pid = ax.AXUIElementGetPid(element, None)
        bounds = ax_bounds(read_ax(element, ax.kAXWindowAttribute))
        if not error and pid == owner.pid and bounds and same_bounds(bounds, owner.bounds):
            return
    raise InterruptedError("grid_covered")


class InputStamp(NamedTuple):
    buttons: tuple[int, int, int]
    keys: int
    scrolls: int
    moves: int


def input_stamp():
    import Quartz as q
    from harness.macos import escape_pressed

    state = q.kCGEventSourceStateHIDSystemState
    if escape_pressed():
        raise InterruptedError("Escape pressed.")
    if any(q.CGEventSourceButtonState(state, k) for k in (0, 1, 2)):
        raise InterruptedError("A mouse button is held down.")

    def count(kind):
        return q.CGEventSourceCounterForEventType(state, kind)

    return InputStamp(
        (
            count(q.kCGEventLeftMouseDown),
            count(q.kCGEventRightMouseDown),
            count(q.kCGEventOtherMouseDown),
        ),
        count(q.kCGEventKeyDown),
        count(q.kCGEventScrollWheel),
        count(q.kCGEventMouseMoved),
    )


def cursor_position():
    import Quartz as q

    pos = q.CGEventGetLocation(q.CGEventCreate(None))
    return pos.x, pos.y


class RoundMouse:
    """Only one mouse move and left click, tied to a unique browser round."""

    def __init__(self):
        self.title = "NanoMage grid " + secrets.token_hex(8)
        self.owner = self.stamp = self.rect = None
        self.hover = threading.Event()
        self.closed = False

    async def wait_visible(self):
        """Let the browser publish this round's title before automatic submission."""
        clock = asyncio.get_running_loop().time
        deadline = clock() + 1.25
        while True:
            try:
                self.front()
                return
            except InterruptedError:
                if clock() >= deadline:
                    raise
                await asyncio.sleep(0.04)

    def close(self):
        self.closed = True
        self.hover.set()


class MacMouse(RoundMouse):
    def __init__(self):
        if sys.platform != "darwin":
            raise ValueError("Real mouse requires macOS and Google Chrome.")
        from harness.macos import permissions

        access = permissions()
        missing = []
        if not access["screen_recording"]:
            missing.append("Screen Recording")
        if not access["accessibility"]:
            missing.append("Accessibility")
        if not access["input"] and access["input_pane"] not in missing:
            missing.append(access["input_pane"])
        if missing:
            raise PermissionError(
                f"Allow {access['host']} under {', '.join(missing)} "
                "in macOS Privacy & Security, then restart NanoMage."
            )
        super().__init__()

    def front(self):
        return front_window(self.title)

    def arm(self):
        self.owner = front_window(self.title)
        self.start_position = cursor_position()
        self.stamp = input_stamp()

    def check(self, *, before_capture=False):
        if self.closed or not self.owner or front_window(self.title) != self.owner:
            raise InterruptedError("Grid window moved or lost focus.")
        now = input_stamp()
        if now.buttons != self.stamp.buttons:
            raise InterruptedError("A mouse button was pressed during the round.")
        if now.keys != self.stamp.keys:
            raise InterruptedError("A key was pressed during the round.")
        if now.scrolls != self.stamp.scrolls:
            raise InterruptedError("Scrolling detected during the round.")
        if now.moves != self.stamp.moves:
            # Only tolerate a few tiny movement events during inference. Compare
            # with the command's position once, never a rolling drift allowance.
            if (
                not before_capture
                or not 0 < now.moves - self.stamp.moves <= 3
                or math.dist(self.start_position, cursor_position()) > 3
            ):
                raise InterruptedError("Pointer moved. Keep it still until the grid clicks.")
            self.stamp = now

    async def prepare(self, reference):
        self.check(before_capture=True)
        window = await capture_window(self.owner)
        self.check()
        self.rect = locate_board(window, reference)
        self.size = reference.size

    def dispatch(self, point, send):
        import objc
        from harness.macos import MacOS, screens

        with objc.autorelease_pool():
            self.check()
            xy = desktop_point(self.rect, self.owner.bounds[:2], self.size, point)
            screen = next((s["id"] for s in screens() if _inside(xy, s["bounds"])), None)
            if screen is None:
                raise InterruptedError("outside_display")
            display = MacOS(screen=screen)

            def guarded(post, *, release=False, characters=0, preflight=None):
                def check():
                    if preflight:
                        preflight()
                    check_point(self.owner, xy)
                    self.check()
                    if self.hover.is_set():
                        x, y = cursor_position()
                        if max(abs(x - xy[0]), abs(y - xy[1])) > 1:
                            raise InterruptedError("pointer_moved")

                send(post, release=release, characters=characters, preflight=check)

            # Move the system cursor first. Require Chrome to observe the
            # trusted pointer inside this round's board before posting down.
            self.hover.clear()
            display.dispatch(dict(op="move", point=xy), None, guarded)
            if not self.hover.wait(1.25):
                raise InterruptedError("grid_hover_unconfirmed")
            # Chrome receives system clicks at the confirmed cursor position.
            # The harness always posts mouse-up, even if focus changes on down.
            display.dispatch(dict(op="click", point=xy), None, guarded)

def _inside(point, bounds):
    x, y, w, h = bounds
    return x <= point[0] < x + w and y <= point[1] < y + h


class WindowsMouse(RoundMouse):
    """Pin the Windows adapter to the Chrome or Edge window containing this round."""

    def front(self):
        from harness.windows import native, require_input, win, _owner

        require_input()
        hwnd = win.api().GetForegroundWindow()
        if hwnd:
            owner = _owner(hwnd)
            # Edge inserts a localized tab count before the profile and product
            # name. Match the complete round token at the start of the title.
            if (
                (owner.title == self.title or owner.title.startswith(self.title + " "))
                and native._is_browser(owner.window.pid)
                and native._identity(hwnd)[2] == "Chrome_WidgetWin_1"
            ):
                return owner.window
        raise InterruptedError("Keep this grid tab in the foreground in Chrome or Edge.")

    def _input(self):
        import ctypes as c
        from harness.windows import escape_pressed, win

        lib = win.api()
        if escape_pressed() or any(lib.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4)):
            raise InterruptedError("Escape or a mouse button is held.")
        info = win.LastInputInfo(c.sizeof(win.LastInputInfo))
        cursor = win.Point()
        win.check(lib.GetLastInputInfo(c.byref(info)), "GetLastInputInfo")
        win.check(lib.GetCursorPos(c.byref(cursor)), "GetCursorPos")
        return info.time, (cursor.x, cursor.y)

    def arm(self):
        self.owner = self.front()
        self.stamp = self._input()

    def check(self):
        if self.closed or not self.owner or self.front() != self.owner:
            raise InterruptedError("Grid window moved or lost focus.")
        if self._input() != self.stamp:
            raise InterruptedError("Input detected. Keep the mouse and keyboard still.")

    async def prepare(self, reference):
        from harness.windows import win

        self.check()
        x, y, width, height = self.owner.bounds
        # Compare the visible client, including any occlusion, with the submitted board.
        window = win.capture(None, width, height, origin=(x, y))
        self.check()
        self.rect = locate_board(window, reference)
        self.size = reference.size

    def dispatch(self, point, send):
        from harness.windows import Windows

        self.check()
        xy = desktop_point(self.rect, self.owner.bounds[:2], self.size, point)
        adapter = Windows(window=self.owner.id)
        if adapter.target != self.owner:
            raise InterruptedError("target_changed")
        self.hover.clear()
        moved = False

        def guarded(post, *, release=False):
            nonlocal moved
            if release:
                send(post, release=True)
                return
            # Win32 click sends a move, down and unconditional release. Require
            # a fresh trusted canvas hover between the move and mouse-down.
            if moved and not self.hover.wait(1.25):
                raise InterruptedError("grid_hover_unconfirmed")
            send(post, preflight=self.check)
            if not moved:
                moved = True
                self.stamp = self._input()
                if self.stamp[1] != xy:
                    raise InterruptedError("pointer_moved")

        try:
            command = dict(op="click", point=xy)
            adapter.dispatch(command, adapter.bind(command), guarded)
        finally:
            adapter.close()


Mouse = WindowsMouse if sys.platform == "win32" else MacMouse
