"""Causality, policy ownership and planner isolation. No media devices needed."""

import os
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from PIL import Image

from nanomage.events import Timeline
from nanomage.history import History
from nanomage.mage import MageVL, TimedVideoProcessor
from nanomage.media import video_event
from nanomage.planning import AsyncContext, planner_for, _advice
from nanomage.runner import run_loop
from nanomage.video import Clip, RollingVideo, VideoStream


class Fixture:
    def __init__(self):
        self.posts = []
        self.color = "white"
        self.meta = dict(source="window", window_id=2, pid=1, bounds=[0, 0, 320, 180])

    def __call__(self):
        return Image.new("RGB", (320, 180), self.color), self.meta.copy()

    def focused(self):
        return True

    def dispatch(self, command, send):
        send(lambda: self.posts.append(command))
        self.color = "blue" if len(self.posts) == 1 else "green"


@contextmanager
def session(model, planner=None):
    recorded = []
    with History(None, model=model, recognize=lambda _: [], planner=planner) as history:

        def collect(event):
            recorded.append(event)
            if event.kind != "video":
                history.accept(event)

        with Timeline(on_event=collect) as timeline:
            yield timeline, history, recorded


class ClipTests(unittest.TestCase):
    def test_bounded_and_reset_on_geometry_or_gap(self):
        video = RollingVideo()
        src = Fixture()
        for i in range(90):
            image, meta = src()
            video.append(video_event(image, i * 50_000, **meta))
        self.assertLessEqual(len(video.frames), 32)
        clip = video.clip()
        self.assertEqual(len(clip.events), 4)
        self.assertEqual(clip.last.source_us, 89 * 50_000)
        video.append(video_event(image, 8_000_000, **meta))
        self.assertIsNone(video.clip())
        video.append(video_event(image, 8_100_000, **dict(meta, window_id=100)))
        self.assertIsNone(video.clip())
        self.assertEqual(len(clip.events), 4)
        with self.assertRaises(ValueError):
            Clip((clip.last,))
        with self.assertRaises(ValueError):
            Clip((clip.last, clip.last))

    def test_real_timestamps_replace_one_second_tags(self):
        vp = Mock(return_value={"frame_timestamps": [[0, 1, 2]]})
        timed = TimedVideoProcessor(vp, [0, 0.125, 0.410])
        self.assertEqual(timed(videos=[])["frame_timestamps"], [[0, 0.125, 0.410]])

    def test_capture_continues_while_inference_is_blocked(self):
        target = Fixture()
        in_flight = threading.Event()
        received = threading.Event()
        inputs = []

        def generate(frames, prompt, *, video, timestamps, limit):
            self.assertTrue(video)
            self.assertGreaterEqual(len(frames), 2)
            self.assertEqual(timestamps, sorted(set(timestamps)))
            inputs.append(prompt)
            if len(inputs) == 1:
                in_flight.set()
                self.assertTrue(received.wait(2))
            if "expected_result" in prompt and "Allowed operations:" in prompt:
                return '{"steps":[{"op":"click","task":"Open preview","expected_result":"Preview opens"}]}'
            if "success_criteria" in prompt:
                return '{"success_criteria":["Preview open"],"coverage":"covered"}'
            if "step_status" in prompt:
                return '{"step_status":"achieved","evidence":"Preview opened"}'
            if "goal_status" in prompt:
                return '{"goal_status":"complete","evidence":"Preview open"}'
            if "JSON object" in prompt:
                return '{"op":"click","x":0.5,"y":0.5}'
            if "Judge only" in prompt:
                return "COMPLETE"
            return "Export screen"

        def capture():
            if in_flight.is_set():
                received.set()
            return target()

        with session(MageVL(generate=generate)) as (timeline, history, events):
            with VideoStream(capture, timeline, 20) as stream:
                result = run_loop(
                    target, timeline, history, "Open preview", execute=True, stream=stream, settle=0
                )
            self.assertEqual(result, {"steps": 1, "status": "model_reports_done"})
            self.assertEqual(len(inputs), 7)
            receipt = next(e for e in events if e.kind == "receipt")
            check = next(e for e in events if e.kind == "verification" and "frame_seqs" in e.meta)
            seq = check.meta["frame_seqs"]
            self.assertLess(seq[0], receipt.seq)
            self.assertGreaterEqual(len(seq), 3)
            self.assertTrue(all(events[i - 1].source_us >= receipt.available_us for i in seq[1:]))

    def test_no_false_success_without_dispatch(self):
        target = Fixture()
        model = Mock()
        model.summarize.return_value = "Browser"
        model.verify_result.return_value = "complete"

        def decide(*args, **kwargs):
            target.color = "gray"
            return (
                {"op": "click", "x": 0.1, "y": 0.1}
                if model.next_action.call_count == 1
                else {"op": "noop"}
            )

        model.next_action.side_effect = decide
        with session(model) as (t, h, _):
            self.assertEqual(
                run_loop(target, t, h, "Open a new tab", execute=True),
                {"status": "noop", "steps": 0},
            )
        self.assertFalse(target.posts)
        model.verify_result.assert_not_called()

    def test_each_explicit_step_requires_its_own_effect(self):
        target = Fixture()
        model = Mock()
        model.summarize.return_value = "Browser"
        model.next_action.return_value = {"op": "click", "x": 0.5, "y": 0.5}
        model.verify_result.return_value = "complete"
        with session(model) as (t, h, _):
            result = run_loop(
                target, t, h, "Open preview, then mark reviewed", execute=True, settle=0
            )
        self.assertEqual(result["steps"], 2)
        self.assertEqual(
            [c.args[1] for c in model.verify_result.call_args_list],
            ["Open preview", "mark reviewed"],
        )
        self.assertTrue(all(isinstance(c.args[0], Clip) for c in model.next_action.call_args_list))


class ContextTests(unittest.TestCase):
    def test_blocked_planner_cannot_stall_the_loop_or_its_shutdown(self):
        blocked, release = threading.Event(), threading.Event()

        def slow(goal, events):
            blocked.set()
            release.wait(5)
            return {"context": "old workspace", "subgoals": ["obsolete"]}

        def decide(*args, **kwargs):
            self.assertTrue(blocked.wait(1))
            self.assertFalse(release.is_set())
            return {"op": "noop"}

        model = Mock()
        model.summarize.return_value = "Browser"
        model.next_action.side_effect = decide
        try:
            with session(model, slow) as (t, h, _):
                result = run_loop(Fixture(), t, h, "Open and review", execute=True, timeout=2)
                self.assertEqual(result["status"], "noop")
        finally:
            release.set()
        h.context.thread.join(1)
        self.assertFalse(h.context.snapshot())

    def test_newest_update_only_and_no_commands_in_plan(self):
        with self.assertRaises(ValueError):
            _advice({"context": "x", "subgoals": [], "action": {"op": "click"}})
        first, release, latest = threading.Event(), threading.Event(), threading.Event()
        requests = []

        def plan(goal, events):
            requests.append(goal)
            if goal == "first":
                first.set()
                release.wait(2)
            if goal == "latest":
                latest.set()
            return {"context": goal, "subgoals": ["check account"]}

        context = AsyncContext(None, plan)
        self.addCleanup(context.close)
        context.update("first", complex_task=True)
        self.assertTrue(first.wait(1))
        context.update("dropped", complex_task=True)
        context.update("latest", complex_task=True)
        release.set()
        self.assertTrue(latest.wait(1))
        with context.cv:
            self.assertTrue(context.cv.wait_for(lambda: bool(context.notes), 1))
        self.assertEqual(context.snapshot(), ("latest", "check account"))
        self.assertEqual(requests, ["first", "latest"])
        context.invalidate()
        self.assertFalse(context.snapshot())

    def test_planner_feedback_is_context_only(self):
        def plan(goal, events):
            return {"context": "workspace", "subgoals": ["review export"]}

        model = Mock()
        model.next_action.return_value = {"op": "noop"}
        with session(model, plan) as (t, h, _):

            def summarize(*args, **kwargs):
                with h.context.cv:
                    self.assertTrue(h.context.cv.wait_for(lambda: bool(h.context.notes), 1))
                return "Export"

            model.summarize.side_effect = summarize
            run_loop(Fixture(), t, h, "Open and review", execute=True)
            self.assertEqual(
                model.next_action.call_args.kwargs["context"], ("workspace", "review export")
            )
            model.verify_result.assert_not_called()

    def test_profile_sends_text_only(self):
        with patch.dict(
            os.environ,
            {"QWEN_API_URL": "http://127.0.0.1:8000/v1/chat/completions", "QWEN_MODEL_ID": "local"},
        ), patch("requests.post") as post:
            post.return_value.json.return_value = {
                "choices": [{"message": {"content": '{"context":"x","subgoals":[]}'}}]
            }
            result = planner_for("qwen")("review file", ("export opened",))
            self.assertEqual(result["context"], "x")
            self.assertTrue(
                all(
                    isinstance(m["content"], str) for m in post.call_args.kwargs["json"]["messages"]
                )
            )
