"""Per-run execution plan. Only the controller can record effects or completion."""

import json
import os
import re
import tempfile
import threading
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from .diagnostics import Diagnostics
from .events import receipt_details


PLAN_DIR = Path(__file__).resolve().parents[1] / ".cache" / "plans"
MAX_BYTES = 128 * 1024


class InvalidPlan(ValueError):
    logged = False


class IncompletePlan(InvalidPlan):
    """The draft parsed, but the model could not confirm all requested outcomes."""

    def __init__(self, message, *, task=None):
        super().__init__(message)
        self.task = task


def corrected_goal(goal, message):
    return goal + "\nUser correction: " + message


def ordered_tasks(goal, parts):
    """Accept only verbatim, consecutive parts of the request, with no omitted constraints."""
    if not isinstance(parts, list) or not 2 <= len(parts) <= 12:
        return []
    if any(not isinstance(p, str) or not p.strip() for p in parts):
        return []
    tasks = [p.strip() for p in parts]
    separator = r"(?:\s+(?:and(?:\s+then)?|then)\s+|[,;]\s*(?:and\s+)?(?:then\s+)?)"
    # Keep the user's spelling and capitalization, including literal arguments.
    pattern = separator.join(f"({re.escape(t)})" for t in tasks)
    match = re.fullmatch(pattern, goal.strip(), re.I)
    return list(match.groups()) if match else []


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidPlan("Duplicate plan field")
    return result


def short_text(value, field, limit=400):
    if (
        not isinstance(value, str)
        or not 1 <= len(value.strip()) <= limit
        or not value.isprintable()
    ):
        raise InvalidPlan("Invalid " + field)
    return value.strip()


def criteria(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 12:
        raise InvalidPlan("Expected 1–12 success criteria")
    return [short_text(c, "success criterion") for c in items]


def steps(items, allowed, *, rich=False, ids=False):
    if not isinstance(items, list) or not 1 <= len(items) <= 12:
        raise InvalidPlan("Expected 1–12 planned steps")
    result = []
    for item in items:
        fields = {"op", "task"}
        if rich or (isinstance(item, dict) and "expected_result" in item):
            fields.add("expected_result")
        if ids and isinstance(item, dict) and "id" in item:
            fields.add("id")
        if not isinstance(item, dict) or set(item) != fields:
            raise InvalidPlan("Unexpected or missing step fields")
        op = item["op"]
        if not isinstance(op, str) or op not in allowed:
            raise InvalidPlan("Unknown or disabled plan operation")
        value = dict(op=op, task=short_text(item["task"], "step objective"))
        if "expected_result" in fields:
            value["expected_result"] = short_text(item["expected_result"], "expected result")
        if "id" in fields:
            if type(item["id"]) is not int or item["id"] < 1:
                raise InvalidPlan("Invalid step ID")
            value["id"] = item["id"]
        result.append(value)
    return result


def edit_steps(snapshot, edit):
    """Prepare a validated edit to the pending tail. No model can advance or finish."""
    if not isinstance(edit, dict):
        raise InvalidPlan("Expected an edit object")
    op = edit.get("operation")
    allowed = snapshot["allowed"]
    pending = deepcopy(snapshot["pending"])
    if op == "replan_remaining" and set(edit) == {"operation", "steps"}:
        return steps(edit["steps"], allowed, rich=True)
    if op not in ("replace", "insert_before", "insert_after", "remove"):
        raise InvalidPlan("Unsupported plan edit")
    keys = {"operation", "step_id"} if op == "remove" else {"operation", "step_id", "steps"}
    if set(edit) != keys or type(edit.get("step_id")) is not int:
        raise InvalidPlan("Invalid edit fields")
    pos = next((i for i, s in enumerate(pending) if s["id"] == edit["step_id"]), None)
    if pos is None:
        raise InvalidPlan("Cannot edit completed or unknown steps")
    value = [] if op == "remove" else steps(edit["steps"], allowed, rich=True)
    if op == "insert_after":
        pos += 1
    pending[pos : pos + int(op in ("replace", "remove"))] = value
    return steps(pending, allowed, rich=True, ids=True)


class ExecutionPlan:
    """Atomic JSON snapshots. A revision identifies the inputs to a proposed action."""

    def __init__(self, goal, allowed, *, path=None, directory=None, raw=False, frames=False):
        run_id = uuid4().hex
        self.path = Path(path) if path else Path(directory or PLAN_DIR) / run_id / "plan.json"
        log_dir = self.path.with_name(self.path.name + ".trace") if path else self.path.parent
        if self.path.exists():
            raise FileExistsError(self.path)
        self.trace = Diagnostics(log_dir, raw=raw, frames=frames)
        self._next_id = 1
        self.allowed = frozenset(allowed)
        self.lock = threading.RLock()
        self.data = dict(
            run_id=run_id,
            revision=0,
            goal=goal,
            success_criteria=[goal],
            recovery="",
            goal_status="incomplete",
            state="planning",
            allowed=sorted(allowed),
            context="",
            completed=[],
            pending=[],
            history=[],
        )
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=False)
        self._write()

    def _write(self):
        self.data["revision"] += 1
        raw = json.dumps(self.data, ensure_ascii=False, indent=2) + "\n"
        f = tempfile.NamedTemporaryFile(
            dir=self.path.parent, mode="w", encoding="utf-8", delete=False
        )
        tmp = Path(f.name)
        try:
            with f:
                f.write(raw)
            os.replace(tmp, self.path)
            self.trace.snapshot(self.data)
        finally:
            tmp.unlink(missing_ok=True)

    def _pending(self, items, *, rich=False):
        items = steps(items, self.allowed, rich=rich, ids=True)
        existing = {s["id"]: s for s in self.data["pending"] if "id" in s}
        for item in items:
            if "id" in item:
                if existing.pop(item["id"], None) != item:
                    raise InvalidPlan("Cannot reuse a step ID for a different objective")
            elif "expected_result" in item:
                item["id"] = self._next_id
                self._next_id += 1
        return items

    def _read_edits(self):
        try:
            if self.path.is_symlink() or not self.path.is_file():
                raise InvalidPlan("Missing plan file")
            with self.path.open("rb") as f:
                raw = f.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise InvalidPlan("Plan too large")
            doc = json.loads(raw, object_pairs_hook=unique_fields)
        except (ValueError, RecursionError, OSError) as exc:
            raise InvalidPlan("Could not read the current plan") from exc
        if doc == self.data:
            return
        if (
            not isinstance(doc, dict)
            or set(doc) != set(self.data)
            or any(doc[k] != v for k, v in self.data.items() if k not in ("context", "pending"))
        ):
            raise InvalidPlan("Stale revision or change to controller-owned fields")
        note = doc["context"]
        if not isinstance(note, str) or len(note) > 2400:
            raise InvalidPlan("Invalid plan context")
        pending = doc["pending"]
        if pending != self.data["pending"]:
            if self.data["state"] != "ready":
                raise InvalidPlan("Only edit queued steps between actions")
            self.data["pending"] = self._pending(
                pending, rich=any("id" in step for step in self.data["pending"])
            )
        self.data["context"] = note
        self._write()

    def snapshot(self):
        with self.lock:
            self._read_edits()
            return deepcopy(self.data)

    def current(self, revision):
        with self.lock:
            self._read_edits()
            return self.data["revision"] == revision

    def advise(self, revision, advice):
        """A late slow-model response cannot change a newer plan."""
        with self.lock:
            if self.data["state"] != "ready" or not self.current(revision):
                return False
            self.data["context"] = "\n".join(advice)[:2400]
            self._write()
            return True

    def replace(self, revision, pending):
        with self.lock:
            if not self.current(revision):
                return False
            if isinstance(pending, dict):
                if set(pending) != {"steps", "success_criteria"}:
                    raise InvalidPlan("Unexpected plan fields")
                conditions = criteria(pending["success_criteria"])
                tail = self._pending(pending["steps"], rich=True)
                self.data["success_criteria"] = conditions
            else:
                tail = self._pending(pending)
            self.data.update(pending=tail, state="ready", recovery="")
            self._write()
            return True

    def amend(self, revision, goal, pending):
        """Controller-only user correction, preserving the run and all dispatched effects."""
        with self.lock:
            if not self.current(revision) or self.data["state"] not in (
                "planning",
                "ready",
                "complete",
                "recovering",
            ):
                return False
            if isinstance(pending, dict):
                if set(pending) != {"steps", "success_criteria"}:
                    raise InvalidPlan("Unexpected correction fields")
                conditions = criteria(pending["success_criteria"])
                tail = self._pending(pending["steps"], rich=True)
            else:
                if pending and any("id" in step for step in self.data["pending"]):
                    raise InvalidPlan("A correction must preserve verifiable steps")
                conditions = [goal]
                tail = [] if pending == [] else self._pending(pending)
            self.data.update(success_criteria=conditions, recovery="", goal_status="incomplete")
            self.data.update(
                goal=goal, pending=tail, context="", state="ready" if tail else "complete"
            )
            self._write()
            return True

    def receipt(self, step, action, event):
        with self.lock:
            self._read_edits()
            status = event.meta["status"]
            if status == "dispatched" and self.data["pending"][0] != step:
                raise InvalidPlan("The active step changed while the input was being sent")
            self.data["history"].append(
                dict(
                    step=step,
                    action=action,
                    action_id=event.meta["action_id"],
                    status=status,
                    **receipt_details(event.meta),
                )
            )
            if status == "dispatched":
                self.data["state"] = "verifying"
            self._write()

    def recovering(self, reason):
        with self.lock:
            self._read_edits()
            self.data.update(recovery=reason, state="recovering")
            self.trace.log("decisions", stage="recovery", reason=reason)
            self._write()

    def review(self, verdict, frames, *, first_check=None, assessment=None, checks=()):
        with self.lock:
            self._read_edits()
            record = self.data["history"][-1]
            if self.data["state"] != "verifying" or record["status"] != "dispatched":
                raise InvalidPlan("No dispatched action to review")
            if first_check is not None:
                record["first_check"] = first_check
            record.update(verdict=verdict, frames=frames)
            if assessment:
                record.update(assessment, checks=list(checks))
                self.data["goal_status"] = assessment["goal_status"]
            self.trace.log(
                "verification",
                action_id=record["action_id"],
                verdict=verdict,
                frames=frames,
                assessment=assessment,
            )
            if verdict == "complete":
                self.data["completed"].append(self.data["pending"].pop(0))
            if assessment and not self.data["pending"] and assessment["goal_status"] != "complete":
                self.data["state"] = "recovering"
            else:
                self.data["state"] = "ready" if self.data["pending"] else "complete"
            self._write()

    def finish(self, result):
        with self.lock:
            self._read_edits()
            self.data.update(state="finished", result=result)
            if result in ("model_reports_done", "verified"):
                self.data["goal_status"] = "complete"
            self.trace.log("decisions", stage="finish", result=result)
            self._write()
