"""Local, wake-phrase-gated voice commands for a single NanoMage target."""

import json
import queue
import re
import sys
import threading
import time
from collections import deque
from contextlib import ExitStack

from .events import Event, Timeline
from .history import History, load_transcriber
from .mage import MageVL
from .media import BLOCK, RATE
from .runner import DEMO_GOAL, run_loop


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
                text = " ".join(s for _, s in self.transcribe(pcm))
                command = parse_command(text, self.wake, self.demo)
                if command and command[0] == "quit":
                    self.closed.set()
                    break
                if command and self.epoch == epoch:
                    _replace(self.commands, (epoch, ended, command))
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


def serve(args, session):
    from .native import backend, review_window

    native = backend()
    voice = not getattr(args, "text_only", False)
    if args.execute and not args.demo:
        native.require_input()
    if voice:
        native.require_microphone()
    with ExitStack() as stack:
        if args.demo:
            target, verified = stack.enter_context(review_window())
            escape = target.pump
        else:
            target = native.Window(args.window)
            verified = None
            escape = native.escape_pressed
        history = stack.enter_context(History(args.record, model=MageVL(args.device)))
        jobs = session.queue

        def observe(event):
            if event.kind in ("proposal", "receipt"):
                jobs.action(job["id"], event)
                if event.kind == "proposal" and event.meta["action"]["op"] in ("click", "scroll"):
                    session.update(
                        "acting", proposal=event.meta["action"], phase="Validating action"
                    )
            if event.kind != "video":
                history.accept(event)

        timeline = stack.enter_context(Timeline(on_event=observe))
        listener, mic = _start_mic(stack, args) if voice else (None, None)
        until = time.monotonic() + args.listen_seconds
        idle = "listening" if voice else "ready"
        session.update(
            idle,
            expires=time.time() + args.listen_seconds,
            app=getattr(target, "app", "") if isinstance(getattr(target, "app", None), str) else "",
        )
        if voice:
            print(
                f"Listening for “{args.wake}, …”. Say “{args.wake}, stop listening” to exit.",
                flush=True,
            )

        def exiting():
            if session.stopping() or time.monotonic() >= until or escape():
                if listener:
                    listener.closed.set()
                return True
            return bool(listener and (listener.closed.is_set() or listener.error or not mic.active))

        while not exiting():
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
                    # Speech supersedes older queued intentions.
                    jobs.cancel()
                    jobs.submit(goal, "voice")
                if listener.buffer is not None:
                    continue
            else:
                time.sleep(0.05)
            job = jobs.take()
            if not job:
                continue
            epoch = listener.epoch if listener else 0
            goal = job["goal"]
            session.update("acting", proposal=None, phase="Observing", step=1)

            def interrupted():
                return (
                    exiting()
                    or bool(listener and listener.epoch != epoch)
                    or jobs.cancelled(job["id"])
                )

            # A typed request starts in the dashboard, so allow time to return
            # to the target before applying the runner's strict focus checks.
            if args.execute and not target.focused():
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
            timeline.publish(
                Event("goal", timeline.elapsed(), {"text": goal, "source": job["source"]})
            )
            print(f"Goal · {goal}", flush=True)
            history.force = True
            result = run_loop(
                target,
                timeline,
                history,
                goal,
                execute=args.execute,
                max_steps=args.max_steps,
                timeout=args.timeout,
                verified=verified if goal == DEMO_GOAL else None,
                stop_requested=interrupted,
                progress=lambda phase, step: session.update("acting", phase=phase, step=step),
            )
            result_status = result["status"]
            print(json.dumps(result), flush=True)
            cancelled = jobs.cancelled(job["id"])
            jobs.finish(job["id"], result_status)
            session.update(idle, last=result_status, phase=None, step=None)
            if (
                result_status == "interrupted"
                and not cancelled
                and (not listener or epoch == listener.epoch)
            ):
                break
            if args.demo and job["source"] == "voice" and result_status in ("verified", "dry_run"):
                break
        if listener and listener.error:
            raise RuntimeError(f"Voice listener stopped: {listener.error}") from listener.error
        if mic and not mic.active:
            raise RuntimeError("Microphone stopped unexpectedly")
