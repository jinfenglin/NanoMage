"""Video-driven fast loop. Only the UI thread can commit input."""

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack
from hashlib import blake2s
from inspect import getattr_static
from uuid import uuid4

from . import chrome
from .actions import (
    BUTTONS,
    KEYBOARD,
    MESSAGES,
    OVERLAY,
    POINTER,
    canonical,
    keyboard_reference,
    public_action,
    resolve,
)
from .address import address_text
from .execution import ExecutionPlan, IncompletePlan, InvalidPlan
from .recovery import MAX_CHECKS, MAX_EDITS, assess, propose_edit
from .conversation import INPUT_ISSUES, clean_response
from .desktop import Desktop, ScreenTarget, possible_caret, same_target
from .events import Event, receipt_details
from .focus import FocusRecovery
from .video import Clip, VideoStream

DEMO_GOAL = "Open the preview, then mark it reviewed."


class RevisionFailed(Exception):
    """A model-generated replacement was invalid. The existing plan is still intact."""


def repeats_input(action, previous, bounds):
    """An unverified click can drift a few pixels when the model locates it again."""
    if not previous or action["op"] == "wait":
        return False
    if action == previous:
        return True
    if action["op"] not in BUTTONS or previous["op"] != action["op"]:
        return False
    width, height = bounds[2:]
    return (
        abs(action["x"] - previous["x"]) * width <= 8
        and abs(action["y"] - previous["y"]) * height <= 8
    )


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
    allow_address=False,
    allow_launch=False,
    pinned_browser=None,
    start_window=None,
    source="typed",
    stop_requested=lambda: False,
    verified=None,
    settle=0.45,
    progress=lambda phase, step: None,
    stream=None,
    report=None,
    dialogue=None,
    prior_actions=(),
    plan_file=None,
    plan_directory=None,
    diagnostics=False,
    diagnostic_frames=False,
    inbox=None,
):
    """Read rolling clips while capture continues through inference and dispatch."""
    deadline = time.monotonic() + timeout
    screen = isinstance(window, ScreenTarget)
    allowed = POINTER | {"wait", "done"}
    if allow_keyboard or not execute:
        allowed |= KEYBOARD
    if screen:
        allowed |= OVERLAY
    # Direct launch APIs are reserved for manual gui --action. Even older
    # callers passing allow_launch cannot add them to a model decision.
    if verified is not None:
        allowed = {"click"}
    model = history.model
    # Action-only adapters can still run the original single-decision interface.
    # The explicit address-only capability remains narrower than keyboard access.
    supports_plan = callable(getattr_static(model, "create_plan", None))
    address_only = execute and allow_address and not allow_keyboard
    literal = (
        address_text(goal) if verified is None and (address_only or not supports_plan) else None
    )
    planned = supports_plan and not literal
    if not planned:
        inbox = None
    conversing = False
    last_target = None
    chat_target = None

    def message_pending():
        nonlocal last_target, chat_target
        if inbox is None:
            return False
        if execute and hasattr(window, "front_window") and chat_target is None:
            front = window.front_window()
            if front and front.is_dashboard:
                # Let the user compose a message without competing for focus.
                chat_target = last_target
            elif front:
                last_target = front
        return chat_target is not None or inbox.pending()

    plan = None
    current_step = proposal_revision = None
    first_check = None
    recheck = object()
    repair_pending = object()
    checks = []
    last_input = unconfirmed_input = None
    plan_ops = allowed - {"done"}
    if dialogue is not None and verified is None:
        plan_ops |= MESSAGES
    browser = None
    address_key = ["cmd" if sys.platform == "darwin" else "ctrl", "l"]
    if literal:
        allowed = {"hotkey"}
    previous = []
    last_action_id = None
    hold_deadline = None
    toolbar_changed_on_click = False
    # Honor explicit ordering in the user's own request. A verified intermediate
    # instruction cannot complete a later instruction in the same request.
    instructions = [goal]
    if not planned and not dialogue and not literal and not any(ch in goal for ch in '"“”'):
        clauses = re.split(r",?\s+(?:and\s+)?then\s+", goal, flags=re.I)
        if len(clauses) > 1 and all(part.strip() for part in clauses):
            instructions = [part.strip().removesuffix(".") for part in clauses]
    instruction = 0
    step_start = 0
    seen = set()
    stopped = None
    control = None
    refreshed = False
    before = None
    since = 0
    planning = history.context
    recovery = None
    input_context = (keyboard_reference(),) if screen and "hotkey" in allowed else ()

    def input_hints(clip):
        if (
            screen
            and execute
            and allow_keyboard
            and desktop.recipient
            and desktop.recipient.is_dashboard
            and hasattr(window, "system_shortcut")
        ):
            return (
                *input_context,
                "The dashboard has keyboard focus. Registered OS shortcuts and pointer input "
                "are available. Confirm a focused target on this display before typing or "
                "using application keys.",
            )
        if (
            screen
            and execute
            and allow_keyboard
            and (desktop.recipient is None or not desktop.recipient.matches(clip.last.meta))
        ):
            return (
                *input_context,
                "Keyboard focus is outside the target or on the dashboard. "
                "Use the mouse on a visible target or ask for help before keyboard input.",
            )
        return input_context

    def check_stop():
        nonlocal stopped
        if stop_requested():
            stopped = "interrupted"
        elif not conversing and time.monotonic() >= deadline:
            stopped = "timeout"
        elif hold_deadline is not None and time.monotonic() >= hold_deadline:
            stopped = "hold_timeout"
        if stopped:
            raise InterruptedError(stopped)

    def guard():
        nonlocal stopped
        check_stop()
        if execute and not window.focused():
            stopped = "display_changed" if screen else "focus_lost"
            raise InterruptedError(stopped)

    def watch():
        """Recovery runs only between native inputs, never in Desktop.perform."""
        nonlocal since, stopped
        if message_pending():
            check_stop()
            if desktop.held:
                stopped = "interrupted"
                raise InterruptedError(stopped)
            return
        if (
            browser
            and previous
            and (
                previous[-1].get("key") == "return"
                or (screen and planned and previous[-1]["op"] == "hotkey")
            )
        ):
            # A shortcut can intentionally transfer focus. Do not reactivate
            # the previous app while collecting evidence of the effect.
            check_stop()
            if screen and not window.focused():
                stopped = "display_changed"
                raise InterruptedError(stopped)
            return
        if recovery is None or desktop.held:
            return guard()
        check_stop()
        try:
            change = recovery.check(check_stop)
        except InterruptedError as error:
            stopped = stopped or str(error) or "focus_lost"
            if stopped in ("escape_pressed", "modifier_held"):
                stopped = "user_intervened"
            raise
        if change:
            since = timeline.elapsed()
            progress(change, max(1, len(previous)))
            timeline.publish(Event("focus", since, {"text": change}))

    desktop = Desktop(
        window,
        timeline,
        execute=execute,
        guard=guard,
        allow_keyboard=allow_keyboard or bool(literal) or not execute,
    )

    def publish_plan():
        data = plan.snapshot()
        timeline.publish(
            Event(
                "plan",
                timeline.elapsed(),
                {
                    "text": f"Plan revision {data['revision']} · {len(data['pending'])} pending",
                    "path": str(plan.path),
                    "success_criteria":data["success_criteria"],
                    "recovery":data["recovery"],
                    "goal_status":data["goal_status"],
                    "diagnostics":str(plan.trace.directory),
                    "revision": data["revision"],
                    "state": data["state"],
                    "completed": data["completed"],
                    "pending": data["pending"],
                },
            )
        )

    def finish(reason):
        if plan is not None:
            try:
                plan.finish(reason)
                publish_plan()
            except InvalidPlan:
                # Preserve malformed external edits for inspection.
                if reason != "interrupted":
                    reason = "invalid_plan"
        timeline.publish(Event("verification", timeline.elapsed(), {"text": reason}))
        return {"status": reason, "steps": len(previous)}

    def update_context():
        planning.update(goal, complex_task=history.complex_task, plan=plan)

    def make_plan(clip, feedback=None):
        snapshot = plan.snapshot()
        progress("Planning" if feedback is None else "Revising plan", len(previous) + 1)
        view = planning.fast(
            plan=snapshot, turns=dialogue or (), previous=[*prior_actions, *previous],
            recovery=feedback is not None,
        )
        notes = [*input_hints(clip), *view.entries]
        try:
            pending = model.create_plan(
                clip, goal, allowed=plan_ops, context=notes, feedback=feedback
            )
        except InvalidPlan as error:
            if feedback is None:
                raise
            # Keep validation failures from external edits distinct. A newer
            # revision supersedes this failed generation as well as a good one.
            if not plan.current(snapshot["revision"]):
                return False
            raise RevisionFailed(str(error)) from error
        if stopped or clip.last.source_us < since:
            return False
        if not plan.replace(snapshot["revision"], pending):
            return False
        publish_plan()
        update_context()
        return True

    validated = None

    def fresh():
        nonlocal validated
        current, image = stream.take(guard, after=timeline.elapsed())
        # The insertion caret can blink while the model decodes. Wait up to one
        # phase for identical pixels. Desktop still checks the entire frame.
        if not screen and op in KEYBOARD:
            until = time.monotonic() + 0.65
            while (
                time.monotonic() < until
                and same_target(clip.last.meta, current.last.meta)
                and possible_caret(raw, image, clip.last.meta["bounds"])
            ):
                current, image = stream.take(guard, after=timeline.elapsed())
        validated = current.last
        return image, current.last.meta

    def retry_address_point(clip, recipient):
        progress("Checking address bar", len(previous) + 1)
        proposal = chrome.address_candidate(clip, recipient)
        if proposal is None or stopped:
            return None
        click, crops = proposal
        return click if model.confirm_address_point(clip, crops) is True else None

    def infer(fn, *args, read_only=False, **kwargs):
        # Once final readback frames have been captured and validated, no
        # further input is possible. Never raise a window to analyze saved pixels.
        checkpoint = check_stop if read_only else watch
        job = worker.submit(fn, *args, **kwargs)
        while not job.done():
            checkpoint()
            wait([job], timeout=0.05)
        result = job.result()
        checkpoint()
        return result

    def handle_messages():
        nonlocal conversing, deadline, goal, since, before, proposal_revision, refreshed, chat_target
        started = time.monotonic()
        conversing = True
        try:

            def capture():
                return stream.take(check_stop, after=timeline.elapsed())[0]

            def talk(fn, *args, **kwargs):
                return infer(fn, *args, read_only=True, **kwargs)

            result = inbox.handle(model, plan, capture, talk, check_stop, reviewer=planning)
            check_stop()
            snapshot = plan.snapshot()
            if snapshot["goal"] != goal:
                # An answer changes the objective, not the receipt for the last input.
                goal = instructions[0] = snapshot["goal"]
                planning.invalidate()
                history.start_goal(goal, defer_planner=True)
                timeline.publish(
                    Event("goal", timeline.elapsed(), {"text": goal, "source": "correction"})
                )
                publish_plan()
                if snapshot["pending"]:
                    update_context()
            if result:
                return result
            if snapshot["state"] == "complete":
                return "model_reports_done"
            if chat_target is not None:
                progress("Waiting for target focus", len(previous) + 1)
                while not inbox.pending():
                    check_stop()
                    front = window.front_window()
                    if front and not front.is_dashboard:
                        if not chat_target.same_window(front):
                            return "user_intervened"
                        chat_target = None
                        if recovery:
                            recovery.stamp = window.input_stamp()
                        break
                    time.sleep(0.05)
            # The plan can survive a question. A proposal based on old pixels cannot.
            before = proposal_revision = None
            refreshed = False
            since = timeline.elapsed()
        finally:
            conversing = False
            deadline += time.monotonic() - started

    def evaluate(clip, oracle):
        """One verification attempt. No branch in this function sends desktop input."""
        nonlocal unconfirmed_input
        snapshot = plan.snapshot()
        step = snapshot["pending"][0]
        attempt = len(checks) + 1
        progress(f"Checking step · {attempt}/{MAX_CHECKS}", len(previous))
        result = assess(model, clip, snapshot, attempt=attempt, held=desktop.held, oracle=oracle)
        if stopped or clip.last.source_us < since:
            return recheck
        frames = [e.seq for e in clip.events]
        focus_issue = None
        if step["op"] == "hotkey" and len(snapshot["pending"]) > 1 and snapshot["pending"][1]["op"] == "type":
            focus_issue = desktop.text_focus_issue()
            if focus_issue:
                # A visible change alone cannot establish who will receive the text.
                result.update(
                    step_status="uncertain", goal_status="incomplete",
                    evidence=INPUT_ISSUES[focus_issue],
                )
        mismatch = snapshot["history"][-1].get("field_check") == "mismatch"
        if mismatch:
            result.update(
                step_status="failed", goal_status="incomplete",
                evidence="The focused field did not contain the expected text.",
                goal_evidence="The requested text could not be confirmed.",
            )
        status = result["step_status"]
        verdict = {"achieved":"complete","failed":"unchanged","pending":"progress",
                   "uncertain":"uncertain"}[status]
        checks.append(dict(**result,frames=frames))
        timeline.publish(
            Event(
                "verification",
                timeline.elapsed(),
                dict(
                    **result,
                    text="Mage-VL · " + status,
                    verdict=verdict,
                    action_id=last_action_id,
                    frame_seqs=frames,
                    before=clip.before,
                    model="Mage-VL",
                    step_id=step["id"],
                    instruction=len(snapshot["completed"]) + 1,
                    attempt=attempt,
                ),
            )
        )
        interrupted_turn = inbox and (chat_target is not None or inbox.pending())
        # A changed final screen can still be settling when the first check
        # reports failure. Inspect it once more before requesting a repair.
        changed_final = (
            status == "failed"
            and not mismatch
            and attempt == 1
            and len(snapshot["pending"]) == 1
            and clip.last.data != clip.events[0].data
        )
        if (
            attempt < MAX_CHECKS
            and not interrupted_turn
            and not desktop.held
            and (
                changed_final
                or status in ("pending", "uncertain")
                or (status == "achieved" and result["goal_status"] == "uncertain")
            )
        ):
            # Reobserve the same effect with a new, disjoint set of post-action frames.
            plan.trace.log(
                "verification",
                action_id=last_action_id,
                attempt=attempt,
                frames=frames,
                **result,
                recovery="observe",
            )
            return recheck
        plan.review(verdict, frames, assessment=result, checks=checks)
        checks.clear()
        snapshot = plan.snapshot()
        complete = snapshot["state"]=="complete"
        if complete:
            plan.trace.log("decisions",stage="finish_goal",step_id=step["id"])
            publish_plan()
            if desktop.held:
                return "goal_unconfirmed"
            if report is not None:
                report["goal_evidence"] = result["goal_evidence"]
            return "verified" if oracle else "model_reports_done"
        if oracle is True:
            # The independent scorer already reports success. No further input is justified.
            publish_plan()
            return "goal_unconfirmed"
        if status=="achieved" and snapshot["pending"]:
            plan.trace.log("decisions",stage="advance",step_id=step["id"])
            publish_plan()
            update_context()
            return None
        unconfirmed_input=last_input
        reason=result["goal_evidence"] if status=="achieved" else result["evidence"]
        plan.recovering(reason)
        publish_plan()
        if focus_issue:
            return "text_focus_unconfirmed"
        if mismatch:
            return "text_mismatch"
        if len(previous)>=max_steps or desktop.held:
            return "no_visible_change" if clip.events[0].data==clip.last.data else "goal_unconfirmed"
        return repair_pending

    def repair(clip):
        snapshot=plan.snapshot()
        version = None
        if planning.planner_enabled:
            version = planning.update(goal, complex_task=True, plan=plan)
        for attempt in range(1,MAX_EDITS+1):
            if stopped or clip.last.source_us < since or (inbox and inbox.pending()):
                return "plan_changed"
            review = ()
            if version is not None and attempt>1:
                progress("Requesting planner review",len(previous))
                review=planning.recovery_advice(version)
                plan.trace.log("decisions",stage="supervisor",received=bool(review))
            notes = planning.fast(
                plan=snapshot, turns=dialogue or (), previous=[*prior_actions, *previous],
                recovery=True, review=review,
            ).entries
            progress(f"Repairing plan · {attempt}/{MAX_EDITS}",len(previous))
            try:
                pending,question=propose_edit(model,clip,plan,snapshot,notes,attempt)
            except InvalidPlan as error:
                plan.trace.log("errors",stage="revision",reason=str(error),attempt=attempt)
                continue
            if not plan.current(snapshot["revision"]) or stopped or (inbox and inbox.pending()):
                return "plan_changed"
            if question:
                plan.trace.log("decisions",stage="ask_user",attempt=attempt)
                return question
            if plan.replace(snapshot["revision"],{"steps":pending,"success_criteria":snapshot["success_criteria"]}):
                publish_plan()
                update_context()
            return None
        if inbox:
            return "I couldn't verify the last change or repair the plan. What should I do next?"
        raise RevisionFailed("No valid edit after two attempts")

    def decide(clip, oracle):
        nonlocal instruction, step_start, allowed, toolbar_changed_on_click
        nonlocal current_step, proposal_revision, first_check, unconfirmed_input
        step = len(previous) + 1
        if clip.before and literal and browser:
            clip = Clip(clip.events, clip.before, region=browser.toolbar)
        progress("Summarizing video", step)
        summary = history.describe(clip, force=True)
        if stopped or clip.last.source_us < since:
            return stopped
        if summary:
            print(f"Video · {summary}", file=sys.stderr, flush=True)
        if report is not None:
            report["after" if clip.before else "screen"] = summary
        if clip.before and plan and "expected_result" in plan.snapshot()["pending"][0]:
            outcome=evaluate(clip,oracle)
            if outcome is not None:
                return outcome
        elif clip.before:
            assessment = {"plan": plan.snapshot()} if plan else {}
            if first_check is not None:
                progress("Rechecking step", len(previous))
                objective = assessment["plan"]["pending"][0]["task"]
                confirmed = model.confirm_step(
                    clip, objective, previous_verdict=first_check["verdict"]
                )
                verdict = "complete" if confirmed is True else first_check["verdict"]
            else:
                progress("Verifying result", len(previous))
                verdict = model.verify_result(
                    clip, instructions[instruction], previous[-1], **assessment
                )
            if stopped or clip.last.source_us < since:
                return stopped
            selection_confirmed = (
                literal and previous[-1]["op"] == "hotkey" and verdict == "selected"
            )
            if selection_confirmed:
                verdict = "progress"
            if verdict not in ("complete", "progress", "unchanged"):
                verdict = "uncertain"
            prev_op = previous[-1]["op"]
            same = clip.last.data == clip.events[0].data
            if plan and same and prev_op != "wait" and not desktop.held:
                verdict = "unchanged"
            if (
                plan
                and verdict == "complete"
                and oracle is False
                and len(assessment["plan"]["pending"]) == 1
            ):
                verdict = "uncertain"
            timeline.publish(
                Event(
                    "verification",
                    timeline.elapsed(),
                    {
                        "text": "Mage-VL · " + verdict,
                        "action_id": last_action_id,
                        "verdict": verdict,
                        "model": "Mage-VL",
                        "frame_seqs": [e.seq for e in clip.events],
                        "before": clip.before,
                        "instruction": (
                            len(assessment["plan"]["completed"]) + 1 if plan else instruction + 1
                        ),
                    },
                )
            )
            if plan:
                # A transitional frame is not a reason to discard a valid tail.
                # Leave the step in "verifying" until one later observation.
                if (
                    first_check is None
                    and verdict in ("progress", "uncertain", "unchanged")
                    and len(assessment["plan"]["pending"]) > 1
                    and not desktop.held
                    and not oracle
                    and callable(getattr_static(model, "confirm_step", None))
                    and not (inbox and (chat_target is not None or inbox.pending()))
                ):
                    first_check = {"verdict": verdict, "frames": [e.seq for e in clip.events]}
                    return recheck
                plan.review(verdict, [e.seq for e in clip.events], first_check=first_check)
                first_check = None
                publish_plan()
                snapshot = plan.snapshot()
                if inbox and (chat_target is not None or inbox.pending()):
                    return "message_pending"
                if not snapshot["pending"]:
                    if desktop.held:
                        return "goal_unconfirmed"
                    if oracle is None:
                        return "model_reports_done"
                    return "verified" if oracle else "goal_unconfirmed"
                if oracle:
                    return "goal_unconfirmed"
                if verdict != "complete" and len(previous) >= max_steps:
                    return {"unchanged": "no_visible_change", "uncertain": "goal_unconfirmed"}.get(
                        verdict, "step_limit"
                    )
                if verdict != "complete":
                    # Never infer success from a receipt. Let the fast model
                    # revise unfinished objectives against the causal result clip.
                    unconfirmed_input = last_input
                    feedback = {
                        "completed": [s["task"] for s in snapshot["completed"]],
                        "remaining": [s["task"] for s in snapshot["pending"]],
                        "pending": snapshot["pending"],
                        "input": previous[-1],
                        "verdict": verdict,
                    }
                    if not make_plan(clip, feedback):
                        return "plan_changed"
                elif verdict == "complete":
                    update_context()
            elif literal:
                if prev_op == "type":
                    if same or verdict == "unchanged":
                        return "no_visible_change"
                    return "model_reports_done" if verdict == "complete" else "goal_unconfirmed"
                if verdict not in ("progress", "complete"):
                    return "address_unconfirmed"
                if prev_op == "click":
                    toolbar_changed_on_click = clip.images[0] != clip.images[-1]
                    allowed = {"hotkey"}
                elif (
                    not selection_confirmed
                    and not toolbar_changed_on_click
                    and clip.images[0] == clip.images[-1]
                ):
                    return "address_unconfirmed"
                else:
                    allowed = {"type"}
            elif desktop.held:
                # Absence of visible feedback must never strand the mouse button.
                if verdict == "uncertain":
                    return "goal_unconfirmed"
            elif prev_op == "wait" and (same or verdict == "unchanged"):
                pass
            elif same or verdict == "unchanged":
                return "no_visible_change"
            elif verdict == "complete" and instruction + 1 < len(instructions):
                instruction += 1
                step_start = len(previous)
                if oracle:
                    return "goal_unconfirmed"
            elif verdict == "complete":
                if oracle is None:
                    return "model_reports_done"
                return "verified" if oracle else "goal_unconfirmed"
            if not plan and (oracle or verdict == "uncertain" or control):
                return "goal_unconfirmed"
        if inbox and (chat_target is not None or inbox.pending()):
            return "message_pending"
        if len(previous) >= max_steps:
            return "step_limit"
        hints = input_hints(clip)
        candidate = None
        if control:
            progress("Finding control", step)
            candidate = chrome.locate(
                clip.last, control, model.read_label, lambda: stopped, clip=clip
            )
            if not candidate:
                return "control_not_found"
            hints += (
                "Possible control center: x=%.5f y=%.5f. Check the video before choosing."
                % (candidate["x"], candidate["y"]),
            )
        if stopped:
            return stopped
        progress("Choosing an action", step)
        choices = allowed
        if desktop.held:
            choices = {"move", "mouse_up"} if step < max_steps else {"mouse_up"}
        elif not literal:
            choices = allowed - {"mouse_up"}
            if step == max_steps:
                choices = choices - {"mouse_down"}
            if dialogue is not None and verified is None:
                choices = choices | MESSAGES
        grounding = {}
        if plan:
            snapshot = plan.snapshot()
            current_step = snapshot["pending"][0]
            proposal_revision = snapshot["revision"]
            grounding["plan"] = snapshot
            if clip.before:
                clip = Clip(clip.events[clip.before :])
        sent = [*prior_actions, *previous[step_start:]]
        view = planning.fast(
            plan=grounding.get("plan"), turns=dialogue or (), previous=sent if plan else (),
            summary=summary, labels=history.label_centers(clip.last) if plan else (),
        )
        decision = model.next_action(
            clip,
            instructions[instruction],
            summary,
            previous=sent,
            allowed=choices,
            context=(*hints, *view.entries),
            **grounding,
        )
        decision = canonical(decision)
        if decision["op"] != "noop" and decision["op"] not in choices:
            return "operation_blocked"
        if candidate and decision["op"] not in MESSAGES | {"noop"}:
            # An optional detector may veto an unsafe click. It cannot dispatch or
            # substitute its own coordinates for a model decision.
            w, h = clip.last.meta["bounds"][2:]
            if (
                decision["op"] != "click"
                or abs(decision["x"] - candidate["x"]) * w > 8
                or abs(decision["y"] - candidate["y"]) * h > 8
            ):
                return "control_unconfirmed"
        return decision

    try:
        with ExitStack() as stack:
            if literal:
                if source != "typed" and not allow_keyboard:
                    return finish("address_typed_only")
                if execute:
                    if not (allow_address or allow_keyboard):
                        return finish("address_disabled")
                    browser = pinned_browser or window.front_browser()
                    if (
                        not browser
                        or browser.is_dashboard
                        or (screen and not browser.inside(window.bounds))
                    ):
                        if not allow_keyboard or not screen or pinned_browser:
                            return finish("focus_browser")
                        browser = None
                        allowed = {"click"}
            # Exclude frames from the dashboard, countdown and previous goals.
            since = timeline.elapsed()
            guard()
            if execute and verified is None and hasattr(window, "input_stamp"):
                owner = browser if screen else window.front_window()
                if browser and window.front_browser() != browser:
                    return finish("browser_changed")
                if not screen and (
                    not owner or (owner.window_id, owner.pid) != (window.id, window.pid)
                ):
                    return finish("focus_lost")
                recovery = FocusRecovery(window, owner, screen)
            if stream is None:
                stream = stack.enter_context(VideoStream(window, timeline))
            worker = stack.enter_context(
                ThreadPoolExecutor(max_workers=1, thread_name_prefix="mage-run")
            )
            # Close before ThreadPoolExecutor waits on an in-flight model call.
            stack.callback(desktop.close)
            history.start_goal(goal, defer_planner=planned)
            if planned:
                plan = ExecutionPlan(goal, plan_ops, path=plan_file, directory=plan_directory,
                                     raw=diagnostics,frames=diagnostic_frames)
                if hasattr(model, "diagnostics"):
                    old_trace=model.diagnostics
                    model.diagnostics=plan.trace
                    stack.callback(setattr,model,"diagnostics",old_trace)
                print(f"Execution plan · {plan.path}", file=sys.stderr, flush=True)
                if report is not None:
                    report["plan_file"] = str(plan.path)
                publish_plan()
            while True:
                watch()
                if message_pending() and plan.snapshot()["state"] != "verifying":
                    reason = handle_messages()
                    if reason:
                        return finish(reason)
                    continue
                progress("Collecting video", len(previous) + 1)
                # Require fresh input after the goal or effect. Keep the pre-action
                # frame pinned even if a long decode has evicted it from the ring.
                submitted = bool(browser and previous and previous[-1].get("key") == "return")
                delay = max(settle, 1.5) if settle and submitted else settle
                clip, raw = stream.take(
                    watch,
                    since=since,
                    anchor=before,
                    after=max(timeline.elapsed(), since + round(delay * 1e6) if before else 0),
                )
                if before and settle:
                    for _ in range(3):
                        if clip.last.data != before.data:
                            break
                        clip, raw = stream.take(
                            watch,
                            since=since,
                            anchor=before,
                            after=clip.last.source_us + round(min(0.25, settle) * 1e6),
                        )
                if clip.events[clip.before].source_us < since:
                    continue  # Discard frames captured before focus was restored.
                if message_pending() and not before:
                    continue
                if start_window and not previous and window.front_window() != start_window:
                    return finish("recipient_changed")
                if browser and literal:
                    front = window.front_browser()
                    readable = front == browser or (
                        screen
                        and clip.before
                        and previous[-1]["op"] == "type"
                        and browser.toolbar_visible_above_popup(window, front)
                    )
                    if not browser.matches(clip.last.meta) or not readable:
                        return finish(
                            "browser_changed" if before or pinned_browser else "focus_browser"
                        )
                elif browser and plan:
                    front = window.front_browser()
                    if submitted:
                        front = browser.navigation_result(window, front)
                    if (
                        screen
                        and previous[-1]["op"] in ("hotkey", "key")
                        and not browser.same_window(front)
                    ):
                        active = window.front_window()
                        if active and active.pid != browser.pid and active.matches(clip.last.meta):
                            if recovery:
                                try:
                                    recovery.check_activity()
                                except InterruptedError:
                                    return finish("user_intervened")
                            browser = None
                            # A different app now owns focus. Ground the next
                            # action on the new recipient, never the previous PID.
                            front = None
                    if browser and not browser.same_window(front):
                        return finish("browser_changed")
                    if recovery:
                        recovery.owner = front
                        recovery.title_transition = False
                desktop.bind(clip.last, raw)
                if plan and plan.snapshot()["state"]=="recovering":
                    question = infer(repair,clip)
                    if question and question!="plan_changed":
                        if inbox:
                            inbox.ask(question)
                        else:
                            return dict(finish("needs_input"),message=question)
                    before=None
                    since=timeline.elapsed()
                    continue
                if plan and plan.snapshot()["state"] == "planning":
                    try:
                        infer(make_plan, clip)
                    except IncompletePlan as error:
                        if not inbox:
                            raise
                        # Keep the original run and its goal. No unvalidated
                        # draft is published or eligible for dispatch.
                        if not inbox.pending():
                            part = f"“{error.task[:200]}”" if error.task else "the whole request"
                            inbox.ask(
                                f"I couldn't confirm that my plan covered {part}. "
                                "I sent no input. Which approach should I try?"
                            )
                    # Never ground actions against the frames used to draft the plan.
                    since = timeline.elapsed()
                    continue
                if (
                    not plan
                    and before is None
                    and verified is None
                    and not literal
                    and not allow_keyboard
                ):
                    control = chrome.intent(clip.last.meta, goal)
                oracle = verified() if verified is not None and before else None
                prior_instruction = instruction
                final_readback = bool(literal and clip.before and previous[-1]["op"] == "type")
                decision = infer(decide, clip, oracle, read_only=final_readback)
                if decision == "text_focus_unconfirmed" and inbox:
                    before = None
                    inbox.ask(
                        plan.snapshot()["recovery"]
                        + " I haven't typed anything. Which input field should I use?"
                    )
                    continue
                if decision is repair_pending:
                    before=None
                    since=timeline.elapsed()
                    continue
                if decision is recheck:
                    # Keep the original pre-input anchor. Every post-input frame
                    # for this pass must be newer than the first model verdict.
                    since = timeline.elapsed()
                    continue
                if message_pending() or decision == "message_pending":
                    continue
                if final_readback:
                    return finish(decision if isinstance(decision, str) else "goal_unconfirmed")
                if clip.last.source_us < since or decision == "plan_changed":
                    if instruction != prior_instruction or (
                        plan and plan.snapshot()["state"] == "ready"
                    ):
                        before = None
                    continue
                if plan and proposal_revision is not None and not isinstance(decision, str):
                    if not plan.current(proposal_revision):
                        publish_plan()
                        before = None
                        since = timeline.elapsed()
                        continue
                if isinstance(decision, str):
                    return finish(decision)
                op = decision["op"]
                if op in MESSAGES:
                    resolve(decision, clip.last.meta["bounds"])
                    message = clean_response(decision.get("text"))
                    if not message:
                        return finish("noop")
                    if op == "ask" and inbox:
                        inbox.ask(message)
                        continue
                    return dict(
                        finish("needs_input" if op == "ask" else "answered"), message=message
                    )
                if report is not None:
                    report["action"] = public_action(decision)
                if op == "noop":
                    if inbox and current_step and previous:
                        inbox.ask(
                            "I couldn't find a safe way to perform this step in the video. "
                            f"“{current_step['task'][:220]}” What should I change?"
                        )
                        continue
                    return finish("address_noop" if literal else "noop")
                if op == "done":
                    return finish("goal_unconfirmed")
                if op not in allowed:
                    return finish("operation_blocked")
                if current_step and "id" in current_step and op != current_step["op"]:
                    return finish("operation_blocked")
                resolve(decision, clip.last.meta["bounds"])
                if literal and op == "type" and decision["text"] != literal:
                    return finish("operation_blocked")
                if literal and op == "hotkey" and decision["keys"] != address_key:
                    return finish("operation_blocked")
                focus_check = None
                if start_window and not previous:
                    focus_check = lambda: window.front_window() == start_window
                if literal and op == "click":
                    point = resolve(decision, clip.last.meta["bounds"])["point"]
                    candidate_browser = window.browser_at(point)
                    if not candidate_browser or not candidate_browser.matches(clip.last.meta):
                        return finish("focus_browser")
                    x, y, w, h = candidate_browser.bounds

                    def inside_toolbar(pos):
                        return x + 0.12 * w <= pos[0] <= x + 0.88 * w and y + min(
                            h * 0.04, 36
                        ) <= pos[1] < y + min(h // 3, 125)

                    if not inside_toolbar(point) and y <= point[1] < y + min(h // 3, 125):
                        # Never send the rejected point. A fresh model decision
                        # must approve a visible field in the very same window.
                        retry = infer(retry_address_point, clip, candidate_browser)
                        if clip.last.source_us < since:
                            continue
                        if retry is not None:
                            decision = retry
                            point = resolve(decision, clip.last.meta["bounds"])["point"]
                            if report is not None:
                                report["action"] = decision
                    if not inside_toolbar(point) or window.browser_at(point) != candidate_browser:
                        return finish("control_unconfirmed")
                    focus_check = lambda: window.browser_at(point) == candidate_browser
                fingerprint = (
                    blake2s(clip.last.data).digest(),
                    json.dumps(decision, sort_keys=True),
                )
                bounds = clip.last.meta["bounds"]
                if repeats_input(decision, unconfirmed_input, bounds) or (
                    not previous
                    and op in BUTTONS
                    and any(repeats_input(decision, p, bounds) for p in prior_actions)
                ):
                    if inbox:
                        inbox.ask(
                            "I already sent that input and couldn't confirm the result. "
                            "I blocked the repeat. Which different approach should I use?"
                        )
                        continue
                    return finish("repeated_action")
                if fingerprint in seen and op != "wait":
                    return finish("repeated_action")
                public = public_action(decision)
                if (
                    not plan
                    and op != "wait"
                    and any(
                        p["op"] == op
                        and all(p.get(k) == v for k, v in public.items() if k != "characters")
                        for p in prior_actions
                    )
                ):
                    return finish("repeated_action")
                if (
                    not plan
                    and op == "type"
                    and any(p["op"] == "type" for p in previous[step_start:])
                ):
                    return finish("repeated_action")
                print(f"Step {len(previous)+1} · {json.dumps(public)}", file=sys.stderr, flush=True)
                guard()
                if plan and execute:
                    browser = None
                    if op in KEYBOARD and hasattr(window, "front_browser"):
                        front = window.front_browser()
                        if (
                            front
                            and front.matches(clip.last.meta)
                            and (not screen or front == desktop.recipient)
                        ):
                            browser = front
                action_id = str(uuid4())
                receipt = desktop.perform(
                    action_id,
                    clip.last,
                    decision,
                    model="Mage-VL",
                    refresh=fresh,
                    focus_check=focus_check,
                    browser=browser,
                    current=(
                        (lambda: not message_pending() and plan.current(proposal_revision))
                        if plan
                        else None
                    ),
                    message_pending=message_pending if inbox else None,
                )
                status = receipt.meta["status"]
                if report is not None:
                    report["status"] = status
                if status == "plan_changed" and message_pending():
                    # No effect occurred. The conversation has its own revision.
                    before = None
                    since = receipt.available_us
                    continue
                if plan:
                    plan.trace.log(
                        "decisions", stage="dispatch", action=public, status=status,
                        action_id=action_id, step_id=current_step.get("id"),
                        **receipt_details(receipt.meta),
                    )
                    plan.receipt(current_step, public, receipt)
                    publish_plan()
                    if status == "plan_changed":
                        before = None
                        since = receipt.available_us
                        continue
                if status == "screen_changed" and not refreshed and not (literal and previous):
                    # No dispatch means no new effect to verify. Re-ground from
                    # scratch without crediting a previous action a second time.
                    before = None
                    since = receipt.available_us
                    refreshed = True
                    continue
                if status != "dispatched":
                    return finish(status if status == "partial" else stopped or status)
                last_action_id = action_id
                last_input = decision
                if op != "wait":
                    unconfirmed_input = None
                if op == "mouse_down":
                    hold_deadline = time.monotonic() + 10
                elif op == "mouse_up":
                    hold_deadline = None
                if literal and op == "click":
                    browser = candidate_browser
                if recovery:
                    if screen and plan:
                        recovery.owner = browser
                    recovery.dispatched(
                        browser, decision, title_transition=bool(plan and op in ("hotkey", "key"))
                    )
                refreshed = False
                seen.add(fingerprint)
                previous.append(public)
                before = validated
                since = receipt.available_us
                if not plan:
                    planning.update(
                        goal,
                        ("Dispatched " + op,),
                        complex_task=history.complex_task,
                    )
    except RevisionFailed as error:
        print(f"Could not revise unfinished steps: {error}", file=sys.stderr)
        return finish("revision_failed")
    except InvalidPlan as error:
        if plan and not error.logged:
            plan.trace.log("errors",stage="controller",reason=str(error))
        print(f"Invalid execution plan: {error}", file=sys.stderr)
        return finish("invalid_plan")
    except (InterruptedError, KeyboardInterrupt):
        desktop.interrupt()
        return finish(stopped or "interrupted")
    finally:
        planning.invalidate()
