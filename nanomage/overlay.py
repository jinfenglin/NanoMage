"""Click-through annotations on a selected display, scoped to one goal."""

import ctypes as c
import sys
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont


class Overlay:
    def __init__(self, bounds):
        self.bounds = bounds
        self.image = Image.new("RGBA", tuple(bounds[2:]))
        self.handle = None

    def draw(self, command):
        left, top, w, h = self.bounds

        def local(p):
            return (p[0] - left, p[1] - top)

        op = command["op"]
        if op == "clear":
            self.image.paste((0, 0, 0, 0), (0, 0, w, h))
            return
        layer = Image.new("RGBA", (w, h))
        d = ImageDraw.Draw(layer)
        if op in ("marker", "pen"):
            marker = op == "marker"
            d.line(
                [local(p) for p in command["path"]],
                fill=(255, 205, 34, 135) if marker else (255, 68, 90, 255),
                width=22 if marker else 5,
                joint="curve",
            )
        else:
            try:
                font = ImageFont.truetype(
                    (
                        "segoeui.ttf"
                        if sys.platform == "win32"
                        else "/System/Library/Fonts/Supplemental/Arial.ttf"
                    ),
                    22,
                )
            except OSError:
                font = ImageFont.load_default(size=22)
            text = command["text"]
            lines = []
            line = ""
            for char in text:
                if line and d.textlength(line + char, font=font) > w - 52:
                    lines.append(line)
                    line = ""
                line += char
            lines.append(line)
            text = "\n".join(lines)
            _, _, tw, th = d.multiline_textbbox((0, 0), text, font=font, spacing=6)
            x, y = local(command["point"]) if op == "label" else ((w - tw) // 2, h - th - 68)
            x, y = max(12, min(x, w - tw - 12)), max(10, min(y, h - th - 10))
            d.rounded_rectangle(
                (x - 10, y - 7, x + tw + 10, y + th + 8), radius=8, fill=(18, 27, 45, 242)
            )
            d.multiline_text((x, y), text, fill="white", font=font, spacing=6)
        self.image.alpha_composite(layer)

    def show(self, command):
        self.close()
        self.draw(command)
        if command["op"] == "clear":
            return
        if sys.platform == "darwin":
            self._mac()
        elif sys.platform == "win32":
            self._windows()
        else:
            raise RuntimeError("Desktop annotations require macOS or Windows")

    def _mac(self):
        import AppKit as a
        import Quartz as q

        x, y, w, h = self.bounds
        rect = ((x, q.CGDisplayBounds(q.CGMainDisplayID()).size.height - y - h), (w, h))
        panel = a.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect,
            a.NSWindowStyleMaskBorderless | a.NSWindowStyleMaskNonactivatingPanel,
            a.NSBackingStoreBuffered,
            False,
        )
        panel.setReleasedWhenClosed_(False)
        panel.setHidesOnDeactivate_(False)
        panel.setIgnoresMouseEvents_(True)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(a.NSColor.clearColor())
        panel.setHasShadow_(False)
        panel.setLevel_(a.NSFloatingWindowLevel)
        panel.setCollectionBehavior_(
            a.NSWindowCollectionBehaviorCanJoinAllSpaces
            | a.NSWindowCollectionBehaviorFullScreenAuxiliary
        )
        data = BytesIO()
        self.image.save(data, "PNG")
        raw = data.getvalue()
        image = a.NSImage.alloc().initWithData_(a.NSData.dataWithBytes_length_(raw, len(raw)))
        view = a.NSImageView.alloc().initWithFrame_(((0, 0), (w, h)))
        view.setImage_(image)
        panel.setContentView_(view)
        self.handle = panel
        panel.orderFrontRegardless()
        panel.displayIfNeeded()

    def _windows(self):
        from ._win32 import HANDLE, LONG, DWORD, Point, BitmapInfo, api, check

        x, y, w, h = self.bounds
        u = c.WinDLL("user32", use_last_error=True)
        lib = api()
        u.CreateWindowExW.restype = HANDLE
        u.CreateWindowExW.argtypes = [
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
        ]
        u.UpdateLayeredWindow.argtypes = [
            HANDLE,
            HANDLE,
            c.POINTER(Point),
            c.POINTER(Point),
            HANDLE,
            c.POINTER(Point),
            DWORD,
            c.c_void_p,
            DWORD,
        ]
        u.ShowWindow.argtypes = [HANDLE, LONG]
        # Layered, transparent to pointer input, topmost, tool window and no activation.
        hwnd = u.CreateWindowExW(
            0x080800A8, "STATIC", "", 0x80000000, x, y, w, h, None, None, None, None
        )
        check(hwnd, "CreateWindowExW")
        self.handle = hwnd
        dc = lib.CreateCompatibleDC(None)
        bitmap = old = None
        try:
            check(dc, "CreateCompatibleDC")
            info = BitmapInfo(size=c.sizeof(BitmapInfo), width=w, height=-h, planes=1, depth=32)
            pixels = c.c_void_p()
            bitmap = lib.CreateDIBSection(dc, c.byref(info), 0, c.byref(pixels), None, 0)
            check(bitmap, "CreateDIBSection")
            old = lib.SelectObject(dc, bitmap)
            r, g, b, a = self.image.convert("RGBa").split()
            data = Image.merge("RGBA", (b, g, r, a)).tobytes()
            c.memmove(pixels, data, len(data))
            blend = (c.c_ubyte * 4)(0, 0, 255, 1)
            check(
                u.UpdateLayeredWindow(
                    hwnd,
                    None,
                    c.byref(Point(x, y)),
                    c.byref(Point(w, h)),
                    dc,
                    c.byref(Point()),
                    0,
                    c.byref(blend),
                    2,
                ),
                "UpdateLayeredWindow",
            )
            u.ShowWindow(hwnd, 4)
        finally:
            if old:
                lib.SelectObject(dc, old)
            if bitmap:
                lib.DeleteObject(bitmap)
            if dc:
                lib.DeleteDC(dc)

    def close(self):
        if self.handle is None:
            return
        if sys.platform == "darwin":
            self.handle.orderOut_(None)
            self.handle.close()
        elif sys.platform == "win32":
            c.windll.user32.DestroyWindow(c.c_void_p(self.handle))
        self.handle = None
