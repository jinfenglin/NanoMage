"""Loopback-only control surface. Desktop and microphone access stay in the worker."""

import json
import secrets
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .runner import DEMO_GOAL
from .voice_session import VoiceSession
from .memory import MemoryStore
from .planning import DEFAULT_PLANNER, PROFILES


ASSETS = Path(__file__).with_name("panel")


def window_list():
    from .native import backend

    native = backend()
    if hasattr(native, "q") and not native.q.CGPreflightScreenCaptureAccess():
        raise PermissionError("Allow Screen Recording for the terminal, then refresh windows.")
    return [
        {
            "id": item["window_id"],
            "app": item["owner"],
            "title": item["title"][:120],
            "pid": item["pid"],
            "bounds": item["bounds"],
        }
        for item in native.windows()
    ]


def screen_list():
    from .native import backend

    return [
        dict(d, primary=d.get("primary", d["name"] == "Main display")) for d in backend().screens()
    ]


class Dashboard:
    def __init__(self, session, memory=None):
        self.session = session
        self.memory = memory or MemoryStore()

    def snapshot(self):
        status = self.session.status()
        state = dict(session=status, jobs=[], paused=False, demoGoal=DEMO_GOAL)
        if status.get("session_id"):
            state.update(self.session.commands(status["session_id"]).snapshot())
        elif status["state"] == "off" and self.session.ended.exists():
            try:
                state["ended"] = json.loads(self.session.ended.read_text())
            except (OSError, ValueError):
                pass
        return state

    def command(self, operation, body):
        if operation == "memory/save":
            return {"id": self.memory.save(body)}
        if operation == "memory/delete":
            self.memory.delete(body)
            return {}
        if operation == "start":
            target = body.get("target")
            if target is None:
                main = next((d for d in screen_list() if d["primary"]), None)
                if main is None:
                    raise ValueError(
                        "Main display unavailable. Refresh targets or choose another screen."
                    )
                target = f"screen:{main['id']}"
            steps = body.get("steps", 12)
            if type(steps) is not int or not 1 <= steps <= 12:
                raise ValueError("Choose between 1 and 12 actions.")
            # Multi-step video inference includes result checks after the last input.
            args = ["voice", "--max-steps", str(steps), "--timeout", "120"]
            planner = body.get("planner", DEFAULT_PLANNER)
            if planner not in PROFILES:
                raise ValueError("Unknown planner")
            args.extend(["--planner", planner])
            if target == "demo":
                args.append("--demo")
            elif (
                isinstance(target, str)
                and target.startswith("screen:")
                and target[7:].isascii()
                and target[7:].isdecimal()
                and int(target[7:]) > 0
            ):
                args.extend(["--screen", target[7:]])
            elif type(target) is int and target > 0:
                args.extend(["--window", str(target)])
            else:
                raise ValueError("Choose a target screen or window.")
            duration = body.get("duration", 600)
            if type(duration) is not int or duration not in (600, 1800, 3600, 0):
                raise ValueError("Choose a valid session duration.")
            args.extend(["--listen-seconds", str(duration)])
            # New dashboards send an explicit mode. Keep older clients' explicit
            # per-operation switches, and default a bare Start to the live main display.
            mode = body.get("mode")
            if mode is None and not any(
                k in body for k in ("allow_address", "allow_keyboard", "allow_launch")
            ):
                if body.get("execute", "target" not in body) is True:
                    mode = "live"
            if mode not in (None, "live", "preview"):
                raise ValueError("Unknown session mode")
            if mode == "live" or (mode is None and body.get("execute") is True):
                args.append("--execute")
                if target != "demo":
                    if mode == "live" or body.get("allow_keyboard") is True:
                        args.append("--allow-keyboard")
                    elif body.get("allow_address") is True:
                        args.append("--allow-address")
            if body.get("microphone") is not True:
                args.append("--text-only")
            if body.get("diagnostics") is True:
                args.append("--diagnostics")
            if body.get("diagnostic_frames") is True:
                args.append("--diagnostic-frames")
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
        if operation in ("submit", "answer"):
            focus = body.get("focus")
            if operation == "answer" and not status.get("interactive"):
                raise ValueError("Restart the session to enable replies.")

            def enqueue(destination=None):
                if operation == "answer":
                    jobs.answer(
                        body.get("id"), body.get("question_id"), body.get("text"), focus=destination
                    )
                    return {"id": body["id"]}
                window, pid = destination or (None, None)
                return {"id": jobs.submit(body.get("goal"), focus_window=window, focus_pid=pid)}

            if focus is None:
                return enqueue()
            target = status.get("target")
            if not status.get("execute") or target == "demo" or not status.get("focus_on_send"):
                raise ValueError("Focus on send requires an updated Execute session.")
            if (
                not isinstance(focus, dict)
                or any(
                    type(focus.get(k)) is not int or not 0 < focus[k] < 2**63 for k in ("id", "pid")
                )
                or (target != focus["id"] and not str(target).startswith("screen:"))
            ):
                raise ValueError("Choose a window within the session target.")
            return enqueue((focus["id"], focus["pid"]))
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
        if self.path == "/favicon.ico":
            return self.reply(b"", 204)
        files = {
            "/": ("index.html", "text/html"),
            "/panel.css": ("panel.css", "text/css"),
            "/panel.js": ("panel.js", "text/javascript"),
            "/memory.js": ("memory.js", "text/javascript"),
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
            if self.path == "/api/screens":
                return self.reply(screen_list())
            if self.path == "/api/memory":
                return self.reply(self.server.panel.memory.entries())
            self.reply({}, 404)
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            self.reply({"error": str(exc)}, 409)

    def do_POST(self):
        if not self.authorized():
            return self.reply({"error": "Unauthorized request."}, 403)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 24576 or self.headers.get_content_type() != "application/json":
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
