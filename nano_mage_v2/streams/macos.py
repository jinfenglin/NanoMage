"""One ScreenCaptureKit source per selected macOS display. No browser video."""

import asyncio
import time

from PIL import Image


async def _call(submit, operation):
    """ScreenCaptureKit may complete on another thread, even after cancellation."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def finish(value, error):
        if future.done():
            return
        if error is not None or value is None:
            future.set_exception(
                RuntimeError(f"macOS failed while {operation}. Check Screen Recording access.")
            )
        else:
            future.set_result(value)

    def completed(value, error):
        try:
            loop.call_soon_threadsafe(finish, value, error)
        except RuntimeError:
            if not loop.is_closed():
                raise

    submit(completed)
    try:
        return await asyncio.wait_for(future, 5)
    except TimeoutError as exc:
        raise RuntimeError(
            f"macOS timed out after 5s while {operation}. "
            "Check Screen Recording access for the host running NanoMage."
        ) from exc


class DisplayCapture:
    """Sample even a static desktop. Serialize regular and pre-dispatch captures."""

    def __init__(self, target):
        if target.kind != "screen":
            raise ValueError("Native capture requires a display target.")
        self.target = target
        width, height = target.bounds[2:]
        scale = min(1, 768 / max(width, height))
        self.size = max(1, round(width * scale)), max(1, round(height * scale))
        self.filter = None
        self.config = None
        self.exclusions = None
        self.excluded_ids = frozenset()
        self.lock = asyncio.Lock()

    def check_display(self):
        from harness.macos import screens

        if not any(
            item["id"] == self.target.id and tuple(item["bounds"]) == self.target.bounds
            for item in screens()
        ):
            raise InterruptedError("The selected display changed. Reconnect to choose a display.")

    async def _configure(self, excluded):
        import AppKit
        import Quartz as q
        import ScreenCaptureKit as sc

        AppKit.NSApplication.sharedApplication()
        content = await _call(
            lambda cb: sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                True, True, cb
            ),
            "listing displays",
        )
        display = next((d for d in content.displays() if d.displayID() == self.target.id), None)
        if display is None:
            raise InterruptedError("The selected display is unavailable.")
        windows = [w for w in content.windows() if w.windowID() in excluded] if excluded else []
        self.filter = sc.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, windows)
        self.excluded_ids = excluded
        cfg = sc.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(self.size[0])
        cfg.setHeight_(self.size[1])
        cfg.setShowsCursor_(False)
        cfg.setColorSpaceName_(q.kCGColorSpaceSRGB)
        self.config = cfg

    async def sample(self):
        import Quartz as q
        import ScreenCaptureKit as sc

        async with self.lock:
            self.check_display()
            # Tabs can change without a new window ID. Rebuild only when the
            # set of visible controller windows changes, including PiP.
            excluded = self.exclusions() if self.exclusions else frozenset()
            if self.filter is None or self.excluded_ids != excluded:
                await self._configure(excluded)
            # A capture already in flight at a command or effect boundary must
            # never count as a later observation, even if its callback is late.
            stamp = time.monotonic()
            capture = await _call(
                lambda cb: sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                    self.filter, self.config, cb
                ),
                f"capturing Display {self.target.id}",
            )
            self.check_display()
            w, h = self.size
            if (q.CGImageGetWidth(capture), q.CGImageGetHeight(capture)) != self.size:
                raise InterruptedError("Native capture dimensions changed. Reconnect the display.")
            pixels = bytearray(4 * w * h)
            ctx = q.CGBitmapContextCreate(
                pixels,
                w,
                h,
                8,
                w * 4,
                q.CGColorSpaceCreateWithName(q.kCGColorSpaceSRGB),
                q.kCGImageAlphaNoneSkipLast | q.kCGBitmapByteOrder32Big,
            )
            q.CGContextDrawImage(ctx, ((0, 0), (w, h)), capture)
            return stamp, Image.frombytes("RGB", self.size, bytes(pixels), "raw", "RGBX")
