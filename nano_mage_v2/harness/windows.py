"""Windows 10/11 queue adapter using the repository's Win32 input implementation."""

import ctypes as c
from pathlib import Path
import sys
import threading

from .actions import KEYBOARD, OVERLAY
from .core import Target
from .focus import FocusManager, Recipient, windows as fields

# python -m harness runs from nano_mage_v2, one level below the v1 package.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
try:
    from nanomage import _win32 as win, windows as native
    from nanomage.overlay import Overlay
finally:
    sys.path.pop(0)

screens = native.screens
windows = native.windows
require_input = native.require_input
escape_pressed = native.escape_pressed


def permissions():
    require_input()
    return dict(platform="Windows", input="checked at dispatch", displays=len(screens()))


def _owner(hwnd):
    lib = win.api()
    try:
        pid, _, _ = native._identity(hwnd)
        bounds = tuple(native._bounds(hwnd))
    except (RuntimeError, OSError):
        raise InterruptedError("focus_unconfirmed") from None
    title = c.create_unicode_buffer(1024)
    lib.GetWindowTextW(hwnd, title, len(title))
    return Recipient(Target("window", hwnd, bounds, pid), title.value)


class Windows:
    def __init__(self, *, screen=None, window=None):
        if (screen is None) == (window is None):
            raise ValueError("Select exactly one screen or window")
        selected = screen if screen is not None else window
        if type(selected) is not int or not 0 < selected < c.c_size_t(-1).value:
            raise ValueError("Select a positive integer ID")
        if screen is not None:
            self.device = native.Screen(screen)
            self.target = Target("screen", screen, tuple(self.device.bounds))
        else:
            self.device = native.Window(window)
            self.device.bounds = self.device._bounds()
            self.target = Target("window", window, tuple(self.device.bounds), self.device.pid)
        self.focus = FocusManager(self)
        self._overlay = None

    def bind(self, command):
        if command["op"] in KEYBOARD | {"click", "double_click"}:
            return self.focus.plan(click=command["op"] not in KEYBOARD)

    def escape_pressed(self):
        return escape_pressed()

    def front(self, typing):
        require_input()
        lib = win.api()
        hwnd = lib.GetForegroundWindow()
        if not hwnd or not lib.IsWindowEnabled(hwnd):
            raise InterruptedError("focus_unconfirmed")
        owner = _owner(hwnd)
        control = fields.focused(hwnd)
        return Recipient(owner.window, owner.title, control)

    def check_target(self, recipient):
        if self.target.kind == "window":
            if recipient.window != self.target:
                raise InterruptedError("focus_lost")
        else:
            x, y, w, h = recipient.window.bounds
            left, top, width, height = self.target.bounds
            if x < left or y < top or x + w > left + width or y + h > top + height:
                raise InterruptedError("outside_display")

    def restore(self, expected, observed, send):
        # SendInput is global. Never pull focus away from a different recipient.
        raise InterruptedError("recipient_changed")

    read = staticmethod(fields.read)
    contains = staticmethod(fields.contains)

    def _guard(self):
        self.focus.guard()
        if not self.device.focused():
            raise InterruptedError("focus_lost" if self.target.kind == "window" else "target_changed")

    def _pin_click(self, ctx, point):
        lib = win.api()
        child = lib.WindowFromPoint(win.Point(*point))
        root = lib.GetAncestor(child, 2) if child else None
        if not root:
            raise InterruptedError("focus_unconfirmed")
        owner = _owner(root)
        if self.target.kind == "window":
            self.check_target(owner)
        if ctx.expected and ctx.expected != owner:
            raise InterruptedError("recipient_changed")
        ctx.point, ctx.expected = point, owner

    def dispatch(self, command, binding, send):
        require_input()
        op = command["op"]
        if op in OVERLAY:
            if self.target.kind != "screen" or threading.current_thread() != threading.main_thread():
                raise InterruptedError("overlay_requires_main_thread_and_screen")
            if self._overlay is None:
                self._overlay = Overlay(self.target.bounds)
            send(lambda: self._overlay.show(command), preflight=self._guard)
            return

        self._guard()
        if op not in KEYBOARD:
            def pointer(post, *, release=False):
                def commit():
                    if not release and binding is not None:
                        self._pin_click(binding, command["point"])
                    post()

                send(commit, release=release)

            self.device.dispatch(command, pointer)
            return

        def dispatch_keyboard(action, progress=None):
            def checked(post, *, release=False, characters=0):
                def commit():
                    # A controller's is_current callback can take time. Recheck
                    # the actual recipient inside the gate, just before input.
                    if not release:
                        self._guard()
                        self.focus.check(binding, typing=op == "type")
                        if op == "type" and not fields.editable(binding.expected.control):
                            raise InterruptedError("text_unverifiable")
                    post()

                send(commit, release=release, characters=characters)

            if op != "type":
                self.device.dispatch(dict(action, pid=binding.window.pid), checked)
                return

            # Commit one Unicode scalar at a time, keeping surrogate pairs together.
            for char in action["text"]:
                checked(lambda: _unicode(char), characters=1)
                if progress:
                    progress(1)

        self.focus.keyboard(command, binding, dispatch_keyboard, send)

    def close(self):
        if self._overlay:
            self._overlay.close()
            self._overlay = None


def _unicode(char):
    if native._modifiers_pressed():
        raise InterruptedError("modifier_held")
    events = [
        win.Input(1, win.Payload(key=win.Keyboard(0, unit, flags | up)))
        for _, unit, flags in native._key_events({"op": "type", "text": char})
        for up in (0, 2)
    ]
    batch = (win.Input * len(events))(*events)
    lib = win.api()
    sent = lib.SendInput(len(events), batch, c.sizeof(win.Input))
    if sent != len(events):
        if sent % 2:
            lib.SendInput(1, c.byref(events[sent]), c.sizeof(win.Input))
        raise InterruptedError("input_incomplete")


Desktop = Windows
