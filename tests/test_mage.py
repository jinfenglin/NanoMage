"""Fast policy tests with scripted model outputs and no native input."""

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from nanomage import __main__ as cli
from nanomage.actions import KEYBOARD
from nanomage.execution import IncompletePlan, InvalidPlan
from nanomage.events import Event, Timeline
from nanomage.history import History, read_log
from nanomage.mage import MageVL, parse_action
from nanomage.media import video_event
from nanomage.video import Clip


def frame(color, t=0):
    return video_event(Image.new("RGB", (320, 200), color), t, "sandbox", window_id=1)


class MageTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "history.jsonl"
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def test_model_action_validation(self):
        self.assertEqual(parse_action('{"op":"click","x":0.12,"y":0.3}')["x"], 0.12)
        for bad in (
            '{"op":"click","x":1.1,"y":0}',
            '{"op":"click","x":NaN,"y":0}',
            '{"op":"noop","op":"noop"}',
            '{"op":"shell"}',
            '["click"]',
            "click(1, 2)",
            '{"op":"noop"} {"op":"noop"}',
            '{"op":"noop","extra":true}',
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_action(bad)

    def test_noop_when_done_uncertain_or_invalid(self):
        for responses in (['{"op":"noop"}'], ["uncertain"], ["malformed"]):
            generate = Mock(side_effect=responses)
            model = MageVL(generate=generate)
            action = model.next_action(
                Clip((frame("blue"), frame("blue", 100000))), "Open the preview"
            )
            self.assertEqual(action, {"op": "noop"})
            self.assertEqual(generate.call_count, len(responses))

    def test_replacement_after_failed_coverage_checks_prerequisites_and_result(self):
        clip = Clip((frame("gray"), frame("gray", 100000)))
        first = dict(op="click", task="Select field", expected_result="Field highlighted")
        replacement = [
            dict(op="key", task="Press Ctrl + F", expected_result="Find field focused"),
            dict(op="type", task="needle", expected_result="Matching word highlighted"),
        ]
        responses = [
            json.dumps(dict(method="general", steps=[first])),
            json.dumps(dict(success_criteria=["Field highlighted"], coverage="missing")),
            json.dumps(dict(steps=replacement)),
        ]
        generate = Mock(side_effect=[*responses, "true", "true"])
        generate.supports_schema = True
        goal = "Find the word needle"
        allowed = KEYBOARD | {"click"}
        plan = MageVL(generate=generate).create_plan(clip, goal, allowed=allowed)
        self.assertEqual([s["op"] for s in plan["steps"]], ["hotkey", "type"])
        self.assertEqual(plan["success_criteria"], [s["expected_result"] for s in replacement])
        for call in generate.call_args_list[2:]:
            self.assertTrue(call.kwargs["video"])
            self.assertIn(goal, call.args[1])
            self.assertNotIn("Field highlighted", call.args[1])
        for verdicts in (["false"], ["true", "false"], ["true", "invalid"]):
            generate = Mock(side_effect=[*responses, *verdicts])
            with self.subTest(verdicts=verdicts), self.assertRaises(IncompletePlan):
                MageVL(generate=generate).create_plan(clip, goal, allowed=allowed)
        for alternate in ([], [first], [dict(op="open_app", task="Run", expected_result="Open")]):
            generate = Mock(side_effect=[*responses[:2], json.dumps(dict(steps=alternate))])
            with self.subTest(alternate=alternate), self.assertRaises(InvalidPlan):
                MageVL(generate=generate).create_plan(clip, goal, allowed=allowed)

    def test_model_summaries_and_suggestions(self):
        generate = Mock(
            side_effect=[
                "The form is visible.",
                '{"op":"type","text":"private"}',
                "NO_CHANGE",
                "Saved. ",
                '{"op":"noop"}',
            ]
        )
        model = MageVL(generate=generate)
        with History(
            self.path, model=model, goal="Complete the form", suggest=True, recognize=lambda _: []
        ) as h, Timeline(on_event=h.accept) as timeline:
            timeline.publish(frame("white", 0))
            for i, color in enumerate(("white", "white", "black", "red")):
                timeline.publish(frame(color, 100_000 + i * 1_000_000))
        records = list(read_log(self.path))
        self.assertEqual(
            [r.kind for r in records], ["screen", "suggestion", "screen", "suggestion"]
        )
        self.assertEqual(records[0].meta["model"], "Mage-VL")
        self.assertEqual(records[1].meta["action"], {"op": "type", "characters": 7})
        self.assertEqual(records[2].meta["previous_seq"], 4)
        self.assertEqual(records[3].meta["action"], {"op": "noop"})
        self.assertNotIn("private", self.path.read_text() + self.output.getvalue())
        self.assertEqual([len(call.args[0]) for call in generate.call_args_list], [2, 2, 4, 4, 4])
        self.assertTrue(all(call.kwargs["video"] for call in generate.call_args_list))

    def test_live_coalesces_and_discards_obsolete_suggestion(self):
        entered, release = threading.Event(), threading.Event()

        def describe(clip, hints, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return "First" if clip.last.seq == 2 else "Last"

        model = Mock()
        model.summarize.side_effect = describe
        model.next_action.side_effect = [{"op": "click", "x": 0.5, "y": 0.5}, {"op": "noop"}]
        with History(
            self.path,
            model=model,
            goal="Open",
            suggest=True,
            background=True,
            recognize=lambda _: [],
        ) as h, Timeline(on_event=h.accept) as t:
            t.publish(frame("white"))
            t.publish(frame("white", 100_000))
            self.assertTrue(entered.wait(2))
            t.publish(frame("red", 1_000_000))
            t.publish(frame("black", 2_000_000))
            release.set()
        rows = list(read_log(self.path))
        self.assertEqual([r.meta["source_seq"] for r in rows], [2, 4, 4])
        self.assertEqual(rows[-1].meta["action"]["op"], "noop")

    def test_sandbox_uses_real_proposal_and_independent_verification(self):
        # Deliberately miss. A model claiming success cannot override the fixture.
        generate = Mock(
            side_effect=[
                '{"steps":[{"op":"click","task":"Open preview","expected_result":"Preview opens"}]}',
                '{"success_criteria":["Preview open"],"coverage":"covered"}',
                "Preview ready",
                '{"op":"click","x":0,"y":0}',
                *(["NO_CHANGE", '{"step_status":"achieved","evidence":"Preview opens"}'] * 3),
            ]
        )
        with patch("nanomage.mage.load_generator", return_value=generate) as loader, patch(
            "sys.argv",
            ["nanomage", "sandbox", "--planner", "memory", "--goal", "Open preview", "--record", str(self.path)],
        ), patch("nanomage.history.History._hints", return_value=None):
            cli.main()
        loader.assert_called_once()
        result = json.loads(self.output.getvalue())
        self.assertEqual(result["status"], "dispatched")
        self.assertFalse(result["preview_open"])
        self.assertIsNone(result["after"])
        self.assertEqual(list(read_log(self.path))[-1].meta["text"], "no_visible_change")

    def test_generated_actions_cannot_use_native_execute(self):
        with patch(
            "sys.argv", ["nanomage", "gui", "--window", "7", "--goal", "open", "--execute"]
        ), patch.object(cli, "native_backend") as mac:
            with self.assertRaises(SystemExit):
                cli.main()
            mac.assert_not_called()

    def test_interrupt_drops_pending_proposal(self):
        model = Mock()
        model.summarize.return_value = "Dialog"
        model.next_action.return_value = {"op": "click", "x": 0.2, "y": 0.3}
        with History(
            self.path,
            model=model,
            goal="Open",
            suggest=True,
            background=True,
            recognize=lambda _: [],
        ) as h, Timeline(on_event=h.accept) as t:
            t.publish(frame("red"))
            t.publish(frame("red", 100000))
            t.publish(Event("interrupt", 1))
        self.assertNotIn("suggestion", self.path.read_text())


if __name__ == "__main__":
    unittest.main()
