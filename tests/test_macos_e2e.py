"""Opt-in desktop test with OS capture, real Mage-VL and two owned Cocoa windows.

Run NANOMAGE_MAC_E2E=1 python -m unittest tests.test_macos_e2e. No cross-app
posting, microphone, existing browser profile or session files are used.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


@unittest.skipUnless(
    sys.platform == "darwin" and os.environ.get("NANOMAGE_MAC_E2E") == "1", "opt-in macOS E2E"
)
class MacAddressE2E(unittest.TestCase):
    def test_focus_and_type(self):
        import AppKit as ui
        from nanomage import macos
        from nanomage.dashboard import Dashboard
        from nanomage.demo import DemoWindow
        from nanomage.voice import serve
        from nanomage.voice_session import VoiceSession

        app = ui.NSApplication.sharedApplication()
        app.setActivationPolicy_(ui.NSApplicationActivationPolicyAccessory)
        app.finishLaunching()

        def owned(title, frame):
            win = ui.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                frame, ui.NSWindowStyleMaskTitled, ui.NSBackingStoreBuffered, False
            )
            win.setReleasedWhenClosed_(False)
            self.addCleanup(win.close)
            win.setTitle_(title)
            return win

        target = owned("Example Domain — Address test", ((110, 180), (1060, 570)))
        dashboard = owned("NanoMage · Control center", ((185, 230), (390, 130)))
        target.setBackgroundColor_(ui.NSColor.whiteColor())
        field = ui.NSTextField.alloc().initWithFrame_(((104, 515), (920, 34)))
        field.setFont_(ui.NSFont.systemFontOfSize_(19))
        field.setBezelStyle_(ui.NSTextFieldRoundedBezel)
        field.setStringValue_("example.org")
        target.contentView().addSubview_(field)
        for text, frame, size in [
            ("‹   ›  ↻", ((14, 514), (90, 37)), 23),
            ("Example Domain", ((221, 349), (600, 42)), 30),
            ("This page is a local NanoMage input test.", ((221, 285), (660, 50)), 20),
        ]:
            label = ui.NSTextField.labelWithString_(text)
            label.setTextColor_(ui.NSColor.blackColor())
            label.setFrame_(frame)
            label.setFont_(ui.NSFont.systemFontOfSize_(size))
            target.contentView().addSubview_(label)

        menu = ui.NSMenu.alloc().initWithTitle_("Address")
        item = menu.addItemWithTitle_action_keyEquivalent_("Select Address", "selectText:", "l")
        item.setTarget_(field)
        item.setKeyEquivalentModifierMask_(ui.NSEventModifierFlagCommand)
        target.makeKeyAndOrderFront_(None)
        target.makeFirstResponder_(target)
        dashboard.makeKeyAndOrderFront_(None)
        app.activateIgnoringOtherApps_(True)
        for win in (target, dashboard):
            win.display()
        ui.NSRunLoop.currentRunLoop().runUntilDate_(ui.NSDate.dateWithTimeIntervalSinceNow_(0.5))

        class OwnedWindow(macos.MacWindow):
            pump = DemoWindow.pump
            native = target

            def request_focus(self, recipient, source, *, guard=None):
                if (
                    recipient.window_id != target.windowNumber()
                    or source.window_id != dashboard.windowNumber()
                ):
                    raise AssertionError("Unexpected window")
                if guard:
                    guard()
                target.makeKeyAndOrderFront_(None)
                return True

            def dismiss_address_popup(self, *args):
                raise AssertionError("The test field has no browser popups")

            def front_browser(self):
                return self.front_window() if self.focused() else None

            def dispatch(self, cmd, send):
                # Route the production Quartz pairs only to the owned Cocoa field.
                def post(event, release=False, characters=0):
                    def commit():
                        key = ui.NSEvent.eventWithCGEvent_(event)
                        if key.type() == ui.NSEventTypeKeyDown and menu.performKeyEquivalent_(key):
                            return characters
                        target.sendEvent_(key)
                        return characters

                    send(commit, release=release)

                macos.dispatch_keyboard(cmd, post)

        capture = OwnedWindow(target.windowNumber())
        self.assertEqual(capture.front_window().window_id, dashboard.windowNumber())
        args = SimpleNamespace(
            window=capture.id,
            screen=None,
            demo=False,
            execute=True,
            text_only=True,
            device="auto",
            record=None,
            planner="memory",
            listen_seconds=100,
            wake="computer",
            allow_keyboard=True,
            max_steps=3,
            timeout=90,
        )
        with tempfile.TemporaryDirectory() as tmp:
            session = VoiceSession(Path(tmp))
            with session.claim(args):
                session.update("ready")
                panel = Dashboard(session)
                panel.command(
                    "submit",
                    dict(
                        session=session.details["session_id"],
                        goal="type hello world in the browser url",
                        focus={"id": capture.id, "pid": capture.pid},
                    ),
                )
                fixture = SimpleNamespace(
                    Window=lambda _id: capture,
                    require_input=lambda: None,
                    windows=macos.windows,
                    escape_pressed=lambda: capture.pump()
                    or session.details.get("last") is not None,
                )
                with patch("nanomage.native.backend", return_value=fixture):
                    serve(args, session)
                job = panel.snapshot()["jobs"][0]
                capture.pump()
                self.assertEqual(str(field.stringValue()), "hello world", job)
                self.assertEqual([a["op"] for a in job["actions"]], ["hotkey", "type"])
                self.assertEqual(job["result"], "model_reports_done", job)
