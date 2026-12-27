"""Private, per-run diagnostics. Raw responses and frame payloads are opt-in."""

import json
import os
import tempfile
import threading
import time
from pathlib import Path


class Diagnostics:
    def __init__(self, directory, *, raw=False, frames=False):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.raw = raw
        self.frames = frames
        self.lock = threading.Lock()
        for name in ("decisions", "verification", "errors"):
            (self.directory / (name + ".jsonl")).touch(mode=0o600, exist_ok=False)

    def log(self, name, **data):
        with self.lock:
            path = self.directory / (name + ".jsonl")
            with os.fdopen(
                os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600), "a", encoding="utf-8"
            ) as f:
                f.write(json.dumps(dict(time=time.time(), **data), ensure_ascii=False) + "\n")

    def generation(self, stage, clip, response, *, elapsed_ms, prompt_bytes):
        row = dict(
            stage=stage,
            frames=[e.seq for e in clip.events],
            characters=len(response),
            elapsed_ms=elapsed_ms,
            prompt_bytes=prompt_bytes,
        )
        if self.raw:
            row["response"] = response
        self.log("decisions", **row)
        if self.frames:
            for event in clip.events:
                dest = self.directory / f"frame-{event.seq}.jpg"
                try:
                    fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    continue
                with os.fdopen(fd, "wb") as f:
                    f.write(event.data)

    def snapshot(self, data):
        # This is a diagnostic mirror. Only the versioned plan accepts edits.
        doc = {k: data[k] for k in ("run_id", "revision", "context", "state", "recovery")}
        with tempfile.NamedTemporaryFile(
            dir=self.directory, mode="w", encoding="utf-8", delete=False
        ) as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        os.replace(f.name, self.directory / "context.json")
