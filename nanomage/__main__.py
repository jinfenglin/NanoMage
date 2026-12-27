"""Capture, summarize and propose GUI actions locally with NanoMage."""

import argparse
import json
import math
import sqlite3
import sys
import time
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
from uuid import uuid4

from .actions import CONTROL, KEYBOARD, LAUNCH, OVERLAY, resolve
from .desktop import Desktop
from .events import Event, Timeline, read_events
from .history import History, load_transcriber, read_log
from .mage import MageVL
from .planning import DEFAULT_PLANNER, PROFILES, check_astra, planner_for
from .media import live, replay
from .sandbox import PreviewSandbox
from .native import backend as native_backend, review_window


def camera_source(index, stack):
    import cv2
    from PIL import Image

    backend = cv2.CAP_ANY
    if sys.platform == "darwin":
        from caption import ensure_macos_camera_access

        ensure_macos_camera_access()
        backend = cv2.CAP_AVFOUNDATION
    capture = cv2.VideoCapture(index, backend)
    stack.callback(capture.release)
    if not capture.isOpened():
        raise RuntimeError(f"Could not open camera {index}")

    def read():
        ok, frame = capture.read()
        if not ok:
            raise RuntimeError("Camera disconnected")
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), dict(
            source="camera", index=index
        )

    return read


def summarize(stream, show_progress=False, show_text=False):
    counts = Counter()
    samples = 0
    end = 0
    next_report = 0
    with closing(stream):
        for event in stream:
            counts[event.kind] += 1
            if show_text and "text" in event.meta:
                print(f"[{event.source_us/1e6:.3f}s] {event.kind} · {event.meta['text']}")
            samples += event.meta.get("samples", 0)
            end = event.available_us
            if show_progress and end >= next_report:
                print(
                    f"[{end / 1e6:.1f}s] video={counts['video']} audio={counts['audio']} "
                    f"gaps={counts['gap']}",
                    file=sys.stderr,
                    flush=True,
                )
                next_report = end + 1_000_000
    if not counts:
        raise ValueError("No events received")
    print(json.dumps({"events": counts, "audio_samples": samples, "last_available_us": end}))


def make_history(args, path):
    model = MageVL(args.device) if args.summary == "mage" else None
    return History(
        path,
        transcribe=load_transcriber() if getattr(args, "transcribe", False) else None,
        model=model,
        planner=planner_for(args.planner) if args.goal else None,
        goal=args.goal,
        suggest=bool(args.goal and args.command in ("summarize", "replay", "live")),
        background=args.command == "live" or getattr(args, "realtime", False),
    )


def run_goal(args, timeline, history, window):
    """One bounded decision. Only the isolated fixture can execute model output."""
    sandbox = isinstance(window, PreviewSandbox)
    from .runner import run_loop

    result = {}
    outcome = run_loop(
        window,
        timeline,
        history,
        args.goal,
        execute=sandbox,
        max_steps=1,
        verified=(lambda: window.opened) if sandbox else None,
        report=result,
        plan_file=args.plan_file,
        diagnostics=args.diagnostics,
        diagnostic_frames=args.diagnostic_frames,
    )
    result.setdefault("status", outcome["status"])
    if sandbox:
        result["preview_open"] = window.opened
        result["verification"] = outcome["status"]
    print(json.dumps(result, ensure_ascii=False))


def _target(backend, args):
    return backend.Screen(args.screen) if args.screen is not None else backend.Window(args.window)


def _check_escape(backend):
    if backend.escape_pressed():
        raise InterruptedError()


def run_desktop(args, stack, timeline, history):
    from .runner import run_loop

    backend = native_backend()
    verified = None
    if args.demo:
        window, verified = stack.enter_context(review_window())
        stop_requested = window.pump
    else:
        if args.execute:
            backend.require_input()
        window = _target(backend, args)
        stop_requested = backend.escape_pressed
        if args.execute:
            print(
                (
                    f"Display {window.id} · hide the dashboard within {args.delay:g}s. "
                    if args.screen is not None
                    else f"Focus {window.app} window {window.id} in {args.delay:g}s. "
                )
                + f"Up to {args.max_steps} actions. Hold Escape to stop.",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(args.delay)
    result = run_loop(
        window,
        timeline,
        history,
        args.goal,
        execute=args.execute,
        max_steps=args.max_steps,
        timeout=args.timeout,
        allow_keyboard=args.allow_keyboard,
        allow_address=args.allow_address,
        stop_requested=stop_requested,
        verified=verified,
        plan_file=args.plan_file,
        diagnostics=args.diagnostics,
        diagnostic_frames=args.diagnostic_frames,
    )
    print(json.dumps(result), flush=True)
    if result["status"] not in ("verified", "model_reports_done", "dry_run"):
        raise SystemExit(1)


def run(args):
    if args.command == "planner-check":
        check_astra()
        return
    if args.command == "ui":
        from .dashboard import launch

        launch(args.port, open_browser=not args.no_open)
        return
    if args.command == "voice":
        native_backend()
        from .voice_session import voice_command

        voice_command(args)
        return
    if args.command == "latency":
        native_backend()
        if sys.platform == "win32":
            from .windows_ui import run_grid
        else:
            from .grid import run_grid

        run_grid(args)
        return
    if args.command == "summarize":
        output = args.output or args.path.with_suffix(".jsonl")
        if not args.path.is_file():
            raise FileNotFoundError(args.path)
        with make_history(args, output) as history:
            if args.goal:
                history.accept(Event("goal", 0, {"text": args.goal}))
            for event in read_events(args.path):
                history.accept(event)
        print(f"{history.count} planning events written to {output}")
        return
    if args.command == "view":
        import webbrowser
        from .viewer import build_viewer

        dest = build_viewer(args.path, args.output)
        print(f"Local replay (contains private media): {dest}")
        if not args.no_open:
            webbrowser.open(dest.as_uri())
        return
    if args.command == "screens":
        displays = list(native_backend().screens())
        if not displays:
            print("No active displays. Wake or reconnect a display and try again.", file=sys.stderr)
        for item in displays:
            x, y, w, h = item["bounds"]
            print(item["id"], item["name"], f"{w} × {h} at ({x}, {y})")
        return
    if args.command == "windows":
        backend = native_backend()
        backend.require_screen()
        for window in backend.windows():
            print(window["window_id"], window["owner"], window["title"])
        return
    if args.command == "inspect":
        summarize(read_log(args.path), show_text=True)
        return

    with ExitStack() as stack:
        if args.command == "live":
            if args.window is None and args.screen is None and args.camera is None and not args.mic:
                raise ValueError("Select --screen ID, --window ID, --camera INDEX or --mic")
            video = None
            if args.window is not None or args.screen is not None:
                video = _target(native_backend(), args)
            if args.camera is not None:
                video = camera_source(args.camera, stack)
            if args.mic and sys.platform == "darwin":
                native_backend().require_microphone()
        history = (
            stack.enter_context(make_history(args, args.record))
            if args.record or args.goal
            else None
        )

        def on_event(event):
            # The desktop loop schedules vision work off the UI thread.
            if event.kind != "video" or args.command not in ("run", "sandbox", "gui"):
                history.accept(event)

        timeline = stack.enter_context(
            Timeline(args.archive, on_event=on_event if history else None)
        )
        if args.goal:
            timeline.publish(Event("goal", 0, {"text": args.goal}))
        if args.record:
            print(f"Text history: {args.record}", file=sys.stderr)
            if getattr(args, "mic", False) and not history.transcribe:
                print(
                    "Microphone chunks are omitted from text history. Use --transcribe for speech.",
                    file=sys.stderr,
                )
        if args.archive:
            print(f"Full media archive: {args.archive}", file=sys.stderr)
        if args.command == "run":
            run_desktop(args, stack, timeline, history)
        elif args.command == "live":
            summarize(
                live(timeline, video, mic=args.mic, fps=args.fps, duration=args.duration), True
            )
        elif args.command == "replay":
            summarize(
                replay(
                    timeline,
                    args.path,
                    audio=args.audio,
                    fps=args.fps,
                    duration=args.duration,
                    realtime=args.realtime,
                ),
                args.realtime,
            )
        elif args.goal and args.command in ("sandbox", "gui"):
            window = (
                PreviewSandbox() if args.command == "sandbox" else _target(native_backend(), args)
            )
            run_goal(args, timeline, history, window)
        elif args.command == "sandbox":
            app = PreviewSandbox()
            desktop = Desktop(app, timeline, execute=True)
            click = {"op": "click", "x": 0.5, "y": 0.5}
            frame = desktop.observe()
            desktop.interrupt()
            first = desktop.perform("obsolete", frame, click)
            if app.opened or first.meta["status"] != "interrupted":
                raise RuntimeError("An interrupted click reached the sandbox")
            second = desktop.perform("current", desktop.observe(), click)
            desktop.observe()
            if not app.opened:
                raise RuntimeError("Preview did not open")
            print(
                "Old click:",
                first.meta["status"],
                "· Fresh click:",
                second.meta["status"],
                "· Preview open:",
                app.opened,
            )
        elif args.command == "gui":
            backend = native_backend()
            window = _target(backend, args)
            desktop = Desktop(
                window,
                timeline,
                execute=args.execute,
                allow_keyboard=args.allow_keyboard or not args.execute,
                allow_launch=args.allow_launch,
                guard=lambda: _check_escape(backend),
            )
            stack.callback(desktop.close)
            if args.execute:
                backend.require_input()
                print(
                    f"Input starts in {args.delay}s. Ctrl+C cancels.",
                    file=sys.stderr,
                )
                time.sleep(args.delay)
            receipt = desktop.perform(str(uuid4()), desktop.observe(), args.action)
            if desktop.overlay:
                for _ in range(50):
                    if backend.escape_pressed():
                        break
                    time.sleep(0.05)
            print(json.dumps(receipt.meta))
            if receipt.meta["status"] not in ("dry_run", "dispatched"):
                raise SystemExit(1)
    if history and history.path:
        print(f"{history.count} planning events written to {history.path}", file=sys.stderr)


def main():
    cli = argparse.ArgumentParser(prog="python -m nanomage", description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("planner-check", help="Test Astra on a synthetic task without desktop access")
    ui = sub.add_parser("ui", help="Open the local NanoMage dashboard and command queue")
    ui.add_argument(
        "--port", type=int, default=0, help="Local port, chosen automatically by default"
    )
    ui.add_argument(
        "--no-open", action="store_true", help="Print the dashboard URL without opening a browser"
    )
    sub.add_parser("windows", help="List visible desktop windows and their IDs")
    sub.add_parser("screens", help="List displays and their desktop coordinates")
    latency = sub.add_parser("latency", help="Measure time to click a lit cell")
    latency.add_argument("--size", type=int, default=4, help="Cells per side (2–8, default 4)")
    latency.add_argument("--trials", type=int, default=10, help="Scored targets after warm-up")
    latency.add_argument("--timeout", type=float, default=15, help="Seconds per scored target")
    latency.add_argument("--seed", type=int, help="Repeat the same sequence of targets")
    latency.add_argument(
        "--output", type=Path, help="Save results and individual trials to new JSON"
    )
    latency.add_argument("--mage", action="store_true", help="Run local Mage-VL inside the grid")
    latency.add_argument("--device", choices=("auto", "mps", "cuda", "cpu"), default="auto")
    inspect = sub.add_parser("inspect", help="Summarize a recorded timeline")
    inspect.add_argument("path", type=Path)
    summary = sub.add_parser(
        "summarize", help="Extract compact text history from an existing media archive"
    )
    summary.add_argument("path", type=Path)
    summary.add_argument("--output", type=Path, help="New log file (default: matching .jsonl)")
    view = sub.add_parser(
        "view", help="Open a standalone HTML replay of a media archive or text history"
    )
    view.add_argument("path", type=Path)
    view.add_argument("--output", type=Path, help="New HTML path (default: next to the recording)")
    view.add_argument("--no-open", action="store_true", help="Build without opening the browser")
    file = sub.add_parser("replay", help="Decode a local video or audio recording")
    file.add_argument("path", type=Path)
    file.add_argument("--audio", type=Path, help="Replace embedded audio with a synchronized file")
    file.add_argument("--realtime", action="store_true", help="Pace delivery by media timestamps")
    stream = sub.add_parser("live", help="Capture live inputs until Ctrl+C or --duration")
    sources = stream.add_mutually_exclusive_group()
    sources.add_argument("--window", type=int)
    sources.add_argument("--camera", type=int)
    stream.add_argument("--mic", action="store_true")
    gui = sub.add_parser("gui", help="Validate one window action, dry-run by default")
    gui_target = gui.add_mutually_exclusive_group(required=True)
    gui_target.add_argument("--window", type=int)
    gui.add_argument("--action", type=json.loads, help="One manually specified JSON action")
    gui.add_argument("--execute", action="store_true", help="Send real input to the focused target")
    gui.add_argument(
        "--delay", type=float, default=3, help="Seconds to switch focus before execution"
    )
    sandbox = sub.add_parser("sandbox", help="Test interruption and clicking in memory")
    voice = sub.add_parser(
        "voice",
        allow_abbrev=False,
        help="Listen for local voice commands, or check/stop a listener",
    )
    voice.add_argument("control", nargs="?", choices=("status", "stop"))
    voice.add_argument(
        "--text-only",
        action="store_true",
        help="Accept dashboard goals without opening the microphone",
    )
    voice_target = voice.add_mutually_exclusive_group()
    voice_target.add_argument("--demo", action="store_true", help="Say 'Computer, run the demo'")
    voice_target.add_argument(
        "--window", type=int, help="One target window from the windows command"
    )
    voice.add_argument(
        "--wake", default="computer", help="Required command prefix, default Computer"
    )
    voice.add_argument(
        "--background", action="store_true", help="Detach after confirming microphone startup"
    )
    voice.add_argument(
        "--execute", action="store_true", help="Enable native desktop input. Default previews only"
    )
    voice.add_argument(
        "--listen-seconds",
        type=float,
        default=600,
        help="Session lifetime, 0 until stopped (default 600)",
    )
    voice.add_argument("--max-steps", type=int, default=3, help="Action budget per command")
    voice.add_argument("--timeout", type=float, default=60, help="Action deadline per command")
    voice.add_argument("--device", choices=("auto", "mps", "cuda", "cpu"), default="auto")
    voice.add_argument("--record", type=Path, help="Opt in to a compact goal and action history")
    desktop = sub.add_parser("run", help="Operate on one window or display, dry-run by default")
    target = desktop.add_mutually_exclusive_group(required=True)
    target.add_argument("--window", type=int, help="Window ID from the windows command")
    for group in (sources, gui_target, voice_target, target):
        group.add_argument("--screen", type=int, help="One display ID from the screens command")
    target.add_argument(
        "--demo", action="store_true", help="Open the disposable two-step review window"
    )
    desktop.add_argument(
        "--execute", action="store_true", help="Enable autonomous input to the selected target"
    )
    for cmd in (desktop, voice, gui):
        cmd.add_argument(
            "--allow-keyboard",
            action="store_true",
            help="Allow typing, keys and shortcuts on the selected target",
        )
    gui.add_argument(
        "--allow-launch",
        action="store_true",
        help="Permit a manually specified open_app or open_url action on a display",
    )
    for cmd in (desktop, sandbox, gui):
        cmd.add_argument(
            "--plan-file",
            type=Path,
            help="New editable execution plan (default .cache/plans/<run>/plan.json)",
        )
    for cmd in (desktop, sandbox, gui, voice):
        cmd.add_argument(
            "--diagnostics",
            action="store_true",
            help="Include raw local model responses in private plan logs",
        )
        cmd.add_argument(
            "--diagnostic-frames",
            action="store_true",
            help="Save model input frames in the private plan directory",
        )
    voice.add_argument("--plan-dir", type=Path, help="Directory for per-command execution plans")
    for cmd in (desktop, voice):
        cmd.add_argument(
            "--allow-address",
            action="store_true",
            help="Allow typed goals to fill the foreground browser address bar without Enter",
        )
    desktop.add_argument("--max-steps", type=int, default=3, help="Action limit (1-12, default 3)")
    desktop.add_argument(
        "--timeout", type=float, default=60, help="Stop issuing actions after this many seconds"
    )
    desktop.add_argument("--delay", type=float, default=5, help="Time to focus the selected window")
    for cmd in (summary, file, stream, gui, sandbox, desktop, voice):
        cmd.add_argument(
            "--planner",
            choices=PROFILES,
            default=DEFAULT_PLANNER,
            help="Slow planner (default OpenAI Astra). Use memory for local-only planning.",
        )
    for cmd in (summary, file, stream, gui, sandbox, desktop):
        cmd.add_argument("--goal", help="Ask Mage-VL for a next action")
        cmd.add_argument("--device", choices=("auto", "mps", "cuda", "cpu"), default="auto")
        cmd.add_argument(
            "--summary",
            choices=("mage", "ocr"),
            default="mage",
            help="Screen summary engine for text history (default: mage)",
        )
    for cmd in (summary, file, stream):
        cmd.add_argument(
            "--transcribe",
            action="store_true",
            help="Include local Whisper speech estimates in the text history",
        )
    for cmd in (file, stream):
        cmd.add_argument("--fps", type=int, default=8, help="Video sample rate, default 8")
        cmd.add_argument("--duration", type=float, help="Limit to this many seconds")
    for cmd in (file, stream, gui, sandbox, desktop):
        cmd.add_argument(
            "--record", type=Path, help="Save compact text history (.jsonl or text-only .sqlite)"
        )
        cmd.add_argument(
            "--archive",
            type=Path,
            help="Explicitly keep full captured media and events in a new SQLite archive",
        )
    args = cli.parse_args()
    if getattr(args, "screen", None) is not None:
        if args.screen <= 0:
            cli.error("Use a positive display ID from 'nanomage screens'")
    if getattr(args, "allow_launch", False) and args.screen is None:
        cli.error("--allow-launch requires a display target")
    if getattr(args, "allow_keyboard", False) and getattr(args, "demo", False):
        cli.error("The demo is mouse-only")
    if args.command == "gui" and isinstance(args.action, dict):
        op = args.action.get("op")
        if not isinstance(op, str) or op in CONTROL | {"mouse_down", "mouse_up"}:
            cli.error("Use run for multi-step operations")
        if (
            args.screen is not None
            and op in KEYBOARD | {"press"}
            and args.execute
            and not args.allow_keyboard
        ):
            cli.error("Display keyboard input requires --allow-keyboard")
        if op in LAUNCH and not args.allow_launch:
            cli.error("Launching requires --screen and --allow-launch")
        if op in OVERLAY and args.screen is None:
            cli.error("Annotations require --screen")
    if getattr(args, "allow_address", False) and getattr(args, "demo", False):
        cli.error("Address typing requires a browser window or display")
    if args.command == "ui" and not 0 <= args.port <= 65535:
        cli.error("--port must be in the range 0–65535")
    if args.command == "voice":
        if args.control:
            if (
                args.window is not None
                or args.screen is not None
                or args.demo
                or args.background
                or args.execute
                or args.allow_address
                or args.allow_keyboard
                or args.record
            ):
                cli.error("Use 'voice status' or 'voice stop' separately from launch options.")
        elif not args.demo and args.window is None and args.screen is None:
            cli.error("Select --demo, --screen ID or --window ID for voice control")
        if not args.wake.strip() or not args.wake.isprintable():
            cli.error("Use a nonempty wake phrase")
        args.wake = " ".join(args.wake.split())
        if (
            not 0 <= args.listen_seconds < math.inf
            or not 1 <= args.max_steps <= 12
            or not 0 < args.timeout < math.inf
        ):
            cli.error("Use 1–12 steps and positive finite timeouts")
    if args.command == "latency":
        if not 2 <= args.size <= 8 or not 1 <= args.trials <= 1000:
            cli.error("Use --size 2–8 and --trials 1–1000")
        if not 0.001 <= args.timeout <= 3600:
            cli.error("Use a --timeout between 0.001 and 3600 seconds")
    if args.command == "run":
        if args.demo:
            if args.goal is not None or args.allow_keyboard:
                cli.error("--demo uses a fixed goal and mouse input only")
            from .runner import DEMO_GOAL

            args.goal = DEMO_GOAL
        elif not args.goal:
            cli.error("A window or screen requires a --goal for run")
        if not 1 <= args.max_steps <= 12 or not 0 < args.timeout < math.inf:
            cli.error("Use 1–12 steps and a finite positive --timeout")
    if getattr(args, "goal", None) is not None:
        if not args.goal.strip() or len(args.goal) > 1000:
            cli.error("--goal must contain 1–1000 characters")
        if args.summary != "mage":
            cli.error("--goal requires Mage-VL. Omit --summary ocr.")
        if args.command == "gui" and (args.action is not None or args.execute):
            cli.error("Model-generated GUI actions are preview-only. Use --goal by itself.")
        if args.command == "live" and args.window is None and args.screen is None:
            cli.error("Live GUI proposals need a --window or --screen source.")
    elif args.command == "gui" and args.action is None:
        cli.error("Choose --action or --goal.")
    if getattr(args, "archive", None) and args.archive.suffix.lower() not in (
        ".sqlite",
        ".sqlite3",
        ".db",
    ):
        cli.error("--archive requires a SQLite path, e.g. recordings/debug.sqlite")
    if getattr(args, "transcribe", False) and args.command != "summarize" and not args.record:
        cli.error("--transcribe requires --record for live input or file replay")
    if args.command == "live" and args.transcribe and not args.mic:
        cli.error("Live transcription requires --mic")
    if hasattr(args, "fps") and not 1 <= args.fps <= 120:
        cli.error("--fps must be between 1 and 120")
    if getattr(args, "duration", None) is not None and not 0 < args.duration < math.inf:
        cli.error("--duration must be finite and positive")
    if args.command in ("gui", "run") and not 0 <= args.delay < math.inf:
        cli.error("--delay must be finite and nonnegative")
    if getattr(args, "camera", None) is not None and args.camera < 0:
        cli.error("--camera must be nonnegative")
    try:
        if args.command == "gui" and args.goal is None:
            resolve(args.action, (0, 0, 1, 1))  # Validate before requesting OS access.
        run(args)
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
    except FileExistsError as exc:
        cli.exit(1, f"File already exists. Choose another path: {exc.filename}\n")
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        cli.exit(1, f"{exc or 'Capture timed out'}\n")


if __name__ == "__main__":
    main()
