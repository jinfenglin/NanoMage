"""Replay using media timestamps or merge independent live capture producers."""

import heapq
import queue
import threading
import time
from contextlib import ExitStack, closing
from io import BytesIO
from pathlib import Path

from .events import Event

RATE = 16_000
BLOCK = 320  # 20 ms mono


def video_event(frame, t, source, **meta):
    jpg = BytesIO()
    frame.save(jpg, "JPEG", quality=90)
    return Event(
        "video",
        t,
        dict(source=source, width=frame.width, height=frame.height, format="jpeg", **meta),
        jpg.getvalue(),
    )


def audio_event(pcm, t, source):
    return Event(
        "audio",
        t,
        dict(source=source, rate=RATE, format="s16le", channels=1, samples=len(pcm) // 2),
        pcm,
    )


def _ready(event):
    # Audio cannot be available before the end of the captured block.
    return event.source_us + round(event.meta.get("samples", 0) * 1_000_000 / RATE)


def _track(path, kind, fps, stop_us):
    import av

    with av.open(str(path)) as container:
        origin = container.start_time or 0
        bucket = -1
        if kind == "audio":
            resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE, frame_size=BLOCK)

            def resampled():
                for source in container.decode(audio=0):
                    yield from resampler.resample(source)
                yield from resampler.resample(None)

            frames = resampled()
        else:
            frames = container.decode(video=0)
        for frame in frames:
            if frame.pts is None:
                raise ValueError(f"Missing {kind} presentation timestamp")
            t = round(frame.pts * frame.time_base * 1_000_000) - origin
            if stop_us is not None and t >= stop_us:
                break
            if kind == "audio":
                pcm = frame.to_ndarray().tobytes()
                if t < 0:
                    pcm = pcm[2 * round(-t * RATE / 1_000_000) :]
                    t = 0
                if stop_us is not None:
                    pcm = pcm[: 2 * round((stop_us - t) * RATE / 1_000_000)]
                if pcm:
                    yield audio_event(pcm, t, "file")
            else:
                current = t * fps // 1_000_000
                if current <= bucket:
                    continue
                bucket = current
                image = frame.to_image()
                if frame.rotation:
                    image = image.rotate(frame.rotation, expand=True)
                yield video_event(image, t, "file")


def replay(timeline, path, *, audio=None, fps=8, duration=None, realtime=False):
    """Yield frames and PCM from local media. A sidecar completely replaces embedded audio."""
    import av

    if fps <= 0:
        raise ValueError("fps must be positive")
    for item in (path, audio):
        if item is not None and not Path(item).is_file():
            raise FileNotFoundError(item)
    stop_us = None if duration is None else round(duration * 1_000_000)
    with av.open(str(path)) as container:
        video = bool(container.streams.video)
        embedded = bool(container.streams.audio)
    tracks = []
    if video:
        tracks.append((path, "video"))
    if audio:
        with av.open(str(audio)) as extra:
            if not extra.streams.audio:
                raise ValueError("Sidecar has no audio track")
        tracks.append((audio, "audio"))
    elif embedded:
        tracks.append((path, "audio"))
    if not tracks:
        raise ValueError("No video or audio tracks found")
    with ExitStack() as stack:
        sources = [stack.enter_context(closing(_track(p, k, fps, stop_us))) for p, k in tracks]
        start = timeline.elapsed()
        for event in heapq.merge(*sources, key=_ready):
            ready = _ready(event)
            if realtime:
                time.sleep(max(0, (start + ready - timeline.elapsed()) / 1_000_000))
            yield timeline.publish(event, None if realtime else ready)


def live(timeline, video=None, *, mic=False, fps=8, duration=None):
    """video is a callable returning (RGB PIL image, metadata). The caller owns the source."""
    if not video and not mic:
        raise ValueError("Choose a video source, microphone, or both")
    if fps <= 0:
        raise ValueError("fps must be positive")
    pending = queue.Queue(maxsize=128)
    stop = threading.Event()
    overflow = threading.Event()

    def enqueue(item):
        try:
            pending.put_nowait(item)
        except queue.Full:
            overflow.set()

    def on_audio(data, samples, timing, status):
        lag = max(0, timing.currentTime - timing.inputBufferAdcTime)
        t = max(0, timeline.elapsed() - round(lag * 1_000_000))
        if status:
            enqueue(Event("gap", t, {"source": "mic", "reason": str(status)}))
        enqueue(audio_event(bytes(data), t, "mic"))

    def on_video():
        try:
            while not stop.is_set():
                t = timeline.elapsed()
                frame, meta = video()
                enqueue(video_event(frame, t, **meta))
                stop.wait(max(0, 1 / fps - (timeline.elapsed() - t) / 1_000_000))
        except Exception as exc:
            enqueue(exc)

    with ExitStack() as stack:
        if mic:
            import sounddevice as sd

            try:
                dev = stack.enter_context(
                    sd.RawInputStream(
                        samplerate=RATE,
                        blocksize=BLOCK,
                        channels=1,
                        dtype="int16",
                        callback=on_audio,
                    )
                )
            except sd.PortAudioError as exc:
                raise RuntimeError(
                    f"Cannot open the default microphone at {RATE} Hz: {exc}"
                ) from exc
        if video:
            worker = threading.Thread(target=on_video, daemon=True)
            worker.start()
            stack.callback(worker.join)
            stack.callback(stop.set)
        deadline = None if duration is None else time.monotonic() + duration
        while deadline is None or time.monotonic() < deadline:
            if overflow.is_set():
                timeline.publish(Event("gap", timeline.elapsed(), {"reason": "queue overflow"}))
                raise RuntimeError("Capture queue overflow. Reduce fps or speed up the consumer.")
            if mic and not dev.active:
                raise RuntimeError("Microphone stopped unexpectedly")
            try:
                item = pending.get(timeout=0.05)
            except queue.Empty:
                continue
            if isinstance(item, Exception):
                raise item
            yield timeline.publish(item)
