"""Disposable native macOS target for testing the desktop loop without another app."""

import time
from contextlib import contextmanager

import AppKit as ui

from .macos import MacWindow, require_screen


class ReviewTask(ui.NSObject):
    def clicked_(self, sender):
        self.stage += 1
        if self.stage == 1:
            self.label.setStringValue_("Preview open")
            sender.setTitle_("Mark reviewed")
        else:
            self.label.setStringValue_("Review complete")
            sender.setTitle_("Reviewed")
            sender.setEnabled_(False)


class DemoWindow(MacWindow):
    """Capture by window ID. Post model clicks only to the owned Cocoa window."""

    def focused(self):
        # In-process events always go to this exact NSWindow, even when another
        # app is active. No system-wide event posting is used by the fixture.
        return self.native.isVisible() and not self.native.isMiniaturized()

    def pump(self):
        app = ui.NSApplication.sharedApplication()
        while event := app.nextEventMatchingMask_untilDate_inMode_dequeue_(
            ui.NSEventMaskAny, ui.NSDate.distantPast(), ui.NSDefaultRunLoopMode, True
        ):
            if event.type() == ui.NSEventTypeKeyDown and event.keyCode() == 53:
                return True
            app.sendEvent_(event)
        app.updateWindows()
        return not self.native.isVisible()

    def dispatch(self, command, send):
        if command["op"] != "click":
            raise InterruptedError()
        x, y = command["point"]
        left, top, _, height = self.bounds
        pos = (x - left, height - (y - top))
        # Cocoa uses a bottom-left origin. Reject title bar and out-of-view clicks.
        if not ui.NSPointInRect(pos, self.native.contentView().bounds()):
            raise InterruptedError()

        def click():
            def event(kind):
                return ui.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                    kind, pos, 0, time.monotonic(), self.id, None, 0, 1, 1.0
                )

            # NSButton tracks until mouse-up inside sendEvent_.
            target = self.native.contentView().hitTest_(pos)
            if not isinstance(target, ui.NSButton):
                raise InterruptedError()
            ui.NSApplication.sharedApplication().postEvent_atStart_(
                event(ui.NSEventTypeLeftMouseUp), True
            )
            target.mouseDown_(event(ui.NSEventTypeLeftMouseDown))

        send(click)


@contextmanager
def review_window():
    app = ui.NSApplication.sharedApplication()
    require_screen()
    app.setActivationPolicy_(ui.NSApplicationActivationPolicyAccessory)
    app.finishLaunching()
    win = ui.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((0, 0), (640, 340)),
        ui.NSWindowStyleMaskTitled | ui.NSWindowStyleMaskClosable,
        ui.NSBackingStoreBuffered,
        False,
    )
    win.setReleasedWhenClosed_(False)
    win.setTitle_("NanoMage · Desktop test")
    win.center()
    task = ReviewTask.alloc().init()
    task.stage = 0
    task.label = ui.NSTextField.labelWithString_("Export complete")
    task.label.setFont_(ui.NSFont.boldSystemFontOfSize_(26))
    task.label.setFrame_(((36, 265), (560, 42)))
    button = ui.NSButton.buttonWithTitle_target_action_("Open preview", task, "clicked:")
    button.setFrame_(((156, 79), (328, 146)))
    button.setBezelStyle_(ui.NSBezelStyleRegularSquare)
    button.setFont_(ui.NSFont.systemFontOfSize_(24))
    button.setFocusRingType_(ui.NSFocusRingTypeNone)
    win.contentView().addSubview_(task.label)
    win.contentView().addSubview_(button)
    try:
        win.makeKeyAndOrderFront_(None)
        app.activateIgnoringOtherApps_(True)
        win.display()
        ui.NSRunLoop.currentRunLoop().runUntilDate_(ui.NSDate.dateWithTimeIntervalSinceNow_(0.35))
        window = DemoWindow(win.windowNumber())
        window.native = win
        # AppKit may relocate the window during activation (especially across displays).
        # Let that settle before pinning the first screenshot to its desktop bounds.
        deadline = time.monotonic() + 5
        bounds = None
        stable_since = time.monotonic()
        while time.monotonic() < deadline:
            if window.pump():
                raise KeyboardInterrupt
            current = window._bounds()
            if current != bounds:
                bounds, stable_since = current, time.monotonic()
            elif time.monotonic() - stable_since >= 1.25:
                break
            time.sleep(0.05)
        yield window, lambda: task.stage == 2
    finally:
        win.close()
