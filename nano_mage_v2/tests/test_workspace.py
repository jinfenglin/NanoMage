"""Desktop workspace protocol. Synthetic media and an in-memory input device."""

import asyncio
import json
import threading
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from PIL import Image

from chat.web import application, _desktop_owner
from fast.desktop import _controller_ids, _check_pointer
from fast.loop import ViewMismatch
from fast import FastLoop
from fast.policy import Decision, Review
from fast.questions import Questions
from fast.session import AgentSession
from harness import Target

HOTKEY = {"op": "hotkey", "keys": ["cmd", "f"]}
TYPE = {"op": "type", "text": "apples"}


class Device:
    target = Target("screen", 1, (0, 0, 160, 90))

    def __init__(self):
        self.sent = []

    def bind(self, command):
        return self.target

    def dispatch(self, command, binding, send):
        send(lambda: self.sent.append(command["op"]))

    def current(self, target):
        return self.target == target

    async def validate(self, *args):
        pass

    def close(self):
        pass


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = Device()
        self.policy = Mock()
        self.events = []
        self.loop = FastLoop(
            self.device, self.send, live=True, guard=self.device, policy=self.policy
        )
        self.addCleanup(self.loop.close)

    async def send(self, kind, **data):
        self.events.append((kind, data))
        if kind == "clock":
            start = data["id"] * 2
            self.loop.clock(data["id"], start)
            for dt in (0.2, 0.5):
                self.loop.frame(
                    start + dt, Image.new("RGB", (160, 90), (len(self.device.sent) * 70, 0, 0))
                )

    async def test_pause_during_decision_forces_new_video_and_decision(self):
        started, release = threading.Event(), threading.Event()

        def wait(*args, **kwargs):
            started.set()
            release.wait(3)
            return Decision("hotkey", action=HOTKEY)

        self.policy.decide.side_effect = wait
        self.loop.command("Open Find")
        work = asyncio.create_task(self.loop._turn(self.loop.revision))
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        self.assertTrue(self.loop.pause())
        self.assertFalse(self.loop.pause())
        release.set()
        await work
        self.assertFalse(self.device.sent)
        self.assertTrue(self.loop.queue.paused)
        self.assertTrue(self.loop.resume())
        self.assertFalse(self.loop.resume())
        self.policy.decide.side_effect = None
        self.policy.decide.return_value = Decision("reply", "Find is already open.")
        await self.loop._turn(self.loop.revision)
        self.assertFalse(self.device.sent)
        self.assertEqual(self.policy.decide.call_count, 2)
        first, second = self.policy.decide.call_args_list
        self.assertGreater(second.args[0].times[0], first.args[0].times[-1])

    async def test_resume_reviews_sent_action_without_replaying_old_queue(self):
        self.policy.decide.return_value = Decision("hotkey", action=HOTKEY, tail=(TYPE,))
        self.policy.review.return_value = Review("done", "Find and query visible")

        async def pause(kind, **data):
            await self.send(kind, **data)
            if kind == "receipt":
                self.assertTrue(self.loop.pause())

        self.loop.send = pause
        self.loop.command("Find apples")
        await self.loop._turn(self.loop.revision)
        self.assertEqual(self.device.sent, ["hotkey"])
        self.assertFalse(self.loop.pending)
        self.assertTrue(self.loop.resume())
        await self.loop._turn(self.loop.revision)
        self.policy.decide.assert_called_once()
        self.policy.review.assert_called_once()
        clip, _, action, _, pending, _ = self.policy.review.call_args.args
        self.assertEqual(action, HOTKEY)
        self.assertEqual(pending, ())
        self.assertNotEqual(clip.frames[0], clip.frames[-1])
        self.assertEqual(self.device.sent, ["hotkey"])
        self.assertEqual(self.loop.outcome, "done")

    async def test_pause_mid_dispatch_forbids_automatic_replay(self):
        started, release = threading.Event(), threading.Event()

        def dispatch(command, binding, send):
            send(lambda: self.device.sent.append("down"))
            started.set()
            release.wait(3)
            try:
                send(lambda: self.device.sent.append("unsafe"))
            finally:
                send(lambda: self.device.sent.append("up"), release=True)

        self.device.dispatch = dispatch
        self.policy.decide.return_value = Decision("hotkey", action=HOTKEY, tail=(TYPE,))
        self.loop.command("Find apples")
        work = asyncio.create_task(self.loop._turn(self.loop.revision))
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        self.assertTrue(self.loop.pause())
        release.set()
        await work
        self.assertTrue(self.loop.resume())
        await self.loop._turn(self.loop.revision)
        self.assertEqual(self.device.sent, ["down", "up"])
        self.assertTrue(self.loop.queue.waiting)
        self.assertEqual(self.events[-1][0], "wait")
        self.loop.cancel()
        self.assertFalse(self.loop.resume())

    async def test_retry_button_only_accepts_the_current_hold_once(self):
        self.policy.decide.return_value = Decision("hotkey", action=HOTKEY)
        self.policy.review.return_value = Review("failed", "No Find panel")
        self.loop.command("Find")
        await self.loop._turn(self.loop.revision)
        revision = self.loop.wait_revision
        session = AgentSession(self.send, self.loop, desktop=True)
        socket = Mock()
        incoming = asyncio.Queue()
        socket.receive = incoming.get
        for ticket in (revision - 1, revision, revision):
            incoming.put_nowait(
                {
                    "type": "websocket.receive",
                    "text": json.dumps({"op": "retry_step", "revision": ticket}),
                }
            )
        incoming.put_nowait({"type": "websocket.disconnect"})
        await session._receive(socket)
        self.assertEqual([kind for kind, _ in self.events[-3:]], ["skipped", "command", "skipped"])
        self.assertEqual(self.loop.goal, "Find")
        self.assertEqual(self.device.sent, ["hotkey"])
        await self.loop._turn(self.loop.revision)
        self.assertEqual(self.device.sent, ["hotkey", "hotkey"])
        self.assertNotEqual(revision, self.loop.wait_revision)

    async def test_ask_cannot_enqueue_model_output_or_change_revision(self):
        self.loop.command("Find apples")
        self.loop._set_plan([HOTKEY, TYPE])
        await self.send("clock", id=1)
        revision = self.loop.revision
        questions = Questions(self.loop, self.send)
        done = asyncio.Event()

        async def send(kind, **data):
            await self.send(kind, **data)
            if kind == "answer":
                done.set()

        questions.send = send
        result = 'action [{"op":"key","key":"return"}]'
        with patch(
            "fast.questions.describe_video", return_value=SimpleNamespace(text=result)
        ) as model:
            job = asyncio.create_task(questions.run())
            try:
                await questions.ask("What are you doing?")
                await asyncio.wait_for(done.wait(), 2)
                self.assertEqual(self.events[-1], ("answer", {"text": result}))
                self.assertIn("Find apples", model.call_args.args[2])
            finally:
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
        self.assertEqual(self.loop.revision, revision)
        self.assertFalse(self.device.sent)
        self.assertEqual(self.loop.pending, (HOTKEY, TYPE))
        self.assertFalse(self.loop.queue.pending)
        self.assertEqual(self.loop.goal, "Find apples")


class WorkspaceWebTests(unittest.TestCase):
    def test_standalone_landing_preserves_regular_chat(self):
        with TestClient(
            application(8792, "fast", workspace=True), base_url="http://127.0.0.1:8792"
        ) as c:
            self.assertIn('id="taskBody"', c.get("/").text)
            self.assertIn('id="agentBar"', c.get("/chat").text)
            with patch("inference.service", return_value={"token": "secret"}) as service:
                self.assertEqual(c.get("/desktop/status").json(), {"ready": True})
                service.assert_called_once_with("fast", "status")

    @unittest.skipUnless(sys.platform == "darwin", "macOS controller protection")
    def test_no_second_live_controller_across_ports(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp, patch(
            "chat.web.WORKSPACE", Path(temp) / "assets"
        ):
            with _desktop_owner(True), _desktop_owner(False):
                with self.assertRaisesRegex(RuntimeError, "Live control is active"):
                    with _desktop_owner(True):
                        self.fail("A second live session was allowed.")
            with _desktop_owner(True):
                pass

    @unittest.skipUnless(sys.platform == "darwin", "macOS window enumeration")
    def test_guard_blocks_pointer_under_controller_but_allows_covered_window(self):
        panel = dict(title="NanoMage · Desktop controller", window_id=21, bounds=[-75, 30, 30, 25])
        workspace = dict(title="NanoMage · Desktop", window_id=40, bounds=[-100, 0, 100, 100])
        editor = dict(title="Editor", window_id=41, bounds=[-100, 0, 100, 100])
        target = Target("screen", 2, (-100, 0, 100, 100))
        normal = [editor, workspace]
        with patch(
            "harness.macos.windows", side_effect=lambda panels=False: [panel] if panels else normal
        ):
            self.assertEqual(_controller_ids(), {21, 40})
            _check_pointer({"x": 0.9, "y": 0.7}, target)
            with self.assertRaises(ViewMismatch):
                _check_pointer({"x": 0.9, "y": 0.7, "to_x": 0.4, "to_y": 0.4}, target)
            normal.reverse()
            with self.assertRaises(ViewMismatch):
                _check_pointer({"x": 0.9, "y": 0.7}, target)

    def test_asset_scope_and_shared_desktop_session(self):
        base = "http://127.0.0.1:8787"
        headers = {"host": "127.0.0.1:8787", "origin": base}
        with TestClient(application(8787), base_url=base) as c:
            for url in (
                "/desktop",
                "/desktop/",
                "/desktop/app.js",
                "/desktop/icons.js",
                "/desktop/compact.js",
                "/desktop/task.js",
                "/desktop/conversation.js",
                "/desktop/mark.svg",
                "/desktop/style.css",
                "/voice.js",
            ):
                response = c.get(url)
                self.assertEqual(response.status_code, 200, url)
                self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertEqual(c.get("/desktop/index.html").status_code, 404)
            self.assertEqual(c.get("/desktop/app.js", headers={"host": "other"}).status_code, 403)
            with c.websocket_connect("/agent", headers=headers) as socket:
                socket.send_json(dict(mode="preview", mic=False, size=[160, 90], workspace=True))
                self.assertEqual(socket.receive_json()["kind"], "ready")
                with c.websocket_connect("/agent", headers=headers) as other:
                    self.assertEqual(other.receive_json()["kind"], "error")
                with patch("fast.questions.stream_chat", return_value=iter(["Hello"])):
                    socket.send_json({"op": "ask", "text": "Hi"})
                    self.assertEqual(socket.receive_json()["kind"], "question")
                    self.assertEqual(socket.receive_json(), {"kind": "answer", "text": "Hello"})
                socket.send_json({"op": "command", "text": "Open Find"})
                command = socket.receive_json()
                self.assertEqual((command["kind"], command["fps"]), ("command", 10))
                self.assertEqual(socket.receive_json()["kind"], "phase")
                self.assertEqual(socket.receive_json()["kind"], "clock")
                socket.send_json({"op": "pause"})
                paused = socket.receive_json()
                self.assertEqual((paused["kind"], paused["fps"]), ("paused", 4))
                socket.send_json({"op": "resume"})
                resumed = socket.receive_json()
                self.assertEqual((resumed["kind"], resumed["fps"]), ("resumed", 10))
                self.assertEqual(socket.receive_json()["kind"], "phase")
                self.assertEqual(socket.receive_json()["kind"], "clock")
                socket.send_json({"op": "cancel"})
                cancelled = socket.receive_json()
                self.assertEqual((cancelled["kind"], cancelled["fps"]), ("cancelled", 4))
