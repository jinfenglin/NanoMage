"""Native grid checks. Never send an event to the real desktop in this suite."""

import asyncio
import io
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image, ImageDraw
from fastapi.testclient import TestClient

from fast import Decision
from grid.mouse import InputStamp, Mouse, desktop_point, locate_board
from grid.server import Board, application
from harness import ActionQueue, Target
from streams.wire import HEADER, SCREEN


def picture():
    board = Image.new("RGB", (300, 200), "#e9edf5")
    ImageDraw.Draw(board).rectangle((125, 75, 185, 135), fill="#ef414e")
    window = Image.new("RGB", (420, 360), "white")
    ImageDraw.Draw(window).rectangle((65, 105, 224, 214), fill="#00c08b")
    window.paste(board.resize((150, 100)), (70, 110))
    return window, board


class GeometryTests(unittest.TestCase):
    def test_scaled_board_and_negative_display_origin(self):
        window, board = picture()
        rect = locate_board(window, board)
        self.assertEqual(rect, (70, 110, 220, 210))
        for src, expected in [
            ((0, 0), (-1210, 70)),
            ((299, 199), (-1061, 169)),
            ((150, 100), (-1135, 120)),
        ]:
            self.assertEqual(desktop_point(rect, (-1280, -40), board.size, src), expected)
        for outside in ((-1, 0), (0, -1), (300, 0), (0, 200)):
            with self.assertRaises(InterruptedError):
                desktop_point(rect, (0, 0), board.size, outside)

    def test_missing_partial_or_wrong_grid_is_blocked(self):
        window, board = picture()
        with self.assertRaises(ValueError):
            locate_board(window, Image.new("RGB", board.size, "blue"))
        with self.assertRaises(ValueError):
            locate_board(window, board.transpose(Image.Transpose.ROTATE_90))
        with self.assertRaises(ValueError):
            locate_board(window.crop((100, 80, 420, 360)), board)
        with self.assertRaises(ValueError):
            locate_board(Image.new("RGB", window.size, "white"), board)
        ImageDraw.Draw(window).rectangle((70, 105, 90, 112), fill="white")
        with self.assertRaises(ValueError):
            locate_board(window, board)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        origin = "http://127.0.0.1:8791"
        self.client = self.enterContext(TestClient(application(8791), base_url=origin))
        self.ws = self.enterContext(
            self.client.websocket_connect(
                "/trial", headers={"host": "127.0.0.1:8791", "origin": origin}
            )
        )

    def test_native_requires_boolean_opt_in(self):
        self.ws.send_json(dict(width=300, height=200, mic=False, mouse="true"))
        self.assertEqual(self.ws.receive_json()["kind"], "error")

    def test_auto_run_cannot_open_the_microphone(self):
        with patch("grid.server.recognizer") as recognizer:
            self.ws.send_json(dict(width=300, height=200, mic=True, auto=True))
            self.assertEqual(self.ws.receive_json()["kind"], "error")
            recognizer.assert_not_called()

    def test_auto_run_confirms_window_before_arming(self):
        mouse = Mock(title="Round token", wait_visible=AsyncMock())
        with patch("grid.mouse.Mouse", return_value=mouse):
            ws = self.ws
            ws.send_json(dict(width=300, height=200, mic=False, mouse=True, auto=True))
            self.assertEqual(ws.receive_json(), dict(kind="ready", mouseTitle=mouse.title))
            self.assertEqual(ws.receive_json(), dict(kind="mouse_ready"))
            mouse.wait_visible.assert_awaited_once()
            mouse.arm.assert_not_called()
            ws.send_json(dict(op="command", text="Click the red cell."))
            self.assertEqual(ws.receive_json()["kind"], "command")
            mouse.arm.assert_called_once()

    def test_auto_run_stops_if_registration_fails(self):
        mouse = Mock(
            title="Round token", wait_visible=AsyncMock(side_effect=InterruptedError("lost focus"))
        )
        with patch("grid.mouse.Mouse", return_value=mouse):
            ws = self.ws
            ws.send_json(dict(width=300, height=200, mic=False, mouse=True, auto=True))
            self.assertEqual(ws.receive_json()["kind"], "ready")
            self.assertEqual(ws.receive_json(), dict(kind="error", text="lost focus"))
            mouse.arm.assert_not_called()
            mouse.dispatch.assert_not_called()

    def test_permission_failure_cannot_fall_back_to_simulated_clicks(self):
        with patch("grid.mouse.Mouse", side_effect=PermissionError("permission denied")):
            self.ws.send_json(dict(width=300, height=200, mic=False, mouse=True))
            self.assertEqual(self.ws.receive_json(), dict(kind="error", text="permission denied"))

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS harness")
    def test_only_missing_permissions_are_reported(self):
        access = dict(
            host="Terminal",
            input=True,
            input_pane="Device Control and Data Access",
            screen_recording=False,
            accessibility=True,
        )
        with patch("harness.macos.permissions", return_value=access):
            self.ws.send_json(dict(width=300, height=200, mic=False, mouse=True))
            error = self.ws.receive_json()
        self.assertEqual(error["kind"], "error")
        self.assertIn("Terminal", error["text"])
        self.assertIn("Screen Recording", error["text"])
        self.assertNotIn("Accessibility", error["text"])
        self.assertNotIn(access["input_pane"], error["text"])

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS harness")
    def test_shared_input_and_accessibility_pane_is_named_once(self):
        access = dict(
            host="Terminal",
            input=False,
            input_pane="Accessibility",
            screen_recording=True,
            accessibility=False,
        )
        with patch("harness.macos.permissions", return_value=access):
            self.ws.send_json(dict(width=300, height=200, mic=False, mouse=True))
            error = self.ws.receive_json()
        self.assertEqual(error["kind"], "error")
        self.assertEqual(error["text"].count("Accessibility"), 1)
        self.assertNotIn("Screen Recording", error["text"])

    def test_native_receipt_does_not_score_the_proposal(self):
        mouse = Mock(title="Nonce", prepare=AsyncMock())

        def dispatch(point, send):
            send(lambda: None)
            send(lambda: None, release=True)

        mouse.dispatch.side_effect = dispatch
        with patch("grid.mouse.Mouse", return_value=mouse), patch(
            "fast.policy.MagePolicy.decide",
            return_value=Decision("click", action=dict(op="click", x=0.5, y=0.25)),
        ):
            ws = self.ws
            ws.send_json(dict(width=300, height=200, mic=False, mouse=True))
            self.assertEqual(ws.receive_json(), dict(kind="ready", mouseTitle="Nonce"))
            ws.send_json(dict(op="command", text="Click the red cell."))
            self.assertEqual(ws.receive_json()["kind"], "command")
            self.assertEqual(ws.receive_json()["kind"], "phase")
            clock = ws.receive_json()
            ws.send_json(dict(op="clock", id=clock["id"], stamp=1))
            buf = io.BytesIO()
            picture()[1].save(buf, format="JPEG")
            for t in (1.1, 1.35):
                ws.send_bytes(HEADER.pack(SCREEN, t) + buf.getvalue())
            self.assertEqual(ws.receive_json()["kind"], "phase")
            self.assertEqual(ws.receive_json()["kind"], "proposal")
            self.assertEqual(ws.receive_json(), dict(kind="mouse_sent"))
            mouse.arm.assert_called_once()
            mouse.prepare.assert_awaited_once()
            mouse.dispatch.assert_called_once()
            self.assertEqual(mouse.dispatch.call_args.args[0], (150, 50))


@unittest.skipUnless(sys.platform == "darwin", "Quartz mocks require macOS")
class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch(
                "harness.macos.permissions",
                return_value={"input": True, "screen_recording": True, "accessibility": True},
            )
        )
        owner = Target("window", 2, (100, 100, 420, 360), 33)
        self.front = self.enterContext(patch("grid.mouse.front_window", return_value=owner))
        self.start = InputStamp((0, 0, 0), 0, 0, 10)
        self.stamp = self.enterContext(patch("grid.mouse.input_stamp", return_value=self.start))
        self.covered = self.enterContext(patch("grid.mouse.check_point"))
        self.enterContext(
            patch("harness.macos.screens", return_value=[{"id": 4, "bounds": (0, 0, 1000, 800)}])
        )
        self.display = self.enterContext(patch("harness.macos.MacOS")).return_value
        self.cursor = self.enterContext(
            patch("Quartz.CGEventGetLocation", return_value=SimpleNamespace(x=245, y=260))
        )
        self.mouse = Mouse()
        self.mouse.arm()
        self.mouse.rect = (70, 110, 220, 210)
        self.mouse.size = (300, 200)
        self.posted = []
        self.queue = ActionQueue(Board(300, 200, self.mouse), execute=True)
        self.addCleanup(self.queue.close)
        self.queue.submit(dict(op="click", x=0.5, y=0.5))

        def dispatch(cmd, binding, send):
            send(lambda: self.posted.append(cmd["op"]))
            if cmd["op"] == "move":
                self.mouse.hover.set()
            else:
                send(lambda: self.posted.append("up"), release=True)

        self.display.dispatch.side_effect = dispatch

    def test_move_before_click_and_release(self):
        self.assertEqual(self.queue.step().status, "dispatched")
        self.assertEqual(self.posted, ["move", "click", "up"])
        self.assertEqual(self.covered.call_count, 2)

    def test_window_changes_before_down(self):
        self.front.side_effect = [self.mouse.owner, self.mouse.owner, None]
        self.assertEqual(self.queue.step().status, "partial")
        self.assertEqual(self.posted, ["move"])

    def test_small_drift_during_inference_allows_verified_click(self):
        window, board = picture()
        self.stamp.return_value = self.start._replace(moves=12)
        self.cursor.return_value = SimpleNamespace(x=247, y=261)
        with patch("grid.mouse.capture_window", return_value=window):
            asyncio.run(self.mouse.prepare(board))
        self.cursor.return_value = SimpleNamespace(x=245, y=260)
        self.assertEqual(self.queue.step().status, "dispatched")
        self.assertEqual(self.posted, ["move", "click", "up"])

    def test_takeover_during_inference_still_blocks_before_capture(self):
        with patch("grid.mouse.capture_window") as capture:
            for changes, reason in [
                (dict(buttons=(0, 1, 0), moves=11), "mouse button"),
                (dict(keys=1, moves=11), "key"),
                (dict(scrolls=1, moves=11), "Scrolling"),
                (dict(moves=20), "Pointer moved"),
            ]:
                with self.subTest(changes=changes), self.assertRaisesRegex(
                    InterruptedError, reason
                ):
                    self.stamp.return_value = self.start._replace(**changes)
                    asyncio.run(self.mouse.prepare(picture()[1]))
            self.stamp.return_value = self.start._replace(moves=11)
            self.cursor.return_value = SimpleNamespace(x=249, y=260)
            with self.assertRaisesRegex(InterruptedError, "Pointer moved"):
                asyncio.run(self.mouse.prepare(picture()[1]))
            capture.assert_not_awaited()
        self.assertEqual(self.posted, [])

    def test_motion_during_capture_is_never_forgiven(self):
        window, board = picture()
        self.stamp.side_effect = [self.start, self.start._replace(moves=11)]
        with patch("grid.mouse.capture_window", return_value=window), self.assertRaisesRegex(
            InterruptedError, "Pointer moved"
        ):
            asyncio.run(self.mouse.prepare(board))
        self.assertEqual(self.posted, [])

    def test_motion_after_hover_blocks_mouse_down(self):
        self.stamp.side_effect = [self.start, self.start, self.start._replace(moves=11)]
        result = self.queue.step()
        self.assertEqual(result.status, "partial")
        self.assertIn("Pointer moved", result.reason)
        self.assertEqual(self.posted, ["move"])

    def test_escape_blocks_move(self):
        self.stamp.side_effect = InterruptedError("Escape pressed.")
        result = self.queue.step()
        self.assertEqual(result.status, "blocked")
        self.assertIn("Escape", result.reason)
        self.assertEqual(self.posted, [])

    def test_covered_target_blocks_move(self):
        self.covered.side_effect = InterruptedError("grid_covered")
        self.assertEqual(self.queue.step().status, "blocked")
        self.assertEqual(self.posted, [])

    def test_no_hover_or_stale_hover_cannot_click(self):
        self.mouse.hover.set()
        with patch.object(self.mouse.hover, "wait", return_value=False):
            self.assertEqual(self.queue.step().reason, "grid_hover_unconfirmed")
        self.assertEqual(self.posted, ["move"])

    def test_wrong_cursor_position_blocks_click(self):
        self.cursor.return_value = SimpleNamespace(x=12, y=24)
        self.assertEqual(self.queue.step().reason, "pointer_moved")
        self.assertEqual(self.posted, ["move"])
