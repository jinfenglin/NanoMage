"""One interruptible controller per shared screen. No UI or platform calls here."""

import asyncio
from collections import deque
from dataclasses import dataclass, replace
import math
import time

from PIL import ImageChops

from harness import ActionQueue
from harness.actions import KEYBOARD
from streams import VideoClip
from .context import MAX_TURNS, ConversationWindow
from .policy import MAX_BURST, MagePolicy, Review
from .prefill import VisualPrefill

FRAME_TIMEOUT = 9.0
REFRESH_INTERVAL = 1.0
TURN_TIMEOUT = 120.0
MAX_FULL_REVIEWS = 3
RETRY_REQUESTS = {"retry", "try again", "try it again", "retry the command", "retry command"}
STEP_REQUESTS = {"retry step", "retry this step", "retry the step"}


@dataclass(frozen=True)
class StepRetry:
    """Index into the current task's delivery log, never an instruction to dispatch."""

    index: int
    needs_confirmation: bool
    blocked_reason: str = ""

    def context(self, effects):
        action, evidence = effects[self.index]
        # Describe the old attempt without supplying reusable pointer coordinates.
        context = {
            "step": self.index + 1,
            "input": {k: action[k] for k in ("op", "key", "keys", "text") if k in action},
            "observation": evidence[:400],
        }
        if self.blocked_reason:
            context["blocked_before_redispatch"] = self.blocked_reason
        return context

    def message(self):
        if self.needs_confirmation:
            return (
                f"I already sent step {self.index + 1}. Check the target first. "
                "If it needs another attempt, say “retry step” or tell me what changed."
            )
        return (
            f"Step {self.index + 1} failed its video check. "
            "Say “retry” to try that step again, or tell me what to change."
        )


class ViewMismatch(InterruptedError):
    """The proposal was blocked before any input could be sent."""


class ScreenChanged(ViewMismatch):
    """A newer image invalidated an unsent proposal on the same display."""


def similar(first, second, action=None):
    """Allow small compression noise. A changed target region vetoes pointer input."""
    if first.size != second.size:
        return False
    diff = ImageChops.difference(first, second).convert("L")

    def fraction(im):
        small = im.resize((min(im.width, 192), min(im.height, 108)))
        return sum(small.histogram()[24:]) / (small.width * small.height)

    if action and "x" in action:
        for prefix in (("", "to_") if "to_x" in action else ("",)):
            x, y = round(action[prefix + "x"] * first.width), round(
                action[prefix + "y"] * first.height
            )
            if fraction(diff.crop((x - 26, y - 26, x + 26, y + 26))) > 0.06:
                return False
    return fraction(diff) < 0.025


class FastLoop:
    """Accept input while one worker decides, dispatches and verifies the current turn."""

    def __init__(
        self,
        adapter,
        send,
        *,
        live=False,
        native=False,
        policy=None,
        guard=None,
        max_actions=6,
        max_burst=MAX_BURST,
        full_reviews=MAX_FULL_REVIEWS,
        turn_timeout=TURN_TIMEOUT,
        history_turns=MAX_TURNS,
        handoff=None,
        prefill=True,
        context=None,
    ):
        self.send = send
        self.policy = policy or MagePolicy()
        self.prefill = (
            VisualPrefill(self.policy.prefill)
            if prefill and isinstance(self.policy, MagePolicy)
            else None
        )
        self.can_prepare = True
        self.live = live
        self.target = adapter.target
        self.native = native
        self.guard = guard
        # Planned actions are provisional. Bind only the reviewed head to
        # the harness so a later field, window or pointer cannot be bound early.
        self.pending = ()
        self.interrupted_task = None
        self.inflight = None
        self.queue = ActionQueue(adapter, execute=live, allow_keyboard=True)
        self.max_actions = max_actions
        self.max_burst = max_burst
        self.full_reviews = full_reviews
        self.turn_timeout = turn_timeout
        self.history_turns = history_turns
        self.handoff = handoff if live and native else None
        self.frames = deque(maxlen=16)
        self.wake = asyncio.Event()
        self.changed = asyncio.Event()
        self.revision = 0
        self.wait_revision = 0
        self.closed = False
        self.goal = None
        self.retry_goal = None
        self.retry_step = None
        self._retry_request = None
        self._superseded = set()
        self.original_goal = None
        self.correction = None
        self._edit_fields = {}
        self.context = context if context is not None else ConversationWindow()
        self._exchange = None
        self._planning_history = []
        self.question = None
        self.effects = []
        self.interrupted = False
        self.clock_id = 0
        self.cutoff = None
        self.stage = "starting the task"
        self.paused = False
        self.review_anchor = None
        self.verified_edit = None
        self.uncertain_delivery = None
        self.outcome = None
        self.last_result = None

    def frame(self, t, image):
        if not math.isfinite(t) or t < 0 or (self.frames and t <= self.frames[-1][0]):
            raise ValueError("Out of order screen frame")
        if self.frames and image.size != self.frames[-1][1].size:
            self.frames.clear()
        # Native samples carry the server's capture-start time. Browser clocks
        # are relative to the tab, so measure their arrival separately.
        self.frames.append((t, image, t if self.native else time.monotonic()))
        self.changed.set()
        if self.prefill and not self.closed:
            self.prefill.observe(self.frames, idle=self.can_prepare)

    def clock(self, seq, stamp):
        if self.native:
            raise ValueError("Live display timing is controlled by macOS.")
        if seq == self.clock_id and self.cutoff is None:
            self.cutoff = stamp
            self.changed.set()

    def _invalidate(self):
        self.revision += 1
        self._retry_request = None
        self.pending = ()
        self.inflight = None
        self.queue.cancel()
        self.changed.set()

    @property
    def history(self):
        return self.context.pairs()[-self.history_turns:] if self.history_turns else []

    def _record(self, answer):
        self.context.finish(self._exchange, answer)
        self._exchange = None

    def _remember_interruption(self):
        self._record("Interrupted by new input. Pending steps were discarded.")
        if self.goal and not self.queue.waiting:
            self.interrupted_task = {
                "superseded_request": self.goal[:400],
                "recent_inputs_and_results": self.effects[-3:],
                "possibly_sent": self.inflight,
            }

    def pause(self):
        """Revoke the current revision. Never replay a held native operation."""
        if self.paused or self.closed or not self.goal or self.outcome == "wait":
            return False
        self.paused = True
        self.queue.pause()
        if self.inflight:
            self.uncertain_delivery = self.inflight
        self._invalidate()
        self.wake.clear()
        self.can_prepare = True
        return True

    def resume(self):
        if not self.paused or self.closed or not self.goal:
            return False
        self.paused = False
        self.interrupted = False
        self.queue.resume()
        self._invalidate()
        self.wake.set()
        return True

    def _reset_pause(self):
        if self.paused:
            self.queue.resume()
        self.paused = False
        self.review_anchor = None
        self.verified_edit = None
        self.uncertain_delivery = None

    def cancel(self):
        if self.goal and self._exchange is None and self.queue.waiting:
            self._exchange = self.context.begin("Cancel task")
        self._record("Task cancelled. Earlier inputs may have taken effect.")
        self._planning_history = []
        self._reset_pause()
        if self.handoff:
            self.handoff.forget()
        self.last_result = None
        self.outcome = "cancelled"
        self.interrupted_task = None
        self._invalidate()
        self.can_prepare = True
        if self.prefill:
            self.prefill.invalidate()
        self.goal = None
        self.retry_goal = None
        self.original_goal = None
        self.correction = None
        self._edit_fields.clear()
        self.retry_step = None
        self._superseded.clear()
        self.question = None
        self.effects = []
        self._wait(False)
        self.wake.clear()

    def speech_started(self):
        # Invalidate the proposal immediately. Partial transcripts have no authority.
        self._remember_interruption()
        self._invalidate()
        self.interrupted = True
        self.can_prepare = True
        if not self.queue.waiting and not self.paused:
            self.goal = None
            self.review_anchor = None
        self.wake.clear()

    def command(self, text):
        text = text.strip()
        message = text
        if not text or len(text) > 1500:
            raise ValueError("Enter a command of up to 1500 characters.")
        request = text.casefold().strip(" .!?。！？")
        # A blocked first step had no effect. A sent step requires a separate,
        # single-use retry decision within the existing task and action budget.
        continuing = self.queue.waiting and self.goal
        offer = self.retry_step if continuing else None
        explicit = request in STEP_REQUESTS
        if not offer and (explicit or request in RETRY_REQUESTS):
            if not self.retry_goal:
                # Control words by themselves never become an executable user goal.
                return False
            text = self.retry_goal
        self.retry_goal = None
        retrying = offer and (
            explicit or request in RETRY_REQUESTS or text == self.original_goal or text == self.goal
        )
        revising = bool(continuing and self.effects and not retrying)
        if continuing and not retrying and not revising and len(self.goal) + len(text) > 2960:
            raise ValueError("Too many clarifications. Cancel and start a new task.")
        self._remember_interruption()
        # An overlapping Ask may inform the next turn, never a running plan.
        self._planning_history = self.history
        self._exchange = self.context.begin(message)
        self._reset_pause()
        self.outcome = None
        self._invalidate()
        self.retry_step = None
        self.correction = None
        if retrying:
            self._retry_request = (offer, explicit)
            self.question = None
        elif revising:
            # Earlier replies are still in the rolling conversation. Only the
            # latest correction defines how to finish the original task.
            self.correction = text
            self.goal = self.original_goal + "\nUser clarification: " + text
            self.question = None
        elif continuing:
            # A clarification may restate the whole task. Keep the turns
            # distinguishable for both planning and post-dispatch review.
            self.goal += "\nUser clarification: " + text
        else:
            self.goal = text
            self.original_goal = text
            self.effects = []
            self._edit_fields.clear()
            self._superseded.clear()
        self.interrupted = False
        self.can_prepare = self.handoff is not None
        # A new user request can retry a failed dispatch. A clarification
        # must leave the model's hold intact until a fresh decision arrives.
        if not continuing and self.queue.paused:
            self.queue.resume()
        self.wake.set()
        return True

    def _wait(self, waiting):
        self.wait_revision += 1
        self.queue.set_wait(self.wait_revision, waiting)

    def current(self, rev):
        return (
            self.revision == rev and not self.closed and not self.paused and self.goal is not None
        )

    def close(self):
        self.closed = True
        self.cancel()
        self.context.clear()
        self.wake.set()
        self.queue.close()
        self.frames.clear()

    async def _fresh(self, rev, count):
        # Start a new capture boundary after every effect. Native timestamps
        # already use the server's monotonic clock.
        self.stage = "collecting fresh screen frames"
        clock = asyncio.get_running_loop().time
        deadline = clock() + FRAME_TIMEOUT
        if self.native:
            self.cutoff = time.monotonic()
            refresh = deadline
        else:
            self.clock_id += 1
            self.cutoff = None
            refresh = clock() + REFRESH_INTERVAL
            await self.send("clock", id=self.clock_id)
        while self.current(rev):
            self.changed.clear()
            fresh = [
                (t, im) for t, im, _ in self.frames if self.cutoff is not None and t >= self.cutoff
            ]
            if len(fresh) >= count:
                return fresh[-3:]
            now = clock()
            if now >= deadline:
                if self.native:
                    raise ViewMismatch("Native display capture stalled. Reconnect Live control.")
                if self.cutoff is None:
                    raise ViewMismatch(
                        "The browser didn't acknowledge the screen request. "
                        "Bring the chat tab forward and reconnect."
                    )
                raise ViewMismatch(
                    f"Screen sharing delivered {len(fresh)} of {count} fresh frames in "
                    f"{FRAME_TIMEOUT:g}s. Reconnect and share the entire display."
                )
            if now >= refresh:
                # A static or background track may stop producing frames. Ask
                # for a new sample without moving the boundary or replaying input.
                refresh = now + REFRESH_INTERVAL
                if self.cutoff is None:
                    await self.send("clock", id=self.clock_id)
                else:
                    await self.send("refresh", id=self.clock_id)
                continue
            try:
                async with asyncio.timeout_at(min(refresh, deadline)):
                    await self.changed.wait()
            except TimeoutError:
                pass
        return None

    async def _clip(self, rev, anchor=None):
        chosen = await self._fresh(rev, 2)
        if not chosen:
            return None
        if anchor:
            if anchor[1].size != chosen[0][1].size:
                raise ValueError("The shared screen changed size.")
            chosen.insert(0, anchor)
        return VideoClip(tuple(im for t, im in chosen), tuple(t for t, im in chosen))

    async def _finish(
        self, rev, text, *, waiting=False, conversation=False, outcome="stopped", retry_step=None
    ):
        if not self.current(rev):
            return
        self.outcome = "wait" if waiting else "answer" if conversation else outcome
        self._retry_request = None
        self.retry_step = retry_step
        self.last_result = (self.goal[:400], text[:500])
        self.review_anchor = None
        self.verified_edit = None
        self.can_prepare = True
        self.pending = ()
        self.interrupted_task = None
        self._wait(waiting)
        self.question = (self._exchange.user, text) if waiting and self._exchange else None
        summary = text
        if self.outcome == "done":
            summary = "Task completed. " + text
        elif retry_step and not retry_step.blocked_reason:
            summary += " Observation: " + self.effects[retry_step.index][1][:240]
        self._record(summary)
        if not waiting:
            self.goal = None
            self.correction = None
            self._edit_fields.clear()
        await self.send("wait" if waiting else "reply", text=text)

    async def _offer_retry(self, rev, index, *, confirm):
        if len(self.effects) >= self.max_actions:
            await self._finish(
                rev, "I reached the action limit. Check the result before starting a new task."
            )
            return
        offer = StepRetry(index, confirm)
        message = offer.message()
        if confirm and self.correction:
            operation = self.effects[index][0]["op"].replace("_", " ")
            message = (
                f"The revised plan still proposes the {operation} from step {index+1}. "
                "I didn’t repeat it. Select the intended target and tell me to continue, "
                "or say “retry step” to allow another attempt."
            )
        await self._finish(rev, message, waiting=True, retry_step=offer)

    async def _blocked_turn(self, rev, reason, *, first_step=False):
        if not self.current(rev):
            return
        self.queue.cancel()
        if self._retry_request:
            # Handoff, capture or planning failed before this attempt could send
            # input. Keep the same task and issue a new hold, never a queued action.
            offer, _ = self._retry_request
            offer = replace(offer, blocked_reason=reason[:240])
            await self._finish(
                rev,
                f"{reason} No new input was sent. Step {offer.index + 1} is still on hold. "
                "Choose Retry step when the target is ready.",
                waiting=True,
                retry_step=offer,
            )
            return
        if first_step and not self.effects:
            self.retry_goal = self.goal
        await self._finish(rev, "Stopped. " + reason)

    async def run(self):
        while not self.closed:
            await self.wake.wait()
            self.wake.clear()
            rev = self.revision
            if not self.current(rev) or self.interrupted:
                continue
            self.stage = "starting the task"
            try:
                async with asyncio.timeout(self.turn_timeout):
                    await self._turn(rev)
            except TimeoutError:
                if self._retry_request:
                    await self._blocked_turn(rev, f"Timed out while {self.stage}.")
                else:
                    self.queue.cancel()
                    await self._finish(
                        rev, f"Timed out while {self.stage}. Check the task before retrying."
                    )
            except ViewMismatch as exc:
                await self._blocked_turn(rev, str(exc), first_step=True)
            except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
                await self._blocked_turn(rev, str(exc)[:240])

    def _latest(self, reference, action):
        if not self.frames or time.monotonic() - self.frames[-1][2] > 2.5:
            if self.native:
                raise ViewMismatch("The native display frame is stale. Input blocked.")
            raise ViewMismatch("Screen sharing stopped updating. Reconnect before retrying.")
        latest = self.frames[-1][1]
        if latest.size != reference.size:
            raise ViewMismatch("The screen changed size. Input blocked.")
        if latest is not reference and not similar(reference, latest, action):
            raise ScreenChanged("The screen changed during inference. Let it settle and retry.")
        return latest

    async def _turn(self, rev):
        try:
            await self._drive(rev)
        finally:
            if rev == self.revision:
                self.pending = ()
                self.inflight = None

    def _set_plan(self, actions):
        budget = min(self.max_burst, self.max_actions - len(self.effects))
        if not 1 <= len(actions) <= budget:
            raise ValueError("Plan exceeds the remaining action budget.")
        self.pending = tuple(actions)

    async def _observe(self, *, expected=None, preserve=False):
        if self.handoff:
            await self.guard.observe_ready(expected=expected, preserve=preserve)
        elif self.live and hasattr(self.guard, "observe"):
            if preserve:
                self.guard.observe(preserve=True)
            else:
                self.guard.observe()

    async def _drive(self, rev):
        retry = self._retry_request
        retry_index = None
        if retry:
            offer, explicit = retry
            if offer.needs_confirmation and not explicit:
                await self._offer_retry(rev, offer.index, confirm=True)
                return
            retry_index = offer.index
        owner = None
        if self.handoff and not self.uncertain_delivery:
            self.stage = "waiting for target focus"
            owner = await self.handoff.acquire(
                lambda: self.current(rev) and self.guard.current(self.target),
                self.send,
                self.changed,
            )
            if owner is None:
                if self.current(rev):
                    raise ViewMismatch("The selected display changed. Check the target and retry.")
                return
        if not self.current(rev):
            return
        self.can_prepare = False
        if self.uncertain_delivery:
            if not self.effects or self.effects[-1][0] != self.uncertain_delivery:
                self.effects.append(
                    (self.uncertain_delivery, "Delivery interrupted. Check before continuing.")
                )
            self.uncertain_delivery = None
            await self._finish(
                rev,
                "I paused during input. Check what reached the target. How should I continue?",
                waiting=True,
            )
            return
        if self.review_anchor is not None:
            # A receipt arrived before Pause. Compare its original anchor to
            # new frames and ask the model for a fresh plan with no old tail.
            anchor, action = self.review_anchor
            result = await self._review(rev, anchor, action)
            if result and self.current(rev) and await self._apply_review(rev, action, result[1]):
                await self._follow(rev, result[0])
            return
        remaining = self.max_actions - len(self.effects)
        if remaining <= 0:
            await self._finish(
                rev, "I reached the action limit. Check the result before continuing."
            )
            return
        if self.guard and not self.guard.current(self.target):
            raise InterruptedError("The control target changed. Input blocked.")
        await self.send("phase", text="Collecting video")
        clip = await self._clip(rev)
        if not clip:
            return
        await self._observe(expected=owner)
        if not self.current(rev):
            return
        if await self._plan(rev,clip,retry_index=retry_index):
            await self._follow(rev, clip, retry_index=retry_index)

    async def _plan(self, rev, clip, *, retry_index=None, blocked=None):
        """Only a fresh, model-authored plan can replace the unsent queue."""
        await self.send("phase", text="Revising the action queue" if self.correction else "Mage-VL is deciding")
        if not self.current(rev):
            return
        self.stage = "waiting for Mage-VL to decide"
        # Corrections and retries need a new observation, even on a static display.
        decision_clip = (
            self.prefill.for_decision(clip) if self.prefill and retry_index is None and not self.correction else clip
        )
        dialogue = []
        if self.history_turns and self.handoff and self.handoff.context and not self.effects:
            dialogue.append(self.handoff.context)
        dialogue.extend(self._planning_history)
        if self.interrupted_task:
            dialogue.append(self.interrupted_task)
        if self.question and self.question not in dialogue:
            dialogue.append(self.question)
        previous = [
            item
            for i, item in enumerate(self.effects)
            if i not in self._superseded and i != retry_index
        ]
        options = {}
        if retry_index is not None:
            options["retry"] = self._retry_request[0].context(self.effects)
        if self.correction:
            options["correction"] = dict(goal=self.original_goal, latest=self.correction, blocked=blocked)
        decision = await asyncio.to_thread(
            self.policy.decide,
            decision_clip,
            self.goal,
            previous,
            dialogue,
            clarifying=self.queue.waiting and retry_index is None,
            limit=min(self.max_actions - len(self.effects), self.max_burst),
            **options,
        )
        if not self.current(rev):
            return
        if decision.op in ("wait", "reply"):
            await self._finish(
                rev,
                decision.text,
                waiting=decision.op == "wait",
                conversation=decision.op == "reply" and not self.effects,
            )
            return
        self._set_plan(decision.actions)
        self._wait(False)
        self.question = None
        return True

    async def _follow(self, rev, clip, *, retry_index=None):
        last_step = None
        replanned = False

        while self.current(rev) and self.pending:
            action = self.pending[0]
            matches = [i for i, (sent, _) in enumerate(self.effects) if sent == action]
            duplicate = matches[-1] if matches else None
            retarget = False
            if duplicate is not None and duplicate != retry_index:
                if self.correction and self.native and action["op"] == "type":
                    fields = [self._edit_fields.get(i) for i in matches]
                    retarget = all(field is not None for field in fields) and (
                        self.guard.new_text_destination(action["text"], fields) is True
                    )
            if duplicate is not None and duplicate != retry_index and not retarget:
                if self.correction and not replanned:
                    # Neither repeat a sent input nor skip straight to the old
                    # tail. Its dependencies may no longer hold after a correction.
                    self.pending = ()
                    replanned = True
                    last_step = None
                    await self.send("phase", text=f"Replanning around step {duplicate+1}", replan=True)
                    if not self.current(rev):
                        return
                    clip = await self._clip(rev)
                    if not clip or not self.current(rev):
                        return
                    await self._observe(preserve=True)
                    if not self.current(rev) or not await self._plan(rev, clip, blocked=action):
                        return
                    continue
                await self._offer_retry(rev, duplicate, confirm=True)
                return
            # Only the head of this fresh plan can use the authorization.
            # Retain delivery history for duplicate checks and budget accounting.
            retry_index = None
            try:
                anchor = await self._dispatch(rev, clip, action, **({"prior_fields":fields} if retarget else {}))
            except ScreenChanged:
                # Only an unsent continuation may be reconsidered. The original
                # pre-action frame is essential: never replay the last input.
                if not self.current(rev):
                    return
                if last_step is None:
                    raise
                anchor, action = last_step
                last_step = None
                resampling = True
                await self.send("phase", text="Screen changed. Rechecking the next step")
            else:
                if not anchor or not self.current(rev):
                    return
                last_step = (anchor, action)
                resampling = False
            # Review the last dispatched input and the unsent queue together.
            result = await self._review(rev, anchor, action, resampling=resampling)
            if not result or not self.current(rev):
                return
            clip, review = result
            if not await self._apply_review(rev, action, review):
                return

    async def _apply_review(self, rev, action, review):
        self.review_anchor = None
        edited = self.verified_edit is action
        evidence = ("Text verified by macOS. " if edited else "") + review.evidence
        self.effects[-1] = (action, evidence)
        if self.handoff:
            self.handoff.remember(self.goal, review)
        if review.status == "done":
            await self._finish(rev, review.evidence, outcome="done")
            return
        if review.status == "wait":
            await self._finish(rev, review.question, waiting=True)
            return
        if review.status not in ("keep", "replace", "limit"):
            if edited:
                await self._finish(
                    rev,
                    "macOS confirmed the text, but I couldn't verify the next step. "
                    "What should I do next?",
                    waiting=True,
                )
                return
            await self._offer_retry(rev, len(self.effects) - 1, confirm=review.status != "failed")
            return
        if len(self.effects) >= self.max_actions:
            await self._finish(
                rev, "I reached the action limit. Check the result before continuing."
            )
            return
        self._set_plan(self.pending if review.status == "keep" else review.actions)
        return True

    async def _dispatch(self, rev, clip, action, *, prior_fields=None):
        if self.live:
            if not self.guard:
                raise RuntimeError("Live display checks are unavailable.")
            # Reject drift in the video before the final target check.
            if self.frames and time.monotonic() - self.frames[-1][2] > 2.5:
                if not await self._fresh(rev, 1):
                    return
            latest = self._latest(clip.frames[-1], action)
            self.stage = "verifying the selected display on macOS"
            await self.guard.validate(latest, action, self.target)
            if not self.current(rev):
                return
        proposal = dict(action=action, step=len(self.effects) + 1)
        if len(self.pending) > 1:
            proposal["upcoming"] = self.pending[1:]
        await self.send("proposal", **proposal)
        if not self.current(rev):
            return
        recipient_current = None
        if self.live:
            self._latest(clip.frames[-1], action)
            if self.native and action["op"] in KEYBOARD:
                after_edit = bool(self.effects and self.effects[-1][0]["op"] == "type")
                if prior_fields and self.guard.new_text_destination(action["text"], prior_fields) is not True:
                    raise ViewMismatch("The new text destination changed. No text was sent.")
                recipient_current = self.guard.keyboard_check(action, after_edit=after_edit)

        def valid():
            return (
                self.current(rev)
                and (not self.live or self.guard.current(self.target))
                and (recipient_current is None or recipient_current())
            )

        anchor = self.frames[-1][:2]
        self.stage = "dispatching input"
        if self.handoff:
            self.handoff.before_input()
        if self.live and self.prefill:
            self.prefill.invalidate()
        self.queue.submit(action, is_current=valid)
        # After this point a native event may be delivered, even if a receipt
        # never arrives. Do not re-arm a retry based on a later exception.
        retry, self._retry_request = self._retry_request, None
        self.inflight = action
        receipt = await asyncio.to_thread(self.queue.step)
        if not self.current(rev):
            return
        self.inflight = None
        if not receipt:
            raise RuntimeError("The action queue is on hold.")
        self.pending = self.pending[1:]
        edited = (
            self.native
            and action["op"] == "type"
            and receipt.status == "dispatched"
            and receipt.verified is True
            and receipt.characters_sent == len(action["text"])
        )
        self.verified_edit = action if edited else None
        if receipt.events_sent:
            if retry:
                self._superseded.add(retry[0].index)
            if edited:
                # Opaque accessibility identity for comparison only. Never use
                # it as a target or include it in the conversation or UI.
                self._edit_fields[len(self.effects)] = getattr(self.guard.recipient, "control", None)
            self.effects.append((action, "Text verified by macOS" if edited else "Unverified"))
            if receipt.status == "dispatched" and receipt.verified is not False:
                self.review_anchor = (anchor, action)
            else:
                self.uncertain_delivery = action
        await self.send(
            "receipt",
            status=receipt.status,
            reason=receipt.reason,
            op=action["op"],
            **({"text_verified": True} if edited else {}),
        )
        if not self.current(rev):
            return
        if receipt.status == "preview":
            await self._finish(rev, "Preview only. No input was sent.", outcome="preview")
            return
        if retry and receipt.status == "blocked" and not receipt.events_sent:
            self._retry_request = retry
            await self._blocked_turn(rev, (receipt.reason or "Input blocked").replace("_", " "))
            return
        if receipt.status != "dispatched" or receipt.verified is False:
            await self._finish(
                rev,
                "Input stopped. "
                + (receipt.reason or receipt.status).replace("_", " ")
                + ". Check the target before retrying.",
            )
            return
        return anchor

    async def _settled_clip(self, rev, anchor):
        """Wait for a fresh, stable pair, including the proposed pointer region."""
        self.stage = "waiting for the screen to settle"
        for _ in range(3):
            if not self.current(rev):
                return None
            if not self.guard.current(self.target):
                raise InterruptedError("The control target changed. Input blocked.")
            clip = await self._clip(rev, anchor)
            if not clip:
                return None
            next_action = self.pending[0] if self.pending else None
            if similar(clip.frames[-2], clip.frames[-1], next_action):
                return clip
        raise ViewMismatch("The screen kept changing. No further input was sent.")

    async def _review(self, rev, anchor, action, *, resampling=False):
        edited = self.verified_edit is action
        pending_sample = None
        # After the ordinary recheck, only a pending result earns more time.
        # Reserve the last slot for readiness, never for another full review.
        for attempt in range(self.full_reviews + 1):
            readiness_only = attempt == self.full_reviews
            settling = attempt >= 2 or readiness_only
            if settling:
                if pending_sample is None or (readiness_only and (edited or not self.pending)):
                    break
                await self.send(
                    "phase",
                    text=(
                        "Checking readiness on the settled screen"
                        if readiness_only
                        else "Waiting for results to settle"
                    ),
                )
                clip = await self._settled_clip(rev, anchor)
            elif resampling and not attempt:
                clip = await self._settled_clip(rev, anchor)
            else:
                await self.send(
                    "phase",
                    text="Checking result and plan" if not attempt else "Checking again",
                )
                await asyncio.sleep(0.25)
                if not self.current(rev):
                    return
                clip = await self._clip(rev, anchor)
            if not clip or not self.current(rev):
                return
            await self._observe(preserve=(resampling or settling) and self.native)
            if not self.current(rev):
                return
            if self.handoff:
                self.handoff.observe_result(self.guard.recipient)
            if edited:
                self.guard.check_edit()
            if pending_sample is not None:
                # Compare the original screen, the latest pending observation and
                # two new samples. Never replay the operation to test it.
                prior_time, prior_image = pending_sample
                clip = VideoClip(
                    (anchor[1], prior_image, *clip.frames[-2:]),
                    (anchor[0], prior_time, *clip.times[-2:]),
                )
            # A changed view or an empty queue needs a full planning decision.
            # Only re-confirm an existing head against a stable, visible effect.
            check_head = bool(
                not edited
                and pending_sample is not None
                and self.pending
                and similar(clip.frames[1], clip.frames[-1], self.pending[0])
                and similar(clip.frames[-2], clip.frames[-1], self.pending[0])
            )
            if check_head:
                self.stage = "checking readiness for the next queued input"
                if clip.frames[0] == clip.frames[-1]:
                    review = Review("uncertain", "No visible change in the video.")
                else:
                    review = await asyncio.to_thread(
                        self.policy.check_readiness, clip, action, self.pending[0]
                    )
            elif readiness_only:
                review = Review(
                    "uncertain", "The view changed again before I could confirm the next step."
                )
            else:
                self.stage = (
                    "checking the next step after verified text entry"
                    if edited
                    else "waiting for Mage-VL to review the result and queue"
                )
                review = await asyncio.to_thread(
                    self.policy.review_edit if edited else self.policy.review,
                    clip,
                    self.goal,
                    action,
                    [item for i, item in enumerate(self.effects[:-1]) if i not in self._superseded],
                    self.pending,
                    min(self.max_burst, self.max_actions - len(self.effects)),
                    **({"dialogue": self._planning_history} if self._planning_history else {}),
                )
            if not self.current(rev):
                return
            if not self.guard.current(self.target):
                raise InterruptedError(
                    "The control target changed during verification. Input blocked."
                )
            if edited:
                self.guard.check_edit()
            if (
                not edited
                and review.status in ("done", "keep", "replace", "limit")
                and clip.frames[0] == clip.frames[-1]
            ):
                review = Review("uncertain", "No visible change in the video.")
            if review.status == "replace" and review.actions == self.pending:
                review = Review("keep", review.evidence)
            progress = review.status in ("keep", "replace", "limit")
            await self.send(
                "check",
                status="progress" if progress else review.status,
                text=review.evidence,
                update=review.status,
            )
            if not self.current(rev):
                return
            if check_head or review.status not in ("uncertain", "pending"):
                break
            pending_sample = (
                (clip.times[-1], clip.frames[-1]) if review.status == "pending" else None
            )
        return clip, review
