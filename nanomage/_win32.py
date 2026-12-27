"""Minimal Win32 bindings. Handles and ULONG_PTR must stay pointer-sized."""

import ctypes as c
import sys
from ctypes import c_int32 as LONG, c_uint32 as DWORD, c_uint16 as WORD, c_void_p as HANDLE
from functools import lru_cache
from types import SimpleNamespace

from PIL import Image


class Point(c.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class Rect(c.Structure):
    _fields_ = [(name, LONG) for name in ("left", "top", "right", "bottom")]


class LastInputInfo(c.Structure):
    _fields_ = [("size", DWORD), ("time", DWORD)]


class BitmapInfo(c.Structure):
    # BITMAPINFOHEADER for an uncompressed top-down 32-bit image, no palette.
    _fields_ = [
        ("size", DWORD),
        ("width", LONG),
        ("height", LONG),
        ("planes", WORD),
        ("depth", WORD),
        ("compression", DWORD),
        ("image_size", DWORD),
        ("xppm", LONG),
        ("yppm", LONG),
        ("used", DWORD),
        ("important", DWORD),
    ]


class Mouse(c.Structure):
    _fields_ = [
        ("dx", LONG),
        ("dy", LONG),
        ("data", DWORD),
        ("flags", DWORD),
        ("time", DWORD),
        ("extra", c.c_size_t),
    ]


class Keyboard(c.Structure):
    _fields_ = [
        ("vk", WORD),
        ("scan", WORD),
        ("flags", DWORD),
        ("time", DWORD),
        ("extra", c.c_size_t),
    ]


class Payload(c.Union):
    _fields_ = [("mouse", Mouse), ("key", Keyboard)]


class Input(c.Structure):
    _fields_ = [("type", DWORD), ("payload", Payload)]


@lru_cache(maxsize=1)
def api():
    if sys.platform != "win32":
        raise RuntimeError("Win32 APIs require Windows")
    u = c.WinDLL("user32", use_last_error=True)
    g = c.WinDLL("gdi32", use_last_error=True)
    dwm = c.WinDLL("dwmapi", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    callback = c.WINFUNCTYPE(LONG, HANDLE, c.c_ssize_t)
    lib = SimpleNamespace(callback=callback)
    lib.monitor_callback = c.WINFUNCTYPE(LONG, HANDLE, HANDLE, c.POINTER(Rect), c.c_ssize_t)

    def bind(dll, name, result, *args):
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, result
        setattr(lib, name, fn)

    bind(kernel, "OpenProcess", HANDLE, DWORD, LONG, DWORD)
    bind(kernel, "QueryFullProcessImageNameW", LONG, HANDLE, DWORD, c.c_wchar_p, c.POINTER(DWORD))
    bind(kernel, "CloseHandle", LONG, HANDLE)
    bind(u, "SetThreadDpiAwarenessContext", HANDLE, HANDLE)
    bind(u, "EnumWindows", LONG, callback, c.c_ssize_t)
    bind(u, "EnumDisplayMonitors", LONG, HANDLE, c.POINTER(Rect), lib.monitor_callback, c.c_ssize_t)
    bind(u, "GetDC", HANDLE, HANDLE)
    bind(u, "ReleaseDC", LONG, HANDLE, HANDLE)
    bind(g, "BitBlt", LONG, HANDLE, LONG, LONG, LONG, LONG, HANDLE, LONG, LONG, DWORD)
    bind(u, "GetWindowThreadProcessId", DWORD, HANDLE, c.POINTER(DWORD))
    bind(u, "GetAncestor", HANDLE, HANDLE, DWORD)
    bind(u, "GetClassNameW", LONG, HANDLE, c.c_wchar_p, LONG)
    bind(u, "GetWindowTextW", LONG, HANDLE, c.c_wchar_p, LONG)
    bind(u, "GetClientRect", LONG, HANDLE, c.POINTER(Rect))
    bind(u, "ClientToScreen", LONG, HANDLE, c.POINTER(Point))
    for name in ("IsWindowVisible", "IsIconic", "IsHungAppWindow", "IsWindowEnabled"):
        bind(u, name, LONG, HANDLE)
    bind(dwm, "DwmGetWindowAttribute", LONG, HANDLE, DWORD, c.POINTER(DWORD), DWORD)
    bind(u, "GetForegroundWindow", HANDLE)
    bind(u, "GetLastInputInfo", LONG, c.POINTER(LastInputInfo))
    bind(u, "SetForegroundWindow", LONG, HANDLE)
    bind(u, "GetAsyncKeyState", c.c_short, LONG)
    bind(u, "WindowFromPoint", HANDLE, Point)
    bind(u, "SetCursorPos", LONG, LONG, LONG)
    bind(u, "GetCursorPos", LONG, c.POINTER(Point))
    bind(u, "SendInput", DWORD, DWORD, c.POINTER(Input), LONG)
    bind(u, "PrintWindow", LONG, HANDLE, HANDLE, DWORD)
    bind(g, "CreateCompatibleDC", HANDLE, HANDLE)
    bind(
        g,
        "CreateDIBSection",
        HANDLE,
        HANDLE,
        c.POINTER(BitmapInfo),
        DWORD,
        c.POINTER(HANDLE),
        HANDLE,
        DWORD,
    )
    bind(g, "SelectObject", HANDLE, HANDLE, HANDLE)
    bind(g, "GdiFlush", LONG)
    bind(g, "DeleteObject", LONG, HANDLE)
    bind(g, "DeleteDC", LONG, HANDLE)
    return lib


def check(result, operation):
    if not result:
        raise OSError(f"Windows {operation} failed (error {c.get_last_error()})")
    return result


def capture(hwnd, width, height, *, origin=None):
    """Use PrintWindow for a window, or BitBlt for one explicit monitor rectangle."""
    lib = api()
    if origin is None and lib.IsHungAppWindow(hwnd):
        raise RuntimeError("The selected window is not responding")
    dc = check(lib.CreateCompatibleDC(None), "CreateCompatibleDC")
    bitmap = previous = None
    try:
        pixels = HANDLE()
        header = BitmapInfo(c.sizeof(BitmapInfo), width, -height, 1, 32)
        bitmap = check(
            lib.CreateDIBSection(dc, c.byref(header), 0, c.byref(pixels), None, 0),
            "CreateDIBSection",
        )
        previous = check(lib.SelectObject(dc, bitmap), "SelectObject")
        # PW_CLIENTONLY | PW_RENDERFULLCONTENT
        if origin is None:
            check(lib.PrintWindow(hwnd, dc, 3), "PrintWindow")
        else:
            screen = check(lib.GetDC(None), "GetDC")
            try:
                check(lib.BitBlt(dc, 0, 0, width, height, screen, *origin, 0x40CC0020), "BitBlt")
            finally:
                lib.ReleaseDC(None, screen)
        check(lib.GdiFlush(), "GdiFlush")
        data = c.string_at(pixels, width * height * 4)
        return Image.frombytes("RGB", (width, height), data, "raw", "BGRX")
    finally:
        if previous:
            lib.SelectObject(dc, previous)
        if bitmap:
            lib.DeleteObject(bitmap)
        lib.DeleteDC(dc)
