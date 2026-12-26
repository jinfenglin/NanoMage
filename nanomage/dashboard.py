"""Loopback-only control surface. Desktop and microphone access stay in the worker."""

import json
import secrets
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .runner import DEMO_GOAL
from .voice_session import VoiceSession


ASSETS = Path(__file__).with_name("panel")


def window_list():
    from .native import backend

    native = backend()
    if hasattr(native, "q") and not native.q.CGPreflightScreenCaptureAccess():
        raise PermissionError("Allow Screen Recording for the terminal, then refresh windows.")
    return [
        {"id": item["window_id"], "app": item["owner"], "title": item["title"][:120]}
        for item in native.windows()
    ]


class Dashboard:
    def __init__(self, session):
        self.session = session

    def snapshot(self):
        status = self.session.status()
        state = dict(session=status, jobs=[], paused=False, demoGoal=DEMO_GOAL)
        if status.get("session_id"):
            state.update(self.session.commands(status["session_id"]).snapshot())
        return state

    def command(self, operation, body):
        if operation == "start":
            target = body.get("target")
            steps = body.get("steps")
            if type(steps) is not int or not 1 <= steps <= 12:
                raise ValueError("Choose between 1 and 12 actions.")
            args = ["voice", "--max-steps", str(steps)]
            if target == "demo":
                args.append("--demo")
            elif type(target) is int and target > 0:
                args.extend(["--window", str(target)])
            else:
                raise ValueError("Choose a target window.")
            if body.get("execute") is True:
                args.append("--execute")
            if body.get("microphone") is not True:
                args.append("--text-only")
            return self.session.start_background(args)
        status = self.session.status()
        if status["state"] == "off" or body.get("session") != status.get("session_id"):
            raise ValueError("The session changed. Check the selected target and try again.")
        if operation == "stop":
            self.session.stop.touch(mode=0o600)
            return {}
        if status["state"] not in ("listening", "ready", "acting"):
            raise ValueError("Wait until the session is ready.")
        jobs = self.session.commands(status.get("session_id"))
        if operation == "submit":
            return {"id": jobs.submit(body.get("goal"))}
        if operation == "cancel":
            if not isinstance(body.get("id"), str):
                raise ValueError("Missing command ID.")
            jobs.cancel(body["id"])
        elif operation == "clear":
            jobs.cancel()
        elif operation in ("pause", "resume"):
            jobs.pause(operation == "pause")
        else:
            raise ValueError("Unknown operation.")
        return {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, code=200, mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        if self.headers.get("Host") != self.server.host:
            return False
        if self.headers.get("Origin", self.server.origin) != self.server.origin:
            return False
        return secrets.compare_digest(
            self.headers.get("X-NanoMage", "").encode(), self.server.token.encode()
        )

    def do_GET(self):
        files = {
            "/": ("index.html", "text/html"),
            "/panel.css": ("panel.css", "text/css"),
            "/panel.js": ("panel.js", "text/javascript"),
        }
        if self.path in files and self.headers.get("Host") == self.server.host:
            file, mime = files[self.path]
            return self.reply((ASSETS / file).read_bytes(), mime=mime)
        if not self.authorized():
            return self.reply({"error": "Open the private link printed by nanomage ui."}, 403)
        try:
            if self.path == "/api/state":
                return self.reply(self.server.panel.snapshot())
            if self.path == "/api/windows":
                return self.reply(window_list())
            self.reply({}, 404)
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            self.reply({"error": str(exc)}, 409)

    def do_POST(self):
        if not self.authorized():
            return self.reply({"error": "Unauthorized request."}, 403)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 8192 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a short JSON request.")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or not self.path.startswith("/api/"):
                raise ValueError("Invalid command.")
            self.reply(self.server.panel.command(self.path[5:], body))
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            self.reply({"error": str(exc)}, 409)


def make_server(port=0, session=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.host = f"127.0.0.1:{server.server_port}"
    server.origin = "http://" + server.host
    server.token = secrets.token_urlsafe(32)
    server.panel = Dashboard(session or VoiceSession())
    return server


def launch(port=0, open_browser=True):
    with make_server(port) as server:
        url = server.origin + "/#" + server.token
        print(f"NanoMage dashboard · keep this link private\n{url}", flush=True)
        print("Ctrl+C closes the dashboard. Stop a background session separately.", flush=True)
        if open_browser:
            webbrowser.open(url, new=1)
        server.serve_forever()
