"""Win32 adapter contract tests. Only the opt-in smoke test opens a native window."""

import ctypes as c
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from PIL import Image

from nanomage import __main__ as cli, _win32 as win, native, windows
from nanomage.desktop import Desktop
from nanomage.events import Timeline
from nanomage.windows_ui import Canvas, Fixture
from nanomage.grid_common import draw_grid
from nanomage.latency import GridTest


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.hwnd = 0x123456
        self.pid = 413
        self.left = -1200
        self.cursor = (0, 0)
        self.events = []
        self.api = lib = Mock()
        self.enterContext(patch.object(win, "api", return_value=lib))
        lib.callback = lambda fn: fn
        lib.EnumWindows.side_effect = lambda fn, arg: fn(self.hwnd, arg)
        lib.GetAncestor.side_effect = lambda hwnd, kind: hwnd
        lib.GetForegroundWindow.return_value = self.hwnd
        lib.IsIconic.return_value = False
        lib.GetAsyncKeyState.return_value = 0
        lib.WindowFromPoint.return_value = self.hwnd
        lib.IsHungAppWindow.return_value = False

        def owner(hwnd, pid):
            pid._obj.value = self.pid
            return 111

        def name(hwnd, result, limit):
            result.value = "Fixture"
            return 7

        def size(hwnd, rect):
            rect._obj.right, rect._obj.bottom = 100, 80
            return 1

        def origin(hwnd, p):
            p._obj.x, p._obj.y = self.left, 30
            return 1

        def move(x, y):
            self.cursor = (x, y)
            return 1

        def position(p):
            p._obj.x, p._obj.y = self.cursor
            return 1

        def post(count, ptr, size):
            event = ptr._obj
            self.assertEqual(size, c.sizeof(win.Input))
            self.events.append(event.payload.key if event.type else event.payload.mouse)
            return 1

        lib.GetWindowThreadProcessId.side_effect = owner
        lib.GetClassNameW.side_effect = name
        lib.GetClientRect.side_effect = size
        lib.ClientToScreen.side_effect = origin
        lib.SetCursorPos.side_effect = move
        lib.GetCursorPos.side_effect = position
        lib.SendInput.side_effect = post
        self.image = Image.new("RGB", (100, 80))
        self.image.putpixel((9, 5), (100, 20, 30))
        self.capture = self.enterContext(patch.object(win, "capture", return_value=self.image))
        self.window = windows.Window(self.hwnd)
        self.timeline = self.enterContext(Timeline())

    def perform(self, op, **args):
        desktop = Desktop(self.window, self.timeline, execute=True)
        receipt = desktop.perform("a", desktop.observe(), dict(op=op, **args))
        return receipt.meta["status"]

    def test_enumerate_and_capture(self):
        (item,) = windows.windows()
        self.assertEqual(item["pid"], self.pid)
        image, meta = self.window()
        self.capture.assert_called_once_with(self.hwnd, 100, 80)
        self.assertEqual(meta["bounds"], [-1200, 30, 100, 80])
        self.assertEqual(meta["window_id"], self.hwnd)
        self.assertEqual(image.getpixel((9, 5)), (100, 20, 30))
        self.api.IsIconic.return_value = True
        self.assertFalse(self.window.focused())
        self.assertEqual(list(windows.windows()), [])

    def test_cli_dry_run_and_selection(self):
        argv = [
            "nanomage",
            "gui",
            "--window",
            str(self.hwnd),
            "--action",
            '{"op":"click","x":0,"y":1}',
        ]
        with patch.object(sys, "platform", "win32"), patch.object(
            sys, "argv", argv
        ), redirect_stdout(io.StringIO()) as out:
            self.assertIs(native.backend(), windows)
            cli.main()
        result = json.loads(out.getvalue())
        self.assertEqual(result["status"], "dry_run")
        self.assertEqual(result["resolved"]["point"], [-1200, 109])
        self.api.SetCursorPos.assert_not_called()
        self.api.SendInput.assert_not_called()

    def test_unsafe_capture(self):
        self.capture.return_value = Image.new("RGB", (100, 80))
        with self.assertRaisesRegex(RuntimeError, "Blank"):
            self.window()
        self.pid += 1
        with self.assertRaisesRegex(RuntimeError, "different target"):
            self.window()

    def test_moved_or_obscured(self):
        desktop = Desktop(self.window, self.timeline, execute=True)
        frame = desktop.observe()
        self.left += 1
        result = desktop.perform("a", frame, dict(op="click", x=0, y=1))
        self.assertEqual(result.meta["status"], "window_changed")
        self.api.WindowFromPoint.return_value = 321
        self.assertEqual(self.perform("click", x=0, y=1), "interrupted")
        self.api.SetCursorPos.assert_not_called()
        self.api.SendInput.assert_not_called()

    def test_lost_focus_between_move_and_click(self):
        self.api.GetForegroundWindow.side_effect = [self.hwnd, self.hwnd, 999]
        self.assertEqual(self.perform("click", x=0, y=1), "partial")
        self.api.SendInput.assert_not_called()

    def test_escape_blocks_keys(self):
        self.api.GetAsyncKeyState.side_effect = lambda key: 0x8000 if key == 27 else 0
        self.assertEqual(self.perform("key", key="return"), "interrupted")
        self.api.SendInput.assert_not_called()

    def test_mouse_events(self):
        for name in ("click", "right_click", "double_click", "move"):
            self.assertEqual(self.perform(name, x=1, y=0), "dispatched")
        self.assertEqual(self.cursor, (-1101, 30))
        self.assertEqual(self.perform("scroll", x=0, y=1, lines=-2), "dispatched")
        self.assertEqual([e.flags for e in self.events], [2, 4, 8, 16, 2, 4, 2, 4, 0x800])
        self.assertEqual(c.c_int32(self.events[-1].data).value, -240)

    def test_release_on_drag_interrupt(self):
        self.api.WindowFromPoint.side_effect = [self.hwnd, self.hwnd, None]
        self.assertEqual(self.perform("drag", x=0, y=0, to_x=1, to_y=1), "partial")
        self.assertEqual([e.flags for e in self.events], [2, 4])

    def test_keys_and_utf16_pairs(self):
        self.assertEqual(self.perform("key", key="left"), "dispatched")
        self.assertEqual(self.perform("type", text="A😀"), "dispatched")
        self.assertEqual([e.flags for e in self.events], [1, 3, 4, 6, 4, 6, 4, 6])
        self.assertEqual([e.scan for e in self.events[2::2]], [65, 0xD83D, 0xDE00])

    def test_fixture_input_stays_local(self):
        self.window = Fixture(self.hwnd)
        self.window.on_click = Mock()
        self.assertEqual(self.perform("click", x=1, y=1), "dispatched")
        self.window.on_click.assert_called_once_with(99, 79)
        self.api.SetCursorPos.assert_not_called()
        self.api.SendInput.assert_not_called()

    def test_bitmap_and_gdi_cleanup(self):
        self.assertEqual(c.sizeof(win.Input), 40 if c.sizeof(c.c_void_p) == 8 else 28)
        self.assertEqual(c.sizeof(win.BitmapInfo), 40)
        self.assertEqual(c.sizeof(win.Point), 8)
        lib = self.api
        raw = c.create_string_buffer(bytes([30, 20, 10, 0, 5, 6, 7, 0]))

        def bitmap(dc, header, kind, bits, section, offset):
            bits._obj.value = c.addressof(raw)
            self.assertEqual(header._obj.height, -1)
            return 23

        lib.CreateDIBSection.side_effect = bitmap
        lib.SelectObject.return_value = 17
        # Exercise the actual GDI wrapper with memory owned by this test.
        with patch.object(win, "capture", REAL_CAPTURE):
            image = win.capture(self.hwnd, 2, 1)
            self.assertEqual(image.getpixel((0, 0)), (10, 20, 30))
            lib.PrintWindow.assert_called_once_with(
                self.hwnd, lib.CreateCompatibleDC.return_value, 3
            )
            lib.PrintWindow.side_effect = OSError("blocked")
            with self.assertRaises(OSError):
                win.capture(self.hwnd, 2, 1)
        self.assertEqual(lib.DeleteDC.call_count, 2)
        self.assertEqual(lib.DeleteObject.call_count, 2)
        self.assertEqual(lib.SelectObject.call_count, 4)


REAL_CAPTURE = win.capture


class FixtureTests(unittest.TestCase):
    def test_grid_bitmap(self):
        canvas = Canvas(800, 588)
        draw_grid(GridTest(4, 10, 15, 42), True, canvas.box, canvas.label)
        self.assertEqual(canvas.image.getpixel((384, 100)), (103, 246, 178))
        self.assertEqual(canvas.image.getpixel((50, 100)), (37, 44, 56))

    @unittest.skipUnless(
        sys.platform == "win32" and os.getenv("NANOMAGE_TEST_GRID") == "1",
        "requires interactive Windows desktop",
    )
    def test_real_win32_demo(self):
        with native.review_window() as (window, verified), Timeline() as timeline:
            self.assertIn(window.id, [w["window_id"] for w in windows.windows()])
            desktop = Desktop(window, timeline, execute=True)
            for n in range(2):
                self.assertFalse(window.pump())
                frame = desktop.observe()
                self.assertEqual(frame.image().size, (640, 340))
                receipt = desktop.perform(str(n), frame, dict(op="click", x=0.5, y=0.5))
                self.assertEqual(receipt.meta["status"], "dispatched")
            self.assertTrue(verified())


if __name__ == "__main__":
    unittest.main()
