"""Disposable Win32 windows for the latency grid and two-step demo."""

import ctypes as c
import sys
from contextlib import contextmanager
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from . import _win32 as win
from .events import Timeline
from .grid_common import HEIGHT, INK, WIDTH, cell_rect, draw_grid, run_trials
from .latency import GridTest
from .windows import Window, require_screen


class Canvas:
    def __init__(self, width, height):
        self.image = Image.new("RGB", (width, height), "#101319")
        self.draw = ImageDraw.Draw(self.image)

    def box(self, x, y, w, h, radius, rgb):
        self.draw.rounded_rectangle(
            (x, y, x + max(1, w) - 1, y + max(1, h) - 1), radius, fill=f"#{rgb:06x}"
        )

    def label(self, text, x, y, size=14, ink=INK, weight=None):
        font = _font(size, weight)
        self.draw.text((x, y), text, font=font, fill=f"#{ink:06x}")


@lru_cache
def _font(size, weight):
    try:
        return ImageFont.truetype("segoeuib.ttf" if weight else "segoeui.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


class Fixture(Window):
    """Capture through the regular adapter but never inject OS input."""

    def dispatch(self, command, send):
        if command["op"] != "click":
            raise InterruptedError()
        x, y = command["point"]
        send(lambda: self.on_click(x - self.bounds[0], y - self.bounds[1]))


@contextmanager
def _fixture(title, width, height):
    require_screen()
    from ._win32 import DWORD, HANDLE, LONG, Rect
    from ctypes.wintypes import MSG

    u, g = c.WinDLL("user32", use_last_error=True), c.WinDLL("gdi32", use_last_error=True)
    proc = c.WINFUNCTYPE(c.c_ssize_t, HANDLE, DWORD, c.c_size_t, c.c_ssize_t)

    class WindowClass(c.Structure):
        _fields_ = [
            ("style", DWORD),
            ("proc", proc),
            ("cls_extra", LONG),
            ("wnd_extra", LONG),
            ("instance", HANDLE),
            ("icon", HANDLE),
            ("cursor", HANDLE),
            ("brush", HANDLE),
            ("menu", c.c_wchar_p),
            ("name", c.c_wchar_p),
        ]

    class Paint(c.Structure):
        _fields_ = [
            ("dc", HANDLE),
            ("erase", LONG),
            ("rect", Rect),
            ("restore", LONG),
            ("update", LONG),
            ("reserved", c.c_byte * 32),
        ]

    def bind(fn, result, *args):
        fn.restype, fn.argtypes = result, args

    bind(u.RegisterClassW, win.WORD, c.POINTER(WindowClass))
    bind(u.UnregisterClassW, LONG, c.c_wchar_p, HANDLE)
    bind(u.DefWindowProcW, c.c_ssize_t, HANDLE, DWORD, c.c_size_t, c.c_ssize_t)
    bind(
        u.CreateWindowExW,
        HANDLE,
        DWORD,
        c.c_wchar_p,
        c.c_wchar_p,
        DWORD,
        LONG,
        LONG,
        LONG,
        LONG,
        HANDLE,
        HANDLE,
        HANDLE,
        HANDLE,
    )
    bind(u.AdjustWindowRectExForDpi, LONG, c.POINTER(Rect), DWORD, LONG, DWORD, DWORD)
    bind(u.GetDpiForWindow, DWORD, HANDLE)
    bind(u.SetWindowPos, LONG, HANDLE, HANDLE, LONG, LONG, LONG, LONG, DWORD)
    bind(u.BeginPaint, HANDLE, HANDLE, c.POINTER(Paint))
    bind(u.EndPaint, LONG, HANDLE, c.POINTER(Paint))
    bind(u.InvalidateRect, LONG, HANDLE, c.POINTER(Rect), LONG)
    bind(u.UpdateWindow, LONG, HANDLE)
    bind(u.DestroyWindow, LONG, HANDLE)
    bind(u.LoadCursorW, HANDLE, HANDLE, HANDLE)
    bind(u.PeekMessageW, LONG, c.POINTER(MSG), HANDLE, DWORD, DWORD, DWORD)
    bind(u.DispatchMessageW, c.c_ssize_t, c.POINTER(MSG))
    bind(u.TranslateMessage, LONG, c.POINTER(MSG))
    bind(u.MsgWaitForMultipleObjects, DWORD, DWORD, HANDLE, LONG, DWORD, DWORD)
    bind(
        g.SetDIBitsToDevice,
        LONG,
        HANDLE,
        LONG,
        LONG,
        DWORD,
        DWORD,
        LONG,
        LONG,
        DWORD,
        DWORD,
        c.c_char_p,
        c.POINTER(win.BitmapInfo),
        DWORD,
    )
    dwm = c.WinDLL("dwmapi")
    bind(dwm.DwmFlush, LONG)
    kernel = c.WinDLL("kernel32")
    bind(kernel.GetModuleHandleW, HANDLE, c.c_wchar_p)
    bind(kernel.GetTickCount, DWORD)
    instance = kernel.GetModuleHandleW(None)
    name = "NanoMageFixture"
    stopped = False
    pixels = None
    header = win.BitmapInfo(c.sizeof(win.BitmapInfo), width, -height, 1, 32)

    def paint(dc):
        if pixels:
            g.SetDIBitsToDevice(
                dc, 0, 0, width, height, 0, 0, 0, height, pixels, c.byref(header), 0
            )

    @proc
    def process(hwnd, message, wparam, lparam):
        nonlocal stopped
        if message == 0x10 or (message == 0x100 and wparam == 27):  # close or Escape
            stopped = True
            return 0
        if message == 0xF:  # WM_PAINT
            ps = Paint()
            dc = u.BeginPaint(hwnd, c.byref(ps))
            paint(dc)
            u.EndPaint(hwnd, c.byref(ps))
            return 0
        if message in (0x317, 0x318):  # WM_PRINT or WM_PRINTCLIENT
            paint(wparam)
            return 0
        return u.DefWindowProcW(hwnd, message, wparam, lparam)

    cls = WindowClass(
        proc=process, instance=instance, cursor=u.LoadCursorW(None, 32512), name=name
    )
    win.check(u.RegisterClassW(c.byref(cls)), "RegisterClass")
    hwnd = None
    try:
        rect = Rect(0, 0, width, height)
        style = 0x10C80000  # visible, caption, system menu, fixed size
        hwnd = win.check(
            u.CreateWindowExW(
                0,
                name,
                title,
                style,
                -2147483648,
                -2147483648,
                rect.right - rect.left,
                rect.bottom - rect.top,
                None,
                None,
                instance,
                None,
            ),
            "CreateWindow",
        )
        win.check(
            u.AdjustWindowRectExForDpi(c.byref(rect), style, False, 0, u.GetDpiForWindow(hwnd)),
            "AdjustWindowRectExForDpi",
        )
        win.check(
            u.SetWindowPos(hwnd, None, 0, 0, rect.right - rect.left, rect.bottom - rect.top, 6),
            "SetWindowPos",
        )
        window = Fixture(hwnd)
        window.click = None
        shown = 0

        def present(canvas):
            nonlocal pixels, shown
            pixels = canvas.image.tobytes("raw", "BGRX")
            u.InvalidateRect(hwnd, None, False)
            u.UpdateWindow(hwnd)
            # PrintWindow can otherwise return the previous composited frame.
            if not window.external:
                dwm.DwmFlush()
            shown = kernel.GetTickCount()

        def pump(delay=0):
            if delay:
                u.MsgWaitForMultipleObjects(0, None, False, round(delay * 1000), 0x04FF)
            msg = MSG()
            while u.PeekMessageW(c.byref(msg), hwnd, 0, 0, 1):
                if msg.message == 0x201:  # WM_LBUTTONDOWN
                    if window.external:
                        if win.LONG(msg.time - shown).value < 0:
                            continue
                        window.on_click(
                            c.c_short(msg.lParam).value, c.c_short(msg.lParam >> 16).value
                        )
                        break
                    return True
                u.TranslateMessage(c.byref(msg))
                u.DispatchMessageW(c.byref(msg))
            return stopped

        window.external = False
        window.pump = pump
        window.present = present
        yield window
    finally:
        if hwnd:
            u.DestroyWindow(hwnd)
        u.UnregisterClassW(name, instance)


@contextmanager
def review_window():
    with _fixture("NanoMage · Desktop test", 640, 340) as window:
        stage = 0

        def redraw():
            canvas = Canvas(640, 340)
            canvas.label(
                ("Export complete", "Preview open", "Review complete")[stage], 36, 34, 26
            )
            canvas.box(150, 115, 340, 140, 12, 0x2452A3 if stage < 2 else 0x186040)
            canvas.label(("Open preview", "Mark reviewed", "Reviewed")[stage], 234, 167, 24)
            window.present(canvas)

        def click(x, y):
            nonlocal stage
            if 150 <= x < 490 and 115 <= y < 255 and stage < 2:
                stage += 1
                redraw()

        window.on_click = click
        redraw()
        yield window, lambda: stage == 2


def run_grid(args):
    test = GridTest(args.size, args.trials, args.timeout, args.seed)
    with Timeline() as timeline, _fixture("NanoMage · Click latency", WIDTH, HEIGHT) as window:
        window.external = not args.mage

        def draw():
            canvas = Canvas(WIDTH, HEIGHT)
            draw_grid(test, args.mage, canvas.box, canvas.label)
            window.present(canvas)

        def click(x, y):
            now = timeline.elapsed()
            cell = None
            for i in range(test.size**2):
                (left, top), (w, h) = cell_rect(i, test.size)
                if left <= x < left + w and top <= y < top + h:
                    cell = i
                    break
            window.click = now, cell

        def pump(delay=0):
            if window.pump(delay):
                raise KeyboardInterrupt

        window.on_click = click
        print(
            f"Grid window {window.id} · seed {test.seed} · Esc to stop",
            file=sys.stderr,
            flush=True,
        )
        run_trials(args, test, timeline, window, draw, pump, window)
