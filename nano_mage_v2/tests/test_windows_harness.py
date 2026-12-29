"""Intercept all OS input. The opt-in tests use only a private Win32 form."""

import ctypes as c
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from harness import Harness, windows_harness
from harness.focus import TextState
from harness import windows as w

CLICK = dict(op="click", x=0.5, y=0.5)
TYPE = dict(op="type", text="a😀")
RETURN = dict(op="key", key="return")


class WindowsTests(unittest.TestCase):
    def setUp(self):
        self.lib = lib = Mock()
        self.enterContext(patch.object(w.win, "api", return_value=lib))
        self.identity = self.enterContext(patch.object(w.native, "_identity", return_value=(12, 8, "Form")))
        self.bounds = self.enterContext(patch.object(w.native, "_bounds", return_value=[-800, 10, 401, 201]))
        self.enterContext(patch.object(w.fields, "editable", return_value=True))
        self.field = self.enterContext(patch.object(w.fields, "focused", return_value=27))
        lib.GetForegroundWindow.return_value = 17
        lib.GetAsyncKeyState.return_value = 0
        lib.WindowFromPoint.return_value = 27
        lib.GetAncestor.return_value = 17
        self.cursor = None
        self.events = []
        self.value = ""

        def move(x, y):
            self.cursor = (x, y)
            return 1

        def position(ptr):
            ptr._obj.x, ptr._obj.y = self.cursor
            return 1

        def post(count, ptr, size):
            self.assertEqual(size, c.sizeof(w.win.Input))
            batch = c.cast(ptr, c.POINTER(w.win.Input))
            text = bytearray()
            for i in range(count):
                event = batch[i]
                if event.type:
                    key = event.payload.key
                    self.events.append((key.vk, key.scan, key.flags))
                    if key.flags == 4:
                        text.extend(key.scan.to_bytes(2, "little"))
                else:
                    mouse = event.payload.mouse
                    self.events.append((mouse.flags, mouse.data))
            self.value += text.decode("utf-16-le")
            return count

        lib.SetCursorPos.side_effect = move
        lib.GetCursorPos.side_effect = position
        lib.SendInput.side_effect = post
        self.adapter = w.Windows(window=17)
        self.adapter.contains = lambda field, point: field == 27 and point == (-600, 110)
        self.adapter.read = lambda field: TextState(self.value, (0, 0))
        self.queue = self.enterContext(Harness(self.adapter, execute=True, allow_keyboard=True))

    def test_preview_and_keyboard_opt_in(self):
        with Harness(self.adapter) as queue:
            queue.submit_many([CLICK, TYPE])
            self.assertEqual([r.status for r in queue.run()], ["preview", "preview"])
        with Harness(self.adapter, execute=True) as queue:
            queue.submit(TYPE)
            self.assertEqual(queue.step().reason, "keyboard_disabled")
        self.lib.SendInput.assert_not_called()
        self.lib.SetCursorPos.assert_not_called()

    def test_target_and_occlusion_checks(self):
        self.lib.GetAncestor.return_value = 99
        self.queue.submit(CLICK)
        self.assertEqual(self.queue.step().reason, "focus_lost")
        self.lib.GetAncestor.return_value = 17
        self.bounds.return_value[0] += 1
        self.queue.resume()
        self.queue.submit(CLICK)
        self.assertEqual(self.queue.step().status, "blocked")
        self.bounds.return_value[0] -= 1
        self.identity.return_value = (13, 8, "Form")
        self.queue.resume()
        self.queue.submit(CLICK)
        self.assertEqual(self.queue.step().status, "blocked")
        self.assertIsNone(self.cursor)
        self.assertFalse(self.events)

    def test_interrupted_drag_releases(self):
        self.lib.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk == 27 and self.events else 0
        self.queue.submit(dict(CLICK, op="drag", to_x=1, to_y=1))
        result = self.queue.step()
        self.assertEqual((result.status, result.reason), ("partial", "escape_pressed"))
        self.assertEqual(self.events, [(2, 0), (4, 0)])

    def test_mouse_and_wheels(self):
        self.queue.submit_many([dict(CLICK, button="right"), dict(CLICK, op="scroll", dx=2, dy=1)])
        self.assertEqual([r.status for r in self.queue.run()], ["dispatched"] * 2)
        self.assertEqual(self.cursor, (-600, 110))
        self.assertEqual(self.events, [(8, 0), (16, 0), (0x800, 2**32 - 120), (0x1000, 240)])

    def test_click_unicode_verify_and_return(self):
        self.queue.submit_many([CLICK, TYPE, RETURN])
        click, edit, submit = self.queue.run()
        self.assertTrue(edit.verified)
        self.assertEqual(edit.characters_sent, 2)
        self.assertEqual(self.value, TYPE["text"])
        self.assertNotIn(self.value, repr(edit))
        self.assertEqual(submit.recipient, click.target)
        self.assertEqual(self.events[-2:], [(13, 0, 0), (13, 0, 2)])

    def test_unconfirmed_field_and_held_modifier(self):
        self.adapter.read = lambda field: None
        self.queue.submit(TYPE)
        self.assertEqual(self.queue.step().reason, "text_unverifiable")
        self.queue.resume()
        self.lib.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk == 17 else 0
        self.queue.submit(RETURN)
        self.assertEqual(self.queue.step().reason, "modifier_held")
        self.assertFalse(self.events)

    def test_changed_edit_blocks_return(self):
        self.queue.submit_many([TYPE, RETURN])
        self.assertTrue(self.queue.step().verified)
        self.value = "changed"
        self.assertEqual(self.queue.step().reason, "text_changed")
        self.assertEqual(len(self.events), 6)

    def test_changed_focus_blocks_shortcut(self):
        self.queue.submit(dict(op="hotkey", keys="ctrl+shift+t"))
        self.lib.GetForegroundWindow.return_value = 18
        self.assertEqual(self.queue.step().status, "blocked")
        self.assertFalse(self.events)

    def test_cancel_after_one_character(self):
        def current():
            if self.value:
                self.queue.cancel()
            return True

        self.queue.submit(TYPE, is_current=current)
        result = self.queue.step()
        self.assertEqual((result.status, result.reason), ("partial", "cancelled"))
        self.assertEqual(result.characters_sent, 1)
        self.assertEqual(self.value, "a")

    def test_overlay_clears_and_closes(self):
        screen = dict(id=5, name="Second", bounds=[0, 0, 800, 600])
        with patch.object(w.native, "screens", return_value=[screen]), patch.object(
            w, "Overlay"
        ) as overlay, Harness(w.Windows(screen=5), execute=True) as queue:
            queue.submit_many([dict(op="caption", text="Hello"), dict(op="clear")])
            self.assertEqual([r.status for r in queue.run()], ["dispatched"] * 2)
            self.assertEqual(overlay.return_value.show.call_count, 2)
        overlay.return_value.close.assert_called_once()
        self.assertFalse(self.events)

    def test_hotkey_batch(self):
        self.queue.submit(dict(op="hotkey", keys="ctrl+shift+t"))
        self.assertEqual(self.queue.step().status, "dispatched")
        self.assertEqual([e[0] for e in self.events], [17, 16, 84, 84, 16, 17])
        self.assertEqual(self.lib.SendInput.call_count, 1)

    def test_screen_keyboard_scope_and_display_change(self):
        screen = dict(id=5, name="Second", bounds=[0, 0, 800, 600])
        with patch.object(w.native, "screens", return_value=[screen]), Harness(
            w.Windows(screen=5), execute=True, allow_keyboard=True
        ) as queue:
            queue.submit(RETURN)
            self.assertEqual(queue.step().reason, "outside_display")
            queue.resume()
            screen["bounds"] = [1, 0, 800, 600]
            queue.submit(CLICK)
            self.assertEqual(queue.step().reason, "target_changed")
        self.assertFalse(self.events)


@unittest.skipUnless(
    sys.platform == "win32" and os.getenv("NANOMAGE_QUEUE_DEMO") == "1", "opt-in Win32 form"
)
class NativeTests(unittest.TestCase):
    def test_native_recipient_and_unicode_input(self):
        from harness.windows_demo import Demo

        demo = Demo()
        self.addCleanup(demo.close)
        demo.u.SetFocus(demo.field)

        def deliver(count, batch, size):
            # Route the actual UTF-16 packets only to this test's edit control.
            for event in batch:
                self.assertEqual(event.type, 1)
                key = event.payload.key
                if key.flags == 4:
                    demo.u.SendMessageW(demo.field, 0x102, key.scan, None)  # WM_CHAR
            return count

        with patch.object(w.win.api(), "SendInput", side_effect=deliver), windows_harness(
            window=demo.window, execute=True, allow_keyboard=True
        ) as queue:
            queue.submit(TYPE)
            result = queue.step()
            self.assertTrue(result.verified, result)
            self.assertEqual(demo.read(demo.field), TextState(TYPE["text"], (3, 0)))
            self.assertEqual(result.recipient.id, demo.window)

    def test_native_field_selection_and_snapshot(self):
        from harness.windows_demo import Demo
        from PIL import Image

        demo = Demo()
        with patch.object(w.win.api(), "SendInput", side_effect=AssertionError), Harness(
            demo, execute=True, allow_keyboard=True
        ) as queue:
            queue.submit_many([dict(op="click", x=0.35, y=0.38), TYPE])
            self.assertTrue(queue.run()[-1].verified)
            self.assertEqual(demo.read(demo.field), TextState("a😀", (3, 0)))
            demo.u.SendMessageW(demo.field, 0xB1, 1, 3)  # EM_SETSEL
            queue.submit(dict(op="type", text="b"))
            self.assertTrue(queue.step().verified)
            self.assertEqual(demo.read(demo.field), TextState("ab", (2, 0)))
            demo.u.SendMessageW(demo.field, 0xCC, ord("*"), None)  # EM_SETPASSWORDCHAR
            with self.assertRaisesRegex(InterruptedError, "secure_field"):
                demo.read(demo.field)
            demo.u.SendMessageW(demo.field, 0xCC, 0, None)
            with windows_harness(window=demo.window) as preview:
                preview.submit(CLICK)
                self.assertEqual(preview.step().status, "preview")
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "form.png"
                demo.snapshot(path)
                with Image.open(path) as image:
                    self.assertEqual(image.size, (600, 300))
                    self.assertNotEqual(image.getextrema()[0][0], image.getextrema()[0][1])
                with self.assertRaises(FileExistsError):
                    demo.snapshot(path)
