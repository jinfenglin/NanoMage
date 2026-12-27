"""Conversational turns share a task, but only user messages grant action arguments."""

import re

INTENTS = {"reply", "update", "new", "clarify", "continue", "retry", "pause", "cancel"}


def intent_label(value):
    """A malformed routing response can only request clarification."""
    if isinstance(value, str):
        label = value.strip().casefold().strip(" .!")
        if label in INTENTS:
            return label
    return "clarify"


# Deterministic evidence for the assistant and for failures before a clip exists.
OUTCOMES = {
    "no_remaining_work": "I removed the remaining steps. No more input will be sent for this task.",
    "invalid_plan": "I couldn't read a valid execution plan. I stopped before sending further input.",
    "text_focus_unconfirmed": "I couldn't confirm a new focused text field after the system shortcut. I stopped before typing.",
    "text_mismatch": "I posted the keystrokes, but the focused field didn't contain the expected text. I stopped before sending further input. Check the field before retrying.",
    "revision_failed": "I couldn't confirm the last step or produce valid replacement steps. I kept the saved plan and stopped before sending more input.",
    "verified": "The demo confirmed that the review is complete.",
    "model_reports_done": "The result looks complete in the latest video.",
    "dry_run": "I previewed the next step. No input was sent.",
    "noop": "I couldn't identify a reliable next action in the video.",
    "address_noop": "I couldn't confirm the next address-bar action. Make sure the browser toolbar is visible.",
    "control_not_found": "I couldn't locate the requested control in the video.",
    "control_unconfirmed": "The proposed click missed the expected control, so I blocked it.",
    "focus_browser": "I couldn't identify a supported browser on the target. Choose its window under Focus on send.",
    "focus_dashboard": "The dashboard still had focus. Open the target in a separate browser window.",
    "browser_off_display": "The browser was outside the selected display. Move the whole window onto it.",
    "browser_wrong_window": "A different window was active. Check the selected window.",
    "focus_timeout": "The selected window didn't receive focus in time. Check Focus on send.",
    "focus_unavailable": "The selected window is no longer available on this target. Refresh Focus on send.",
    "focus_lost": "The target lost focus. I stopped to avoid sending input to another app.",
    "unfocused": "The target was never in front. Select it under Focus on send.",
    "window_changed": "The target window changed during the task. Check the selected window.",
    "recipient_changed": "I couldn't confirm which window would receive the input. Select the intended window under Focus on send before trying again.",
    "user_intervened": "I detected your input and stopped automatic focus recovery.",
    "browser_changed": "The browser changed while I was working. Check which tab is in front.",
    "display_changed": "The selected display moved or disconnected. Refresh the target list.",
    "screen_changed": "The screen changed before I could act. I blocked the stale proposal.",
    "address_unconfirmed": "I couldn't verify the address bar in the video. I stopped before the next input.",
    "invalid_address": "I need a valid website address without credentials.",
    "operation_blocked": "The proposed operation didn't match this request or target. I blocked it.",
    "keyboard_required": "This running session has no keyboard access. Start a new desktop session.",
    "address_disabled": "This session has no address-bar access. Start a new desktop session.",
    "address_typed_only": "This session requires a typed address-bar request.",
    "no_visible_change": "I sent input, but the video showed no visible change. I stopped to avoid repeating it.",
    "goal_unconfirmed": "I couldn't verify that the requested result appeared on screen.",
    "repeated_action": "I stopped because the next action repeated an earlier one.",
    "step_limit": "I reached the action limit before I could confirm completion.",
    "timeout": "The task reached its time limit. Check the screen before trying again.",
    "hold_timeout": "I released the mouse after the hold timed out.",
    "partial": "Input stopped partway through. Check the current field before continuing. I won't repeat the input.",
    "permission_denied": "The operating system denied input access. Check permissions for the app that started NanoMage.",
    "task_failed": "A capture, input or model error stopped this task. Check the target and session.",
    "interrupted": "I stopped when the task was interrupted.",
    "cancelled": "Canceled. Any input already sent may still have taken effect.",
}


def question(text):
    """Questions about the screen or the preceding turn are always read-only."""
    return bool(
        re.match(
            r"^(?:what|why|where|who|when|which|how|explain|describe|summari[sz]e|tell me|"
            r"(?:can|could|would) you (?:tell|explain|describe|summari[sz]e|see)|"
            r"did (?:you|it)|is (?:it|there|this|that)|are (?:you|there))\b",
            text.strip(),
            re.I,
        )
        or text.strip().endswith(("?", "？"))
    )


def missing_detail(goal):
    """An explicit but incomplete operation needs a user-supplied argument."""
    text = goal.strip().removesuffix(".").casefold().removeprefix("please ")
    if re.fullmatch(
        r"(?:open|launch|visit|go to)(?: (?:it|that|this|the site|the website|the app|a website|an app))?",
        text,
    ):
        return "Which app or website should I open?"
    if re.fullmatch(r"(?:click|select|choose)(?: (?:it|that|this|one|the button))?", text):
        return "Which item should I select?"
    if re.fullmatch(
        r"type(?: (?:it|something|text))?(?: (?:in|into) (?:the )?(?:browser )?(?:url|address bar|field))?",
        text,
    ):
        return "What exact text should I type, and where?"
    return None


def user_goal(job):
    """Include answers in the instruction, keeping assistant prose out of its authority."""
    if job["read_only"] and job["turns"]:
        return job["turns"][-1]["text"]
    request = (job.get("retry") or {}).get("request", job["goal"])
    replies = [
        m for m in job["turns"] if m["role"] == "user" and m.get("kind") in ("answer", "update")
    ]
    if not replies:
        return request
    # Complete an explicit address-field request without losing its no-Enter
    # policy or treating the assistant's question as text the user authorized.
    if re.fullmatch(
        r"(?:please +)?type(?: +(?:it|something|text))? +(?:in|into) +(?:the +)?(?:browser +)?(?:url|address bar)[.!]?",
        request,
        re.I,
    ):
        return f'Type "{replies[-1]["text"]}" in the browser address bar'
    for message in replies[-4:]:
        kind = "correction" if message["kind"] == "update" else "clarification"
        request += f"\nUser {kind}: " + message["text"]
    return request


def completion(summary):
    """Present the model's visible result as a sentence in the thread."""
    text = clean_response(summary)
    if not text:
        return OUTCOMES["model_reports_done"]
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?", "。", "！", "？")) else text + "."


def clean_response(text):
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    if not text or not text.isprintable() or text.startswith(("{", "[", "```", "<|")):
        return None
    if text.lower().strip(" .!") in {
        "none",
        "null",
        "noop",
        "unknown",
        "n/a",
        "done",
        "uncertain",
        "none of the choices provided",
    }:
        return None
    return text[:500]


INPUT_ISSUES = {
    "no_foreground_window": "The operating system didn't report an active window.",
    "dashboard_focused": "The NanoMage dashboard still had keyboard focus, so typing would go into this chat.",
    "outside_display": "The active window was outside the selected display or spanned multiple displays.",
    "starting_window_changed": "The window selected under Focus on send was no longer active.",
    "shortcut_unavailable": "macOS didn't confirm this as an enabled system shortcut.",
    "focus_not_transferred": "I couldn't confirm that keyboard focus moved after the system shortcut.",
    "text_focus_unconfirmed": "macOS didn't confirm an editable control in the new window.",
    "text_control_changed": "The focused text field changed before I could finish typing.",
    "focus_lost": "The application lost focus while I was checking the screen.",
    "front_window_changed": "Another window in the same application became active.",
    "title_changed": "The active window's title changed, which can happen when switching tabs.",
    "bounds_changed": "The active window moved or changed size.",
    "recipient_changed": "I couldn't confirm an active window on the selected display. The earlier log doesn't say whether focus changed or the window was already outside the target.",
}


def incident_facts(turn):
    """Use the task receipt as evidence, independent of the phrasing of earlier answers."""
    if not isinstance(turn, dict) or "request" not in turn:
        return None
    result = turn.get("result")
    if result not in OUTCOMES or result in {
        "model_reports_done",
        "verified",
        "dry_run",
        "cancelled",
    }:
        return None
    actions = turn.get("actions") or []
    last = actions[-1] if actions else {}
    facts = {"task": turn["request"], "result": feedback(result, actions)}
    if last:
        facts["last input"] = {
            k: last[k]
            for k in (
                "op",
                "key",
                "keys",
                "state",
                "verdict",
                "characters_sent",
                "characters_total",
            )
            if k in last
        }
    if result in (
        "recipient_changed",
        "browser_changed",
        "focus_lost",
        "unfocused",
        "focus_timeout",
        "focus_dashboard",
    ):
        facts["meaning"] = (
            "The keyboard target is the window that receives keystrokes. "
            "Selecting a display controls what NanoMage can see. A window on another display "
            "can still have keyboard focus. Visibility alone does not establish focus."
        )
        facts["next step"] = (
            "Select the intended window under Focus on send, resume the queue if paused, then resend the original request. Resume by itself does not retry a failed action."
        )
    return facts


def feedback(status, actions=()):
    text = OUTCOMES.get(status, "I stopped before confirming the result.")
    if actions:
        action = actions[-1]
        if status == "revision_failed" and action.get("state") == "dispatched":
            name = " + ".join(action.get("keys", ())).upper() or action["op"].replace("_", " ")
            count = sum(
                a.get("state") == "dispatched" and a.get("op") == action["op"] for a in actions
            )
            if count > 1 and action["op"] == "click":
                name = f"{count} clicks"
            return (
                f"I sent {name}, but couldn't verify the result. I stopped because the proposed "
                "revision failed validation. Check the target display before retrying."
            )
        if (
            status in ("recipient_changed", "browser_changed")
            and action.get("reason") in INPUT_ISSUES
        ):
            op = action.get("op")
            control = " + ".join(action.get("keys", ())).upper() if op == "hotkey" else ""
            what = control or {
                "type": "the text",
                "click": "the click",
                "key": "the keystroke",
            }.get(op, "the input")
            return (
                f"I blocked {what}. {INPUT_ISSUES[action['reason']]} "
                "Choose a window on that display under Focus on send, then retry the task."
            )
        if status == "partial" and "characters_sent" in action:
            text = f"I sent {action['characters_sent']} of {action['characters_total']} characters before input stopped. Check the field before continuing."
        if status == "dry_run":
            text = f"My next step would be {action['op'].replace('_',' ')}. Preview sent no input."
    return text
