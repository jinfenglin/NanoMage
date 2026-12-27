"""Windows 10/11 desktop adapter. Coordinates are physical client-area pixels."""

import ctypes as c
import ntpath
import os
import time

from . import _win32 as win
from .actions import APPS, DRAW, KEYBOARD, path_points
from .address import Browser
from .desktop import ScreenTarget


def screens():
    require_screen()
    lib = win.api()
    result = []

    @lib.monitor_callback
    def collect(handle, dc, rect, data):
        r = rect.contents
        result.append(
            dict(
                id=int(handle),
                name="Main display" if r.left == r.top == 0 else "Display",
                bounds=[r.left, r.top, r.right - r.left, r.bottom - r.top],
            )
        )
        return 1

    win.check(lib.EnumDisplayMonitors(None, None, collect, 0), "EnumDisplayMonitors")
    return result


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


def _modifiers_pressed():
    return any(win.api().GetAsyncKeyState(vk) & 0x8000 for vk in (16, 17, 18, 91, 92))


def _is_browser(pid):
    lib = win.api()
    handle = lib.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        path = c.create_unicode_buffer(32768)
        size = win.DWORD(len(path))
        if not lib.QueryFullProcessImageNameW(handle, 0, path, c.byref(size)):
            return False
        return ntpath.basename(path.value).lower() in {"chrome.exe", "msedge.exe", "firefox.exe"}
    finally:
        lib.CloseHandle(handle)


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
    **{k: ord(k.upper()) for k in "abcdefghijklmnopqrstuvwxyz0123456789"},
    **{f"f{i}": 111 + i for i in range(1, 13)},
    **dict(zip(";=,-./`[\\]'", (186, 187, 188, 189, 190, 191, 192, 219, 220, 221, 222))),
    "pageup": 33,
    "pagedown": 34,
    "end": 35,
    "home": 36,
    "delete": 46,
    "ctrl": 17,
    "alt": 18,
    "win": 91,
    "shift": 16,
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
        yield vk, 0, int(33 <= vk <= 40 or vk == 46)  # KEYEVENTF_EXTENDEDKEY for arrows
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

    def _recipient(self, hwnd, browser=False):
        lib = win.api()
        if not hwnd or not lib.IsWindowEnabled(hwnd):
            return None
        try:
            pid, _, name = _identity(hwnd)
            if browser and (
                name not in {"Chrome_WidgetWin_1", "MozillaWindowClass"} or not _is_browser(pid)
            ):
                return None
            title = c.create_unicode_buffer(1024)
            lib.GetWindowTextW(hwnd, title, len(title))
            return Browser(hwnd, pid, tuple(_bounds(hwnd)), title.value)
        except (RuntimeError, OSError):
            return None

    def front_window(self):
        return self._recipient(win.api().GetForegroundWindow())

    def input_stamp(self):
        # SendInput may also advance this timestamp. Decline ambiguous recovery.
        info = win.LastInputInfo(c.sizeof(win.LastInputInfo), 0)
        if win.api().GetLastInputInfo(c.byref(info)):
            return info.time

    def request_focus(self, recipient, dashboard, *, guard=None):
        """Respect Windows foreground restrictions. The worker verifies the result."""
        if self._recipient(recipient.window_id) != recipient or self.front_window() != dashboard:
            return False
        if guard:
            guard()
        return bool(win.api().SetForegroundWindow(recipient.window_id))

    def front_browser(self):
        return self._recipient(win.api().GetForegroundWindow(), True)

    def browser_at(self, point):
        lib = win.api()
        return self._recipient(lib.GetAncestor(lib.WindowFromPoint(win.Point(*point)), 2), True)

    def launch(self, command):
        if command["op"] == "open_url":
            os.startfile(command["url"])
            return
        # Resolve only the fixed named apps from Windows or registered App Paths.
        import winreg

        name = APPS[command["app"]][1]
        root = os.environ["SystemRoot"]
        paths = [ntpath.join(root, "System32", name), ntpath.join(root, name)]
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                    hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + name
                ) as key:
                    paths.append(os.path.expandvars(winreg.QueryValueEx(key, None)[0].strip('"')))
            except OSError:
                continue
        for path in paths:
            if (
                ntpath.isabs(path)
                and ntpath.basename(path).lower() == name.lower()
                and os.path.isfile(path)
            ):
                os.startfile(path)
                return
        raise ValueError("Application not installed or missing from Windows App Paths")

    _held_point = None

    def release_mouse(self):
        if self._held_point is not None:
            event = win.Input(0, win.Payload(mouse=win.Mouse(0, 0, 0, 4)))
            win.check(win.api().SendInput(1, c.byref(event), c.sizeof(event)), "SendInput")
            self._held_point = None

    def dispatch(self, command, send):
        """SendInput is global. Recheck the actual recipient inside each commit."""
        lib = win.api()
        op = command["op"]

        def guard(point=None):
            if not self.focused():
                raise InterruptedError("focus_lost")
            if escape_pressed():
                raise InterruptedError("escape_pressed")
            if _modifiers_pressed():
                raise InterruptedError("modifier_held")
            if point is not None and not isinstance(self, ScreenTarget):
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
                if op == "type" and not release:
                    # Count supplementary characters only on their second UTF-16 unit.
                    return int(not 0xD800 <= event.payload.key.scan <= 0xDBFF)

            send(commit, release=release)

        if op == "hotkey":

            def shortcut():
                guard()
                keys = [_KEYS[k] for k in command["keys"]]

                def event(vk, up):
                    flags = int(33 <= vk <= 40 or vk in (46, 91)) | (2 if up else 0)
                    return win.Input(1, win.Payload(key=win.Keyboard(vk, 0, flags)))

                items = [event(v, False) for v in keys] + [event(v, True) for v in reversed(keys)]
                batch = (win.Input * len(items))(*items)
                sent = lib.SendInput(len(items), batch, c.sizeof(win.Input))
                if sent != len(items):
                    held = min(sent, len(items) - sent)
                    for vk in reversed(keys[:held]):
                        lib.SendInput(1, c.byref(event(vk, True)), c.sizeof(win.Input))
                    raise OSError("Windows could not send the complete keyboard shortcut")

            send(shortcut)
            return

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
        if getattr(self, "_held_point", None) is not None:
            if op not in ("move", "mouse_up"):
                raise InterruptedError()
            send(lambda: move(point))
            self._held_point = point
            if op == "mouse_up":
                send(self.release_mouse, release=True)
            return
        if op == "mouse_up" or any(lib.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4)):
            raise InterruptedError()
        send(lambda: move(point))
        if op == "mouse_down":
            post(mouse(2), point=point)
            self._held_point = point
            return
        if op == "move":
            return
        if op == "scroll":
            dx = command.get("dx", 0)
            dy = command["lines"] if "lines" in command else -command["dy"]
            if dy:
                post(mouse(0x0800, dy * 120), point=point)
            if dx:
                post(mouse(0x1000, dx * 120), point=point)
            return
        down, up = {"right_click": (8, 16), "middle_click": (32, 64)}.get(op, (2, 4))
        for _ in range(2 if op == "double_click" else 1):
            post(mouse(down), point=point)
            try:
                if op in DRAW | {"drag"}:
                    for pos in path_points(command):
                        send(lambda: move(pos))
                        time.sleep(0.015 if op == "drag" else 0.005)
            finally:
                post(mouse(up), release=True)


class Screen(ScreenTarget, Window):
    def __init__(self, screen_id):
        super().__init__(screen_id, screens)

    def capture(self):
        x, y, width, height = self.bounds
        return win.capture(None, width, height, origin=(x, y))

    def dispatch(self, command, send):
        if command["op"] not in KEYBOARD:
            self.check_point(command)
        elif not command.get("pid"):
            raise InterruptedError()
        super().dispatch(command, send)
