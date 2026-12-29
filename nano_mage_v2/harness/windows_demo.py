"""Disposable Win32 task form. All messages stay inside this process."""

import ctypes as c
from ctypes.wintypes import DWORD, HWND, RECT
import os

from .core import Target
from .focus import FocusManager, Recipient
from .focus.windows import read
from .windows import escape_pressed, require_input, win

TITLE = "NanoMage · Action queue demo"
WIDTH, HEIGHT = 600, 300
EXPECTED = "Verify the NanoMage action queue"


def _user32():
    u = c.WinDLL("user32", use_last_error=True)
    u.CreateWindowExW.argtypes = [
        DWORD, c.c_wchar_p, c.c_wchar_p, DWORD, c.c_int, c.c_int, c.c_int, c.c_int,
        HWND, HWND, HWND, c.c_void_p,
    ]
    u.CreateWindowExW.restype = HWND
    u.AdjustWindowRect.argtypes = [c.POINTER(RECT), DWORD, c.c_int]
    u.ShowWindow.argtypes = [HWND, c.c_int]
    u.UpdateWindow.argtypes = [HWND]
    u.DestroyWindow.argtypes = [HWND]
    u.IsWindowVisible.argtypes = [HWND]
    u.IsWindowEnabled.argtypes = [HWND]
    u.EnableWindow.argtypes = [HWND, c.c_int]
    u.GetWindowTextW.argtypes = [HWND, c.c_wchar_p, c.c_int]
    u.SetWindowTextW.argtypes = [HWND, c.c_wchar_p]
    u.SetFocus.argtypes = [HWND]
    u.SetFocus.restype = u.GetFocus.restype = HWND
    u.ChildWindowFromPoint.argtypes = [HWND, win.Point]
    u.ChildWindowFromPoint.restype = HWND
    u.SendMessageW.argtypes = [HWND, DWORD, c.c_size_t, c.c_void_p]
    u.SendMessageW.restype = c.c_ssize_t
    return u


class Demo:
    escape_pressed = staticmethod(escape_pressed)
    read = staticmethod(read)

    def __init__(self):
        require_input()
        self.u = u = _user32()
        size = RECT(0, 0, WIDTH, HEIGHT)
        style = 0x80C00000  # WS_POPUP | WS_CAPTION
        win.check(u.AdjustWindowRect(c.byref(size), style, 0), "AdjustWindowRect")
        self.window = win.check(u.CreateWindowExW(
            0, "STATIC", TITLE, style, 100, 100, size.right - size.left, size.bottom - size.top,
            None, None, None, None,
        ), "CreateWindowExW")
        self.target = Target("window", self.window, (0, 0, WIDTH, HEIGHT), os.getpid())
        self.focus = FocusManager(self)
        try:
            self._build()
            u.ShowWindow(self.window, 4)  # SW_SHOWNOACTIVATE
            u.UpdateWindow(self.window)
        except BaseException:
            self.close()
            raise

    def _build(self):
        def add(kind, text, x, y, w, h, style=0):
            return win.check(self.u.CreateWindowExW(
                0, kind, text, 0x50000000 | style, x, y, w, h, self.window, None, None, None,
            ), "CreateWindowExW")

        add("STATIC", "NanoMage tasks", 30, 30, 420, 30)
        self.field = add("EDIT", "", 30, 97, 390, 34, 0x00800080)
        self.add = add("BUTTON", "Add task", 434, 94, 140, 40)
        self.item = add("STATIC", "No tasks yet", 30, 204, 390, 32)
        self.done = add("BUTTON", "Complete", 434, 196, 140, 40)
        self.u.EnableWindow(self.done, False)
        self.status = add("STATIC", "No tasks", 30, 260, 390, 30)

    def _text(self, handle):
        buf = c.create_unicode_buffer(512)
        self.u.GetWindowTextW(handle, buf, len(buf))
        return buf.value

    def bind(self, command):
        if command["op"] not in ("click", "type"):
            raise ValueError("The demo accepts click and type only")
        return self.focus.plan(click=command["op"] == "click")

    def front(self, typing):
        field = self.field if self.u.GetFocus() == self.field else None
        if typing and not field:
            raise InterruptedError("text_focus_unconfirmed")
        return Recipient(self.target, TITLE, field)

    def contains(self, control, point):
        return self.u.ChildWindowFromPoint(self.window, win.Point(*point)) == control

    def check_target(self, recipient):
        if not self.u.IsWindowVisible(self.window) or recipient.window != self.target:
            raise InterruptedError("window_closed")

    def restore(self, expected, observed, send):
        if expected.control == self.field:
            send(lambda: self.u.SetFocus(self.field))

    def _activate(self, control):
        u = self.u
        u.SetFocus(control)
        if control == self.add:
            text = self._text(self.field).strip()
            if text:
                u.SetWindowTextW(self.item, text)
                u.SetWindowTextW(self.field, "")
                u.EnableWindow(self.done, True)
                u.SetWindowTextW(self.status, "1 task remaining")
        elif control == self.done:
            u.SetWindowTextW(self.done, "Completed")
            u.EnableWindow(self.done, False)
            u.SetWindowTextW(self.status, "1 task completed")

    def dispatch(self, command, binding, send):
        self.focus.guard()
        if command["op"] == "type":
            def insert(action, progress=None):
                text = action["text"]
                send(
                    lambda: self.u.SendMessageW(self.field, 0xC2, 1, c.c_wchar_p(text)),  # EM_REPLACESEL
                    characters=len(text),
                    preflight=lambda: self.focus.check(binding, typing=True),
                )
                if progress:
                    progress(len(text))

            self.focus.keyboard(command, binding, insert, send)
            return
        hit = self.u.ChildWindowFromPoint(self.window, win.Point(*command["point"]))
        if hit not in (self.field, self.add, self.done) or not self.u.IsWindowEnabled(hit):
            raise InterruptedError("no_enabled_control")
        send(lambda: self._activate(hit))
        if hit == self.field:
            binding.point = command["point"]
            binding.expected = Recipient(self.target, TITLE, hit)

    def verify(self, receipt):
        self.u.UpdateWindow(self.window)
        if receipt.action_id == "A1":
            return self.u.GetFocus() == self.field
        if receipt.action_id == "A2":
            return self._text(self.field) == EXPECTED
        if self._text(self.item) != EXPECTED:
            return False
        if receipt.action_id == "A3":
            return bool(self.u.IsWindowEnabled(self.done)) and not self._text(self.field)
        return (
            receipt.action_id == "A4" and not self.u.IsWindowEnabled(self.done)
            and self._text(self.status) == "1 task completed"
        )

    def snapshot(self, path):
        image = win.capture(self.window, WIDTH, HEIGHT)
        with path.open("xb") as dest:
            image.save(dest, "PNG")

    def close(self):
        if self.window:
            self.u.DestroyWindow(self.window)
            self.window = None
