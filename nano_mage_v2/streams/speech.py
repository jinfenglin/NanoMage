"""Segment 16 kHz mono PCM on the capture clock. Decode each utterance locally."""

from collections import deque
from dataclasses import dataclass
from pathlib import Path
import math
import threading

SAMPLE_RATE = 16000
FRAME_BYTES = 640  # 20 ms of signed 16-bit little-endian samples
CHUNK_BYTES = 10 * FRAME_BYTES
MODEL = Path(__file__).resolve().parents[1] / ".runtime" / "ggml-base-q5_1.bin"


@dataclass(frozen=True)
class Phrase:
    start: float
    pcm: bytes
    final: bool = True
    trailing_bytes: int = 0

    @property
    def end(self):
        return self.start + len(self.pcm) / (2 * SAMPLE_RATE)

    @property
    def speech_end(self):
        """End of the last VAD-positive frame on the browser's capture clock."""
        return self.start + (len(self.pcm) - self.trailing_bytes) / (2 * SAMPLE_RATE)


class SpeechBuffer:
    """Group detected speech into phrases with bounded pre-roll and duration."""

    def __init__(self, vad=None, *, start_ms=60, silence_ms=500, hands_free=False):
        self.hands_free = hands_free
        self.blocked = False
        if hands_free and vad is None:
            from .voice_activity import Silero

            vad = Silero()
        if vad is None:
            import webrtcvad

            vad = webrtcvad.Vad(2).is_speech
        self.vad = vad
        if not (0 < start_ms <= 200 and 0 < silence_ms <= 8000):
            raise ValueError("Invalid speech detection interval")
        self.start_frames = math.ceil(start_ms / 20)
        self.end_frames = math.ceil(silence_ms / 20)
        # The recurrent detector needs enough context to keep the start of "Computer".
        self.leading = deque(maxlen=25 if hands_free else 10)
        self.active = []
        self.voiced = 0
        self.silence = 0
        self.until = None
        self.start = None

    def _finish(self):
        phrase = None
        if self.active and len(self.active) - self.silence >= 12:
            tail = sum(map(len, self.active[-self.silence :])) if self.silence else 0
            phrase = Phrase(self.start, b"".join(self.active), trailing_bytes=tail)
        self.active.clear()
        self.leading.clear()
        self.voiced = self.silence = 0
        return phrase

    def feed(self, start, pcm):
        if not math.isfinite(start) or start < 0 or not 0 < len(pcm) <= CHUNK_BYTES or len(pcm) % 2:
            raise ValueError("Invalid audio chunk")
        if self.until is not None:
            if start < self.until - 0.001:
                raise ValueError("Overlapping audio chunks")
            if start > self.until + 0.001:
                phrase = self._finish()
                if self.hands_free and hasattr(self.vad, "reset"):
                    self.vad.reset()
                if phrase and not self.hands_free:
                    yield phrase
        self.until = start + len(pcm) / (2 * SAMPLE_RATE)
        for offset in range(0, len(pcm), FRAME_BYTES):
            frame = pcm[offset : offset + FRAME_BYTES]
            speech = self.vad(frame.ljust(FRAME_BYTES, b"\0"), SAMPLE_RATE)
            if self.blocked:
                self.silence = 0 if speech else self.silence + 1
                if self.silence >= self.end_frames:
                    self.blocked = False
                    self.silence = 0
                continue
            if not self.active:
                self.leading.append((start + offset / (2 * SAMPLE_RATE), frame))
                self.voiced = self.voiced + 1 if speech else 0
                if self.voiced >= self.start_frames:
                    self.start = self.leading[0][0]
                    self.active = [p for _, p in self.leading]
                    self.leading.clear()
                continue
            self.active.append(frame)
            self.silence = 0 if speech else self.silence + 1
            if self.hands_free and len(self.active) >= 400 and self.silence < self.end_frames:
                # The cap is not an utterance boundary. Never execute a fragment
                # or re-trigger on the next frame of the same continuous sound.
                self._finish()
                self.blocked = True
            elif self.silence >= self.end_frames or len(self.active) >= 400:
                if phrase := self._finish():
                    yield phrase
            elif len(self.active) % 75 == 0 and self.silence < 10:
                yield Phrase(self.start, b"".join(self.active), False)

    def finish(self):
        return self._finish()


class Whisper:
    """One local ASR model. The audio never goes to the visual model or an external API."""

    def __init__(self, language=""):
        if not MODEL.is_file():
            raise RuntimeError("Run python3.12 setup_streams.py to install Whisper.")
        from pywhispercpp.model import Model

        self.lock = threading.Lock()
        self.model = Model(
            str(MODEL),
            context_params={"use_gpu": False},
            no_context=True,
            language=language,  # An empty language enables per-utterance detection.
            n_threads=4,
            print_progress=False,
            print_timestamps=False,
            redirect_whispercpp_logs_to=None,
        )

    def __call__(self, phrase):
        import numpy as np

        audio = np.frombuffer(phrase.pcm, dtype="<i2").astype(np.float32) / 32768.0
        with self.lock:
            segments = self.model.transcribe(audio)
        return " ".join(
            s.text.strip()
            for s in segments
            if s.text.strip() and not s.text.strip().startswith(("[", "("))
        )
