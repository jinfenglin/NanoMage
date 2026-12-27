"""Serialise live conversation with the active fast-model worker."""

import queue
import time

from .conversation import clean_response, intent_label
from .context import recent_turns
from .execution import InvalidPlan, corrected_goal


class TurnInbox:
    """Messages are staged in SQLite until the model chooses their relationship to the job."""

    def __init__(self, jobs, job, listener, epoch, session):
        self.jobs = jobs
        self.job = job
        self.listener = listener
        self.epoch = epoch
        self.session = session
        self.waiting = None
        self.paused = False

    def pending(self):
        return bool(
            self.waiting
            or (self.listener and self.listener.epoch != self.epoch)
            or self.jobs.incoming(self.job["id"])
        )

    def _speech(self):
        listener = self.listener
        if not listener or listener.epoch == self.epoch:
            return True
        try:
            epoch, ended, (kind, text) = listener.commands.get_nowait()
        except queue.Empty:
            if listener.resolved_epoch == listener.epoch and listener.commands.empty():
                # Unaddressed speech invalidated the old proposal only.
                self.epoch = listener.resolved_epoch
                return True
            return False
        if epoch != listener.epoch:
            return False
        self.epoch = epoch
        if time.monotonic() - ended > 10:
            return True
        if kind == "cancel":
            self.jobs.cancel()
            raise InterruptedError("interrupted")
        question = self.jobs.waiting()
        if question:
            try:
                self.jobs.answer(*question, text, source="voice")
            except ValueError:
                pass  # A typed reply already consumed the question token.
        else:
            self.jobs.submit(text, "voice")
        return True

    def ask(self, text, *, pause=False):
        if not self.jobs.ask(self.job["id"], text, live=True):
            raise InterruptedError("interrupted")
        self.waiting = text
        self.paused = pause
        self.session.update("acting", phase="Waiting for your reply")

    def handle(self, model, plan, capture, infer, check, *, reviewer=None):
        """Run at an action boundary with no concurrent decoder or held input."""
        job_id = self.job["id"]
        while self.pending():
            check()
            if not self._speech():
                time.sleep(0.03)
                continue
            check()
            msg = self.jobs.incoming(job_id)
            if not msg:
                if self.waiting:
                    time.sleep(0.03)
                continue
            self.session.update("acting", phase="Understanding your message")
            clip = capture()
            snapshot = plan.snapshot()
            turns = recent_turns(self.job["turns"])
            text = msg["goal"]
            active = {k: snapshot[k] for k in ("goal", "completed", "pending")}
            intent = intent_label(
                infer(
                    model.route_message,
                    clip,
                    text,
                    active=active,
                    turns=turns,
                    waiting=self.waiting,
                )
            )
            check()
            if intent == "new":
                self.jobs.route_task(msg["id"], followup=True)
                if self.waiting:
                    self.ask(self.waiting, pause=self.paused)
                continue
            if intent == "retry":
                # A retry of a finished task only makes sense in the idle worker.
                intent = "clarify"
            reply = question = revised = None
            if intent == "reply":
                response = infer(model.respond, clip, text, turns=[active, *turns[-5:]])
                reply = clean_response(response) or "I couldn't answer from the current view."
                question = self.waiting
            elif intent == "clarify":
                response = infer(model.respond, clip, text, turns=[active, *turns[-5:]], ask=True)
                question = clean_response(response) or "What should I change in this task?"
            elif intent == "pause":
                question = "I've paused the task. Should I continue or change the plan?"
            elif intent == "continue":
                reply = "Continuing the current task."
            elif intent == "update":
                self.session.update("acting", phase="Revising the remaining steps")
                try:
                    details = {"clarification": [*turns[-4:], self.waiting]} if self.waiting else {}
                    if reviewer is not None and reviewer.planner_enabled:
                        details["reviewer"] = reviewer
                    revised = infer(model.revise_plan, clip, text, plan=snapshot, **details)
                except InvalidPlan:
                    question = "I couldn't safely apply that change. What should I do next?"
                if revised is not None and not plan.current(snapshot["revision"]):
                    continue  # Reinterpret against a concurrent context edit.
            check()
            # A newer utterance may supersede a proposed change before it is committed.
            if self.listener and self.listener.epoch != self.epoch:
                continue
            if revised is not None:
                tail = revised["steps"] if isinstance(revised, dict) else revised
                if tail:
                    preview = " → ".join(step["task"] for step in tail[:4])
                    reply = clean_response("Proposed steps · " + preview)
                else:
                    reply = "No further steps are pending."
            updated = self.jobs.consume(job_id, msg["id"], intent, reply)
            if updated is None:
                continue
            self.job["turns"][:] = updated
            if intent == "cancel":
                self.jobs.cancel(job_id)
                raise InterruptedError("interrupted")
            if revised is not None:
                goal = corrected_goal(snapshot["goal"], text)
                if not plan.amend(snapshot["revision"], goal, revised):
                    question = "The plan changed during your correction. Please clarify the remaining task."
                elif not revised:
                    return "no_remaining_work"
            if question:
                self.ask(question, pause=intent == "pause" or (intent == "reply" and self.paused))
            else:
                self.waiting = None
                self.paused = False
        return None
