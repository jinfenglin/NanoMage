"""Native, single-window target for the NanoMage latency benchmark."""

import sys
import time
from contextlib import ExitStack

import AppKit as ui
import objc
import Quartz

from .events import Timeline
from .latency import GridTest
from .macos import MacWindow
from .grid_common import WIDTH, HEIGHT, INK, cell_rect, draw_grid, run_trials


def color(rgb):
    return ui.NSColor.colorWithSRGBRed_green_blue_alpha_(
        (rgb >> 16) / 255, (rgb >> 8 & 255) / 255, (rgb & 255) / 255, 1
    )


def box(x, y, w, h, radius, rgb):
    color(rgb).setFill()
    ui.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        ((x, y), (w, h)), radius, radius
    ).fill()


def label(text, x, y, size=14, ink=INK, weight=None):
    weight = {"bold": ui.NSFontWeightBold, "semibold": ui.NSFontWeightSemibold}.get(
        weight, ui.NSFontWeightMedium
    )
    ui.NSString.stringWithString_(text).drawAtPoint_withAttributes_(
        (x, y),
        {
            ui.NSForegroundColorAttributeName: color(ink),
            ui.NSFontAttributeName: ui.NSFont.systemFontOfSize_weight_(size, weight),
        },
    )


class LatencyGrid(ui.NSView):
    def isFlipped(self):
        return True

    def acceptsFirstMouse_(self, event):
        return True

    def mouseDown_(self, event):
        if self.automatic:
            self.cancelled = True  # User takeover during a model run.
            return
        # Don't apply queued presses from the previous target to the new one.
        if event.timestamp() < self.shown_uptime or self.click is not None:
            return
        self.click = self.score_point(self.convertPoint_fromView_(event.locationInWindow(), None))

    @objc.python_method
    def score_point(self, point):
        now = self.timeline.elapsed()
        for i in range(self.test.size**2):
            if ui.NSPointInRect(point, cell_rect(i, self.test.size)):
                return now, i
        return now, None

    def drawRect_(self, rect):
        draw_grid(self.test, self.automatic, box, label)


class GridWindow(MacWindow):
    """Capture the real window. Deliver clicks to its view only, never to the OS."""

    def __init__(self, view):
        self.view = view
        self.click = None
        super().__init__(view.window().windowNumber())

    def focused(self):
        return self.view.window().isVisible() and not self.view.window().isMiniaturized()

    def dispatch(self, command, send):
        if command["op"] != "click":
            raise InterruptedError()
        left, top, _, height = self.bounds
        x, y = command["point"]
        point = self.view.convertPoint_fromView_((x - left, height - (y - top)), None)

        def deliver():
            self.click = self.view.score_point(point)

        send(deliver)


def run_grid(args):
    test = GridTest(args.size, args.trials, args.timeout, args.seed)
    with ExitStack() as stack:
        if args.output and args.output.exists():
            raise ValueError(f"Choose a new results path. {args.output} already exists.")
        timeline = stack.enter_context(Timeline())
        app = ui.NSApplication.sharedApplication()
        app.setActivationPolicy_(ui.NSApplicationActivationPolicyAccessory)
        app.finishLaunching()
        frame = ((0, 0), (WIDTH, HEIGHT))
        win = ui.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            frame,
            ui.NSWindowStyleMaskTitled | ui.NSWindowStyleMaskClosable,
            ui.NSBackingStoreBuffered,
            False,
        )
        win.setReleasedWhenClosed_(False)
        stack.callback(win.close)
        win.setTitle_("NanoMage · Click latency")
        view = LatencyGrid.alloc().initWithFrame_(frame)
        view.test, view.timeline = test, timeline
        view.automatic, view.cancelled, view.click = args.mage, False, None
        view.shown_uptime = 0
        win.setContentView_(view)
        win.center()
        win.makeKeyAndOrderFront_(None)
        app.activateIgnoringOtherApps_(True)

        def pump(delay=0):
            with objc.autorelease_pool():
                until = ui.NSDate.dateWithTimeIntervalSinceNow_(delay)
                while event := app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                    ui.NSEventMaskAny, until, ui.NSDefaultRunLoopMode, True
                ):
                    if event.type() == ui.NSEventTypeKeyDown and event.keyCode() == 53:
                        raise KeyboardInterrupt
                    app.sendEvent_(event)
                    if view.click is not None:
                        break
                    until = ui.NSDate.distantPast()
                app.updateWindows()
                if view.cancelled or not win.isVisible():
                    raise KeyboardInterrupt

        def draw():
            view.setNeedsDisplay_(True)
            win.display()
            view.displayIfNeeded()
            Quartz.CATransaction.flush()
            view.shown_uptime = ui.NSProcessInfo.processInfo().systemUptime()

        print(
            f"Grid window {win.windowNumber()} · seed {test.seed} · Esc to stop",
            file=sys.stderr,
            flush=True,
        )
        if args.mage:
            # Let AppKit publish the window before ScreenCaptureKit enumerates it.
            settled = time.monotonic() + 0.6
            while time.monotonic() < settled:
                pump(0.02)
            window = GridWindow(view)
        else:
            window = None
        run_trials(args, test, timeline, view, draw, pump, window)
