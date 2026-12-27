"""Bounded visual observation and revision of the unexecuted tail."""

from .execution import InvalidPlan, edit_steps, short_text
from .structured import STEP_STATUS, GOAL_STATUS

MAX_CHECKS = 3
MAX_EDITS = 2


def assess(model, clip, snapshot, *, attempt, held=False, oracle=None):
    """Verify the current step separately from the overall request."""
    if not clip.before or len(clip.events) - clip.before < 2:
        raise InvalidPlan("Verification needs before and after evidence")
    step = snapshot["pending"][0]
    record = snapshot["history"][-1]
    if record["status"] != "dispatched" or record["step"] != step:
        raise InvalidPlan("Mismatched verification receipt")
    status, evidence = model.assess_step(clip, step, record["action"], attempt=attempt)
    if status not in STEP_STATUS:
        raise InvalidPlan("Invalid step verdict")
    evidence = short_text(evidence, "step evidence")
    same = clip.last.data == clip.events[0].data
    if same and record["action"]["op"] != "wait" and not held and status == "achieved":
        status, evidence = "uncertain", "No visible change from the pre-action frame."
    goal_status, goal_evidence = "incomplete", "There are unfinished objectives."
    if len(snapshot["pending"]) == 1 and status == "achieved":
        goal_status, goal_evidence = model.assess_goal(clip, snapshot, evidence)
        if goal_status not in GOAL_STATUS:
            raise InvalidPlan("Invalid goal verdict")
        goal_evidence = short_text(goal_evidence, "goal evidence")
        if oracle is False:
            goal_status, goal_evidence = (
                "incomplete",
                "The independent fixture has not confirmed success.",
            )
    elif len(snapshot["pending"]) == 1 and status == "uncertain":
        goal_status, goal_evidence = "uncertain", "The final step could not be confirmed."
    return dict(
        step_status=status, goal_status=goal_status, evidence=evidence, goal_evidence=goal_evidence
    )


def propose_edit(model, clip, plan, snapshot, advice, attempt):
    """Validate identity, schema and semantic coverage before the controller commits."""
    edit = model.edit_plan(
        clip, snapshot, reason=snapshot["recovery"], advice=advice, attempt=attempt
    )
    if (
        isinstance(edit, dict)
        and set(edit) == {"operation", "question"}
        and edit["operation"] == "ask_user"
    ):
        return None, short_text(edit["question"], "clarification")
    pending = edit_steps(snapshot, edit)

    def objectives(items):
        return [(s["op"], s["task"], s["expected_result"]) for s in items]

    if objectives(pending) == objectives(snapshot["pending"]):
        raise InvalidPlan("The proposed edit makes no change")
    _, covered = model.check_coverage(
        clip, snapshot["goal"], pending, snapshot["completed"], snapshot["success_criteria"]
    )
    if not covered:
        raise InvalidPlan("The proposed edit drops a required outcome")
    plan.trace.log(
        "decisions",
        stage="validated_edit",
        operation=edit["operation"],
        step_id=edit.get("step_id"),
        attempt=attempt,
    )
    return pending, None
