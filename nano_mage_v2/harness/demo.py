"""A native task form. Only controls in this process receive the demo's operations."""

import os
from pathlib import Path

import AppKit as ui

from .core import Target
from .focus import FocusManager, Recipient, TextState
from .macos import escape_pressed

DRAFT = Path(__file__).with_name("examples") / "task.json"
WIDTH, HEIGHT = 600, 300


class TaskSurface(ui.NSView):
    """Paint the content background too, including in offscreen AppKit snapshots."""

    def drawRect_(self, rect):
        ui.NSColor.colorWithSRGBRed_green_blue_alpha_(0.95, 0.96, 0.98, 1).setFill()
        ui.NSRectFill(self.bounds())
        ui.NSColor.whiteColor().setFill()
        ui.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            ((20, 48), (560, 75)), 12, 12
        ).fill()


class TaskForm(ui.NSObject):
    def add_(self, sender):
        self.window.makeFirstResponder_(None)
        text = self.field.stringValue().strip()
        if text:
            self.item.setStringValue_(text)
            self.field.setStringValue_("")
            self.done.setEnabled_(True)
            self.status.setStringValue_("1 task remaining")

    def complete_(self, sender):
        if self.item.stringValue():
            sender.setTitle_("Completed")
            sender.setEnabled_(False)
            self.status.setStringValue_("1 task completed")
            self.status.setTextColor_(
                ui.NSColor.colorWithSRGBRed_green_blue_alpha_(0.05, 0.45, 0.3, 1)
            )


class Demo:
    def __init__(self):
        app = ui.NSApplication.sharedApplication()
        app.setActivationPolicy_(ui.NSApplicationActivationPolicyAccessory)
        app.finishLaunching()
        self.window = win = ui.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (WIDTH, HEIGHT)),
            ui.NSWindowStyleMaskTitled | ui.NSWindowStyleMaskClosable,
            ui.NSBackingStoreBuffered,
            False,
        )
        win.setReleasedWhenClosed_(False)
        win.setTitle_("NanoMage · Action queue demo")
        win.setAppearance_(ui.NSAppearance.appearanceNamed_(ui.NSAppearanceNameAqua))
        win.setContentView_(TaskSurface.alloc().initWithFrame_(((0, 0), (WIDTH, HEIGHT))))
        win.center()
        self.form = form = TaskForm.alloc().init()
        form.window = win

        def add(view, x, y, width, height, size):
            view.setFrame_(((x, HEIGHT - y - height), (width, height)))
            view.setFont_(ui.NSFont.systemFontOfSize_(size))
            win.contentView().addSubview_(view)
            return view

        label = ui.NSTextField.labelWithString_
        button = ui.NSButton.buttonWithTitle_target_action_
        heading = add(label("NanoMage tasks"), 30, 22, 440, 39, 27)
        heading.setFont_(ui.NSFont.boldSystemFontOfSize_(27))
        add(label("Action queue demo"), 31, 58, 320, 22, 14).setTextColor_(
            ui.NSColor.secondaryLabelColor()
        )
        form.field = add(ui.NSTextField.alloc().init(), 30, 97, 390, 34, 17)
        form.field.setPlaceholderString_("Enter a task")
        form.add_button = add(button("Add task", form, "add:"), 434, 94, 140, 40, 15)
        form.item = add(label("No tasks yet"), 35, 203, 390, 32, 18)
        form.done = add(button("Complete", form, "complete:"), 434, 196, 140, 40, 15)
        form.done.setEnabled_(False)
        form.status = add(label("No tasks"), 30, 262, 360, 22, 14)
        form.status.setTextColor_(ui.NSColor.secondaryLabelColor())
        win.makeKeyAndOrderFront_(None)
        win.makeFirstResponder_(None)
        win.display()
        self.focus = FocusManager(self)
        self.target = Target("window", win.windowNumber(), (0, 0, WIDTH, HEIGHT), os.getpid())

    def bind(self, command):
        if command["op"] not in ("click", "type"):
            raise ValueError("The demo accepts click and type only")

        return self.focus.plan(click=command["op"] == "click")

    escape_pressed = staticmethod(escape_pressed)

    def front(self, typing):
        field = self.form.field
        editor = field.currentEditor()
        if editor is None or self.window.firstResponder() != editor:
            if typing:
                raise InterruptedError("text_focus_unconfirmed")
            field = None
        return Recipient(self.target, self.window.title(), field)

    def check_target(self, recipient):
        if not self.window.isVisible() or recipient.window != self.target:
            raise InterruptedError("window_closed")

    def contains(self, control, point):
        x, y = point
        return ui.NSPointInRect((x, HEIGHT - 1 - y), control.frame())

    def read(self, control):
        editor = control.currentEditor()
        if editor is not None:
            return TextState(str(editor.string()), tuple(editor.selectedRange()))

    def restore(self, expected, observed, send):
        if expected.control == self.form.field:
            send(lambda: self.window.makeFirstResponder_(self.form.field))

    def dispatch(self, command, binding, send):
        if not self.window.isVisible():
            raise InterruptedError("window_closed")
        form = self.form
        if command["op"] == "type":

            def insert(action, progress=None):
                text = action["text"]
                editor = form.field.currentEditor()
                send(
                    lambda: editor.insertText_replacementRange_(text, editor.selectedRange()),
                    characters=len(text),
                    preflight=lambda: self.focus.check(binding, typing=True),
                )
                if progress:
                    progress(len(text))

            self.focus.keyboard(command, binding, insert, send)
            return
        x, y = command["point"]
        hit = self.window.contentView().hitTest_((x, HEIGHT - 1 - y))
        if hit == form.field:
            send(lambda: self.window.makeFirstResponder_(form.field))
            binding.point = command["point"]
            binding.expected = Recipient(self.target, self.window.title(), form.field)
        elif hit in (form.add_button, form.done) and hit.isEnabled():
            send(lambda: hit.performClick_(None))
        else:
            raise InterruptedError("no_enabled_control")

    def verify(self, receipt):
        """Check actual Cocoa controls independently of the dispatch receipt."""
        self.window.display()
        form = self.form
        editor = form.field.currentEditor()
        expected = "Verify the NanoMage action queue"
        if receipt.action_id == "A1":
            return editor is not None and self.window.firstResponder() == editor
        if receipt.action_id == "A2":
            return editor is not None and editor.string() == expected
        if receipt.action_id == "A3":
            return form.item.stringValue() == expected and bool(form.done.isEnabled())
        if receipt.action_id == "A4":
            return (
                form.item.stringValue() == expected
                and not form.done.isEnabled()
                and form.status.stringValue() == "1 task completed"
            )
        return False

    def snapshot(self, path):
        view = self.window.contentView()
        rect = view.bounds()
        rep = view.bitmapImageRepForCachingDisplayInRect_(rect)
        view.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
        png = rep.representationUsingType_properties_(ui.NSBitmapImageFileTypePNG, {})
        with path.open("xb") as dest:
            dest.write(bytes(png))

    def close(self):
        self.window.close()
