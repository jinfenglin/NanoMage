"""Inspect targets and preview or explicitly execute manual desktop operations."""

import argparse
import json
import math
import sys
import time
from pathlib import Path
from dataclasses import asdict

from . import ActionQueue, resolve
from .action_queue import MAX_PENDING
from .actions import KEYBOARD, OVERLAY


def _unique(fields):
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ValueError("Duplicate action field")
    return obj


def _sequence(path):
    actions = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if not isinstance(actions, list) or not actions:
        raise ValueError("A sequence must be a nonempty JSON array of actions")
    return actions


def _print(receipt):
    print(json.dumps(asdict(receipt)), flush=True)


def _run(args, native):
    if args.command == "status":
        print(json.dumps(native.permissions(), ensure_ascii=False))
        return
    if args.command in ("windows", "screens"):
        items = native.windows() if args.command == "windows" else native.screens()
        for item in items:
            print(json.dumps(item, ensure_ascii=sys.platform == "win32"))
        return
    if args.command == "demo":
        if sys.platform == "win32":
            from .windows_demo import Demo
        else:
            from .demo import Demo

        actions = _sequence(Path(__file__).with_name("examples") / "task.json")
        if args.snapshot and (args.snapshot.exists() or not args.execute):
            raise ValueError("Choose a new snapshot path and use --execute")
        demo = Demo()
        with ActionQueue(demo, execute=args.execute, allow_keyboard=True) as queue:
            queue.submit_many(actions, action_ids=("A1", "A2", "A3", "A4"))
            results = queue.run(verify=demo.verify, on_receipt=_print)
            if args.snapshot:
                demo.snapshot(args.snapshot)
            if args.execute and not (len(results) == 4 and all(r.verified for r in results)):
                return 1
        return
    target = native.Desktop(screen=args.screen, window=args.window)
    actions = (
        _sequence(args.sequence)
        if args.sequence
        else [json.loads(raw, object_pairs_hook=_unique) for raw in args.action]
    )
    # Reject the whole batch before the countdown, permissions, or any input.
    if len(actions) > MAX_PENDING:
        raise ValueError(f"At most {MAX_PENDING} operations per batch")
    ops = {resolve(a, target.target.bounds)["op"] for a in actions}
    if ops & OVERLAY and args.screen is None:
        raise ValueError("Use --screen for annotations")
    if args.execute and ops & KEYBOARD and not args.allow_keyboard:
        raise ValueError("Use --allow-keyboard with --execute to send keyboard input")

    with ActionQueue(target, execute=args.execute, allow_keyboard=args.allow_keyboard) as harness:
        if args.execute and ops - OVERLAY:
            native.require_input()
            print(
                f"Live input in {args.delay:g}s. Focus the target now. "
                "Hold Escape to interrupt or use Ctrl+C.",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(args.delay)
        harness.submit_many(actions, action_ids=[f"A{i+1}" for i in range(len(actions))])
        results = harness.run(on_receipt=_print)
        if len(results) != len(actions) or any(
            r.status not in ("preview", "dispatched") for r in results
        ):
            for cancelled in harness.cancel():
                _print(cancelled)
            return 1
        if args.execute and ops & (OVERLAY - {"clear"}):
            until = time.monotonic() + args.show_for
            while time.monotonic() < until and not native.escape_pressed():
                time.sleep(0.03)


def main():
    cli = argparse.ArgumentParser(prog="python -m harness", description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Read permission status without prompting")
    sub.add_parser("screens", help="List displays and global bounds")
    sub.add_parser("windows", help="List visible windows, owner PIDs and bounds")
    demo = sub.add_parser(
        "demo",
        allow_abbrev=False,
        help="Run the four-step example inside a disposable window",
    )
    demo.add_argument(
        "--execute", action="store_true", help="Interact only with the demo's own controls"
    )
    demo.add_argument(
        "--snapshot", type=Path, help="Save only the demo's final content as a new PNG"
    )
    run = sub.add_parser(
        "run", allow_abbrev=False, help="Preview JSON actions in order, or explicitly send them"
    )
    target = run.add_mutually_exclusive_group(required=True)
    target.add_argument("--screen", type=int)
    target.add_argument("--window", type=int)
    inputs = run.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--sequence", type=Path, help="Path to a JSON array of actions")
    inputs.add_argument(
        "--action",
        action="append",
        help="One JSON operation. Repeat to queue more.",
    )
    run.add_argument("--execute", action="store_true", help="Enable native effects")
    run.add_argument(
        "--allow-keyboard", action="store_true", help="Permit keys, hotkeys and typing"
    )
    run.add_argument("--delay", type=float, default=3, help="Seconds before live input")
    run.add_argument(
        "--show-for", type=float, default=3, help="Seconds to display annotations after dispatch"
    )
    args = cli.parse_args()
    if args.command == "run" and not all(0 <= v < math.inf for v in (args.delay, args.show_for)):
        cli.error("Delays must be finite and nonnegative")
    try:
        if sys.platform == "win32":
            from . import windows as native
        elif sys.platform == "darwin":
            from . import macos as native
        else:
            cli.error("The desktop harness requires macOS or Windows")

        return _run(args, native)
    except ImportError as exc:
        cli.exit(1, f"{exc}. Install requirements-harness.txt first.\n")
    except (ValueError, RuntimeError, OSError) as exc:
        cli.exit(1, f"{exc}\n")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
