"""Offline checks for localized controls and one-shot Chrome requests."""

import unittest
from unittest.mock import Mock

from PIL import Image, ImageDraw

from nanomage import chrome
from nanomage.events import Timeline
from nanomage.history import History
from nanomage.media import video_event
from nanomage.runner import run_loop


TAB = "open a new tab"
CHAT = "open a new conversation for gemini in that window"


class ChromeControlsTest(unittest.TestCase):
    def setUp(self):
        self.meta = dict(
            source="window", app="Google Chrome", window_id=1, pid=2, bounds=[-900, 30, 900, 600]
        )
        self.image = Image.new("RGB", (900, 600), "white")
        self.draw = ImageDraw.Draw(self.image)
        self.model = Mock()
        self.model.summarize.return_value = "Chrome"

    def plus(self, x):
        self.draw.rectangle((x - 5, 19, x + 5, 20), fill="black")
        self.draw.rectangle((x - 1, 15, x, 25), fill="black")

    def locate(self, goal, scale=1):
        image = self.image.resize((900 * scale, 600 * scale))
        event = video_event(image, 0, **self.meta)
        return chrome.locate(
            event, chrome.intent(event.meta, goal), self.model.read_label, lambda: False
        )

    def test_only_explicit_chrome_window_goals(self):
        self.assertEqual(chrome.intent(self.meta, TAB), "new_tab")
        self.assertEqual(chrome.intent(self.meta, "open a new tab in the browser"), "new_tab")
        self.assertEqual(chrome.intent(self.meta, CHAT), "gemini_chat")
        self.assertIsNone(chrome.intent(self.meta, "do not open a new tab"))
        self.assertIsNone(chrome.intent(self.meta, "open a new tab and search for news"))
        self.assertIsNone(chrome.intent(dict(self.meta, source="screen"), TAB))
        self.assertIsNone(chrome.intent(dict(self.meta, app="Another app"), TAB))

    def test_plus_not_close_icon_or_toolbar(self):
        self.draw.line((300, 15, 310, 25), fill="black", width=2)
        self.draw.line((300, 25, 310, 15), fill="black", width=2)
        self.draw.rectangle((800, 72, 810, 74), fill="black")
        self.assertIsNone(self.locate(TAB))
        self.plus(352)
        for scale in [1, 2]:
            result = self.locate(TAB, scale)
            self.assertAlmostEqual(result["x"] * 899, 352, delta=1)
            self.assertAlmostEqual(result["y"] * 599, 20, delta=1)
        self.plus(469)
        self.assertIsNone(self.locate(TAB))
        self.model.read_label.assert_not_called()

    def test_expanded_sidebar_translated_and_ambiguous(self):
        self.draw.rectangle((14, 130, 70, 143), fill="black")
        for y in (179, 211, 243):
            self.draw.rectangle((18, y - 6, 31, y + 6), fill="black")
            self.draw.rectangle((48, y - 6, 110, y + 6), fill="black")
        for label in ("发起新对话", "New chat"):
            self.model.read_label.side_effect = ["Gemini", "Agent", label, "Library"]
            action = self.locate(CHAT, 2)
            self.assertAlmostEqual(action["y"] * 599, 211, delta=1)
            self.assertAlmostEqual(action["x"] * 899, 79, delta=1)
        self.model.read_label.side_effect = ["Gemini", "Agent", "New chat", "New chat"]
        self.assertIsNone(self.locate(CHAT))
        self.model.read_label.side_effect = None
        self.model.read_label.return_value = "Other site"
        self.assertIsNone(self.locate(CHAT))

    def loop(self, *, execute, changed_after=0):
        received = []
        frames_after = 0

        def capture():
            nonlocal frames_after
            if received:
                frames_after += 1
                if frames_after >= changed_after:
                    return Image.new("RGB", self.image.size, "gray"), self.meta
            return self.image, self.meta

        # This capture fixture has no native focus recovery capability. An
        # unrestricted Mock fabricates input_stamp and a fake foreground PID.
        window = Mock(spec=["focused", "dispatch"], side_effect=capture)
        window.focused.return_value = True
        window.dispatch.side_effect = lambda command, send: send(lambda: received.append(command))
        with History(None, model=self.model, recognize=lambda _: []) as h, Timeline() as t:
            result = run_loop(window, t, h, TAB, execute=execute, settle=0.001)
        return result, received

    def test_one_click_even_if_change_delayed_and_goal_unconfirmed(self):
        self.plus(520)
        self.model.next_action.return_value = dict(op="click", x=520 / 899, y=20 / 599)
        self.model.verify_result.return_value = "progress"
        result, received = self.loop(execute=True, changed_after=3)
        self.model.next_action.assert_called_once()
        self.model.verify_result.assert_called_once()
        self.assertEqual(result, dict(steps=1, status="goal_unconfirmed"))
        self.assertEqual(len(received), 1)
        x, y = received[0]["point"]
        self.assertAlmostEqual(x, -380, delta=1)
        self.assertAlmostEqual(y, 50, delta=1)

    def test_no_guess_or_blind_retry(self):
        self.assertEqual(self.loop(execute=True), ({"steps": 0, "status": "control_not_found"}, []))
        self.plus(380)
        self.model.next_action.return_value = dict(op="click", x=380 / 899, y=20 / 599)
        self.assertEqual(self.loop(execute=False), ({"steps": 0, "status": "dry_run"}, []))
        result, received = self.loop(execute=True, changed_after=10)
        self.assertEqual(result["status"], "no_visible_change")
        self.assertEqual(len(received), 1)

    def test_locator_cannot_bypass_model(self):
        self.plus(380)
        for decision, status in [
            ({"op": "noop"}, "noop"),
            (dict(op="click", x=0.9, y=0.8), "control_unconfirmed"),
        ]:
            self.model.next_action.return_value = decision
            self.assertEqual(self.loop(execute=True), ({"steps": 0, "status": status}, []))
