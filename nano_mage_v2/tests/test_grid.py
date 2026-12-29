"""Isolated grid tests. The agent and queue run without a desktop or model service."""

import io
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from fast.policy import Decision
from grid.server import Board, application
from harness import ActionQueue
from streams.speech import CHUNK_BYTES, SpeechBuffer
from streams.wire import HEADER, MIC, SCREEN

ORIGIN = "http://127.0.0.1:8791"


class GridTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(application(8791, 8, 12, 3), base_url=ORIGIN))

    def test_defaults_limits_and_origin(self):
        page = self.client.get("/")
        self.assertIn('id="rows" type="number" min="2" max="30" required value="8"', page.text)
        self.assertIn('value="12"', page.text)
        self.assertIn('value="3"', page.text)
        self.assertIn("display-capture=()", page.headers["permissions-policy"])
        for name in ("grid.js", "grid.css", "score.js", "capture.js", "microphone.js", "mark.svg"):
            self.assertEqual(self.client.get("/" + name).status_code, 200)
        self.assertEqual(self.client.get("/server.py").status_code, 404)
        self.assertEqual(self.client.get("/", headers={"host": "other"}).status_code, 403)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                "/trial", headers={"host": "127.0.0.1:8791", "origin": "https://other"}
            ):
                pass
        for args in [(0,), (8791, 1, 2, 3), (8791, 3, 31, 3), (8791, 3, 3, 0), (8791, 3, 3, 501)]:
            with self.assertRaises(ValueError):
                application(*args)

    def test_scope_and_one_click_limit(self):
        board = Board(300, 200)
        queue = ActionQueue(board, execute=True, allow_keyboard=True)
        self.addCleanup(queue.close)
        for action in [{"op": "key", "key": "return"}, {"op": "move", "x": 0, "y": 0}]:
            queue.resume()
            queue.submit(action)
            self.assertEqual(queue.step().status, "blocked")
        queue.resume()
        self.assertIsNone(board.point)
        queue.submit(dict(op="click", x=1, y=0))
        self.assertEqual(queue.step().status, "dispatched")
        queue.submit(dict(op="click", x=0, y=1))
        self.assertEqual(queue.step().status, "blocked")
        self.assertEqual(board.point, (299, 0))

    def session(self, mic=False):
        ws = self.enterContext(
            self.client.websocket_connect(
                "/trial", headers={"host": "127.0.0.1:8791", "origin": ORIGIN}
            )
        )
        ws.send_json(dict(width=300, height=200, mic=mic))
        self.assertEqual(ws.receive_json(), dict(kind="ready"))
        return ws

    def frames(self, ws, size=(300, 200)):
        self.assertEqual(ws.receive_json()["kind"], "phase")
        clock = ws.receive_json()
        self.assertEqual(clock["kind"], "clock")
        ws.send_json(dict(op="clock", id=clock["id"], stamp=2))
        data = io.BytesIO()
        Image.new("RGB", size, "white").save(data, format="JPEG")
        for t in [2.1, 2.35]:
            ws.send_bytes(HEADER.pack(SCREEN, t) + data.getvalue())
        self.assertEqual(ws.receive_json()["kind"], "phase")

    def test_speech_timestamp_through_click(self):
        segmenter = SpeechBuffer(vad=lambda data, rate: any(data))
        with patch("fast.session.SpeechBuffer", return_value=segmenter), patch(
            "grid.server.recognizer", return_value=lambda phrase: "Computer, click blue"
        ), patch(
            "fast.policy.MagePolicy.decide",
            return_value=Decision("click", action=dict(op="click", x=0.75, y=0.5)),
        ) as decide:
            ws = self.session(mic=True)
            for i in range(6):
                pcm = (b"1" if i < 3 else b"\0") * CHUNK_BYTES
                ws.send_bytes(HEADER.pack(MIC, 0.2 * i) + pcm)
            hearing = ws.receive_json()
            self.assertEqual((hearing["kind"], hearing["fps"]), ("hearing", 8))
            command = ws.receive_json()
            self.assertEqual(command["source"], "voice")
            self.assertEqual(command["fps"], 10)
            self.assertAlmostEqual(command["speech_end"], 0.6)
            self.frames(ws)
            self.assertEqual(
                ws.receive_json(),
                {"kind": "proposal", "action": {"op": "click", "x": 0.75, "y": 0.5}, "step": 1},
            )
            self.assertEqual(ws.receive_json(), {"kind": "click", "point": [224, 100]})
            self.assertEqual(decide.call_count, 1)
            self.assertEqual(decide.call_args.args[1:], ("click blue", [], []))
            self.assertEqual(decide.call_args.args[0].times, (2.1, 2.35))

    def test_idle_board_slows_down_then_restores_rate_on_change(self):
        with patch("fast.policy.MagePolicy.prefill"):
            ws = self.session()
            for t, color in [(0, "red"), (0.5, "red"), (1, "red"), (1.5, "red"), (2, "blue")]:
                data = io.BytesIO()
                Image.new("RGB", (300, 200), color).save(data, format="JPEG")
                ws.send_bytes(HEADER.pack(SCREEN, t) + data.getvalue())
            ws.send_json(dict(op="cancel"))
            for fps in (2, 4):
                self.assertEqual(ws.receive_json(), {"kind": "capture_rate", "fps": fps})
            self.assertEqual(ws.receive_json()["kind"], "cancelled")

    def test_silence_tail_on_gap_or_partial_packet(self):
        gate = SpeechBuffer(vad=lambda data, rate: any(data))
        for i in range(2):
            list(gate.feed(i * 0.2, b"1" * CHUNK_BYTES))
        list(gate.feed(0.4, bytes(1200)))
        final = gate.finish()
        self.assertAlmostEqual(final.speech_end, 0.4)
        self.assertAlmostEqual(final.end, 0.4375)

    def test_no_click_on_bad_dimensions_or_keyboard(self):
        for decision, size in [
            (Decision("key", action=dict(op="key", key="return")), (300, 200)),
            (Decision("click", action=dict(op="click", x=0, y=1)), (310, 200)),
        ]:
            with patch("fast.policy.MagePolicy.decide", return_value=decision):
                ws = self.session()
                ws.send_json(dict(op="command", text="Test"))
                command = ws.receive_json()
                self.assertEqual((command["kind"], command["fps"]), ("command", 10))
                self.frames(ws, size)
                reply = ws.receive_json()
                self.assertEqual((reply["kind"], reply["fps"]), ("reply", 4))
                ws.close()
