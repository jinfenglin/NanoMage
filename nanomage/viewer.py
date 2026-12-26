"""Build a private, self-contained replay from a completed NanoMage recording."""

import base64
import json
import statistics
from io import BytesIO
from pathlib import Path

from PIL import Image

from .history import read_log
from .media import RATE

ASSETS = Path(__file__).with_name("viewer")
PREVIEW_SIZE = 1600


def _preview(data):
    with Image.open(BytesIO(data)) as image:
        if image.format != "JPEG":
            raise ValueError("Expected a JPEG video event")
        if max(image.size) <= PREVIEW_SIZE:
            return data
        image.thumbnail((PREVIEW_SIZE, PREVIEW_SIZE), Image.Resampling.LANCZOS, reducing_gap=1)
        out = BytesIO()
        image.save(out, "JPEG", quality=88)
        return out.getvalue()


def _assemble_audio(blocks, origin):
    """Keep adjacent samples contiguous through callback jitter. Preserve real gaps."""
    pcm = bytearray()
    for t, data in sorted(blocks, key=lambda block: block[0]):
        target = round((t - origin) * RATE / 1_000_000)
        delta = target - len(pcm) // 2
        if not pcm or abs(delta) > RATE * 0.008:
            if delta > 0:
                pcm.extend(bytes(2 * delta))
            elif delta < 0:
                data = data[-2 * delta :]
        pcm.extend(data)
    return pcm


def _write_recording(src, out):
    # Keep the JPEGs outside the JSON index. The browser only decodes nearby frames.
    entries, audio, frames = [], [], []
    for event in read_log(src):
        entries.append(
            dict(
                seq=event.seq,
                kind=event.kind,
                source=event.source_us,
                ready=event.available_us,
                meta=event.meta,
            )
        )
        if event.kind == "video":
            frames.append(event.source_us)
            out.write(f'<script type="application/octet-stream" id="f{event.seq}">'.encode())
            out.write(base64.b64encode(_preview(event.data)))
            out.write(b"</script>\n")
        elif event.kind == "audio":
            m = event.meta
            if (m.get("rate"), m.get("format"), m.get("channels")) != (RATE, "s16le", 1):
                raise ValueError("Expected 16 kHz mono s16le audio")
            if len(event.data) != m.get("samples", 0) * 2:
                raise ValueError(f"Incorrect audio payload length for event {event.seq}")
            audio.append((event.source_us, event.data))
    if not entries:
        raise ValueError("This recording has no events to display.")

    entries.sort(key=lambda item: (item["source"], item["seq"]))
    origin = entries[0]["source"]
    pcm = _assemble_audio(audio, origin)
    end = max(entries[-1]["source"], origin + round(len(pcm) / 2 * 1_000_000 / RATE))
    if not frames and not pcm:
        end += 1_000_000
    if frames and not pcm:
        frames.sort()
        tail = (
            statistics.median(b - a for a, b in zip(frames, frames[1:]))
            if len(frames) > 1
            else 500_000
        )
        end = max(end, frames[-1] + round(tail))
    info = dict(
        name=src.name, origin=origin, duration=max(1_000, end - origin), rate=RATE, events=entries
    )
    out.write(b'<script type="application/octet-stream" id="pcm">')
    out.write(base64.b64encode(pcm))
    out.write(b'</script>\n<script type="application/json" id="index">')
    # Labels, keystrokes and other event metadata must remain inert in an HTML document.
    out.write(
        json.dumps(info, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c").encode()
    )
    out.write(b"</script>\n")


def build_viewer(path, output=None):
    src = Path(path).resolve(strict=True)
    dest = (
        Path(output).absolute()
        if output
        else src.with_suffix(
            ".html" if src.suffix.lower() in (".sqlite", ".sqlite3", ".db") else ".history.html"
        )
    )
    if dest.suffix.lower() != ".html" or src == dest:
        raise ValueError("Choose a separate .html file for the viewer")
    assets = [ASSETS / name for name in ("index.html", "style.css", "player.js")]
    # Reopen an unchanged default export without re-encoding the recording.
    stamp = max(item.stat().st_mtime_ns for item in [src, Path(__file__), *assets])
    header = f"<!doctype html>\n<!-- NanoMage {src.stat().st_ino} {stamp} -->\n".encode()
    if not output and dest.is_file():
        with dest.open("rb") as existing:
            if existing.read(len(header)) == header:
                return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    template = assets[0].read_text().replace("/*STYLE*/", assets[1].read_text())
    before, after = template.split("<!--RECORDING-->")
    dest.touch(mode=0o600, exist_ok=False)
    try:
        with dest.open("wb") as out:
            out.write(header)
            out.write(before.encode())
            _write_recording(src, out)
            out.write(after.replace("/*PLAYER*/", assets[2].read_text()).encode())
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest
