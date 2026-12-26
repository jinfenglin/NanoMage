"""Windows 10/11 desktop adapter. Coordinates are physical client-area pixels."""

import ctypes as c
import time

from . import _win32 as win


def require_screen():
    # Live capture runs on its own thread. Set the context on every calling thread.
    win.check(win.api().SetThreadDpiAwarenessContext(-4), "per-monitor DPI awareness")


def require_input():
    # SendInput checks desktop and integrity permissions at dispatch.
    require_screen()


def require_microphone():
    # Windows applies user privacy settings when PortAudio opens the stream.
    pass


def escape_pressed():
    return bool(win.api().GetAsyncKeyState(0x1B) & 0x8000)


def _identity(hwnd):
    lib = win.api()
    if (
        not lib.IsWindowVisible(hwnd) or lib.IsIconic(hwnd) or lib.GetAncestor(hwnd, 2) != hwnd
    ):  # GA_ROOT
        raise RuntimeError("Target must be a visible, restored top-level window")
    cloaked = win.DWORD()
    lib.DwmGetWindowAttribute(hwnd, 14, c.byref(cloaked), c.sizeof(cloaked))
    if cloaked.value:
        raise RuntimeError("Target is on an inactive desktop or hidden")
    pid = win.DWORD()
    thread = lib.GetWindowThreadProcessId(hwnd, c.byref(pid))
    name = c.create_unicode_buffer(256)
    if not thread or not pid.value or not lib.GetClassNameW(hwnd, name, len(name)):
        raise RuntimeError("Target is unavailable. Run 'python -m nanomage windows' again.")
    return pid.value, thread, name.value


def _bounds(hwnd):
    lib = win.api()
    rect, origin = win.Rect(), win.Point()
    win.check(lib.GetClientRect(hwnd, c.byref(rect)), "GetClientRect")
    win.check(lib.ClientToScreen(hwnd, c.byref(origin)), "ClientToScreen")
    if rect.right <= 0 or rect.bottom <= 0:
        raise RuntimeError("The target has no visible client area")
    return [origin.x, origin.y, rect.right, rect.bottom]


def windows():
    require_screen()
    lib = win.api()
    ids = []

    @lib.callback
    def collect(hwnd, _):
        ids.append(hwnd)
        return True

    win.check(lib.EnumWindows(collect, 0), "EnumWindows")
    for hwnd in ids:
        try:
            pid, _, name = _identity(hwnd)
            bounds = _bounds(hwnd)
        except (RuntimeError, OSError):
            continue  # Window closed, minimized or moved desktops during enumeration.
        title = c.create_unicode_buffer(1024)
        lib.GetWindowTextW(hwnd, title, len(title))
        yield dict(window_id=hwnd, pid=pid, bounds=bounds, owner=name, title=title.value)


_KEYS = {
    "backspace": 8,
    "tab": 9,
    "return": 13,
    "escape": 27,
    "space": 32,
    "left": 37,
    "up": 38,
    "right": 39,
    "down": 40,
}


def _key_events(command):
    if command["op"] == "key":
        vk = _KEYS[command["key"]]
        yield vk, 0, int(37 <= vk <= 40)  # KEYEVENTF_EXTENDEDKEY for arrows
    else:
        data = command["text"].encode("utf-16-le")
        for i in range(0, len(data), 2):
            yield 0, int.from_bytes(data[i : i + 2], "little"), 4  # KEYEVENTF_UNICODE


class Window:
    def __init__(self, window_id):
        if not 0 < window_id < c.c_size_t(-1).value:
            raise ValueError("Select a positive Windows HWND from 'nanomage windows'")
        require_screen()
        self.id = window_id
        self.identity = _identity(window_id)
        self.pid, _, self.app = self.identity
        self.bounds = None

    def _bounds(self):
        if _identity(self.id) != self.identity:
            raise RuntimeError("The window handle belongs to a different target")
        return _bounds(self.id)

    def __call__(self):
        require_screen()
        bounds = self._bounds()
        image = win.capture(self.id, *bounds[2:])
        if self._bounds() != bounds:
            raise RuntimeError("Window moved during capture. Select a stable target.")
        if image.size != tuple(bounds[2:]) or all(lo == hi for lo, hi in image.getextrema()):
            raise RuntimeError("Blank or invalid PrintWindow capture. Try a different window.")
        self.bounds = bounds
        return image, dict(
            source="window", window_id=self.id, pid=self.pid, bounds=bounds, app=self.app
        )

    def focused(self):
        lib = win.api()
        if lib.GetForegroundWindow() != self.id or not lib.IsWindowEnabled(self.id):
            return False
        try:
            bounds = self._bounds()
            return self.bounds is None or self.bounds == bounds
        except (OSError, RuntimeError):
            return False

    def dispatch(self, command, send):
        """SendInput is global. Recheck the actual recipient inside each commit."""
        lib = win.api()
        op = command["op"]

        def guard(point=None):
            if (
                not self.focused()
                or escape_pressed()
                or any(lib.GetAsyncKeyState(vk) & 0x8000 for vk in (16, 17, 18, 91, 92))
            ):
                raise InterruptedError()
            if point is not None:
                child = lib.WindowFromPoint(win.Point(*point))
                if not child or lib.GetAncestor(child, 2) != self.id:
                    raise InterruptedError()

        def move(point):
            guard(point)
            win.check(lib.SetCursorPos(*point), "SetCursorPos")

        def post(event, *, point=None, release=False):
            def commit():
                if not release:
                    guard(point)
                    if point is not None:
                        pos = win.Point()
                        if not lib.GetCursorPos(c.byref(pos)) or (pos.x, pos.y) != point:
                            raise InterruptedError()
                win.check(lib.SendInput(1, c.byref(event), c.sizeof(event)), "SendInput")

            send(commit, release=release)

        if op in ("key", "type"):
            for vk, unit, flags in _key_events(command):

                def key_event(bits):
                    return win.Input(1, win.Payload(key=win.Keyboard(vk, unit, bits)))

                post(key_event(flags))
                post(key_event(flags | 2), release=True)
            return

        def mouse(flags, data=0):
            return win.Input(0, win.Payload(mouse=win.Mouse(0, 0, data, flags)))

        point = command["point"]
        if any(lib.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4)):
            raise InterruptedError()
        send(lambda: move(point))
        if op == "move":
            return
        if op == "scroll":
            post(mouse(0x0800, command["lines"] * 120), point=point)
            return
        down, up = (8, 16) if op == "right_click" else (2, 4)
        for _ in range(2 if op == "double_click" else 1):
            post(mouse(down), point=point)
            try:
                if op == "drag":
                    for step in range(1, 13):
                        pos = tuple(
                            round(a + (b - a) * step / 12) for a, b in zip(point, command["end"])
                        )
                        send(lambda: move(pos))
                        time.sleep(0.015)
            finally:
                post(mouse(up), release=True)
