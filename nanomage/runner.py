"""Bounded observe → decide → dispatch → observe loop for one desktop window."""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait
from hashlib import blake2s
from uuid import uuid4

from .desktop import Desktop
from .events import Event
from .mage import screen_image

DEMO_GOAL = "Open the preview, then mark it reviewed."


def run_loop(
    window,
    timeline,
    history,
    goal,
    *,
    execute=False,
    max_steps=3,
    timeout=60,
    allow_keyboard=False,
    stop_requested=lambda: False,
    verified=None,
    settle=0.45,
    progress=lambda phase, step: None,
):
    """Run model work off the UI thread. Only the calling thread may commit an action.

    The caller forwards non-video events to history. This loop processes each observed
    frame explicitly so inference cannot block the stop checks or the timeline lock.
    """
    deadline = time.monotonic() + timeout
    allowed = {"click"} if verified is not None else {"click", "scroll"}
    if allow_keyboard:
        allowed.update(("type", "key"))
    previous = []
    seen = set()
    model = history.model
    stopped = None
    refreshed = False

    def guard():
        nonlocal stopped
        if stop_requested():
            stopped = "interrupted"
        elif time.monotonic() >= deadline:
            stopped = "timeout"
        elif execute and not window.focused():
            stopped = "focus_lost"
        if stopped:
            raise InterruptedError(stopped)

    desktop = Desktop(window, timeline, execute=execute, guard=guard)
    last = None

    def finish(reason):
        timeline.publish(Event("verification", timeline.elapsed(), {"text": reason}))
        return {"status": reason, "steps": len(previous)}

    def decide(frame):
        progress("Reading the screen", len(previous) + 1)
        history.accept(frame)
        if stopped:
            return stopped
        summary = history.last_summary if history.last_summary_seq == frame.seq else None
        image = screen_image(frame)
        if summary:
            print(f"Screen · {summary}", file=sys.stderr, flush=True)
        if verified is None:
            progress("Checking goal", len(previous) + 1)
            done = model.goal_met(image, goal, summary)
            if stopped:
                return stopped
            if done is not False:
                return "model_reports_done" if done else "uncertain"
        if len(previous) >= max_steps:
            return "step_limit"
        progress("Choosing an action", len(previous) + 1)
        return model.next_action(image, goal, summary, previous=previous.copy(), allowed=allowed)

    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="mage-run") as worker:
            while True:
                guard()
                frame = desktop.observe()
                guard()
                # The demo can confirm success from its actual button callback.
                complete = verified is not None and verified()
                if last is not None:
                    if any(frame.meta[k] != last.meta[k] for k in ("window_id", "pid", "bounds")):
                        return finish("window_changed")
                    if not complete and frame.data == last.data:
                        return finish("no_visible_change")
                job = worker.submit(history.accept if complete else decide, frame)
                while not job.done():
                    guard()
                    wait([job], timeout=0.05)
                decision = job.result()
                guard()
                if complete:
                    return finish("verified")
                if isinstance(decision, str):
                    return finish(decision)
                op = decision["op"]
                if op == "noop":
                    return finish("noop")
                if op not in allowed or (op == "type" and decision["text"] not in goal):
                    return finish("operation_blocked")
                # Never repeat an identical decision on an already visited screen.
                fingerprint = (blake2s(frame.data).digest(), json.dumps(decision, sort_keys=True))
                if fingerprint in seen:
                    return finish("repeated_action")
                public = (
                    decision if op != "type" else {"op": op, "characters": len(decision["text"])}
                )
                if op == "type" and public in previous:
                    return finish("repeated_action")
                print(f"Step {len(previous)+1} · {json.dumps(public)}", file=sys.stderr, flush=True)
                guard()
                receipt = desktop.perform(str(uuid4()), frame, decision, model="Mage-VL")
                status = receipt.meta["status"]
                if status == "screen_changed" and not refreshed:
                    print("Screen changed before dispatch. Rechecking once.", file=sys.stderr)
                    refreshed = True
                    continue
                if status != "dispatched":
                    return finish(stopped or status)
                refreshed = False
                seen.add(fingerprint)
                previous.append(public)
                progress("Checking result", len(previous))
                last = frame
                until = time.monotonic() + settle
                while time.monotonic() < until:
                    guard()
                    time.sleep(min(0.05, max(0, until - time.monotonic())))
    except (InterruptedError, KeyboardInterrupt):
        desktop.interrupt()
        return finish(stopped or "interrupted")
