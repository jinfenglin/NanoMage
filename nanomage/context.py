"""Per-session context assembly. No model, tokenizer, media or desktop dependencies.

Keep the goal, permissions, current step and live visual evidence in the caller's
required prompt. Only supplementary evidence competes for the budgets below.
"""

import json
import re
import sys
import threading
from collections import deque
from dataclasses import dataclass


class PlannerUnavailable(RuntimeError):
    """Sanitized error suitable for display. Never include input text or credentials."""


@dataclass(frozen=True)
class ContextLimits:
    """UTF-8 byte ceilings on serialized optional text, independent of tokenizer."""

    simple: int = 1536
    complex: int = 3072
    recovery: int = 4608
    slow: int = 12288

    def __post_init__(self):
        if any(type(n) is not int or n < 2 for n in vars(self).values()):
            raise ValueError("Each context budget must fit at least an empty list")


@dataclass(frozen=True)
class ContextSnapshot:
    role: str
    version: int
    revision: int | None
    entries: tuple[str, ...]
    budget: int
    used: int
    omitted: int


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<|", "< |")


def _pack(role, version, revision, candidates, budget):
    """Prefer whole, higher-priority facts. Never cut a negation or a JSON value."""
    seen = set()
    items = []
    used = 2  # list brackets
    omitted = 0
    for text in candidates:
        if not text:
            continue
        key = " ".join(text.split())
        if not key or key in seen:
            continue
        seen.add(key)
        cost = len(_json(text).encode("utf-8")) + (2 if items else 0)
        if used + cost > budget:
            omitted += 1
            continue
        used += cost
        items.append(text)
    return ContextSnapshot(role, version, revision, tuple(items), budget, used, omitted)


def recent_turns(turns, limit=6):
    """Detach prompt data from the mutable inbox and remove queue metadata."""
    return [{"role": t["role"], "text": t["text"]} for t in turns[-limit:]]


def compound_goal(goal):
    """Keep the existing opt-in planner activation rule independent of model latency."""
    return bool(re.search(r"\b(then|after|before|and|plan|until)\b|[;\n]", goal, re.I))


def _target_hint(plan, labels):
    """Use only a unique visible label from the current step. Never propose an action."""
    pending = plan.get("pending")
    if not pending or pending[0]["op"] not in ("click", "double_click", "right_click", "move"):
        return None
    task = " ".join(pending[0]["task"].casefold().split())
    match = None
    for text, x, y in labels:
        name = " ".join(text.casefold().split())
        if not (2 <= len(name) <= 85 and 0 <= x <= 1 and 0 <= y <= 1):
            continue
        if name not in task or not re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", task):
            continue
        if match is not None:
            return None
        match = f"Current frame OCR: {_json(text)} center x={x:.4f}, y={y:.4f}. Check visually."
    return match


def _fast_candidates(plan, turns, previous, notes, observations, summary, review, rich, labels):
    yield _target_hint(plan, labels)
    # Do not copy raw receipts, typed literals or URLs into supplementary context.
    if previous:
        last = previous[-1]
        yield "Last sent: " + _json(
            {k: v for k, v in last.items() if k in ("op", "key", "keys", "characters", "lines")}
        )
    if plan.get("recovery"):
        yield "Recovery evidence: " + plan["recovery"]
    if plan.get("history"):
        receipt = plan["history"][-1]
        if receipt.get("verdict"):
            yield "Last verdict: " + receipt["verdict"]
    yield from review
    dialogue = list(reversed(recent_turns(turns)))
    for turn in dialogue[:2]:
        yield "Recent dialogue (newest first): " + _json(turn)
    if plan.get("context"):
        yield "Plan advice: " + plan["context"]
    completed = plan.get("completed", ())
    pending = plan.get("pending", ())
    if completed:
        yield "Last completed: " + completed[-1]["task"]
    if len(pending) > 1:
        yield "Later step: " + pending[1]["task"]
    yield from notes
    for turn in dialogue[2:]:
        yield "Recent dialogue (newest first): " + _json(turn)
    if rich:
        for event in reversed(observations):
            if event != summary:
                yield "Earlier screen (newest first): " + event
        for step in reversed(completed[:-1]):
            yield "Earlier completed: " + step["task"]
        for step in pending[2:]:
            yield "Later step: " + step["task"]


def slow_snapshot(events, *, plan=None, version=0, budget=ContextLimits.slow):
    """Only the existing text allowlist can leave the process, even for local endpoints."""
    revision = plan["revision"] if plan else None
    latest = tuple(dict.fromkeys(reversed(events)))[: 5 if plan else 6]
    candidates = []
    if plan:
        # Keep a valid plan document, dropping the oldest completed objectives
        # and most distant pending objectives before the current task.
        data = {
            field: plan[field]
            for field in (
                "completed",
                "pending",
                "context",
                "success_criteria",
                "goal_status",
                "recovery",
            )
            if field in plan
        }
        for field in ("completed", "pending"):
            data[field] = [
                {k: step[k] for k in ("id", "op", "task", "expected_result") if k in step}
                for step in data.get(field, ())
            ]
        while len(_json([_json(data)]).encode("utf-8")) > budget:
            data["partial"] = True
            if data["completed"]:
                data["completed"].pop(0)
            elif len(data["pending"]) > 1:
                data["pending"].pop()
            elif data.get("context"):
                data["context"] = ""
            else:
                raise ValueError(
                    "Planner budget cannot fit the current step and success criteria"
                )
        candidates.append(_json(data))
    candidates.extend(latest)
    result = _pack("slow", version, revision, candidates, budget)
    # Planner protocol is chronological with the plan last.
    return ContextSnapshot(
        "slow", version, revision, result.entries[::-1], budget, result.used, result.omitted
    )


def parse_advice(data):
    if not isinstance(data, dict) or set(data) != {"context", "subgoals"}:
        raise ValueError("Unexpected planning fields")
    facts, steps = data["context"], data["subgoals"]
    if (
        not isinstance(facts, str)
        or not isinstance(steps, list)
        or not all(isinstance(s, str) for s in steps)
    ):
        raise ValueError("Invalid planning result")
    return tuple(s[:300] for s in [facts, *steps[:4]] if s.strip())


class ContextManager:
    """One owner per session. Retrieval and planner calls have independent latest-only queues."""

    def __init__(self, memory=None, planner=None, *, limits=None):
        self.limits = limits or ContextLimits()
        # Serialize a plan write with invalidation. Fast readers never take this lock.
        self._commit = threading.RLock()
        self.memory = memory
        self.planner = planner
        self.cv = threading.Condition()
        self.thread = self._reader = None
        self.pending = self._lookup = None
        self.version = 0
        self.closed = False
        self._observations = deque(maxlen=6)
        self._goal = None
        self._complex = False
        self._memory = self._advice = self.review = ()
        self.reviewed = None

    @property
    def notes(self):
        return self._memory + self._advice

    @property
    def planner_enabled(self):
        return self.planner is not None and getattr(self.planner, "disabled", False) is not True

    def observe(self, text):
        if text:
            with self.cv:
                if not self._observations or self._observations[-1] != text:
                    self._observations.append(text)

    def fast(
        self,
        *,
        plan=None,
        turns=(),
        previous=(),
        summary=None,
        review=(),
        recovery=False,
        labels=(),
    ):
        """Build an immutable view without waiting for storage or a planner response."""
        with self.cv:
            version, notes = self.version, self.notes
            observations = tuple(self._observations)
            rich = self._complex or recovery
        plan = plan or {}
        rich = rich or len(plan.get("pending", ())) > 1
        limit = self.limits.complex if rich else self.limits.simple
        if recovery:
            limit = self.limits.recovery
        items = _fast_candidates(
            plan, turns, previous, notes, observations, summary, review, rich, labels
        )
        return _pack("fast", version, plan.get("revision"), items, limit)

    def snapshot(self):
        """Notes-only compatibility for callers without a running plan."""
        with self.cv:
            return _pack("fast", self.version, None, self.notes, self.limits.simple).entries

    def update(
        self,
        goal,
        events=(),
        *,
        complex_task=False,
        plan=None,
        new_task=False,
        defer_planner=False,
    ):
        """Refresh on a plan boundary. Never expose dialogue or local memories to the planner."""
        consult = complex_task and self.planner_enabled and not defer_planner
        doc = plan.snapshot() if plan is not None and consult else None
        with self._commit, self.cv:
            if self.closed:
                raise RuntimeError("Context manager is closed")
            if new_task or goal != self._goal:
                self._observations.clear()
                self._memory = ()
            self._goal, self._complex = goal, complex_task
            self.version += 1
            self._advice = self.review = ()
            self.pending = None
            if self.memory is not None:
                self._lookup = self.version, goal
                if self._reader is None:
                    self._reader = threading.Thread(
                        target=self._retrieve, daemon=True, name="nanomage-memory"
                    )
                    self._reader.start()
            if consult:
                self._queue_review(goal, (*self._observations, *events), plan, doc)
            self.cv.notify_all()
            return self.version

    def _queue_review(self, goal, events, plan, doc):
        self.pending = (self.version, goal, events, plan, doc)
        if self.thread is None:
            self.thread = threading.Thread(
                target=self._work, daemon=True, name="nanomage-planner"
            )
            self.thread.start()

    def review_draft(self, goal, pending, completed):
        """Review an uncommitted correction without giving it access to the active plan."""
        with self._commit, self.cv:
            if self.closed or not self.planner_enabled:
                return None
            self.version += 1
            self._advice = self.review = ()
            # No writable plan reference. Only the matching retry may read this response.
            draft = dict(
                revision=self.version,
                pending=[dict(step) for step in pending],
                completed=[dict(step) for step in completed],
                recovery="Review this proposed correction against the latest user instruction.",
            )
            self._queue_review(goal, tuple(self._observations), None, draft)
            self.cv.notify_all()
            return self.version

    def recovery_advice(self, version, timeout=1.0):
        """Only a failed fast revision may spend a bounded interval waiting for advice."""
        with self.cv:
            self.cv.wait_for(
                lambda: self.reviewed == version or self.version != version or self.closed,
                timeout,
            )
            return self.review if self.version == self.reviewed == version else ()

    def invalidate(self):
        with self._commit, self.cv:
            self.version += 1
            self._lookup = self.pending = self._goal = None
            self._observations.clear()
            self._memory = self._advice = self.review = ()
            self.cv.notify_all()

    def close(self):
        with self._commit, self.cv:
            self.invalidate()
            self.closed = True

    def _retrieve(self):
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.closed or self._lookup is not None)
                if self.closed:
                    return
                version, goal = self._lookup
                self._lookup = None
            try:
                notes = tuple(self.memory.context(goal))
            except Exception as exc:
                print(f"Memory lookup skipped ({type(exc).__name__}).", file=sys.stderr)
                notes = ()
            with self.cv:
                if version == self.version:
                    self._memory = notes
                    self.cv.notify_all()

    def _work(self):
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.closed or self.pending is not None)
                if self.closed:
                    return
                version, goal, events, plan, doc = self.pending
                self.pending = None
            try:
                view = slow_snapshot(events, version=version, plan=doc, budget=self.limits.slow)
                with self.cv:
                    if version != self.version:
                        continue
                advice = parse_advice(self.planner(goal, view.entries))
                with self._commit:
                    if version != self.version:
                        continue
                    if plan is not None:
                        if doc.get("state") == "ready" and advice:
                            if not plan.advise(view.revision, advice):
                                continue
                        elif not plan.current(view.revision):
                            continue
                    with self.cv:
                        if plan is None and doc is None:
                            self._advice = advice
                        self.review = advice
            except PlannerUnavailable as exc:
                print(f"Planner review unavailable. {exc}. Continuing locally.", file=sys.stderr)
            except Exception as exc:
                print(f"Context update skipped ({type(exc).__name__}).", file=sys.stderr)
            finally:
                with self.cv:
                    if version == self.version:
                        self.reviewed = version
                        self.cv.notify_all()
