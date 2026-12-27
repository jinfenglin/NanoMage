"""Short-lived, per-session command queue shared by the UI and the desktop worker."""

import json
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4

from .conversation import clean_response, feedback, question, user_goal
from .events import receipt_details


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
                    state TEXT DEFAULT 'queued', result TEXT, actions TEXT DEFAULT '[]',
                    focus_window INTEGER, focus_pid INTEGER,
                    turns TEXT DEFAULT '[]', question_id TEXT, read_only INTEGER DEFAULT 0,
                    plan TEXT, parent TEXT, routed INTEGER DEFAULT 0, live_wait INTEGER DEFAULT 0,
                    retry TEXT
                );
                CREATE TABLE control (paused INTEGER);
                INSERT INTO control VALUES (0);
            """
            )

    def submit(self, goal, source="typed", *, focus_window=None, focus_pid=None):
        if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 500 or not goal.isprintable():
            raise ValueError("Enter a single command of up to 500 characters.")
        job_id = uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute(
                "SELECT id FROM jobs WHERE state IN ('running','waiting') LIMIT 1"
            ).fetchone()
            if goal.strip(" .!?").casefold() in (
                "cancel",
                "stop",
                "cancel task",
                "never mind",
            ):
                # A stop can race the worker's first take(). Never enqueue it
                # behind the command it was intended to interrupt.
                target = (
                    active
                    or db.execute(
                        "SELECT id FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1"
                    ).fetchone()
                )
                if target:
                    db.execute(
                        "UPDATE jobs SET state='cancelled',result='cancelled' WHERE id=? OR parent=?",
                        (target[0], target[0]),
                    )
                    return target[0]
                db.execute(
                    "INSERT INTO jobs(id,goal,source,created,state,result) VALUES (?,?,?,?,'cancelled','cancelled')",
                    (job_id, goal.strip(), source, time.time()),
                )
                self._prune(db)
                return job_id
            if self._waiting(db):
                raise ValueError("Answer the current question or cancel that task first.")
            if db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= 12:
                raise ValueError("The queue is full. Remove a pending command first.")
            if focus_window is None:
                # Existing sessions can still receive normal commands while the UI updates.
                db.execute(
                    "INSERT INTO jobs(id,goal,source,created) VALUES(?,?,?,?)",
                    (job_id, goal.strip(), source, time.time()),
                )
            else:
                db.execute(
                    "INSERT INTO jobs(id,goal,source,created,focus_window,focus_pid) VALUES(?,?,?,?,?,?)",
                    (job_id, goal.strip(), source, time.time(), focus_window, focus_pid),
                )
            if question(goal) and self._supports_turns(db):
                db.execute("UPDATE jobs SET read_only=1 WHERE id=?", (job_id,))
            if active and any(
                col["name"] == "parent" for col in db.execute("PRAGMA table_info(jobs)")
            ):
                db.execute("UPDATE jobs SET parent=? WHERE id=?", (active[0], job_id))
        return job_id

    @staticmethod
    def _supports_turns(db):
        return any(row["name"] == "turns" for row in db.execute("PRAGMA table_info(jobs)"))

    @staticmethod
    def _waiting(db):
        return db.execute("SELECT * FROM jobs WHERE state='waiting' LIMIT 1").fetchone()

    def waiting(self):
        with self._connect() as db:
            row = self._waiting(db)
            return (row["id"], row["question_id"]) if row else None

    def ask(self, job_id, text, *, live=False):
        text = clean_response(text)
        if not text:
            raise ValueError("Missing clarification question")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT turns FROM jobs WHERE id=? AND state='running'", (job_id,)
            ).fetchone()
            if not row:
                return
            turns = json.loads(row["turns"])
            turns.append(dict(role="assistant", kind="ask", text=text, at=time.time()))
            token = uuid4().hex
            db.execute(
                "UPDATE jobs SET state='waiting',turns=?,question_id=?,live_wait=? WHERE id=?",
                (json.dumps(turns), token, int(live), job_id),
            )
            return token

    def answer(self, job_id, token, text, source="typed", *, focus=None):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 500 or not text.isprintable():
            raise ValueError("Enter a single answer of up to 500 characters.")
        if not isinstance(job_id, str) or not isinstance(token, str):
            raise ValueError("Missing question ID.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._waiting(db)
            if not row or (job_id, token) != (row["id"], row["question_id"]):
                raise ValueError("This question was already answered or canceled.")
            if text.strip(" .!?").casefold() in ("cancel", "stop", "cancel task", "never mind"):
                db.execute(
                    "UPDATE jobs SET state='cancelled',result='cancelled' WHERE id=? OR parent=?",
                    (job_id, job_id),
                )
                return
            if row["live_wait"]:
                # The original runner is still alive with a suspended plan.
                # Give it a turn to classify, never start a second runner.
                db.execute(
                    "UPDATE jobs SET state='running',live_wait=0,question_id=NULL WHERE id=?",
                    (job_id,),
                )
                db.execute(
                    "INSERT INTO jobs(id,goal,source,created,parent) VALUES(?,?,?,?,?)",
                    (uuid4().hex, text.strip(), source, time.time(), job_id),
                )
                return
            turns = json.loads(row["turns"])
            inquiry = question(text)
            turns.append(
                dict(
                    role="user",
                    kind="question" if inquiry else "answer",
                    text=text.strip(),
                    source=source,
                    at=time.time(),
                )
            )
            window, pid = focus if focus is not None else (row["focus_window"], row["focus_pid"])
            db.execute(
                """UPDATE jobs SET state='queued',turns=?,question_id=NULL,routed=0,
                       focus_window=?,focus_pid=?,read_only=? WHERE id=?""",
                (json.dumps(turns), window, pid, int(inquiry), job_id),
            )

    def previous_turn(self, job_id, *, retry=False):
        """Keep the latest task and its receipts while the user asks follow-ups."""
        with self._connect() as db:
            rows = db.execute(
                """SELECT * FROM jobs
                WHERE rowid < (SELECT rowid FROM jobs WHERE id=?)
                AND state IN ('finished','cancelled') ORDER BY rowid DESC LIMIT 40""",
                (job_id,),
            ).fetchall()
        if not rows:
            return None
        # A chat answer is not a new desktop outcome. Bound the conversational
        # tail separately so a string of questions cannot hide the actual task.
        index = next((i for i, r in enumerate(rows) if r["result"] != "answered"), 0)
        row = dict(rows[index])
        row["turns"] = json.loads(row["turns"])
        row["retry"] = json.loads(row["retry"]) if row.get("retry") else None
        actions = json.loads(row["actions"])
        request = user_goal(row)
        if retry:
            # A retry starts a new plan. Only carry over failed pointer attempts
            # as exclusions. Never replay typing, submissions or partial effects.
            if (
                row["result"]
                not in (
                    "noop",
                    "no_visible_change",
                    "repeated_action",
                    "goal_unconfirmed",
                    "revision_failed",
                    "invalid_plan",
                    "operation_blocked",
                    "screen_changed",
                )
                or row["read_only"]
            ):
                return None
            exclusions = list((row["retry"] or {}).get("actions", ()))
            for action in actions:
                if action.get("state") in ("partial", "checking"):
                    return None
                if action.get("state") != "dispatched":
                    continue
                if action.get("op") != "click" or action.get("verdict") not in (
                    "unchanged",
                    "progress",
                    "uncertain",
                ):
                    return None
                exclusions.append({k: action[k] for k in ("op", "x", "y")})
            return dict(request=request, actions=exclusions)
        context = dict(
            request=request,
            result=row["result"],
            messages=row["turns"][-4:],
            actions=actions[-3:],
        )
        if index:
            context["followups"] = []
            for item in reversed(rows[: min(index, 3)]):
                turns = json.loads(item["turns"])
                context["followups"].append(
                    dict(user=item["goal"], assistant=turns[-1]["text"] if turns else "")
                )
        return context

    def take(self, *, route=False):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM jobs WHERE state='queued' AND
                NOT EXISTS(SELECT 1 FROM jobs WHERE state='waiting') AND
                ((SELECT paused FROM control)=0 OR read_only=1 OR (? AND routed=0))
                ORDER BY rowid LIMIT 1""",
                (route,),
            ).fetchone()
            if row:
                db.execute("UPDATE jobs SET state='running' WHERE id=?", (row["id"],))
                job = dict(row)
                job["turns"] = json.loads(row["turns"])
                job["actions"] = json.loads(row["actions"])
                job["retry"] = json.loads(job["retry"]) if job.get("retry") else None
                if job["turns"]:
                    job["created"] = job["turns"][-1]["at"]
                    job["source"] = job["turns"][-1]["source"]
                return job

    def incoming(self, job_id):
        with self._connect() as db:
            row = db.execute(
                "SELECT id,goal,source,created FROM jobs WHERE parent=? AND state='queued' ORDER BY rowid LIMIT 1",
                (job_id,),
            ).fetchone()
            return dict(row) if row else None

    def route_task(self, job_id, *, followup=False, retry=None):
        """Keep an independent task in FIFO order. A paused queue stays paused."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            queued = followup or bool(db.execute("SELECT paused FROM control").fetchone()[0])
            if retry:
                db.execute(
                    "UPDATE jobs SET retry=? WHERE id=? AND state='running'",
                    (json.dumps(retry), job_id),
                )
            cursor = db.execute(
                "UPDATE jobs SET parent=NULL,routed=1,read_only=0,state=? WHERE id=? AND state=?",
                ("queued" if queued else "running", job_id, "queued" if followup else "running"),
            )
            if not queued and cursor.rowcount:
                # Include turns submitted in the gap before the worker claimed
                # the original request. Already routed jobs keep their FIFO slot.
                db.execute(
                    """UPDATE jobs SET parent=? WHERE state='queued' AND parent IS NULL
                    AND routed=0 AND rowid>(SELECT rowid FROM jobs WHERE id=?)""",
                    (job_id, job_id),
                )
            return cursor.rowcount == 1 and not queued

    def consume(self, job_id, message_id, kind, reply=None):
        """Move a linked message into the active conversation exactly once."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT turns FROM jobs WHERE id=? AND state IN ('running','waiting')", (job_id,)
            ).fetchone()
            message = db.execute(
                "SELECT * FROM jobs WHERE id=? AND parent=? AND state='queued'",
                (message_id, job_id),
            ).fetchone()
            if not row or not message:
                return None
            turns = json.loads(row["turns"])
            turns.append(
                dict(
                    role="user",
                    kind=kind,
                    text=message["goal"],
                    source=message["source"],
                    at=message["created"],
                )
            )
            if reply:
                turns.append(dict(role="assistant", kind="reply", text=reply, at=time.time()))
            db.execute(
                "UPDATE jobs SET turns=?,state='running',question_id=NULL,live_wait=0 WHERE id=?",
                (json.dumps(turns), job_id),
            )
            db.execute("DELETE FROM jobs WHERE id=?", (message_id,))
            return turns

    def classify_answer(self, job_id, kind):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT turns FROM jobs WHERE id=? AND state='running'", (job_id,)
            ).fetchone()
            if not row:
                return
            turns = json.loads(row["turns"])
            if turns:
                turns[-1]["kind"] = kind
            db.execute(
                "UPDATE jobs SET turns=?,read_only=? WHERE id=?",
                (json.dumps(turns), kind == "question", job_id),
            )

    def cancel(self, job_id=None):
        with self._connect() as db:
            db.execute(
                """UPDATE jobs SET state='cancelled',result='cancelled'
                       WHERE state IN ('running','queued','waiting') AND (? IS NULL OR id=? OR parent=?)""",
                (job_id, job_id, job_id),
            )
            self._prune(db)

    def cancelled(self, job_id):
        with self._connect() as db:
            row = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
            return not row or row[0] == "cancelled"

    def pause(self, value):
        with self._connect() as db:
            db.execute("UPDATE control SET paused=?", (int(value),))

    def plan(self, job_id, snapshot):
        with self._connect() as db:
            db.execute(
                "UPDATE jobs SET plan=? WHERE id=? AND state='running'",
                (json.dumps(snapshot), job_id),
            )

    def action(self, job_id, event):
        with self._connect() as db:
            actions = json.loads(
                db.execute("SELECT actions FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
            )
            if event.kind == "proposal":
                # Public action parameters only. Exclude typed content, URLs and frames.
                action = event.meta["action"]
                actions.append(
                    dict(
                        id=event.meta["action_id"],
                        state="checking",
                        **{
                            k: action[k]
                            for k in (
                                "op",
                                "x",
                                "y",
                                "lines",
                                "to_x",
                                "to_y",
                                "dx",
                                "dy",
                                "app",
                                "ms",
                                "key",
                                "keys",
                                "radius",
                                "rx",
                                "ry",
                            )
                            if k in action
                        }
                    )
                )
            else:
                for action in actions:
                    if action["id"] == event.meta["action_id"]:
                        if event.kind == "verification":
                            if "verdict" in action:
                                action["first_verdict"] = action["verdict"]
                            action["verdict"] = event.meta["verdict"]
                            for key in ("step_id","step_status","goal_status","evidence","goal_evidence","attempt"):
                                if key in event.meta:
                                    action[key]=event.meta[key]
                        else:
                            action["state"] = event.meta["status"]
                            action.update(receipt_details(event.meta))
            db.execute("UPDATE jobs SET actions=? WHERE id=?", (json.dumps(actions), job_id))

    def finish(self, job_id, result, reply=None):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT turns,actions FROM jobs WHERE state='running' AND id=?", (job_id,)
            ).fetchone()
            if not row:
                return
            turns = json.loads(row["turns"])
            turns.append(
                dict(
                    role="assistant",
                    kind="reply",
                    text=clean_response(reply) or feedback(result, json.loads(row["actions"])),
                    at=time.time(),
                )
            )
            db.execute(
                "UPDATE jobs SET state='finished',result=?,turns=? WHERE id=? AND state='running'",
                (result, json.dumps(turns), job_id),
            )
            self._prune(db)

    @staticmethod
    def _prune(db):
        db.execute(
            """DELETE FROM jobs WHERE state IN ('finished','cancelled') AND rowid NOT IN
            (SELECT rowid FROM jobs WHERE state IN ('finished','cancelled') ORDER BY rowid DESC LIMIT 40)"""
        )

    def snapshot(self):
        with self._connect() as db:
            paused = bool(db.execute("SELECT paused FROM control").fetchone()[0])
            rows = db.execute("SELECT * FROM jobs ORDER BY rowid").fetchall()
            jobs = []
            for row in rows:
                job = dict(row)
                job["actions"] = json.loads(job["actions"])
                job["turns"] = json.loads(job.get("turns", "[]"))
                job["conversation_revision"] = 1 + sum(m["role"] == "user" for m in job["turns"])
                if job.get("plan"):
                    job["plan"] = json.loads(job["plan"])
                jobs.append(job)
            return dict(paused=paused, jobs=jobs)
