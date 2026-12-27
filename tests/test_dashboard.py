"""Isolated control-panel and queue tests. No desktop or microphone access."""

import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nanomage.address import Browser
from nanomage.dashboard import Dashboard, make_server
from nanomage.desktop import ScreenTarget
from nanomage.events import Event
from nanomage.voice import serve
from nanomage.voice_session import VoiceSession


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = VoiceSession(self.root)
        self.panel = Dashboard(self.session)
        self.args = SimpleNamespace(
            demo=False,
            window=267,
            wake="computer",
            execute=False,
            text_only=True,
            record=None,
            device="auto",
            max_steps=2,
            planner="memory",
            listen_seconds=3,
            timeout=10,
        )

    def start(self):
        self.enterContext(self.session.claim(self.args))
        self.session.update("ready")
        self.sid = self.session.details["session_id"]
        return self.session.queue

    def command(self, op, **kwargs):
        return self.panel.command(op, {"session": self.sid, **kwargs})

    def test_stale_status_and_session_isolation(self):
        self.session.info.write_text('{"state":"listening","pid":123}')
        self.assertEqual(self.panel.snapshot()["session"]["state"], "off")
        with self.session.claim(self.args):
            stale = self.session.details["session_id"]
            path = self.session.queue.path
        self.assertFalse(path.exists())
        self.start()
        with self.assertRaises(ValueError):
            self.panel.command("submit", {"session": stale, "goal": "Click"})

    def test_fifo_pause_cancel_and_bounded_history(self):
        queue = self.start()
        self.command("pause")
        job_id = self.command("submit", goal="Open preview")["id"]
        queue.submit("Scroll down", "voice")
        self.assertIsNone(queue.take())
        self.command("resume")
        self.assertEqual(queue.take()["id"], job_id)
        self.command("cancel", id=job_id)
        queue.finish(job_id, "model_reports_done")
        self.assertTrue(queue.cancelled(job_id))
        self.assertEqual(queue.take()["source"], "voice")
        self.command("clear")
        for _ in range(45):
            self.command("submit", goal="Next")
            self.command("clear")
        jobs = self.panel.snapshot()["jobs"]
        self.assertEqual(len(jobs), 40)
        self.assertTrue(all(j["state"] == "cancelled" for j in jobs))

    def test_only_public_action_fields_and_receipt(self):
        queue = self.start()
        job = queue.submit("Edit")
        queue.take()
        queue.action(
            job,
            Event("proposal", 0, {"action_id": "abc", "action": {"op": "type", "text": "private"}}),
        )
        queue.action(job, Event("receipt", 1, {"action_id": "abc", "status": "dry_run"}))
        queue.finish(job, "dry_run")
        data = self.panel.snapshot()
        self.assertEqual(data["jobs"][0]["actions"], [dict(id="abc", state="dry_run", op="type")])
        self.assertNotIn("private", json.dumps(data))

    def test_partial_input_reports_counts_and_reason_without_text(self):
        queue = self.start()
        job = queue.submit("Edit")
        queue.take()
        queue.action(
            job,
            Event("proposal", 0, dict(action_id="a", action=dict(op="type", text="hello world"))),
        )
        queue.action(
            job,
            Event(
                "receipt",
                1,
                dict(
                    action_id="a",
                    status="partial",
                    reason="front_window_changed",
                    characters_sent=8,
                    characters_total=11,
                ),
            ),
        )
        queue.finish(job, "partial")
        data = self.panel.snapshot()
        self.assertEqual(
            data["jobs"][0]["actions"],
            [
                dict(
                    id="a",
                    op="type",
                    state="partial",
                    reason="front_window_changed",
                    characters_sent=8,
                    characters_total=11,
                )
            ],
        )
        self.assertNotIn("hello world", json.dumps(data))

    def test_start_is_preview_and_text_only_by_default(self):
        with patch.object(self.session, "start_background") as spawn:
            self.panel.command("start", dict(target=267, steps=1))
            argv = spawn.call_args.args[0]
            self.assertIn("--text-only", argv)
            self.assertEqual(argv[argv.index("--timeout") + 1], "120")
            self.assertNotIn("--execute", argv)
            self.assertNotIn("--allow-address", argv)
            with self.assertRaises(ValueError):
                self.panel.command("start", dict(target="267 --execute", steps=2))

    def test_address_requires_explicit_execute_and_opt_in(self):
        with patch.object(self.session, "start_background") as spawn:
            for target, execute, opt_in, expected in [
                ("screen:4", False, True, False),
                ("screen:4", True, False, False),
                ("screen:4", True, True, True),
                (267, True, True, True),
                ("demo", True, True, False),
            ]:
                self.panel.command(
                    "start", dict(target=target, steps=1, execute=execute, allow_address=opt_in)
                )
                self.assertEqual("--allow-address" in spawn.call_args.args[0], expected)
        self.args.allow_address = self.args.execute = True
        self.start()
        self.assertTrue(self.panel.snapshot()["session"]["allow_address"])

    def test_text_worker_without_mic(self):
        self.start()
        self.command("submit", goal="Scroll down")
        backend = unittest.mock.Mock()
        backend.escape_pressed.return_value = False

        def act(window, timeline, history, goal, **options):
            self.assertEqual(goal, "Scroll down")
            self.assertFalse(options["execute"])
            self.assertFalse(options["allow_address"])
            self.assertEqual(options["source"], "typed")
            self.assertFalse(options["stop_requested"]())
            self.command("cancel", id=self.panel.snapshot()["jobs"][0]["id"])
            self.assertTrue(options["stop_requested"]())
            self.command("stop")
            return {"status": "interrupted"}

        with patch("nanomage.native.backend", return_value=backend), patch(
            "nanomage.voice._start_mic"
        ) as mic, patch("nanomage.voice.run_loop", side_effect=act) as run, patch(
            "nanomage.voice.MageVL.route_message", return_value="new"
        ), patch(
            "nanomage.voice.VideoStream"
        ) as stream:
            stream.return_value.__enter__.return_value.take.return_value = (object(), None)
            serve(self.args, self.session)
            run.assert_called_once()
            mic.assert_not_called()
            backend.require_microphone.assert_not_called()

    def test_address_goal_waits_for_browser_on_screen_then_runs_original_goal(self):
        self.args.screen = 4
        self.args.window = None
        self.args.execute = self.args.allow_address = True
        self.start()
        goal = "type hello world in the browser url"
        self.command("submit", goal=goal)
        target = ScreenTarget(4, lambda: [dict(id=4, name="Main", bounds=[0, 0, 2560, 1440])])
        dashboard = Browser(2637, 11, (2560, 30, 2560, 1410), "NanoMage · Control center")
        browser = Browser(267, 11, (0, 30, 2560, 1310), "New Tab")
        target.front_browser = unittest.mock.Mock(side_effect=[dashboard, browser])
        with patch("nanomage.native.backend") as backend, patch(
            "nanomage.voice.VideoStream"
        ) as stream, patch("nanomage.voice.run_loop") as run, patch(
            "nanomage.voice.MageVL.route_message", return_value="new"
        ):
            stream.return_value.__enter__.return_value.take.return_value = (object(), None)
            backend.return_value.Screen.return_value = target
            backend.return_value.escape_pressed.side_effect = lambda: run.called
            stream.return_value.__enter__.return_value.snapshot.return_value = None
            run.return_value = {"status": "no_visible_change"}
            serve(self.args, self.session)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[3], goal)
        self.assertEqual(run.call_args.kwargs["pinned_browser"], browser)
        self.assertIsNone(self.session.details["focus_issue"])
        self.assertEqual(self.panel.snapshot()["jobs"][0]["result"], "no_visible_change")

    def test_local_http_requires_token_and_rejects_foreign_origin(self):
        self.start()
        server = make_server(session=self.session)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def send(headers):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            try:
                payload = json.dumps({"session": self.sid, "goal": "Inspect"})
                conn.request(
                    "POST", "/api/submit", payload, {"Content-Type": "application/json", **headers}
                )
                return conn.getresponse().status
            finally:
                conn.close()

        auth = {"X-NanoMage": server.token}
        self.assertEqual(send({}), 403)
        self.assertEqual(send({**auth, "Origin": "https://other.invalid"}), 403)
        self.assertEqual(send({**auth, "Host": "other.invalid"}), 403)
        self.assertEqual(send({**auth, "Origin": server.origin}), 200)
        self.assertEqual(len(self.panel.snapshot()["jobs"]), 1)
