"""Local, user-curated agent memory. The media archive is never modified."""

import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


class MemoryStore:
    def __init__(self, path=None):
        self.path = path or Path(__file__).resolve().parents[1] / ".nanomage" / "memory.sqlite"

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute(
                    """CREATE TABLE IF NOT EXISTS entries (
                  id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
                  body TEXT NOT NULL, enabled INTEGER NOT NULL, updated REAL NOT NULL,
                  version INTEGER NOT NULL DEFAULT 1)"""
                )
                yield db
        finally:
            db.close()

    def entries(self):
        if not self.path.exists():
            return []
        with self._connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM entries ORDER BY updated DESC")]

    def save(self, data):
        kind = data.get("kind")
        if kind not in ("event", "knowledge", "skill"):
            raise ValueError("Choose Events, Knowledge or Skills.")
        title, body = data.get("title"), data.get("body")
        for field, text, limit in (("Title", title, 100), ("Content", body, 3000)):
            if not isinstance(text, str) or not text.strip() or len(text) > limit or "\x00" in text:
                raise ValueError(f"{field} must contain 1–{limit} characters.")
        values = (kind, title.strip(), body.strip(), data.get("enabled") is True, time.time())
        with self._connect() as db:
            if "id" in data:
                key = self._key(data)
                result = db.execute(
                    """UPDATE entries SET kind=?,title=?,body=?,enabled=?,updated=?,
                    version=version+1 WHERE id=? AND version=?""",
                    values + key,
                )
                self._check(result)
                return key[0]
            uid = uuid4().hex
            db.execute(
                "INSERT INTO entries (kind,title,body,enabled,updated,id) VALUES(?,?,?,?,?,?)",
                values + (uid,),
            )
            return uid

    @staticmethod
    def _key(data):
        if not isinstance(data.get("id"), str) or type(data.get("version")) is not int:
            raise ValueError("Missing memory ID or version.")
        return data["id"], data["version"]

    @staticmethod
    def _check(cursor):
        if cursor.rowcount != 1:
            raise ValueError("Entry changed in another tab. Refresh memory and try again.")

    def delete(self, data):
        with self._connect() as db:
            self._check(db.execute("DELETE FROM entries WHERE id=? AND version=?", self._key(data)))

    def context(self, goal):
        """Bound the prompt and rank overlap ahead of recency. Match skills and events by task."""

        def words(s):
            return set(re.findall(r"\w{2,}", s.casefold())) - {
                "the",
                "and",
                "to",
                "of",
                "an",
                "in",
                "for",
                "it",
                "on",
            }

        terms = words(goal)
        ranked = []
        for row in self.entries():
            if not row["enabled"]:
                continue
            score = len(terms & words(row["body"])) + 3 * len(terms & words(row["title"]))
            if score or row["kind"] == "knowledge":
                ranked.append((score, row))
        remaining = 2400
        result = []
        for _, row in sorted(ranked, key=lambda pair: -pair[0])[:6]:
            text = f"{row['kind']} · {row['title']} — {row['body']}"
            result.append(text[:remaining])
            remaining -= len(text)
            if remaining <= 0:
                break
        return result
