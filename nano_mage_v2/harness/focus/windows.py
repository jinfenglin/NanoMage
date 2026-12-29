"""Bounded Win32 focus and text queries for standard, non-password edit controls."""

import ctypes as c
from ctypes.wintypes import DWORD, HWND, RECT
from functools import lru_cache

from .verification import TextState


class GuiThreadInfo(c.Structure):
    _fields_ = [
        ("size", DWORD), ("flags", DWORD), ("active", HWND), ("focus", HWND),
        ("capture", HWND), ("menu", HWND), ("move", HWND), ("caret", HWND),
        ("rect", RECT),
    ]


@lru_cache
def api():
    u = c.WinDLL("user32", use_last_error=True)
    u.GetGUIThreadInfo.argtypes = [DWORD, c.POINTER(GuiThreadInfo)]
    u.GetAncestor.argtypes = [HWND, DWORD]
    u.GetAncestor.restype = HWND
    u.GetClassNameW.argtypes = [HWND, c.c_wchar_p, c.c_int]
    u.GetWindowLongW.argtypes = [HWND, c.c_int]
    u.GetWindowRect.argtypes = [HWND, c.POINTER(RECT)]
    u.IsWindowEnabled.argtypes = [HWND]
    u.SendMessageTimeoutW.argtypes = [
        HWND, DWORD, c.c_size_t, c.c_void_p, DWORD, DWORD, c.POINTER(c.c_size_t),
    ]
    u.SendMessageTimeoutW.restype = c.c_ssize_t
    return u


def focused(hwnd):
    u = api()
    info = GuiThreadInfo(c.sizeof(GuiThreadInfo))
    if not u.GetGUIThreadInfo(0, c.byref(info)) or info.active != hwnd or info.menu:
        raise InterruptedError("focus_unconfirmed")
    if not info.focus or u.GetAncestor(info.focus, 2) != hwnd:
        raise InterruptedError("focus_unconfirmed")
    return info.focus


def contains(control, point):
    rect = RECT()
    x, y = point
    return bool(api().GetWindowRect(control, c.byref(rect))) and (
        rect.left <= x < rect.right and rect.top <= y < rect.bottom
    )


def _query(control, message, count=0, buffer=None):
    result = c.c_size_t()
    # SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT. Use only system-marshalled messages.
    if not api().SendMessageTimeoutW(control, message, count, buffer, 0x22, 150, c.byref(result)):
        raise InterruptedError("text_unverifiable")
    return result.value


def editable(control):
    u = api()
    name = c.create_unicode_buffer(64)
    if not u.GetClassNameW(control, name, len(name)) or not u.IsWindowEnabled(control):
        return False
    if name.value.lower() not in {"edit", "richedit20w", "richedit50w", "richeditd2dpt"}:
        return False
    style = u.GetWindowLongW(control, -16)
    if style & 0x20 or _query(control, 0xD2):  # ES_PASSWORD or EM_GETPASSWORDCHAR
        raise InterruptedError("secure_field")
    return bool(style) and not style & 0x800  # ES_READONLY


def read(control):
    if not editable(control):
        return None
    # EM_GETSEL packs two UTF-16 offsets into 16-bit words. Reject overflow,
    # truncated reads and a selection which changed while reading the text.
    length = _query(control, 0x0E)
    if length >= 65535:
        return None
    selection = _query(control, 0xB0)
    buf = c.create_unicode_buffer(length + 2)
    copied = _query(control, 0x0D, len(buf), buf)
    if copied != length or selection != _query(control, 0xB0):
        return None
    start, end = selection & 0xFFFF, selection >> 16
    if 0 <= start <= end <= length:
        return TextState(buf.value, (start, end - start))
