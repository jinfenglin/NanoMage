"""Compound desktop requests retain every objective through planning and grounding."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

from nanomage.actions import KEYBOARD
from nanomage.events import Timeline
from nanomage.execution import IncompletePlan, ordered_tasks
from nanomage.history import History
from nanomage.mage import MageVL
from nanomage.media import video_event
from nanomage.runner import run_loop
from nanomage.video import Clip
from tests.test_execution import Window


TASKS = ["open the document", "find the next match"]
GOAL = " and ".join(TASKS)
OPS = KEYBOARD | {"click", "ask"}


def group(*steps):
    return json.dumps(
        {"steps": [dict(op=op, task=task, expected_result=result) for op, task, result in steps]}
    )


FIRST = group(("key", "Press Ctrl+O", "Dialog open"), ("key", "Return", "Document visible"))
LAST = group(("hotkey", "Early shortcut guess", "Next match highlighted"))


class CompoundPlanTests(unittest.TestCase):
    def setUp(self):
        self.clip = Clip(
            tuple(video_event(Image.new("RGB", (32, 32)), t, "sandbox") for t in (0, 100000))
        )

    def test_verbatim_partition_preserves_user_text(self):
        self.assertEqual(
            ordered_tasks("Open Report and then Find XYZ", ["open report", "find xyz"]),
            ["Open Report", "Find XYZ"],
        )
        for parts in (TASKS[::-1], TASKS[:1], [TASKS[0], "submit"], [TASKS[0], 12]):
            self.assertFalse(ordered_tasks(GOAL, parts))
        self.assertFalse(ordered_tasks(GOAL + " without submitting", TASKS))

    def test_quoted_text_stays_together(self):
        generate = Mock(
            side_effect=[
                group(("type", "Rock and roll", "Text entered")),
                json.dumps(dict(coverage="covered", success_criteria=["Text entered"])),
            ]
        )
        MageVL(generate=generate).create_plan(self.clip, 'Type "Rock and roll"', allowed=OPS)
        self.assertEqual(generate.call_count, 2)

    def test_mismatch_rejects_the_entire_proposal(self):
        for answer in ("0", "1", "invalid"):
            with self.subTest(answer=answer):
                generate = Mock(side_effect=[json.dumps(TASKS), FIRST, "1", LAST, answer])
                with self.assertRaises(IncompletePlan) as failure:
                    MageVL(generate=generate).create_plan(self.clip, GOAL, allowed=OPS)
                self.assertEqual(failure.exception.task, TASKS[1])

    def test_two_groups_ground_from_fresh_video_in_one_run(self):
        answers = [json.dumps(TASKS), FIRST, "1", LAST, "2", "Window visible"]
        actions = [
            dict(op="hotkey", keys=["ctrl", "o"]),
            dict(op="key", key="return"),
            dict(op="hotkey", keys=["ctrl", "g"]),
        ]
        for action in actions:
            answers.extend(
                [
                    json.dumps(action),
                    "Window changed",
                    json.dumps(dict(step_status="achieved", evidence="Expected change visible")),
                ]
            )
        answers.append(json.dumps(dict(goal_status="complete", evidence="Next match highlighted")))
        generate = Mock(side_effect=answers)
        generate.supports_schema = True
        window = Window()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with Timeline() as timeline, History(
            None, model=MageVL(generate=generate), recognize=lambda _: []
        ) as history:
            result = run_loop(
                window,
                timeline,
                history,
                GOAL,
                execute=True,
                allow_keyboard=True,
                dialogue=[],
                settle=0,
                plan_file=root / "plan.json",
            )
        self.assertEqual(result, {"status": "model_reports_done", "steps": 3})
        self.assertEqual(window.sent, actions)
        plan = json.loads((root / "plan.json").read_text())
        self.assertEqual(plan["success_criteria"], ["Document visible", "Next match highlighted"])
        self.assertEqual(plan["completed"][-1]["task"], TASKS[1])
        self.assertEqual([s["id"] for s in plan["completed"]], [1, 2, 3])
        self.assertEqual(len(plan["history"]), 3)
        self.assertTrue(all(c.kwargs["video"] for c in generate.call_args_list))
        self.assertNotIn("Early shortcut guess", generate.call_args_list[-4].args[1])
        self.assertIn("Next match highlighted", generate.call_args_list[-1].args[1])
