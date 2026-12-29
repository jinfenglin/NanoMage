"""Check the Windows grid bridge without a GPU or system input."""

import asyncio
import base64
import io
import json
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from grid.mouse import WindowsMouse
from grid.server import Board
from harness import ActionQueue, Target
from harness import windows as native
from harness.focus import Recipient
from inference.cuda import CudaWorker
from inference.cuda_worker import generate
from streams import VideoClip
from tests.test_grid_mouse import picture


class WorkerTests(unittest.TestCase):
    def test_startup_probes_a_synthetic_board_before_serving(self):
        proc = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(b'{"ready":true}\n'))
        worker = CudaWorker()
        with patch("inference.cuda.subprocess.Popen", return_value=proc), patch.object(
            worker.policy, "decide"
        ) as decide:
            with worker:
                decide.assert_called_once()
                clip, goal, history = decide.call_args.args
                self.assertEqual((goal, history), ("Click the red cell.", []))
                self.assertEqual(clip.frames[0].getpixel((384, 384)), (255, 0, 0))
                self.assertEqual(decide.call_args.kwargs, {"limit": 1})
            self.assertTrue(proc.stdin.closed)
            self.assertTrue(proc.stdout.closed)

    def test_real_timestamps_and_one_checked_operation(self):
        worker = CudaWorker()
        worker.proc = Mock(stdin=io.BytesIO())
        worker.proc.poll.return_value = None
        response = 'action {"op":"click","x":0.1,"y":0.2}'
        worker.lines.put(json.dumps(dict(text=response)))
        clip = VideoClip((Image.new("RGB", (32, 32), "red"),) * 2, (3, 3.25))
        decision = worker.policy.decide(clip, "Click the red cell.", [], limit=1)
        self.assertEqual(decision.action, dict(op="click", x=0.1, y=0.2))
        request = json.loads(worker.proc.stdin.getvalue())
        self.assertEqual(request["times"], [0, 0.25])
        self.assertIn("Click the red cell.", request["prompt"])
        self.assertRegex(response, request["grammar"])
        with Image.open(io.BytesIO(base64.b64decode(request["frames"][0]))) as im:
            self.assertEqual(im.getpixel((0, 0)), (255, 0, 0))
        worker.lines.put(json.dumps(dict(text='action {"op":"shell"}')))
        with self.assertRaises(ValueError):
            worker.policy.decide(clip, "Click the red cell.", [], limit=1)

    def test_sglang_prefill_and_decision_use_same_video(self):
        worker = CudaWorker()
        worker.proc = Mock(stdin=io.BytesIO())
        worker.proc.poll.return_value = None
        clip = VideoClip((Image.new("RGB", (32, 32), "red"),) * 2, (3, 3.25))
        worker.lines.put(json.dumps(dict(text="")))
        worker.policy.prefill(clip)
        action = 'action {"op":"click","x":0.1,"y":0.2}'
        worker.lines.put(json.dumps(dict(text=action)))
        worker.policy.decide(clip, "Click red", [], limit=1)
        warm, decision = map(json.loads, worker.proc.stdin.getvalue().splitlines())
        engine = Mock()
        meta = dict(finish_reason=dict(type="stop"), cached_tokens=0, completion_tokens=0)
        engine.generate.return_value = dict(text="", meta_info=meta)
        self.assertEqual(generate(engine, warm)["text"], "")
        request = engine.generate.call_args.kwargs
        self.assertEqual(request["sampling_params"], dict(temperature=0, max_new_tokens=0))
        engine.generate.return_value = dict(
            text=action, meta_info=dict(meta, cached_tokens=999, completion_tokens=20)
        )
        with self.assertRaisesRegex(RuntimeError, "prefill"):
            generate(engine, warm)
        self.assertEqual(generate(engine, decision), dict(text=action, cached_tokens=999))
        actual = engine.generate.call_args.kwargs
        self.assertEqual(actual["video_data"], request["video_data"])
        self.assertTrue(actual["prompt"].startswith(request["prompt"]))
        self.assertRegex(action, actual["sampling_params"]["regex"])

    def test_worker_exit_and_timeout_fail_closed(self):
        worker = CudaWorker()
        worker.proc = Mock()
        worker.lines.put(None)
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            worker._response(0)
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            worker._response(0)
        worker.proc.stdin.close.assert_called_once()


class WindowsForegroundTests(unittest.TestCase):
    def setUp(self):
        self.mouse = WindowsMouse()
        self.window = Target("window", 42, (0, 0, 1280, 960), 33)
        self.enterContext(patch.object(native, "require_input"))
        api = self.enterContext(patch.object(native.win, "api")).return_value
        api.GetForegroundWindow.return_value = self.window.id
        self.owner = self.enterContext(patch.object(native, "_owner"))
        self.browser = self.enterContext(patch.object(native.native, "_is_browser", return_value=True))
        self.identity = self.enterContext(
            patch.object(native.native, "_identity", return_value=(33, 1, "Chrome_WidgetWin_1"))
        )

    def test_active_chrome_and_localized_edge_titles(self):
        for suffix in ("", " - Google Chrome", " 和另外 1 个页面 - 个人 - Microsoft\u200b Edge"):
            with self.subTest(suffix=suffix):
                self.owner.return_value = Recipient(self.window, self.mouse.title + suffix)
                self.assertEqual(self.mouse.front(), self.window)
                self.owner.assert_called_with(self.window.id)
                self.browser.assert_called_with(self.window.pid)

    def test_requires_current_round_and_browser_window(self):
        title = self.mouse.title
        for wrong in ("Voice grid · NanoMage v2", "Other " + title, title + "f - Google Chrome"):
            self.owner.return_value = Recipient(self.window, wrong)
            with self.assertRaises(InterruptedError):
                self.mouse.front()
        self.owner.return_value = Recipient(self.window, title)
        self.browser.return_value = False
        with self.assertRaises(InterruptedError):
            self.mouse.front()
        self.browser.return_value = True
        self.identity.return_value = (33, 1, "OtherWindow")
        with self.assertRaises(InterruptedError):
            self.mouse.front()


class WindowsMouseTests(unittest.TestCase):
    def setUp(self):
        owner = Target("window", 2, (-1280, -40, 420, 360), 33)
        self.mouse = mouse = WindowsMouse()
        mouse.front = Mock(return_value=owner)
        mouse._input = Mock(return_value=(1, (50, 50)))
        mouse.arm()
        window, board = picture()
        with patch.object(native.win, "capture", return_value=window):
            asyncio.run(mouse.prepare(board))
        self.queue = self.enterContext(ActionQueue(Board(300, 200, mouse), execute=True))
        self.queue.submit(dict(op="click", x=0.5, y=0.5))
        self.events = []
        self.adapter = self.enterContext(patch.object(native, "Windows")).return_value
        self.adapter.target = owner
        self.adapter.dispatch.side_effect = self.dispatch

    def dispatch(self, command, binding, send):
        def move():
            self.events.append(command["point"])
            self.mouse._input.return_value = (2, command["point"])
            self.mouse.hover.set()

        send(move)
        send(lambda: self.events.append("down"))
        send(lambda: self.events.append("up"), release=True)

    def test_chrome_hover_and_receipt(self):
        self.assertEqual(self.queue.step().status, "dispatched")
        self.assertEqual(self.events, [(-1135, 120), "down", "up"])
        self.adapter.close.assert_called_once()

    def test_input_interrupts_before_move(self):
        self.mouse._input.return_value = (2, (50, 50))
        self.assertEqual(self.queue.step().status, "blocked")
        self.assertFalse(self.events)

    def test_focus_loss_after_hover(self):
        def hover(timeout):
            self.mouse.front.return_value = None
            return True

        with patch.object(self.mouse.hover, "wait", side_effect=hover):
            self.assertEqual(self.queue.step().status, "partial")
        self.assertEqual(len(self.events), 1)

    def test_unconfirmed_hover_blocks_down(self):
        with patch.object(self.mouse.hover, "wait", return_value=False):
            self.assertEqual(self.queue.step().reason, "grid_hover_unconfirmed")
        self.assertEqual(len(self.events), 1)
