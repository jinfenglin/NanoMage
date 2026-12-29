"""Exercise native image conversion and keyboard focus checks without desktop access."""

from importlib.util import find_spec
import sys
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from fast.desktop import DisplayGuard
from streams.macos import DisplayCapture, _call
from fast.loop import ViewMismatch
from harness import Target
from harness.focus import Recipient, TextState


@unittest.skipUnless(
    sys.platform == "darwin" and find_spec("ScreenCaptureKit"),
    "requires macOS and the native harness packages",
)
class GuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.adapter = Mock(target=Target("screen", 4, (0, 0, 2560, 1440)))
        self.front = Recipient(Target("window", 42, (50, 10, 600, 200), 123), "App", object())
        self.adapter.front.return_value = self.front
        self.guard = DisplayGuard(self.adapter)
        self.guard.observe()
        self.guard.capture.filter = object()
        self.adapter.escape_pressed.return_value = False
        self.enterContext(
            patch(
                "harness.macos.screens",
                return_value=[dict(id=4, bounds=self.adapter.target.bounds)],
            )
        )

    def test_only_escape_interrupts_the_pinned_display(self):
        target = self.adapter.target
        self.assertTrue(self.guard.current(target))
        self.adapter.stamp.return_value = (1, 1, 2, 3, 4, 5)
        self.assertTrue(self.guard.current(target))
        self.adapter.stamp.assert_not_called()
        self.adapter.target = Target("screen", 3, target.bounds)
        self.assertFalse(self.guard.current(target))
        self.adapter.target = target
        self.adapter.escape_pressed.return_value = True
        with self.assertRaisesRegex(InterruptedError, "Escape pressed"):
            self.guard.current(target)
        self.adapter.escape_pressed.return_value = False
        self.assertTrue(self.guard.escape_pressed())

    async def test_native_timeout_identifies_the_display_check(self):
        with patch("streams.macos.asyncio.wait_for", side_effect=TimeoutError()):
            with self.assertRaisesRegex(RuntimeError, "macOS.*capturing Display 4"):
                await _call(lambda cb: cb(True, None), "capturing Display 4")

    async def test_native_sample_and_independent_guard_capture(self):
        import Quartz as q

        desktop = Image.new("RGB", (2560, 1440), "#ddeeff")
        draw = ImageDraw.Draw(desktop)
        for y in range(30, 1150, 34):
            draw.text(
                (35, y), "NanoMage testing a shared screen. " * 6, fill="black", font_size=20
            )
        size = (768, 432)
        rgbx = desktop.resize(size, Image.Resampling.BILINEAR).tobytes("raw", "RGBX")
        capture = q.CGImageCreate(
            *size,
            8,
            32,
            size[0] * 4,
            q.CGColorSpaceCreateWithName(q.kCGColorSpaceSRGB),
            q.kCGImageAlphaNoneSkipLast | q.kCGBitmapByteOrder32Big,
            q.CGDataProviderCreateWithCFData(rgbx),
            None,
            False,
            q.kCGRenderingIntentDefault,
        )
        key = dict(op="key", key="return")
        with patch("streams.macos._call", return_value=capture) as request:
            _, shared = await self.guard.capture.sample()
            self.assertEqual(
                shared.tobytes(), desktop.resize(size, Image.Resampling.BILINEAR).tobytes()
            )
            await self.guard.validate(shared, key, self.adapter.target)
            self.assertEqual(request.await_count, 2)
            self.guard.recipient = None
            with self.assertRaisesRegex(InterruptedError, "focus changed"):
                await self.guard.validate(shared, key, self.adapter.target)
            self.guard.observe()
            with self.assertRaisesRegex(ViewMismatch, "Display 4"):
                await self.guard.validate(
                    Image.new("RGB", size, "black"), key, self.adapter.target
                )
            shared.paste("black", (372, 204, 396, 228))
            with self.assertRaisesRegex(ViewMismatch, "pointer target"):
                await self.guard.validate(
                    shared, dict(op="click", x=0.5, y=0.5), self.adapter.target
                )

    async def test_display_id_and_bounds_are_pinned_before_and_after_capture(self):
        original = self.adapter.target
        valid = [dict(id=original.id, bounds=original.bounds)]
        for changed in (
            [dict(id=3, bounds=original.bounds)],
            [dict(id=4, bounds=(-2560, 0, 2560, 1440))],
            [],
        ):
            with patch("harness.macos.screens", side_effect=[valid, changed]), patch(
                "streams.macos._call"
            ):
                with self.assertRaisesRegex(InterruptedError, "display changed"):
                    await self.guard.capture.sample()

    def test_native_size_uses_target_orientation_and_never_upscales(self):
        self.assertEqual(
            DisplayCapture(Target("screen", 3, (-1440, 0, 1440, 2560))).size, (432, 768)
        )
        self.assertEqual(DisplayCapture(Target("screen", 4, (0, 0, 320, 200))).size, (320, 200))

    def test_keyboard_input_stays_in_the_observed_field(self):
        valid = self.guard.keyboard_check(dict(op="type", text="test"), after_edit=False)
        self.assertTrue(valid())
        self.adapter.front.return_value = Recipient(
            self.front.window, self.front.title, object()
        )
        self.assertFalse(valid())
        with self.assertRaisesRegex(InterruptedError, "focus changed"):
            self.guard.keyboard_check(dict(op="type", text="test"), after_edit=False)

    def test_return_requires_the_verified_edit_for_any_application(self):
        self.adapter.last_edit = (self.front, hash("my search query"))
        self.adapter.read.return_value = TextState("my search query", (15, 0))
        submit = dict(op="key", key="return")
        valid = self.guard.keyboard_check(submit, after_edit=True)
        self.assertTrue(valid())
        self.adapter.read.return_value = TextState("other", (5, 0))
        self.assertFalse(valid())
        with self.assertRaisesRegex(InterruptedError, "Return blocked"):
            self.guard.keyboard_check(submit, after_edit=True)
        self.adapter.last_edit = None
        with self.assertRaisesRegex(InterruptedError, "Return blocked"):
            self.guard.keyboard_check(submit, after_edit=True)

    def test_results_panel_can_resize_without_transferring_field_ownership(self):
        self.adapter.last_edit = (self.front, hash("query"))
        self.adapter.read.return_value = TextState("query", (5, 0))
        resized = Target("window", 42, (50, 10, 600, 400), 123)
        self.adapter.front.return_value = Recipient(
            resized, self.front.title, self.front.control
        )
        self.guard.observe(preserve=True)
        check = self.guard.keyboard_check(dict(op="key", key="return"), after_edit=True)
        self.assertTrue(check())
        self.adapter.read.return_value = TextState("changed", (7, 0))
        self.assertFalse(check())
        self.adapter.front.return_value = Recipient(resized, self.front.title, object())
        with self.assertRaisesRegex(InterruptedError, "Focus changed"):
            self.guard.observe(preserve=True)

    def test_recovery_cannot_move_to_another_window(self):
        other = Target("window", 99, self.front.window.bounds, self.front.window.pid)
        self.adapter.front.return_value = Recipient(other, self.front.title, self.front.control)
        with self.assertRaisesRegex(InterruptedError, "Focus changed"):
            self.guard.observe(preserve=True)
