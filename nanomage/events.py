"""Ordered local events with optional lossless storage of the emitted payloads."""

import json
import sqlite3
from dataclasses import dataclass, field, replace
from io import BytesIO
from pathlib import Path
from threading import Lock
from time import monotonic_ns

from PIL import Image


def receipt_details(meta):
    """Public dispatch metadata shared by the queue, plan, trace and event log."""
    fields = (
        "reason", "characters_sent", "characters_total", "scope",
        "recipient_app", "recipient_pid", "recipient_window", "field_check",
    )
    return {key: meta[key] for key in fields if key in meta}


def now_us():
    return monotonic_ns() // 1000


@dataclass(frozen=True)
class Event:
    kind: str
    source_us: int
    meta: dict = field(default_factory=dict)
    data: bytes = b""
    seq: int = 0
    available_us: int = 0

    def image(self):
        if self.kind != "video":
            raise ValueError("Only video events contain images")
        with Image.open(BytesIO(self.data)) as image:
            return image.convert("RGB")


class Timeline:
    """Serialized appends. Source timestamps may arrive out of order, sequence IDs never do."""

    def __init__(self, path=None, *, on_event=None):
        self.start = now_us()
        self.on_event = on_event
        self.lock = Lock()
        self.seq = self.last_us = 0
        self.db = None
        if path:
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o600, exist_ok=False)
            self.db = sqlite3.connect(path, check_same_thread=False)
            self.db.executescript(
                """
                PRAGMA user_version = 1;
                CREATE TABLE events (seq INTEGER PRIMARY KEY, kind TEXT, source_us INTEGER,
                                     available_us INTEGER, meta TEXT);
                CREATE TABLE media (seq INTEGER PRIMARY KEY, payload BLOB);
                CREATE INDEX by_time ON events (source_us);
            """
            )

    def elapsed(self):
        return now_us() - self.start

    def publish(self, event, available_us=None):
        with self.lock:
            event = self._append(event, available_us)
            if self.on_event:
                self.on_event(event)
            return event

    def _append(self, event, available_us):
        self.seq += 1
        ready = self.elapsed() if available_us is None else available_us
        self.last_us = max(self.last_us, ready, event.source_us)
        event = replace(event, seq=self.seq, available_us=self.last_us)
        if self.db:
            self.db.execute(
                "INSERT INTO events VALUES (?,?,?,?,?)",
                (
                    event.seq,
                    event.kind,
                    event.source_us,
                    event.available_us,
                    json.dumps(event.meta),
                ),
            )
            if event.data:
                self.db.execute("INSERT INTO media VALUES (?,?)", (event.seq, event.data))
            if self.seq % 50 == 0:
                self.db.commit()
        return event

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.db:
            try:
                self.db.commit()
            finally:
                self.db.close()


def read_events(path):
    """Iterate a recording in original delivery order, without contacting a model."""
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        for row in db.execute(
            "SELECT kind,source_us,meta,payload,seq,available_us FROM events "
            "LEFT JOIN media USING(seq) ORDER BY seq"
        ):
            kind, source, meta, payload, seq, ready = row
            yield Event(kind, source, json.loads(meta), payload or b"", seq, ready)
    finally:
        db.close()
