"""Exercise address bar requests without sending any real keyboard events."""

import json
import sys
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from nanomage import chrome, windows
from nanomage.address import Browser, address_text
from nanomage.desktop import Desktop, ScreenTarget
from nanomage.events import Timeline
from nanomage.history import History
from nanomage.mage import MageVL, parse_action
from nanomage.media import video_event
from nanomage.runner import run_loop
from nanomage.video import Clip
from nanomage.voice import _wait_for_browser

GOAL = "type hello world in the browser url"
BROWSER = Browser(100, 11, (8, 0, 100, 80), "New Tab")
HOTKEY = {"op": "hotkey", "keys": ["cmd" if sys.platform == "darwin" else "ctrl", "l"]}
TYPE = {"op": "type", "text": "hello world"}


class AddressTests(unittest.TestCase):
    def setUp(self):
        self.timeline = self.enterContext(Timeline())
        self.target = ScreenTarget(4, lambda: [dict(id=4, name="Main", bounds=[0, 0, 120, 80])])
        self.browser = BROWSER
        self.target.front_browser = self.target.front_window = lambda: self.browser
        self.pressed = []
        self.typed = []
        self.target.capture = lambda: Image.new(
            "RGB", (120, 80), "blue" if self.typed else ("red" if self.pressed else "white")
        )
        self.target.dispatch = self.dispatch
        self.model = Mock()
        self.model.summarize.return_value = "A browser."
        self.model.next_action.side_effect = [HOTKEY, TYPE]
        self.model.verify_result.return_value = "complete"

    def dispatch(self, command, send):
        if command["op"] == "hotkey":
            self.assertEqual(command["keys"], HOTKEY["keys"])
            send(lambda: self.pressed.append(command))
        else:
            self.assertEqual(command["op"], "type")
            send(lambda: self.typed.append(command["text"]))

    def run_goal(self, goal=GOAL, *, execute=True, allow_address=True, **kwargs):
        with History(None, model=self.model, recognize=lambda _: []) as history:
            return run_loop(
                self.target,
                self.timeline,
                history,
                goal,
                execute=execute,
                allow_address=allow_address,
                settle=0,
                **kwargs
            )

    def test_literals(self):
        self.assertEqual(address_text(GOAL), "hello world")
        self.assertEqual(address_text('Type "Hello  World!" into the URL field.'), "Hello  World!")
        self.assertEqual(address_text("type google in the browser address bar"), "google")
        for goal in (
            "type here",
            GOAL + " then press return",
            "type x\ny in the URL",
            "type " + ("A" * 257) + " in the URL",
        ):
            self.assertIsNone(address_text(goal))
        with self.assertRaises(ValueError):
            parse_action('{"op":"address","text":"generated"}')

    def test_preview_uses_video_and_never_sends_input(self):
        gen = Mock(
            side_effect=[
                '{"steps":[{"op":"hotkey","task":"Focus address","expected_result":"Field selected"}]}',
                '{"success_criteria":["Field selected"],"coverage":"covered"}',
                "Web browser",
                json.dumps(HOTKEY),
            ]
        )
        self.model = MageVL(generate=gen)
        self.browser = None
        report = {}
        result = self.run_goal(execute=False, allow_address=False, report=report)
        self.assertEqual(result, {"status": "dry_run", "steps": 0})
        self.assertEqual(report["action"], HOTKEY)
        self.assertFalse(self.typed)
        for call in gen.call_args_list:
            self.assertTrue(call.kwargs["video"])
            self.assertGreater(len(call.kwargs["timestamps"]), 1)
        self.assertEqual(gen.call_count, 4)

    def test_opt_in_and_source(self):
        self.assertEqual(self.run_goal(allow_address=False)["status"], "address_disabled")
        self.assertEqual(self.run_goal(source="voice")["status"], "address_typed_only")
        self.model.next_action.assert_not_called()
        self.assertFalse(self.typed)

    def test_requires_browser_in_target(self):
        for bad in (
            None,
            Browser(100, 11, (300, 0, 100, 80), "Tab"),
            Browser(100, 11, (0, 0, 100, 80), "NanoMage · Control center - Google Chrome"),
        ):
            self.browser = bad
            self.assertEqual(self.run_goal()["status"], "focus_browser")
        meta = dict(source="window", window_id=100, pid=11, bounds=[8, 0, 100, 80])
        self.assertTrue(BROWSER.matches(meta))
        self.assertFalse(BROWSER.matches(dict(meta, pid=12)))
        self.assertFalse(BROWSER.matches(dict(meta, window_id=101)))
        self.assertFalse(self.typed)

    def test_wait_tracks_focus_across_displays_without_sending_input(self):
        dashboard = Browser(2637, 11, (120, 0, 120, 80), "NanoMage · Control center")
        elsewhere = Browser(255, 11, (120, 0, 120, 80), "Other")
        self.target.front_browser = Mock(side_effect=[dashboard, elsewhere, None, BROWSER])
        session = Mock()
        with patch("nanomage.voice.time.sleep"):
            pinned, issue = _wait_for_browser(self.target, session, lambda: False)
        self.assertEqual((pinned, issue), (BROWSER, None))
        updates = [call.kwargs for call in session.update.call_args_list]
        self.assertEqual(
            [entry["focus_issue"] for entry in updates],
            ["focus_dashboard", "browser_off_display", "focus_browser"],
        )
        self.assertEqual(len({entry["focus_until"] for entry in updates}), 1)
        self.assertFalse(self.typed)

    def test_focus_timeout_reports_last_problem(self):
        window = Mock(id=267)
        window.front_browser.return_value = BROWSER
        with patch("nanomage.voice.time.monotonic", side_effect=[0, 1, 15]), patch(
            "nanomage.voice.time.sleep"
        ):
            self.assertEqual(
                _wait_for_browser(window, Mock(), lambda: False), (None, "browser_wrong_window")
            )
        self.assertFalse(self.typed)

    def test_wait_can_be_cancelled_or_lose_display(self):
        self.target.front_browser = Mock()
        self.assertEqual(
            _wait_for_browser(self.target, Mock(), lambda: True), (None, "interrupted")
        )
        self.target.focused = lambda: False
        self.assertEqual(
            _wait_for_browser(self.target, Mock(), lambda: False), (None, "display_changed")
        )
        self.target.front_browser.assert_not_called()

    def test_browser_cannot_change_between_wait_and_decision(self):
        self.browser = Browser(200, 11, BROWSER.bounds, "Other")
        self.assertEqual(self.run_goal(pinned_browser=BROWSER)["status"], "browser_changed")
        self.model.next_action.assert_not_called()
        self.assertFalse(self.typed)

    def test_model_can_decline_and_cannot_substitute_another_action(self):
        self.model.next_action.side_effect = None
        self.model.next_action.return_value = {"op": "noop"}
        self.assertEqual(self.run_goal()["status"], "address_noop")
        self.model.next_action.return_value = {"op": "click", "x": 0.1, "y": 0.5}
        self.assertEqual(self.run_goal()["status"], "operation_blocked")
        self.model.next_action.return_value = HOTKEY
        self.assertEqual(self.run_goal("scroll down")["status"], "operation_blocked")
        self.assertFalse(self.typed)

    def test_no_raw_shortcut_authority(self):
        desktop = Desktop(self.target, self.timeline, execute=True)
        with self.assertRaises(ValueError):
            desktop.perform("a", desktop.observe(), {"op": "address"})
        self.assertFalse(self.typed)

    def test_dispatch_once_and_verify(self):
        result = self.run_goal()
        self.assertEqual(result, {"status": "model_reports_done", "steps": 2})
        self.assertEqual(self.typed, ["hello world"])
        self.assertEqual(
            [call.kwargs["allowed"] for call in self.model.next_action.call_args_list],
            [{"hotkey"}, {"type"}],
        )
        self.assertEqual(self.model.verify_result.call_count, 2)
        clip, goal, action = self.model.verify_result.call_args.args
        self.assertEqual((clip.before, goal, action), (1, GOAL, {"op": "type", "characters": 11}))
        self.assertGreaterEqual(len(clip.events), 3)

    def test_no_retry_after_progress(self):
        self.model.verify_result.return_value = "progress"
        self.assertEqual(self.run_goal(max_steps=12)["status"], "goal_unconfirmed")
        self.assertEqual(self.typed, ["hello world"])
        self.assertEqual(self.model.next_action.call_count, 2)

    def test_final_readback_never_takes_back_focus(self):
        self.target.input_stamp = lambda: 0
        self.target.request_focus = Mock(return_value=False)

        def verify(clip, goal, action):
            if action["op"] == "type":
                self.browser = Browser(55, 33, (0, 0, 120, 80), "Another app")
                return "complete"
            return "progress"

        self.model.verify_result.side_effect = verify
        self.assertEqual(self.run_goal()["status"], "model_reports_done")
        self.target.request_focus.assert_not_called()
        self.assertEqual(self.typed, ["hello world"])

    def test_read_back_toolbar_video_without_supplying_answer(self):
        def event(t, color):
            image = Image.new("RGB", (240, 160), color)
            return video_event(image, t, "screen", screen_id=4, bounds=[0, 0, 120, 80])

        clip = Clip(
            (event(0, "white"), event(100000, "red"), event(200000, "red")),
            1,
            region=BROWSER.toolbar,
        )
        gen = Mock(side_effect=["wrong text", "UNKNOWN", "hello world"])
        model = MageVL(generate=gen)
        for result in ("uncertain", "uncertain", "complete"):
            self.assertEqual(model.verify_result(clip, GOAL, TYPE), result)
        self.assertEqual(gen.call_args.kwargs["timestamps"], [0, 0.1, 0.2])
        images, prompt = gen.call_args.args
        self.assertEqual([im.size for im in images], [(200, 160)] * 3)
        self.assertNotIn("hello world", prompt)

    def test_focus_changes_during_inference(self):
        def switch(*args, **kwargs):
            self.browser = Browser(4, 11, BROWSER.bounds, "Another Tab")
            return HOTKEY

        self.model.next_action.side_effect = switch
        self.assertEqual(self.run_goal()["status"], "browser_changed")
        self.assertFalse(self.typed)

    def test_focus_changes_after_shortcut(self):
        def switch(command, send):
            send(lambda: setattr(self, "browser", None))

        self.target.dispatch = switch
        self.assertEqual(self.run_goal()["status"], "browser_changed")
        self.assertFalse(self.typed)
        self.model.verify_result.assert_not_called()

    def test_no_typing_without_focus_evidence(self):
        self.model.verify_result.return_value = "uncertain"
        self.assertEqual(self.run_goal()["status"], "address_unconfirmed")
        self.assertFalse(self.typed)
        self.model.next_action.assert_called_once()

    def test_unchanged_shortcut_cannot_authorize_text_on_its_own(self):
        self.target.capture = lambda: Image.new("RGB", (120, 80), "white")
        self.assertEqual(self.run_goal()["status"], "address_unconfirmed")
        self.assertFalse(self.typed)
        self.model.next_action.assert_called_once()

    def test_automatic_focus_rejects_page_content(self):
        self.browser = None
        self.target.browser_at = lambda point: BROWSER
        self.model.next_action.side_effect = [{"op": "click", "x": 0.5, "y": 0.7}]
        self.assertEqual(self.run_goal(allow_keyboard=True)["status"], "control_unconfirmed")
        self.assertFalse(self.typed)
        self.assertFalse(self.pressed)

    def test_wide_browser_retry_requires_stable_field_and_explicit_model_confirmation(self):
        self.target = ScreenTarget(
            4, lambda: [dict(id=4, name="Main", bounds=[-2560, 0, 2560, 1440])]
        )
        browser = Browser(42, 5, (-2560, 30, 2560, 1310), "Example Domain")
        self.target.front_browser = self.target.front_window = lambda: None
        self.target.browser_at = lambda point: browser
        im = Image.new("RGB", (2560, 1440), "white")
        ImageDraw.Draw(im).rounded_rectangle((120, 76, 2400, 109), radius=15, fill="#edf2fa")
        self.target.capture = im.copy
        self.target.dispatch = Mock(side_effect=lambda cmd, send: send(lambda: None))
        miss = dict(op="click", x=0.041, y=0.046)
        self.model.next_action.side_effect = [miss, miss]
        self.model.confirm_address_point.return_value = False
        self.assertEqual(self.run_goal(allow_keyboard=True)["status"], "control_unconfirmed")
        self.target.dispatch.assert_not_called()
        self.model.confirm_address_point.return_value = True
        self.assertEqual(self.run_goal(allow_keyboard=True)["status"], "browser_changed")
        self.target.dispatch.assert_called_once()
        self.assertEqual(self.target.dispatch.call_args.args[0]["point"], (-2085, 93))
        self.assertEqual(self.model.confirm_address_point.call_count, 2)
        self.assertFalse(self.typed)

    def test_retry_rejects_dividers_and_transient_fields(self):
        browser = Browser(42, 5, (0, 0, 1024, 600), "Test")

        def frame(t, left):
            im = Image.new("RGB", (1024, 600), "white")
            ImageDraw.Draw(im).rectangle((left, 46, 954, 79), fill="#edf2fa")
            return video_event(im, t, source="screen", screen_id=4, bounds=[0, 0, 1024, 600])

        for left in (0, 120):
            self.assertIsNone(
                chrome.address_candidate(Clip((frame(0, 0), frame(1, left))), browser)
            )

    def test_unchanged_focus_requires_independent_selection_evidence(self):
        browser = Browser(42, 5, (0, 0, 1024, 600), "Test")
        im = Image.new("RGB", (1024, 600), "white")

        def frame(t):
            return video_event(im, t, "screen", screen_id=4, bounds=[0, 0, 1024, 600])

        clip = Clip((frame(0), frame(125000), frame(250000)), 1, region=browser.toolbar)
        model = MageVL(generate=Mock(side_effect=["NO", "SELECTED"]))
        self.assertIsNone(model.summarize(clip, after_action=True))
        self.assertEqual(model.verify_result(clip, GOAL, HOTKEY), "uncertain")
        model.generate.assert_not_called()
        ImageDraw.Draw(im).rounded_rectangle(
            (120, 46, 980, 80), radius=16, outline="#3377df", width=2
        )
        clip = Clip((frame(0), frame(125000), frame(250000)), 1, region=browser.toolbar)
        self.assertEqual(model.verify_result(clip, GOAL, HOTKEY), "uncertain")
        self.assertEqual(model.verify_result(clip, GOAL, HOTKEY), "selected")

    def test_confirmed_existing_selection_allows_one_type_then_readback(self):
        self.target.capture = lambda: Image.new(
            "RGB", (120, 80), "white" if not self.typed else "blue"
        )
        self.model.verify_result.side_effect = ["selected", "complete"]
        self.assertEqual(self.run_goal()["status"], "model_reports_done")
        self.assertEqual(self.typed, ["hello world"])

    def test_wrong_literal_cannot_replace_user_text(self):
        self.model.next_action.side_effect = [HOTKEY, {"op": "type", "text": "hello"}]
        self.assertEqual(self.run_goal()["status"], "operation_blocked")
        self.assertFalse(self.typed)

    def test_display_browser_click_then_shortcut_then_type(self):
        self.browser = Browser(9, 11, (175, 0, 100, 80), "NanoMage · Control center")
        self.target.browser_at = lambda point: BROWSER

        def dispatch(command, send):
            if command["op"] == "click":
                send(lambda: setattr(self, "browser", BROWSER))
            else:
                self.dispatch(command, send)

        self.target.dispatch = dispatch
        self.model.next_action.side_effect = [{"op": "click", "x": 0.5, "y": 0.18}, HOTKEY, TYPE]
        self.assertEqual(
            self.run_goal(allow_keyboard=True, allow_address=False),
            {"status": "model_reports_done", "steps": 3},
        )
        self.assertEqual(self.typed, ["hello world"])
        self.assertEqual(self.model.verify_result.call_count, 3)

    def test_windows_shortcut_and_unicode(self):
        lib = Mock()
        lib.GetAsyncKeyState.return_value = 0
        keys = []

        def record(count, ptr, size):
            for event in (ptr if count > 1 else [ptr._obj]):
                key = event.payload.key
                keys.append((key.vk, key.scan, key.flags))
            return count

        lib.SendInput.side_effect = record
        with patch.object(windows.win, "api", return_value=lib):
            for command in ({"op": "hotkey", "keys": ["ctrl", "l"]}, {"op": "type", "text": "Hi"}):
                windows.Window.dispatch(self.target, command, lambda post, **opts: post())
        self.assertEqual(keys[:4], [(17, 0, 0), (76, 0, 0), (76, 0, 2), (17, 0, 2)])
        self.assertEqual(keys[4:], [(0, 72, 4), (0, 72, 6), (0, 105, 4), (0, 105, 6)])

    @unittest.skipUnless(sys.platform == "darwin", "macOS adapter")
    def test_mac_shortcut_and_unicode(self):
        from nanomage import macos

        with patch.object(macos, "require_input"), patch.object(
            macos, "_check_modifiers"
        ), patch.object(macos, "q") as q:
            q.kCGEventFlagMaskCommand = 1 << 20
            for command in (HOTKEY, {"op": "type", "text": "Hi"}):
                macos.MacWindow.dispatch(
                    self.target, dict(command, pid=BROWSER.pid), lambda post, **opts: post()
                )
            self.assertEqual(q.CGEventCreateKeyboardEvent.call_args_list[0].args, (None, 37, True))
            self.assertEqual(q.CGEventSetFlags.call_args_list[0].args[1], q.kCGEventFlagMaskCommand)
            self.assertEqual(
                [call.args[-1] for call in q.CGEventKeyboardSetUnicodeString.call_args_list],
                ["Hi", "Hi"],
            )
            self.assertEqual(
                [call.args[0] for call in q.CGEventPostToPid.call_args_list], [BROWSER.pid] * 4
            )

    @unittest.skipUnless(sys.platform == "darwin", "Quartz adapter")
    def test_mac_address_survives_suggestions_and_reads_back(self):
        from nanomage import macos

        q = macos.q
        posted = []
        popup = Browser(101, BROWSER.pid, (16, 35, 82, 41), "")
        self.target.browser_at = lambda point: BROWSER

        def capture_event(pid, event):
            self.assertEqual(pid, BROWSER.pid)
            if q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventKeycode) == 37:
                self.pressed.append(event)
                return
            _, text = q.CGEventKeyboardGetUnicodeString(event, 32, None, None)
            posted.append((q.CGEventGetType(event), text))
            if q.CGEventGetType(event) == q.kCGEventKeyDown:
                self.typed.append(text)
                self.browser = popup

        self.target.dispatch = lambda command, send: macos.MacWindow.dispatch(
            self.target, command, send
        )
        with patch.object(macos, "require_input"), patch.object(
            macos, "_check_modifiers"
        ), patch.object(q, "CGEventPostToPid", side_effect=capture_event):
            result = self.run_goal()
        self.assertEqual(result, {"steps": 2, "status": "model_reports_done"})
        self.assertEqual(
            posted, [(q.kCGEventKeyDown, "hello world"), (q.kCGEventKeyUp, "hello world")]
        )
        self.assertEqual(self.typed, ["hello world"])
        self.assertEqual(self.model.verify_result.call_count, 2)

    @unittest.skipUnless(sys.platform == "darwin", "Quartz adapter")
    def test_mac_long_unicode_stops_at_focus_change(self):
        from nanomage import macos

        text = "abcdefghijklmno🍎plus more"
        self.assertEqual(list(macos._text_chunks(text)), [text[:15], text[15:]])
        self.target.dispatch = lambda command, send: macos.MacWindow.dispatch(
            self.target, command, send
        )
        desktop = Desktop(self.target, self.timeline, execute=True, allow_keyboard=True)
        frame = desktop.observe()
        posted = []

        def change(pid, event):
            posted.append(macos.q.CGEventKeyboardGetUnicodeString(event, 32, None, None)[1])
            self.browser = Browser(101, BROWSER.pid, (16, 35, 82, 41), "")

        with patch.object(macos, "require_input"), patch.object(
            macos, "_check_modifiers"
        ), patch.object(macos.q, "CGEventPostToPid", side_effect=change):
            receipt = desktop.perform("partial", frame, dict(op="type", text=text), browser=BROWSER)
        self.assertEqual(posted, [text[:15], text[:15]])
        self.assertEqual(receipt.meta["status"], "partial")
        self.assertEqual(receipt.meta["reason"], "front_window_changed")
        self.assertEqual(receipt.meta["characters_sent"], 15)
        self.assertEqual(receipt.meta["characters_total"], len(text))

    def test_popup_never_authorizes_typing(self):
        popup = Browser(101, BROWSER.pid, (16, 35, 82, 41), "")
        self.target.browser_at = lambda point: BROWSER

        def switch(command, send):
            send(lambda: setattr(self, "browser", popup))

        self.target.dispatch = switch
        self.assertEqual(self.run_goal()["status"], "browser_changed")
        self.assertFalse(self.typed)
        self.model.next_action.assert_called_once()
