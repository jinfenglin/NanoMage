"""Bridge desktop capture, a local control connection and optional voice input."""

import asyncio
import base64
from dataclasses import asdict
from io import BytesIO
import math
import re
import time

from streams.cadence import CaptureRate
from streams.speech import SpeechBuffer, Whisper
from streams.wire import MIC, SCREEN, unpack
from .context import ConversationWindow
from .desktop import DisplayGuard, target
from .loop import FastLoop
from .questions import Questions
from .settings import DesktopSettings

# Require a separate leading wake word, even if Whisper joins the punctuation.
WAKE = re.compile(
    r"^(?:(?:hey|ok|okay)[\s,，.!?]+)?computer(?=$|[\s,，。.!?:：—–-])[\s,，。.!?:：—–-]*", re.I
)


class AgentSession:
    def __init__(self, send, loop, transcribe=None, *, desktop=False, push=False, rate=None):
        self.send = send
        self.rate = rate or CaptureRate()
        self.loop = loop
        self.desktop = desktop
        self.show_display = False
        self.questions = None
        self.push = push
        self.holding = False
        self.deadline = 0
        self.speech = self._buffer() if transcribe else None
        self.transcribe = transcribe
        self.pending = asyncio.Queue(maxsize=4)
        self.voice_revision = None
        self.blocked_revision = None

    def _buffer(self):
        if self.push:
            return SpeechBuffer(silence_ms=8000)  # Release defines the utterance.
        if self.desktop:
            # Ignore short noises and keep natural pauses after the wake word.
            return SpeechBuffer(start_ms=140, silence_ms=900, hands_free=True)
        return SpeechBuffer()

    def _reset_hold(self):
        if self.holding:
            self.holding = False
            self.voice_revision = None
            self.speech = self._buffer()

    async def _rejected(self, reason, transcript=""):
        await self.send(
            "heard", waiting=self.loop.queue.waiting, text=reason, transcript=transcript[:300]
        )

    async def _started(self):
        interrupted = self.loop.goal is not None and not self.loop.queue.waiting
        self.loop.speech_started()
        self.voice_revision = self.loop.revision
        await self.send(
            "hearing",
            stage="recording" if self.push else "listening",
            text="Recording… Release to send." if self.push else "Listening…",
            interrupted=interrupted,
        )

    async def talk(self, pressed):
        if not self.push or not self.speech or type(pressed) is not bool:
            raise ValueError("Hold to talk is disabled.")
        if pressed:
            if self.holding:
                return
            self.holding = True
            self.deadline = asyncio.get_running_loop().time() + 8.3
            await self._started()
        elif self.holding:
            revision = self.voice_revision
            phrase = self.speech.finish()
            self._reset_hold()
            if revision != self.loop.revision:
                return
            if asyncio.get_running_loop().time() > self.deadline:
                await self._rejected("Recording expired. Please try a shorter command.")
                return
            if not phrase:
                await self._rejected("No clear speech. Hold the button while speaking.")
                return
            self._enqueue(revision, phrase)

    def _enqueue(self, revision, phrase):
        if self.pending.full() and phrase.final:
            raise RuntimeError("Microphone processing fell behind. Reconnect to continue.")
        if phrase.final or self.pending.empty():
            self.pending.put_nowait((revision, phrase))

    async def text(self, text, source, *, speech_end=None):
        self._reset_hold()
        if not isinstance(text, str) or not text.strip() or len(text) > 1500:
            raise ValueError("Send a command of up to 1500 characters.")
        if text.strip(" .!?").casefold() in {
            "cancel",
            "stop",
            "/cancel",
            "/stop",
            "never mind",
        }:
            await self.cancel()
            return
        if self.loop.command(text) is False:
            reason = (
                "Please answer the pending question or cancel this task."
                if self.loop.queue.waiting
                else "There’s no pending retry. Send the full task to start a new attempt."
            )
            await self.send(
                "retry_unavailable",
                text=reason,
                request=text,
                source=source,
                waiting=self.loop.queue.waiting,
                active=bool(self.loop.goal),
            )
            return
        extra = {"goal": self.loop.goal} if self.questions else {}
        if self.desktop and self.loop.correction:
            extra["correction"] = self.loop.correction
        await self.send("command", text=text, source=source, speech_end=speech_end, **extra)

    async def cancel(self):
        self._reset_hold()
        self.loop.cancel()
        await self.send("cancelled", text="Cancelled. Inputs already sent may have taken effect.")

    async def packet(self, packet):
        if self.loop.native and packet[:1] != bytes([MIC]):
            raise ValueError("Live control accepts screen frames only from macOS.")
        channel, stamp, data = unpack(packet)
        if channel == SCREEN:
            self.loop.frame(stamp, data)
            if self.rate.observe(stamp, data):
                await self.send("capture_rate", fps=self.rate.fps)
        elif channel == MIC and self.speech:
            if self.push and not self.holding:
                return
            blocked = self.speech.blocked
            for phrase in self.speech.feed(stamp, data):
                if self.push:
                    if phrase.final:
                        self._reset_hold()
                        await self._rejected(
                            "Recording was too long or audio dropped out. Try a shorter command."
                        )
                        return
                    continue
                if self.voice_revision is None:
                    await self._started()
                self._enqueue(self.voice_revision, phrase)
                if phrase.final:
                    self.voice_revision = None
            if self.push:
                return
            if self.speech.blocked:
                if not blocked:
                    self.blocked_revision = self.voice_revision
                    self.voice_revision = None
                    if self.blocked_revision == self.loop.revision:
                        await self.send(
                            "continuous",
                            waiting=self.loop.queue.waiting,
                            text="Continuous speech for 8 seconds. Pause for a second, then repeat a shorter command.",
                        )
                return
            if blocked:
                if self.blocked_revision == self.loop.revision:
                    await self.send(
                        "quiet",
                        waiting=self.loop.queue.waiting,
                        text="Listening for “Computer” again.",
                    )
                self.blocked_revision = None
            if self.speech.active and self.voice_revision is None:
                await self._started()
            if not self.speech.active and self.voice_revision is not None:
                stale = self.voice_revision != self.loop.revision
                self.voice_revision = None
                if stale:
                    return
                await self._rejected("Speech was too short. Send your command again.")
        else:
            raise ValueError("Microphone was not enabled.")

    async def listen(self):
        while self.transcribe:
            revision, phrase = await self.pending.get()
            if revision != self.loop.revision:
                continue
            if not phrase.final and (not self.pending.empty() or self.speech.blocked):
                # A newer transcript is already available. Prioritize the final decode.
                continue
            if self.desktop and phrase.final:
                await self.send("hearing", stage="transcribing", text="Transcribing with Whisper…")
            text = await asyncio.to_thread(self.transcribe, phrase)
            if revision != self.loop.revision:
                if self.desktop and phrase.final:
                    await self.send(
                        "skipped", text="New input arrived before transcription finished."
                    )
                continue
            text = text.strip()
            if not phrase.final:
                if self.desktop and self.voice_revision != revision:
                    continue
                await self.send("hearing", text=text or "Listening…")
                continue
            wake = WAKE.match(text)
            command = text[wake.end() :].strip() if wake else text
            if not text:
                await self._rejected(
                    "Whisper couldn't understand the audio. Check your microphone or language."
                )
            elif not command:
                await self._rejected("Say “Computer” and your command in one phrase.", text)
            elif self.push or wake:
                await self.text(command, "voice", speech_end=phrase.speech_end)
            else:
                await self._rejected("Wake word missing. Start with “Computer”.", text)

    async def receive(self, socket):
        try:
            await self._receive(socket)
        finally:
            # Invalidate an in-flight decision as soon as the controller
            # disconnects, before the session supervisor reaps its tasks.
            self.loop.cancel()

    async def _receive(self, socket):
        import json

        while True:
            message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if "bytes" in message:
                await self.packet(message["bytes"])
                continue
            data = json.loads(message["text"])
            if not isinstance(data, dict):
                raise ValueError("Invalid control")
            if data.get("op") == "command":
                await self.text(data.get("text"), "typed")
            elif data.get("op") == "retry_step" and self.desktop:
                # A delayed click must not authorize a different hold or become a command.
                revision = data.get("revision")
                if (
                    type(revision) is int
                    and revision == self.loop.wait_revision
                    and self.loop.retry_step
                    and self.loop.queue.waiting
                ):
                    await self.text("Retry step", "typed")
                else:
                    await self.send("skipped", text="That retry is no longer available.")
            elif data.get("op") == "ask" and self.questions:
                await self.questions.ask(data.get("text"))
            elif data.get("op") == "pause" and self.desktop:
                if self.loop.pause():
                    await self.send("paused", text="Paused. Resume will check the screen again.")
            elif data.get("op") == "resume" and self.desktop:
                if self.loop.resume():
                    await self.send("resumed", text="Resuming with fresh video.")
            elif data.get("op") == "replace" and self.desktop:
                self.loop.cancel()
                await self.text(data.get("text"), "typed")
            elif data.get("op") == "talk":
                await self.talk(data.get("pressed"))
            elif data.get("op") == "monitor" and self.loop.native:
                if type(data.get("visible")) is not bool:
                    raise ValueError("Invalid monitor setting")
                self.show_display = data["visible"]
            elif data.get("op") == "clock":
                stamp = data.get("stamp")
                if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
                    raise ValueError("Invalid time")
                self.loop.clock(data.get("id"), stamp)
            elif data.get("op") == "cancel":
                await self.cancel()
            elif data.get("op") == "stop":
                return
            else:
                raise ValueError("Unsupported control")

    async def escape(self):
        while not self.loop.closed:
            if self.loop.guard.escape_pressed():
                self.loop.cancel()
                await self.send("error", text="Escape stopped the session.")
                return
            # Check only Escape, including while waiting for inference.
            await asyncio.sleep(0.01)

    async def capture_display(self, last):
        # A slow capture or validation never queues a backlog of overdue requests.
        next_thumbnail = 0
        while not self.loop.closed:
            await self.rate.wait_for_sample(last)
            if self.loop.closed:
                return
            last, image = await self.loop.guard.capture.sample()
            if self.loop.closed:
                return
            self.loop.frame(last, image)
            self.rate.observe(last, image)
            if self.show_display and last >= next_thumbnail:
                # Only the optional monitor copy is compressed. Never resize
                # the image already in the model's frame buffer.
                thumbnail = image.copy()
                if not self.questions:
                    thumbnail.thumbnail((384, 240))
                data = BytesIO()
                thumbnail.save(data, "JPEG", quality=80)
                await self.send("frame", jpeg=base64.b64encode(data.getvalue()).decode("ascii"))
                next_thumbnail = last + (0.5 if self.questions else 1)
            else:
                await self.send("frame")


async def serve_agent(socket, settings, send, *, config=None):
    config = config or DesktopSettings()
    mode = settings.get("mode")
    live = mode == "live"
    if mode not in ("live", "preview") or type(settings.get("mic")) is not bool:
        raise ValueError("Invalid agent settings")
    voice = settings.get("voice", "wake")
    language = settings.get("language", "")
    if voice not in ("wake", "push") or language not in ("", "en", "zh"):
        raise ValueError("Invalid voice settings")
    if voice == "push" and not settings["mic"]:
        raise ValueError("Enable the microphone to use hold to talk.")
    context = ConversationWindow(settings.get("history", []))
    adapter, guard = target(
        mode, settings.get("screen"), settings.get("surface"), settings.get("size")
    )
    workspace = settings.get("workspace") is True
    rate = CaptureRate(task_fps=config.task_fps)
    if live:
        adapter.focus.settle = config.focus_settle_ms / 1000

    async def publish(kind, **data):
        if rate.event(kind) and not live:
            data["fps"] = rate.fps
        # Only sync dialogue, never retry tickets, queued actions or focus handles.
        if (
            "history" in settings
            and kind in ("command", "reply", "answer", "wait", "cancelled", "hearing")
            and (kind != "hearing" or data.get("interrupted"))
        ):
            data["history"] = context.pairs()
        if workspace and kind in ("wait", "reply"):
            data.update(outcome=loop.outcome, retry=bool(loop.retry_goal), stage=loop.stage)
        if kind == "wait" and loop.retry_step:
            data.update(retryStep=loop.retry_step.index + 1, retryRevision=loop.wait_revision)
        await send(kind, **data)

    loop = FastLoop(
        adapter,
        publish,
        live=live,
        native=live,
        guard=guard,
        context=context,
        max_actions=config.max_actions,
        max_burst=config.max_burst,
        full_reviews=config.full_reviews,
        turn_timeout=config.turn_timeout,
        history_turns=config.history_turns,
        prefill=config.prefill,
        handoff=guard.handoff if isinstance(guard, DisplayGuard) else None,
    )
    jobs = []
    try:
        transcribe = await asyncio.to_thread(Whisper, language) if settings["mic"] else None
        session = AgentSession(
            publish, loop, transcribe, desktop=True, push=voice == "push", rate=rate
        )
        if workspace:
            session.questions = Questions(loop, publish)
        if live:
            # Confirm access to this exact display before enabling commands.
            first, image = await guard.capture.sample()
            loop.frame(first, image)
            del image
        await send("ready", mode=mode, **({"config": asdict(config)} if workspace else {}))
        jobs = [asyncio.create_task(session.receive(socket)), asyncio.create_task(loop.run())]
        if session.questions:
            jobs.append(asyncio.create_task(session.questions.run()))
        if transcribe:
            jobs.append(asyncio.create_task(session.listen()))
        if live:
            jobs.append(asyncio.create_task(session.capture_display(first)))
            jobs.append(asyncio.create_task(session.escape()))
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for job in done:
            job.result()
    finally:
        loop.close()
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
