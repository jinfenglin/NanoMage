"""Short-lived, per-session command queue shared by the UI and the desktop worker."""

import json
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4


class CommandQueue:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self):
        self.path.touch(mode=0o600, exist_ok=False)
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE jobs (
                    id TEXT PRIMARY KEY, goal TEXT, source TEXT, created REAL,
                    state TEXT DEFAULT 'queued', result TEXT, actions TEXT DEFAULT '[]'
                );
                CREATE TABLE control (paused INTEGER);
                INSERT INTO control VALUES (0);
            """
            )

    def submit(self, goal, source="typed"):
        if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 500 or not goal.isprintable():
            raise ValueError("Enter a single command of up to 500 characters.")
        job_id = uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= 12:
                raise ValueError("The queue is full. Remove a pending command first.")
            db.execute(
                "INSERT INTO jobs(id,goal,source,created) VALUES(?,?,?,?)",
                (job_id, goal.strip(), source, time.time()),
            )
        return job_id

    def take(self):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM jobs WHERE state='queued' AND
                (SELECT paused FROM control)=0 ORDER BY rowid LIMIT 1"""
            ).fetchone()
            if row:
                db.execute("UPDATE jobs SET state='running' WHERE id=?", (row["id"],))
                return dict(row)

    def cancel(self, job_id=None):
        with self._connect() as db:
            db.execute(
                """UPDATE jobs SET state='cancelled',result='cancelled'
                       WHERE state IN ('running','queued') AND (? IS NULL OR id=?)""",
                (job_id, job_id),
            )

    def cancelled(self, job_id):
        with self._connect() as db:
            row = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
            return not row or row[0] == "cancelled"

    def pause(self, value):
        with self._connect() as db:
            db.execute("UPDATE control SET paused=?", (int(value),))

    def action(self, job_id, event):
        with self._connect() as db:
            actions = json.loads(
                db.execute("SELECT actions FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
            )
            if event.kind == "proposal":
                # Don't persist generated text, keystrokes or raw frames in the UI queue.
                action = event.meta["action"]
                actions.append(
                    dict(
                        id=event.meta["action_id"],
                        state="checking",
                        **{k: action[k] for k in ("op", "x", "y", "lines") if k in action}
                    )
                )
            else:
                for action in actions:
                    if action["id"] == event.meta["action_id"]:
                        action["state"] = event.meta["status"]
            db.execute("UPDATE jobs SET actions=? WHERE id=?", (json.dumps(actions), job_id))

    def finish(self, job_id, result):
        with self._connect() as db:
            db.execute(
                "UPDATE jobs SET state='finished',result=? WHERE id=? AND state='running'",
                (result, job_id),
            )
            db.execute(
                """DELETE FROM jobs WHERE state IN ('finished','cancelled') AND rowid NOT IN
                    (SELECT rowid FROM jobs ORDER BY rowid DESC LIMIT 40)"""
            )

    def snapshot(self):
        with self._connect() as db:
            paused = bool(db.execute("SELECT paused FROM control").fetchone()[0])
            rows = db.execute("SELECT * FROM jobs ORDER BY rowid").fetchall()
            return dict(
                paused=paused, jobs=[dict(dict(r), actions=json.loads(r["actions"])) for r in rows]
            )
