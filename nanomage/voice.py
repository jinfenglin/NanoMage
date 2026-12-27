"""Local, wake-phrase-gated voice commands for a single NanoMage target."""

import json
import queue
import re
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack
from inspect import getattr_static

from .actions import public_action
from .address import Browser, address_text
from .conversation import (
    clean_response,
    completion,
    feedback,
    intent_label,
    missing_detail,
    user_goal,
)
from .routing import TurnInbox
from .context import recent_turns
from .desktop import ScreenTarget
from .events import Event, Timeline
from .history import History, load_transcriber
from .mage import MageVL
from .media import BLOCK, RATE
from .runner import DEMO_GOAL, run_loop
from .video import VideoStream
from .planning import DEFAULT_PLANNER, planner_for


def parse_command(text, wake="computer", demo=False):
    """Only whole, explicitly addressed utterances can initiate a task."""
    text = " ".join(text.split()).strip(" .,!?:")
    if text.casefold() in ("stop", "cancel"):
        return "cancel", None
    match = re.fullmatch(re.escape(wake) + r"[\s,:.!?–—-]+(.+)", text, re.I)
    if not match:
        return None
    goal = match[1].strip(" .,!?:")
    phrase = goal.casefold()
    if phrase in ("stop listening", "quit", "exit"):
        return "quit", None
    if phrase in ("stop", "cancel", "never mind"):
        return "cancel", None
    if demo:
        return (
            ("goal", DEMO_GOAL)
            if phrase in ("run the demo", "run demo", "start the demo")
            else None
        )
    if len(goal) < 2 or len(goal) > 500 or not goal.isprintable():
        return None
    return "goal", goal


def _replace(q, value):
    # Single producer, single consumer. Keep only the newest item.
    try:
        q.get_nowait()
    except queue.Empty:
        pass
    q.put_nowait(value)


class Listener:
    """VAD runs on 20 ms blocks. Decoding never blocks speech-onset cancellation."""

    def __init__(self, transcribe, wake, demo):
        import webrtcvad

        self.vad = webrtcvad.Vad(2)
        self.transcribe = transcribe
        self.wake = wake
        self.demo = demo
        self.epoch = 0
        self.resolved_epoch = 0
        self.cancel_epoch = -1
        self.decoding = False
        self.error = None
        self.closed = threading.Event()
        self.utterances = queue.Queue(maxsize=1)
        self.commands = queue.Queue(maxsize=1)
        self.pre = deque(maxlen=10)
        self.buffer = None
        self.voiced = self.quiet = 0
        self.overlong = False
        self.worker = threading.Thread(target=self._decode, name="voice-asr", daemon=True)

    def feed(self, pcm):
        voiced = self.vad.is_speech(pcm, RATE)
        self.quiet = 0 if voiced else self.quiet + 1
        if self.overlong:
            if self.quiet >= 25:
                self.overlong = False
                self.resolved_epoch = self.epoch
            return
        if self.buffer is None:
            self.pre.append(pcm)
            self.voiced = self.voiced + 1 if voiced else 0
            if self.voiced >= 3:
                self.epoch += 1
                self.buffer = bytearray(b"".join(self.pre))
                self.pre.clear()
                self.voiced = 0
            return
        self.buffer.extend(pcm)
        if len(self.buffer) > RATE * 2 * 12:
            # Do not act on a truncated instruction.
            self.overlong = True
            self.buffer = None
        elif self.quiet >= 25:
            _replace(self.utterances, (self.epoch, time.monotonic(), self.buffer))
            self.buffer = None

    def callback(self, data, frames, timing, status):
        if self.closed.is_set() or self.error:
            return
        try:
            if status or frames != BLOCK:
                raise RuntimeError(f"Microphone discontinuity: {status or frames}")
            self.feed(bytes(data))
        except Exception as exc:
            self.error = exc

    def _decode(self):
        try:
            while not self.closed.is_set():
                item = self.utterances.get()
                if item is None:
                    break
                epoch, ended, pcm = item
                self.decoding = True
                text = " ".join(s for _, s in self.transcribe(pcm))
                self.decoding = False
                command = parse_command(text, self.wake, self.demo)
                if command and command[0] == "quit":
                    self.closed.set()
                    break
                if command and self.epoch == epoch:
                    if command[0] == "cancel":
                        self.cancel_epoch = epoch
                    _replace(self.commands, (epoch, ended, command))
                self.resolved_epoch = epoch
        except Exception as exc:
            self.error = exc

    def close(self):
        self.closed.set()
        _replace(self.utterances, None)
        self.worker.join()


def _start_mic(stack, args):
    import sounddevice as sd

    listener = Listener(load_transcriber(commands=True), args.wake, args.demo)
    listener.worker.start()
    stack.callback(listener.close)
    try:
        mic = stack.enter_context(
            sd.RawInputStream(
                samplerate=RATE,
                blocksize=BLOCK,
                channels=1,
                dtype="int16",
                callback=listener.callback,
            )
        )
    except sd.PortAudioError as exc:
        raise RuntimeError(f"Cannot open microphone: {exc}") from exc
    return listener, mic


def _focus_on_send(native, target, session, job, interrupted, timeout=15):
    """Return focus once on a fresh dashboard submission. Never chase a focus change."""
    window_id, pid = job["focus_window"], job["focus_pid"]
    screen = isinstance(target, ScreenTarget)
    if interrupted():
        return None, "interrupted"
    if not screen and (target.id, target.pid) != (window_id, pid):
        return None, "focus_unavailable"
    item = next(
        (w for w in native.windows() if (w["window_id"], w["pid"]) == (window_id, pid)), None
    )
    if item is None:
        return None, "focus_unavailable"
    recipient = Browser(window_id, pid, tuple(item["bounds"]), item["title"])
    if recipient.is_dashboard or (screen and not recipient.inside(target.bounds)):
        return None, "focus_unavailable"

    front = target.front_window()
    if front == recipient and target.focused():
        return recipient, None
    started = time.monotonic()
    deadline = started + timeout
    session.update(
        "acting", phase="Returning focus", focus_target=window_id, focus_until=time.time() + timeout
    )
    # A delayed queue item must not bring an app forward over other work.
    requested = False
    if front and front.is_dashboard and time.time() - job["created"] < 3 and not interrupted():
        try:
            requested = target.request_focus(recipient, front)
        except PermissionError:
            session.update("acting", focus_issue="focus_permission")
    manual = False
    while time.monotonic() < deadline:
        if interrupted():
            return None, "interrupted"
        if screen and not target.focused():
            return None, "display_changed"
        if target.front_window() == recipient and target.focused():
            return recipient, None
        if not manual and (not requested or time.monotonic() >= started + 1):
            session.update("acting", phase="Focus the target window")
            manual = True
        time.sleep(0.05)
    return None, "focus_timeout"


def _wait_for_browser(target, session, interrupted, timeout=15):
    """Wait for a manual focus change, without issuing a click or reading page content."""
    deadline = time.monotonic() + timeout
    focus_until = time.time() + timeout
    screen = isinstance(target, ScreenTarget)
    last_issue = None
    while True:
        if interrupted():
            return None, "interrupted"
        if screen and not target.focused():
            return None, "display_changed"
        if time.monotonic() >= deadline:
            return None, last_issue or "focus_browser"
        front = target.front_browser()
        if front is None:
            issue = "focus_browser"
        elif front.is_dashboard:
            issue = "focus_dashboard"
        elif screen and not front.inside(target.bounds):
            issue = "browser_off_display"
        elif not screen and (front.window_id != target.id or not target.focused()):
            issue = "browser_wrong_window"
        else:
            return front, None
        if issue != last_issue:
            session.update(
                "acting", phase="Waiting for browser", focus_until=focus_until, focus_issue=issue
            )
            last_issue = issue
        time.sleep(0.1)


def serve(args, session):
    from .native import backend, review_window

    native = backend()
    voice = not getattr(args, "text_only", False)
    screen = getattr(args, "screen", None)
    if args.execute and not args.demo:
        native.require_input()
    if voice:
        native.require_microphone()
    with ExitStack() as stack:
        if args.demo:
            target, verified = stack.enter_context(review_window())
            escape = target.pump
        else:
            target = native.Screen(screen) if screen else native.Window(args.window)
            verified = None
            escape = native.escape_pressed
        planner = planner_for(getattr(args, "planner", DEFAULT_PLANNER))
        session.planner = planner
        history = stack.enter_context(
            History(
                args.record,
                model=MageVL(args.device),
                planner=planner,
            )
        )
        jobs = session.queue
        semantic = not args.demo and callable(getattr_static(history.model, "route_message", None))

        def observe(event):
            if event.kind == "plan":
                jobs.plan(job["id"], event.meta)
                session.update("acting", plan_file=event.meta["path"])
            if event.kind in ("proposal", "receipt") or (
                event.kind == "verification" and event.meta.get("action_id")
            ):
                jobs.action(job["id"], event)
                if event.kind == "proposal":
                    session.update(
                        "acting",
                        proposal=public_action(event.meta["action"]),
                        phase="Validating action",
                    )
            if event.kind != "video":
                history.accept(event)

        timeline = stack.enter_context(Timeline(on_event=observe))
        stream = stack.enter_context(VideoStream(target, timeline))
        idle_worker = stack.enter_context(
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="mage-idle")
        )
        observation = None
        last_review = -1_000_000
        listener, mic = _start_mic(stack, args) if voice else (None, None)
        until = time.monotonic() + args.listen_seconds if args.listen_seconds else float("inf")
        idle = "listening" if voice else "ready"
        session.update(
            idle,
            expires=time.time() + args.listen_seconds if args.listen_seconds else None,
            app=getattr(target, "app", "") if isinstance(getattr(target, "app", None), str) else "",
        )
        if voice:
            print(
                f"Listening for “{args.wake}, …”. Say “{args.wake}, stop listening” to exit.",
                flush=True,
            )

        def exiting():
            if session.stopping() or time.monotonic() >= until or escape():
                session.end_reason = "expired" if time.monotonic() >= until else "stopped"
                if listener:
                    listener.closed.set()
                return True
            return bool(listener and (listener.closed.is_set() or listener.error or not mic.active))

        while not exiting():
            if getattr(planner, "status", None) != session.details.get("planner_status"):
                session.update(idle)
            if listener:
                try:
                    epoch, ended, (kind, goal) = listener.commands.get(timeout=0.05)
                except queue.Empty:
                    pass
                else:
                    if epoch != listener.epoch or time.monotonic() - ended > 10:
                        continue
                    if kind == "cancel":
                        jobs.cancel()
                        continue
                    pending = jobs.waiting()
                    if pending:
                        # The question ID prevents a late utterance from answering
                        # another question or becoming an independent command.
                        try:
                            jobs.answer(*pending, goal, source="voice")
                        except ValueError:
                            pass
                    else:
                        if not semantic:
                            jobs.cancel()
                        jobs.submit(goal, "voice")
                phase = (
                    "Speech detected"
                    if listener.buffer is not None
                    else "Transcribing" if listener.decoding else None
                )
                if session.details.get("phase") != phase:
                    session.update(idle, phase=phase)
                if phase or listener.overlong:
                    continue
            else:
                time.sleep(0.05)
            job = jobs.take(route=semantic)
            if not job:
                # Keep perception running between goals. Use one fast model at a
                # time and skip intermediate work if the decoder is still busy.
                if observation is None or observation.done():
                    if observation is not None:
                        observation.result()
                        observation = None
                    clip = stream.snapshot()
                    if clip and clip.last.source_us - last_review >= 1_000_000:
                        last_review = clip.last.source_us
                        observation = idle_worker.submit(history.describe, clip)
                continue
            epoch = listener.epoch if listener else 0
            inbox = None
            goal = user_goal(job)
            session.update(
                "acting",
                proposal=None,
                plan_file=None,
                phase="Observing",
                step=1,
                focus_until=None,
                focus_issue=None,
                focus_target=None,
            )

            def interrupted():
                return (
                    exiting()
                    or bool(
                        listener
                        and listener.epoch != epoch
                        and (inbox is None or listener.cancel_epoch == listener.epoch)
                    )
                    or jobs.cancelled(job["id"])
                )

            def publish_reply(text, *, ask=False, result="answered"):
                if jobs.cancelled(job["id"]):
                    session.update(idle, last="cancelled", phase=None, step=None)
                    return
                timeline.publish(Event("reply", timeline.elapsed(), {"text": text}))
                if ask:
                    jobs.ask(job["id"], text)
                else:
                    jobs.finish(job["id"], result, text)
                session.update(idle, last="needs_input" if ask else result, phase=None, step=None)

            def discuss(*, reason=None, ask=False, classify=False):
                nonlocal observation
                # Keep the model serialized with idle perception and continue to
                # poll for cancellation. Natural-language output never reaches Desktop.
                session.update(
                    "acting",
                    phase=(
                        "Understanding your message"
                        if classify
                        else "Preparing a question" if ask else "Writing a reply"
                    ),
                    step=None,
                )

                def check():
                    if interrupted():
                        raise InterruptedError()

                if observation is not None:
                    while not observation.done():
                        check()
                        wait([observation], timeout=0.05)
                    completed = observation
                    observation = None
                    completed.result()
                check()
                clip, _ = stream.take(check, after=timeline.elapsed())
                context = recent_turns(job["turns"])
                if (classify or job["read_only"]) and context:
                    context = [{"role": "user", "text": job["goal"]}, *context[:-1]]
                elif classify or job["read_only"]:
                    previous = jobs.previous_turn(job["id"])
                    if previous:
                        context = [previous, *context]
                if classify:
                    waiting = next(
                        (m["text"] for m in reversed(job["turns"]) if m["kind"] == "ask"), None
                    )
                    observation = idle_worker.submit(
                        history.model.route_message,
                        clip,
                        job["turns"][-1]["text"] if job["turns"] else goal,
                        turns=context,
                        waiting=waiting,
                        active={"goal": job["goal"]} if waiting else None,
                    )
                else:
                    observation = idle_worker.submit(
                        history.model.respond, clip, goal, turns=context, reason=reason, ask=ask
                    )
                while not observation.done():
                    check()
                    wait([observation], timeout=0.05)
                result = observation
                observation = None
                check()
                return (
                    intent_label(result.result()) if classify else clean_response(result.result())
                )

            detail = missing_detail(goal) if not job["turns"] and not semantic else None
            if semantic and not job.get("routed"):
                # A cold start can take several seconds. Retain the original
                # handoff only if the same dashboard stayed active and idle.
                origin = None
                started = time.monotonic()
                if (
                    args.execute
                    and job.get("focus_window")
                    and time.time() - job["created"] < 3
                    and hasattr(target, "input_stamp")
                ):
                    origin = target.front_window()
                    activity = target.input_stamp()
                try:
                    intent = discuss(classify=True)
                except InterruptedError:
                    jobs.finish(job["id"], "interrupted")
                    session.update(idle, phase=None)
                    continue
                except (RuntimeError, OSError, ValueError):
                    intent = "clarify"
                if intent == "cancel":
                    jobs.cancel(job["id"])
                    session.update(idle, phase=None, last="cancelled")
                    continue
                if intent == "pause":
                    jobs.pause(True)
                    publish_reply("The action queue is paused.")
                    continue
                if intent == "continue" and not job["turns"]:
                    publish_reply(
                        "Use /resume to resume the paused queue."
                        if jobs.snapshot()["paused"]
                        else "There is no suspended task to resume."
                    )
                    continue
                if intent == "retry":
                    retry = jobs.previous_turn(job["id"], retry=True) if not job["turns"] else None
                    if not retry:
                        publish_reply(
                            "I can't safely repeat the previous task. Which unfinished step should I try?",
                            ask=True,
                        )
                        continue
                    job["retry"] = retry
                    goal = user_goal(job)
                job["read_only"] = intent == "reply"
                kind = "question" if job["read_only"] else "answer"
                jobs.classify_answer(job["id"], kind)
                if job["turns"]:
                    job["turns"][-1]["kind"] = kind
                    goal = user_goal(job)
                if intent == "clarify" or (intent == "update" and not job["turns"]):
                    detail = "What would you like me to do?"
                elif not job["read_only"] and not jobs.route_task(
                    job["id"], retry=job.get("retry")
                ):
                    session.update(idle, phase=None)
                    continue
                elif (
                    origin
                    and origin.is_dashboard
                    and target.front_window() == origin
                    and activity is not None
                    and target.input_stamp() == activity
                ):
                    job["created"] += time.monotonic() - started
            if job["read_only"] or (detail and not args.demo):
                try:
                    timeline.publish(
                        Event("goal", timeline.elapsed(), {"text": goal, "source": job["source"]})
                    )
                    text = discuss(ask=bool(detail))
                    if detail:
                        publish_reply(
                            text if text and text.endswith(("?", "？")) else detail, ask=True
                        )
                    elif job["turns"]:
                        # Asking about a pending clarification never supplies an
                        # action argument. Keep the original task waiting.
                        question = next(
                            m["text"] for m in reversed(job["turns"]) if m.get("kind") == "ask"
                        )
                        explanation = text or "I still need more detail to continue."
                        publish_reply(explanation[:230] + " " + question[:265], ask=True)
                    else:
                        publish_reply(
                            text
                            or "I couldn't answer from this view. Show the relevant window and ask again."
                        )
                except InterruptedError:
                    jobs.finish(job["id"], "interrupted")
                    session.update(idle, phase=None, step=None)
                except (RuntimeError, OSError, ValueError) as error:
                    print(f"Reply failed: {error}", file=sys.stderr)
                    publish_reply(
                        detail or feedback("task_failed"), ask=bool(detail), result="task_failed"
                    )
                continue

            # A typed request starts in the dashboard, so allow time to return
            # to the target before applying the runner's strict focus checks.
            allow_keyboard = getattr(args, "allow_keyboard", False)
            address_request = (
                args.execute and not args.demo and job["source"] == "typed" and address_text(goal)
            )
            manual_address = address_request and not allow_keyboard
            handoff = (
                args.execute
                and not args.demo
                and job["source"] == "typed"
                and job.get("focus_window")
            )
            if screen and job["source"] == "typed" and not manual_address and not handoff:
                session.update("acting", phase="Prepare display", focus_until=time.time() + 3)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and not interrupted():
                    time.sleep(0.05)
                if interrupted():
                    jobs.finish(job["id"], "interrupted")
                    session.update(idle, phase=None)
                    continue
            if screen and not target.focused():
                jobs.finish(job["id"], "display_changed")
                jobs.pause(True)
                session.update(idle, last="display_changed", phase=None)
                continue
            pinned_browser = start_window = None
            if handoff:
                # Return focus before waiting on idle inference, which can include
                # loading model weights. Never use a delayed request to take focus.
                try:
                    if manual_address and not getattr(args, "allow_address", False):
                        issue = "address_disabled"
                    else:
                        start_window, issue = _focus_on_send(
                            native, target, session, job, interrupted
                        )
                    if not issue and address_request:
                        pinned_browser = target.front_browser()
                        if pinned_browser != start_window:
                            issue = "focus_browser"
                except (RuntimeError, OSError, ValueError) as error:
                    print(f"Cannot focus the selected window: {error}", file=sys.stderr)
                    issue = "focus_unavailable"
                session.update(
                    "acting",
                    phase="Observing",
                    focus_until=None,
                    focus_target=None,
                    focus_issue=None,
                )
                if issue:
                    jobs.finish(job["id"], issue)
                    if issue not in ("interrupted", "address_disabled"):
                        jobs.pause(True)
                    session.update(idle, last=issue, phase=None, step=None)
                    continue
            if args.execute and not handoff and not manual_address and not target.focused():
                if job["source"] == "typed":
                    session.update(
                        "acting", phase="Focus the target window", focus_until=time.time() + 15
                    )
                    deadline = time.monotonic() + 15
                    while (
                        time.monotonic() < deadline and not interrupted() and not target.focused()
                    ):
                        time.sleep(0.05)
                if interrupted() or not target.focused():
                    jobs.finish(job["id"], "unfocused")
                    session.update(idle, last="unfocused", phase=None)
                    continue
            if observation is not None:
                while not observation.done() and not exiting():
                    wait([observation], timeout=0.05)
                if exiting():
                    break
                observation.result()
                observation = None
            if interrupted():
                jobs.finish(job["id"], "interrupted")
                session.update(idle, phase=None)
                continue
            timeline.publish(
                Event("goal", timeline.elapsed(), {"text": goal, "source": job["source"]})
            )
            print(f"Goal · {goal}", flush=True)
            history.force = True
            try:
                if not handoff and manual_address and getattr(args, "allow_address", False):
                    pinned_browser, issue = _wait_for_browser(target, session, interrupted)
                    session.update("acting", phase="Observing", focus_until=None, focus_issue=None)
                    if issue:
                        jobs.finish(job["id"], issue)
                        if issue == "display_changed":
                            jobs.pause(True)
                        session.update(idle, last=issue, phase=None, step=None)
                        continue
                prior = [
                    {k: v for k, v in action.items() if k not in ("id", "state", "verdict")}
                    for action in job["actions"]
                    if action["state"] == "dispatched"
                ]
                if job.get("retry"):
                    prior = [*job["retry"]["actions"], *prior]
                report = {}
                if semantic and not manual_address:
                    inbox = TurnInbox(jobs, job, listener, epoch, session)
                result = run_loop(
                    target,
                    timeline,
                    history,
                    goal,
                    execute=args.execute,
                    allow_address=getattr(args, "allow_address", False),
                    pinned_browser=pinned_browser,
                    start_window=start_window,
                    allow_keyboard=allow_keyboard,
                    source=job["source"],
                    max_steps=max(0, args.max_steps - len(prior)),
                    # TurnInbox updates this list in place. Freeze it at each model call.
                    dialogue=None if args.demo else job["turns"],
                    prior_actions=prior,
                    report=report,
                    timeout=args.timeout,
                    verified=verified if goal == DEMO_GOAL else None,
                    stop_requested=interrupted,
                    progress=lambda phase, step: session.update("acting", phase=phase, step=step),
                    stream=stream,
                    plan_directory=getattr(args, "plan_dir", None),
                    diagnostics=getattr(args, "diagnostics", False),
                    diagnostic_frames=getattr(args, "diagnostic_frames", False),
                    inbox=inbox,
                )
            except (RuntimeError, OSError, ValueError) as error:
                status = (
                    "permission_denied" if isinstance(error, PermissionError) else "task_failed"
                )
                jobs.finish(job["id"], status)
                jobs.pause(True)
                session.update(idle, last=status, phase=None, step=None)
                print(f"Task stopped: {error}", file=sys.stderr)
                continue
            result_status = result["status"]
            print(json.dumps(result), flush=True)
            cancelled = jobs.cancelled(job["id"])
            if result_status in ("needs_input", "answered") and result.get("message"):
                publish_reply(result["message"], ask=result_status == "needs_input")
                continue
            if (
                not cancelled
                and not args.demo
                and not job["turns"]
                and result.get("steps") == 0
                and result_status
                in (
                    "noop",
                    "control_not_found",
                    "control_unconfirmed",
                    "operation_blocked",
                    "address_noop",
                )
            ):
                reason = feedback(result_status)
                try:
                    text = discuss(reason=reason, ask=True)
                except (RuntimeError, OSError, ValueError):
                    text = None
                if not interrupted():
                    question = (
                        text
                        if text and text.endswith(("?", "？"))
                        else "Which target or next step should I use?"
                    )
                    publish_reply(reason + " " + question[:320], ask=True)
                    continue
            observation_text = report.get("goal_evidence") or report.get("after")
            if result_status == "model_reports_done" and observation_text:
                publish_reply(
                    completion(observation_text),
                    result=result_status,
                )
            else:
                jobs.finish(job["id"], result_status)
            if result_status in (
                "focus_lost",
                "invalid_plan",
                "text_mismatch",
                "text_focus_unconfirmed",
                "revision_failed",
                "user_intervened",
                "window_changed",
                "browser_changed",
                "recipient_changed",
                "display_changed",
                "timeout",
                "partial",
                "hold_timeout",
                "unfocused",
            ):
                jobs.pause(True)
            session.update(idle, last=result_status, phase=None, step=None)
            if (
                result_status == "interrupted"
                and not cancelled
                and (not listener or epoch == listener.epoch)
            ):
                jobs.pause(True)
            if args.demo and job["source"] == "voice" and result_status in ("verified", "dry_run"):
                session.end_reason = result_status
                break
        if listener and listener.error:
            raise RuntimeError(f"Voice listener stopped: {listener.error}") from listener.error
        if mic and not mic.active:
            raise RuntimeError("Microphone stopped unexpectedly")
