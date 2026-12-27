"""One user-started listener per checkout. No network listener or login service."""

import errno
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from uuid import uuid4

from .mage import CACHE
from .planning import DEFAULT_PLANNER
from .queue_state import CommandQueue


def _lock(handle):
    """Hold the exclusive listener lock until this file handle closes."""
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise BlockingIOError from exc
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


class VoiceSession:
    def __init__(self, directory=CACHE / "voice"):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = directory / "listener.lock"
        self.info = directory / "status.json"
        self.ended = directory / "ended.json"
        self.stop = directory / "stop"
        self.details = {}
        self.planner = None

    def stopping(self):
        return self.stop.exists()

    def commands(self, session_id):
        if not isinstance(session_id, str) or len(session_id) != 32 or not session_id.isalnum():
            raise ValueError("This listener needs a restart to receive typed commands.")
        return CommandQueue(self.lock.parent / f"queue-{session_id}.sqlite")

    def update(self, state, **fields):
        if state in ("listening", "ready") and os.environ.pop("NANOMAGE_DETACHED", None) == "1":
            with open(os.devnull, "w") as sink:
                os.dup2(sink.fileno(), 2)
        self.details.update(
            state=state, planner_status=getattr(self.planner, "status", None), **fields
        )
        tmp = self.info.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.details))
        tmp.replace(self.info)

    @contextmanager
    def claim(self, args):
        with self.lock.open("a+b") as handle:
            try:
                _lock(handle)
            except BlockingIOError:
                raise RuntimeError(
                    "A voice listener is already running. Use 'voice status'."
                ) from None
            self.stop.unlink(missing_ok=True)
            self.ended.unlink(missing_ok=True)
            self.end_reason = "stopped"
            # Only the process holding the listener lock can remove abandoned queues.
            for old in self.lock.parent.glob("queue-*.sqlite"):
                tag = old.stem.removeprefix("queue-")
                if len(tag) == 32 and all(c in "0123456789abcdef" for c in tag):
                    old.unlink(missing_ok=True)
            session_id = uuid4().hex
            self.queue = self.commands(session_id)
            try:
                self.queue.create()
                self.update(
                    "starting",
                    session_id=session_id,
                    started=time.time(),
                    duration=getattr(args, "listen_seconds", 600),
                    pid=os.getpid(),
                    target=(
                        "demo"
                        if args.demo
                        else (
                            f"screen:{args.screen}"
                            if getattr(args, "screen", None)
                            else args.window
                        )
                    ),
                    execute=args.execute,
                    focus_on_send=True,
                    interactive=True,
                    allow_address=getattr(args, "allow_address", False),
                    allow_keyboard=getattr(args, "allow_keyboard", False),
                    microphone=not getattr(args, "text_only", False),
                    max_steps=getattr(args, "max_steps", 3),
                    planner=getattr(args, "planner", DEFAULT_PLANNER),
                    diagnostics=getattr(args, "diagnostics", False),
                    diagnostic_frames=getattr(args, "diagnostic_frames", False),
                    wake=args.wake,
                )
                yield
            except Exception:
                self.end_reason = "worker_error"
                raise
            finally:
                # Keep only a reason, never the final goal or captured content.
                self.ended.write_text(
                    json.dumps({"session_id": session_id, "reason": self.end_reason})
                )
                self.info.unlink(missing_ok=True)
                self.stop.unlink(missing_ok=True)
                self.queue.path.unlink(missing_ok=True)

    def status(self):
        with self.lock.open("a+b") as handle:
            try:
                _lock(handle)
            except BlockingIOError:
                try:
                    data = json.loads(self.info.read_text())
                except FileNotFoundError:
                    return {"state": "starting"}
                if self.stopping():
                    data["state"] = "stopping"
                return data
            return {"state": "off"}

    def start_background(self, argv=None):
        if self.status()["state"] != "off":
            raise RuntimeError("A voice listener is already running. Use 'voice status'.")
        if argv is None:
            argv = [arg for arg in sys.argv[1:] if arg != "--background"]
        # Wait until the worker (including optional microphone) is ready.
        with tempfile.TemporaryFile() as errors:
            child = subprocess.Popen(
                [sys.executable, "-m", "nanomage", *argv],
                start_new_session=sys.platform != "win32",
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                env={**os.environ, "NANOMAGE_DETACHED": "1", "PYTHONIOENCODING": "utf-8"},
            )
            try:
                deadline = time.monotonic() + 120
                while child.poll() is None:
                    state = self.status()
                    if state.get("pid") == child.pid and state["state"] in (
                        "listening",
                        "ready",
                        "acting",
                    ):
                        return state
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Voice startup timed out. Try again in the foreground.")
                    time.sleep(0.1)
                errors.seek(0)
                raise RuntimeError(
                    errors.read().decode(errors="replace").strip()
                    or "Listener exited before startup."
                )
            except BaseException:
                if child.poll() is None:
                    child.terminate()
                    child.wait()
                raise


def voice_command(args):
    session = VoiceSession()
    if args.control:
        state = session.status()
        if args.control == "stop" and state["state"] != "off":
            session.stop.touch(mode=0o600)
            deadline = time.monotonic() + 15
            while session.status()["state"] != "off" and time.monotonic() < deadline:
                time.sleep(0.1)
            state = session.status()
        print(json.dumps(state))
        return
    if args.background:
        print(json.dumps(session.start_background()))
        return
    from .voice import serve

    with session.claim(args):
        serve(args, session)
