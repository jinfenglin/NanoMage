"""Compact, evidence-based desktop history. Media is used in memory only."""

import json
import os
import re
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

from PIL import Image

from .events import Event, Timeline, read_events
from .mage import screen_image
from .media import RATE


def _thumbnail(event):
    with Image.open(BytesIO(event.data)) as image:
        image.draft("L", (128, 72))
        return image.convert("L").resize((160, 90)).tobytes()


def _changed(before, after):
    return sum(abs(a - b) > 16 for a, b in zip(before, after))


def load_transcriber(*, commands=False):
    """Use a pinned local speech model. Never download audio or send it to a provider."""
    from pywhispercpp.model import Model
    import numpy as np

    path = Path(__file__).resolve().parents[1] / ".cache" / "ggml-base-q5_1.bin"
    if not path.is_file():
        raise ValueError(
            "Run setup_windows.py on Windows or ./setup.sh on macOS to install the local Whisper checkpoint first."
        )
    model = Model(
        str(path),
        context_params={"use_gpu": False},
        no_context=True,
        redirect_whispercpp_logs_to=None,
        n_threads=4,
        print_progress=False,
        print_timestamps=False,
        **({"language": "en", "single_segment": True} if commands else {}),
    )

    def transcribe(pcm):
        samples = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
        if len(samples) < RATE // 4 or np.max(np.abs(samples)) < 0.01:
            return []
        return [
            (s.t0 * 10_000, s.text.strip())
            for s in model.transcribe(samples, extract_probability=True)
            if s.probability >= (0.45 if commands else 0.55)
            and s.text.strip()
            and not s.text.strip().startswith(("[", "(", "♪"))
        ]

    return transcribe


def screen_text(data):
    """Return text and normalized top-left coordinates using local macOS OCR."""
    if sys.platform != "darwin":
        return []
    import Foundation
    import Vision
    import objc

    with objc.autorelease_pool():
        raw = Foundation.NSData.dataWithBytes_length_(data, len(data))
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelFast)
        request.setUsesLanguageCorrection_(False)
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(
            raw, Foundation.NSDictionary.dictionary()
        )
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"Screen text recognition failed: {error}")
        result = []
        for observation in request.results() or []:
            choices = observation.topCandidates_(1)
            if not choices or choices[0].confidence() < 0.4:
                continue
            box = observation.boundingBox()
            result.append(
                (str(choices[0].string()), box.origin.x, 1 - box.origin.y - box.size.height)
            )
        return result


_NOISE = re.compile(
    r"video\s*[-=:].*audio\s*[-=:]|\b(?:fps|ms|mb|gb)\s*$|\b\d{1,2}:\d{2}\b|"
    r"https?://|@|/Users/|\b(?:token|password|secret|credential|api[_ -]?key)\b|"
    r"[A-Za-z0-9_-]{24,}|[{}<>;=]",
    re.I,
)
_STATUS = re.compile(
    r"^(error|failed|failure|denied|warning|confirm|blocked|saved|success|invalid)\b|"
    r"^[\w ]{0,20}\b(complete|ready|offline|failed|denied|saved|successful)$",
    re.I,
)
_CONTROL = re.compile(
    r"^(ok|yes|no|cancel|open|save|allow|deny|retry|next|apply|submit|continue|close|install|export|preview|sign in|download)( [\w-]+){0,2}$",
    re.I,
)


def _labels(lines):
    """Rank short status messages, controls, document names and panel labels."""
    for raw, x, y in lines:
        text = " ".join(raw.split()).strip(" •|›·+")
        if re.search(r"video\s*[-=:].*audio\s*[-=:].*gaps", text, re.I):
            yield (0, y, x, "Capture progress")
            continue
        text = re.sub(r"^[\d •]+(?=[A-Za-z])", "", text)
        text = re.sub(r"^[A-Za-z] (?=\w+\.\w+$)", "", text)
        text = re.sub(r"(?<=\w)- (?=\w)", " – ", text)
        if re.search(r"^\w \w |^\w{1,2}'[a-z] |\.\.\.$", text):
            continue
        if not 2 <= len(text) <= 85 or _NOISE.search(text) or not any(c.isalpha() for c in text):
            continue
        if y < 0.024:
            priority = -1
        elif _STATUS.search(text):
            priority = 0
        elif _CONTROL.search(text):
            priority = 1
        elif re.fullmatch(r"[A-Z][A-Z ]{3,17}", text):
            priority = 2
        elif re.fullmatch(r"[\w.-]+\.(py|md|txt|pdf|csv|xlsx|docx|json|html|sqlite)", text, re.I):
            priority = 3
        elif len(text) <= 34 and len(text.split()) <= 5 and re.fullmatch(r"\w[\w .'-]+", text):
            priority = 4
        else:
            continue
        yield (priority, round(y, 2), round(x, 2), text)


class History:
    """Keep a bounded screen comparison state and append compact text records."""

    def __init__(
        self,
        path,
        *,
        recognize=screen_text,
        transcribe=None,
        model=None,
        goal=None,
        suggest=False,
        background=False,
    ):
        self.path = Path(path) if path is not None else None
        self.model = model
        self.goal = goal
        self.suggest = suggest
        self.background = background and model is not None
        self.worker = self.pending = self.latest = None
        self.previous_image = self.previous_seq = None
        self.last_summary = self.last_summary_seq = self.last_suggestion = None
        self.interrupted_at = -1
        self.recognize = recognize
        self.transcribe = transcribe
        self.audio = bytearray()
        self.audio_start = 0
        self.last_audio = None
        self.previous = None
        self.last_sample = -1_000_000
        self.last_ocr = -5_000_000
        self.recent = deque(maxlen=5)
        self.force = False
        self.count = 0
        self.db = self.file = None

    def __enter__(self):
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
                self.db = Timeline(self.path)
            else:
                self.file = open(self.path, "x", encoding="utf-8", opener=_private)
        if self.background:
            self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mage")
        return self

    def __exit__(self, *exc):
        try:
            if exc[0] in (None, KeyboardInterrupt):
                if self.pending:
                    self._emit_screen(*self.pending.result(), newest=self.latest)
                if self.latest is not None and exc[0] is None:
                    self._emit_screen(*self.worker.submit(self._analyze, self.latest).result())
                self._flush_audio()
        finally:
            if self.worker:
                self.worker.shutdown(wait=True)
            if self.db:
                self.db.__exit__(*exc)
            elif self.file:
                self.file.close()

    def _flush_audio(self):
        if not self.audio:
            return
        last = self.last_audio
        audio, self.audio = self.audio, bytearray()
        for offset, text in self.transcribe(audio):
            self.accept(
                Event(
                    "transcript",
                    self.audio_start + offset,
                    {"text": text},
                    seq=last.seq,
                    available_us=last.available_us,
                )
            )

    def _analyze(self, event):
        """Only the inference worker mutates the screen comparison state during live input."""
        skip = (event, None, None, None)
        if not self.force and event.source_us - self.last_sample < 1_000_000:
            return skip
        self.last_sample = event.source_us
        thumbnail = _thumbnail(event)
        changed = 0
        if self.previous and not self.force:
            changed = _changed(self.previous, thumbnail)
            if thumbnail == self.previous or (
                changed < 24 and event.source_us - self.last_ocr < 5_000_000
            ):
                return skip
        forced = self.force
        self.last_ocr = event.source_us
        self.force = False
        self.previous = thumbnail
        hints = self._hints(event)
        if not self.model:
            return event, hints, None, None
        # A blinking caret or a regularly updating counter rarely changes the task.
        # Still analyze substantial visual changes even without any recognized text.
        if self.previous_image is not None and not hints and not forced and changed < 144:
            return skip
        current = screen_image(event)
        prior = self.previous_seq
        text = self.model.summarize(current, self.previous_image, hints, after_action=forced)
        self.previous_image, self.previous_seq = current, event.seq
        if text and self.last_summary and text.casefold() == self.last_summary.casefold():
            text = None
        action = None
        if self.suggest and (text or prior is None):
            action = self.model.propose(current, self.goal, text)
        return event, text, prior, action

    def _hints(self, event):
        lines = sorted(_labels(self.recognize(event.data)))
        visible = {}
        for priority, y, x, text in lines:
            key = re.sub(r"[^\w]+", "", text.casefold())
            visible.setdefault(key, (priority, text))
        old = set().union(*self.recent)
        last = self.recent[-1] if self.recent else {}
        new = [text for k, (p, text) in visible.items() if k not in (last if p <= 1 else old)]
        removed = []
        if self.recent:
            removed = [text for k, (p, text) in last.items() if k not in visible and p <= 1]
        first = not self.recent
        self.recent.append(visible)
        parts = []
        if first and event.meta.get("app"):
            parts.append(event.meta["app"])
        if new:
            parts.append(("Visible" if first else "Newly visible") + " · " + " | ".join(new[:5]))
        if removed:
            parts.append("No longer visible · " + " | ".join(removed[:3]))
        if parts:
            return " · ".join(parts)

    def _emit_screen(self, event, text, prior, action, *, newest=None):
        details = {"model": "Mage-VL"} if self.model else {}
        if prior is not None:
            details["previous_seq"] = prior
        if "window_id" in event.meta:
            details["window_id"] = event.meta["window_id"]
        if text:
            self.last_summary = text
            self.last_summary_seq = event.seq
            self._write(event, "screen", text, details)
        if action is None or event.seq <= self.interrupted_at or action == self.last_suggestion:
            return
        # A delayed observation is still useful history. A stale proposal is not.
        if newest is not None and _changed(self.previous, _thumbnail(newest)) >= 24:
            return
        self.last_suggestion = action
        safe = _safe_action(action)
        self._write(event, "suggestion", f"Suggested {action['op']}", {**details, "action": safe})
        print(json.dumps({"frame": event.seq, "suggestion": safe}, ensure_ascii=False), flush=True)

    def _video(self, event):
        if not self.worker:
            self._emit_screen(*self._analyze(event))
            return
        # Coalesce live frames while busy. Never enqueue a growing inference backlog.
        if self.pending:
            if not self.pending.done():
                self.latest = event
                return
            self._emit_screen(*self.pending.result(), newest=event)
        self.latest = None
        self.pending = self.worker.submit(self._analyze, event)

    def accept(self, event):
        kind, m = event.kind, event.meta
        details = {}
        if kind == "audio" and self.transcribe:
            if self.last_audio and event.source_us - self.last_audio.source_us > 100_000:
                self._flush_audio()
            if not self.audio:
                self.audio_start = event.source_us
            self.last_audio = event
            self.audio.extend(event.data)
            if len(self.audio) >= 8 * RATE * 2:
                self._flush_audio()
            return
        if kind == "video":
            self._video(event)
            return
        elif kind == "proposal":
            action = _safe_action(m["action"])
            text = f"Proposed {action.pop('op')}"
            details.update(action_id=m["action_id"], **action)
            if "model" in m:
                details["model"] = m["model"]
        elif kind == "receipt":
            text = f"Dispatch result · {m['status']}"
            details["action_id"] = m["action_id"]
            self.force = True
        elif kind == "interrupt":
            text = "Interrupted pending actions"
            self.interrupted_at = event.seq
            self.last_suggestion = None
        elif kind == "gap":
            text = f"Capture gap · {m.get('reason','unknown')}"
        elif kind in (
            "transcript",
            "goal",
            "plan",
            "verification",
            "reply",
            "correction",
            "screen",
        ):
            if not m.get("final", True) or not m.get("text"):
                return
            text = m["text"][:500]
        else:
            return  # PCM chunks, partial speech and timing ticks have no planning semantics.
        self._write(event, kind, text, details)

    def _write(self, event, kind, text, details):
        meta = dict(text=text, source_seq=event.seq, **details)
        if self.db:
            self.db.publish(Event(kind, event.source_us, meta), event.available_us)
        elif self.file:
            row = dict(
                t=round(event.source_us / 1e6, 3),
                available=round(event.available_us / 1e6, 3),
                kind=kind,
                **meta,
            )
            self.file.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.file.flush()
        self.count += 1


def _safe_action(action):
    fields = dict(action)
    if "text" in fields:
        fields["characters"] = len(fields.pop("text"))
    return fields


def _private(path, flags):
    return os.open(path, flags, 0o600)


def read_log(path):
    """Recognize compact JSON Lines and both compact and full SQLite sessions."""
    path = Path(path)
    if path.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
        yield from read_events(path)
        return
    with path.open(encoding="utf-8") as lines:
        for seq, line in enumerate(lines, 1):
            try:
                row = json.loads(line)
                t = round(row.pop("t") * 1e6)
                ready = round(row.pop("available", t / 1e6) * 1e6)
                kind = row.pop("kind")
                if not isinstance(kind, str) or not isinstance(row["text"], str):
                    raise ValueError()
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
                raise ValueError(f"Invalid text history at line {seq}") from exc
            yield Event(kind, t, row, seq=seq, available_us=ready)
