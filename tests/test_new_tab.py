"""A browser tab, address, and submission have separate evidence and permissions."""

import sys
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import Mock

from PIL import Image

from nanomage.address import Browser
from nanomage.desktop import ScreenTarget, _fresh
from nanomage.events import Timeline
from nanomage.history import History
from nanomage.runner import run_loop


GOAL = "open a new tab in browser and type youtube.com and enter the website"
TAB = {"op": "hotkey", "keys": ["cmd" if sys.platform == "darwin" else "ctrl", "t"]}
TYPE = {"op": "type", "text": "youtube.com"}
RETURN = {"op": "key", "key": "return"}


class NewTabTests(unittest.TestCase):
    def setUp(self):
        self.target = ScreenTarget(4, lambda: [dict(id=4, name="Main", bounds=[0, 0, 240, 140])])
        self.browser = Browser(255, 42, (0, 0, 240, 140), "Original tab")
        self.sent = []
        self.target.input_stamp = lambda: 0
        self.target.front_window = self.target.front_browser = lambda: self.browser
        self.target.address_matches = lambda browser, text: browser == self.browser and text == (
            TYPE["text"] if len(self.sent) == 2 else ""
        )
        self.target.capture = lambda: Image.new(
            "RGB", (240, 140), ("white", "green", "blue", "red")[len(self.sent)]
        )
        self.target.dispatch = self.dispatch
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.model = Mock()
        self.steps = [
            dict(op="hotkey", task="Open a new tab"),
            dict(op="type", task="Enter the requested address"),
            dict(op="key", task="Navigate"),
        ]
        self.model.create_plan = Mock(return_value=self.steps)
        self.model.next_action.side_effect = [TAB, TYPE, RETURN]
        self.model.verify_result.side_effect = ["complete"] * 3
        self.model.summarize.return_value = "A browser"

    def dispatch(self, command, send):
        def post():
            self.sent.append({k: v for k, v in command.items() if k != "pid"})
            if command["op"] == "hotkey":
                self.browser = replace(self.browser, title="New Tab")
            if command["op"] == "key":
                self.browser = replace(self.browser, title="YouTube")

        send(post)

    def goal(self, text=GOAL, *, execute=True, keyboard=True, steps=12):
        with Timeline() as timeline, History(None, model=self.model, recognize=lambda _: []) as h:
            return run_loop(
                self.target,
                timeline,
                h,
                text,
                execute=execute,
                allow_keyboard=keyboard,
                plan_directory=self.directory,
                allow_launch=False,
                max_steps=steps,
                settle=0,
            )["status"]

    def test_dashboard_goal_and_title_transitions(self):
        self.assertEqual(self.goal(), "model_reports_done")
        self.assertEqual(self.sent, [TAB, TYPE, RETURN])
        self.assertEqual(
            [call.kwargs["plan"]["pending"][0] for call in self.model.next_action.call_args_list],
            self.steps,
        )
        self.assertEqual(self.model.verify_result.call_count, 3)
        self.assertTrue(
            all("click" in call.kwargs["allowed"] for call in self.model.next_action.call_args_list)
        )

    def test_new_tab_typing_does_not_imply_submission(self):
        self.model.create_plan.return_value = self.steps[:2]
        self.assertEqual(self.goal("Open a new tab, then type youtube.com"), "model_reports_done")
        self.assertEqual(self.sent, [TAB, TYPE])

    def test_dock_changes_are_outside_pinned_keyboard_recipient(self):
        meta = dict(source="screen", bounds=[-100, 0, 400, 300])
        browser = Browser(255, 42, (-100, 30, 400, 220), "New Tab")
        before = Image.new("RGB", (800, 600), "white")
        after = before.copy()
        after.paste("black", (80, 510, 700, 590))
        self.assertFalse(_fresh(before, after, meta, TAB))
        self.assertTrue(_fresh(before, after, meta, TAB, browser=browser))
        after.paste("black", (0, 60, 800, 180))
        self.assertFalse(_fresh(before, after, meta, TAB, browser=browser))

    def test_permission_budget_and_preview(self):
        self.assertEqual(self.goal(keyboard=False), "invalid_plan")
        self.assertEqual(self.goal(execute=False, keyboard=False), "dry_run")
        self.assertFalse(self.sent)

    def test_step_budget_still_limits_planned_actions(self):
        self.assertEqual(self.goal(steps=2), "step_limit")
        self.assertEqual(self.sent, [TAB, TYPE])

    def test_action_cannot_enable_launch(self):
        for action in [
            {"op": "open_app", "app": "chrome"},
            {"op": "open_url", "url": "https://youtube.com"},
        ]:
            self.model.next_action.side_effect = [action]
            self.assertEqual(self.goal(), "operation_blocked")
        self.assertFalse(self.sent)

    def test_uncertain_address_stays_pending(self):
        self.model.verify_result.side_effect = ["complete", "uncertain"]
        self.assertEqual(self.goal(steps=2), "goal_unconfirmed")
        self.assertEqual(self.sent, [TAB, TYPE])

    def test_replanning_can_replace_a_shortcut_with_a_click(self):
        self.model.create_plan.side_effect = [self.steps, [dict(op="click", task="Click the tab")]]
        self.model.verify_result.side_effect = ["progress", "complete"]
        self.model.next_action.side_effect = [TAB, dict(op="click", x=0.5, y=0.5)]
        self.assertEqual(self.goal(), "model_reports_done")
        self.assertEqual([a["op"] for a in self.sent], ["hotkey", "click"])

    def test_new_tab_loading_rechecks_without_opening_another_tab(self):
        changed = False

        def propose(*args, **kwargs):
            nonlocal changed
            if len(self.sent) == 1 and not changed:
                changed = True
                self.target.capture = lambda: Image.new(
                    "RGB", (240, 140), ("white", "yellow", "blue", "red")[len(self.sent)]
                )
            return [TAB, TYPE, RETURN][len(self.sent)]

        self.model.next_action.side_effect = propose
        self.model.verify_result.side_effect = ["complete"] * 3
        self.assertEqual(self.goal(), "model_reports_done")
        self.assertEqual(self.sent, [TAB, TYPE, RETURN])
        self.assertEqual(self.model.next_action.call_count, 4)

    def test_tab_cannot_change_window(self):
        def dispatch(command, send):
            self.dispatch(command, send)
            self.browser = replace(self.browser, window_id=999)

        self.target.dispatch = dispatch
        self.assertEqual(self.goal(), "browser_changed")
        self.assertEqual(self.sent, [TAB])

    def test_link_status_after_return_only_allows_final_readback(self):
        def dispatch(command, send):
            self.dispatch(command, send)
            if command["op"] == "key":
                page = self.browser
                self.target.browser_at = lambda point: page
                self.browser = Browser(3767, page.pid, (-1, 119, 105, 22), "")

        self.target.dispatch = dispatch
        self.target.request_focus = Mock()
        self.assertEqual(self.goal(), "model_reports_done")
        self.assertEqual(self.sent, [TAB, TYPE, RETURN])
        self.target.request_focus.assert_not_called()

    def test_status_cannot_mask_an_unrelated_popup_or_owner(self):
        owner = Browser(255, 1522, (0, 30, 2560, 1310), "New Tab")
        status = Browser(3767, 1522, (-1, 1319, 289, 22), "")
        page = replace(owner, title="YouTube")
        self.target.browser_at = lambda point: page
        self.assertEqual(owner.navigation_result(self.target, status), page)
        for wrong in (
            replace(status, title="Dialog"),
            replace(status, pid=123),
            replace(status, bounds=(0, 40, 289, 22)),
            replace(status, bounds=(0, 1000, 289, 340)),
        ):
            self.assertIsNone(owner.navigation_result(self.target, wrong))
        self.target.browser_at = lambda point: replace(page, window_id=999)
        self.assertIsNone(owner.navigation_result(self.target, status))

    def test_unverified_navigation_does_not_claim_completion(self):
        self.model.verify_result.side_effect = ["complete", "complete", "uncertain"]
        self.assertEqual(self.goal(steps=3), "goal_unconfirmed")
        self.assertEqual(self.sent, [TAB, TYPE, RETURN])

    @unittest.skipUnless(sys.platform == "darwin", "Quartz key codes")
    def test_mac_tab_shortcut(self):
        from nanomage.macos import _KEYCODES

        self.assertEqual((_KEYCODES["t"], _KEYCODES["y"]), (17, 16))
