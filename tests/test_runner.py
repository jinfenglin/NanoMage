"""Exercise autonomous decisions without granting native input permission."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from nanomage import __main__ as cli
from nanomage.events import Timeline
from nanomage.history import History, read_log
from nanomage.runner import run_loop


CLICK = {"op": "click", "x": 0.5, "y": 0.5}


class TestWindow:
    app = "Fixture"
    id = 42
    active = True
    state = 0

    def __init__(self):
        self.actions = []

    def __call__(self):
        return Image.new("RGB", (100, 100), (self.state * 50, 0, 0)), dict(
            source="window", pid=3, window_id=self.id, bounds=[100, 50, 100, 100]
        )

    def focused(self):
        return self.active

    def dispatch(self, command, send):
        def post():
            self.actions.append(command)
            self.state += 1

        send(post)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "run.jsonl"
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.window = TestWindow()
        self.model = Mock()
        self.model.verify_result.return_value = "progress"
        self.model.next_action.return_value = CLICK
        self.model.summarize.return_value = "Observed"

    def loop(self, execute=True, **options):
        with History(self.path, model=self.model, recognize=lambda _: []) as h:
            with Timeline(on_event=lambda e: h.accept(e) if e.kind != "video" else None) as t:
                return run_loop(
                    self.window, t, h, "Open preview", execute=execute, settle=0, **options
                )

    def test_cli_dry_run_and_explicit_execute(self):
        backend = Mock()
        backend.Window.return_value = self.window
        backend.escape_pressed.return_value = False
        with patch.object(cli, "native_backend", return_value=backend), patch.object(
            cli, "MageVL", return_value=self.model
        ), patch.object(History, "_hints", return_value=None):
            argv = ["nanomage", "run", "--window", "42", "--goal", "Open preview", "--delay", "0", "--planner", "memory"]
            with patch("sys.argv", argv):
                cli.main()
            backend.require_input.assert_not_called()
            self.assertFalse(self.window.actions)
            self.model.verify_result.return_value = "complete"
            with patch("sys.argv", argv + ["--execute"]):
                cli.main()
            backend.require_input.assert_called_once()
            self.assertEqual(len(self.window.actions), 1)
            self.assertEqual(
                [json.loads(l)["status"] for l in self.out.getvalue().splitlines()],
                ["dry_run", "model_reports_done"],
            )

    def test_two_steps_with_independent_verification(self):
        self.model.verify_result.side_effect = ["progress", "complete"]
        result = self.loop(verified=lambda: self.window.state == 2, max_steps=2)
        self.assertEqual(result, {"steps": 2, "status": "verified"})
        self.assertEqual(len(self.window.actions), 2)
        self.assertEqual(self.model.summarize.call_count, 3)
        self.assertEqual(self.model.next_action.call_args.kwargs["previous"], [CLICK])
        self.assertEqual(list(read_log(self.path))[-1].meta["text"], "verified")

    def test_noop_is_not_verification(self):
        self.model.next_action.return_value = {"op": "noop"}
        self.assertEqual(self.loop()["status"], "noop")
        self.assertFalse(self.window.actions)

    def test_step_limit(self):
        self.assertEqual(self.loop(max_steps=1), {"steps": 1, "status": "step_limit"})
        self.assertEqual(self.model.verify_result.call_count, 1)
        self.assertEqual(self.model.next_action.call_count, 1)

    def test_no_effect_no_retry(self):
        self.window.dispatch = lambda command, send: send(lambda: None)
        self.assertEqual(self.loop(), {"steps": 1, "status": "no_visible_change"})

    def test_cycle_guard(self):
        def toggle(command, send):
            send(lambda: setattr(self.window, "state", 1 - self.window.state))

        self.window.dispatch = toggle
        self.assertEqual(self.loop(), {"steps": 2, "status": "repeated_action"})

    def test_changed_screen_gets_new_decision(self):
        def change(*args, **kwargs):
            if self.window.state == 0:
                self.window.state = 1
                return CLICK
            return {**CLICK, "x": 0.8}

        self.model.next_action.side_effect = change
        result = self.loop(max_steps=1)
        self.assertEqual(result["steps"], 1)
        self.assertEqual(self.window.actions[0]["point"], (179, 100))
        self.assertEqual(self.model.next_action.call_count, 2)

    def test_focus_loss_during_decision(self):
        def lose_focus(*args, **kwargs):
            self.window.active = False
            return CLICK

        self.model.next_action.side_effect = lose_focus
        self.assertEqual(self.loop()["status"], "focus_lost")
        self.assertFalse(self.window.actions)

    def test_stop_before_native_event(self):
        def dispatch(command, send):
            self.window.active = False
            send(lambda: self.fail("Lost focus before commit"))

        self.window.dispatch = dispatch
        self.assertEqual(self.loop()["status"], "focus_lost")

    def test_escape(self):
        self.assertEqual(self.loop(stop_requested=lambda: True)["status"], "interrupted")
        self.model.next_action.assert_not_called()

    def test_timeout(self):
        self.assertEqual(self.loop(timeout=0)["status"], "timeout")
        self.model.next_action.assert_not_called()

    def test_keyboard_opt_in(self):
        self.model.next_action.return_value = {"op": "key", "key": "return"}
        self.assertEqual(self.loop()["status"], "operation_blocked")
        self.assertFalse(self.window.actions)

    def test_keyboard_permission_allows_model_composed_text(self):
        self.model.next_action.return_value = {"op": "type", "text": "draft"}
        self.model.verify_result.return_value = "complete"
        self.assertEqual(self.loop(allow_keyboard=True)["status"], "model_reports_done")
        self.assertEqual(self.window.actions[0]["text"], "draft")
