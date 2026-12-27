"""Small JSON grammars for local greedy generation. Always validate the decoded object too."""

import json
import regex


def choice(values):
    return "(?:" + "|".join(regex.escape(json.dumps(v)) for v in sorted(values)) + ")"


def obj(**fields):
    return (
        r"\{\s*"
        + r"\s*,\s*".join(json.dumps(k) + r"\s*:\s*" + v for k, v in fields.items())
        + r"\s*\}"
    )


def array(item):
    return r"\[\s*" + item + r"(?:\s*,\s*" + item + r"){0,11}\s*\]"


TEXT = r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9A-Fa-f]{4})){1,400}"'
STEP_STATUS = {"achieved", "pending", "failed", "uncertain"}
GOAL_STATUS = {"complete", "incomplete", "uncertain"}
ASSESSMENT = obj(step_status=choice(STEP_STATUS), evidence=TEXT)
CURRENT_STATE = obj(evidence=TEXT, step_status=choice(STEP_STATUS))
GOAL = obj(goal_status=choice(GOAL_STATUS), evidence=TEXT)
REMAINING_GOALS = obj(evidence=TEXT, goal_status=choice(GOAL_STATUS))
COVERAGE = obj(success_criteria=array(TEXT), coverage=choice({"covered", "missing"}))
NOOP = obj(op=choice({"noop"}))
HOTKEY = "(?:" + obj(op=choice({"hotkey"}), keys=array(TEXT)) + "|" + NOOP + ")"
KEY = "(?:" + obj(op=choice({"key"}), key=TEXT) + "|" + NOOP + ")"


def step(allowed):
    return obj(op=choice(allowed), task=TEXT, expected_result=TEXT)


def draft(allowed, *, allow_empty=False, keyboard=()):
    items = array(step(allowed))
    if allow_empty:
        items = r"(?:" + items + r"|\[\s*\])"
    if keyboard:
        # The VLM selects a method before decoding any steps. The general
        # branch supports mixed input and the entire current action vocabulary.
        branches = [
            obj(method=choice({"keyboard"}), steps=array(step(keyboard))),
            obj(method=choice({"general"}), steps=items),
        ]
        return "(?:" + "|".join(branches) + ")"
    return obj(steps=items)


def revision(allowed, pending):
    branches = [
        obj(operation=choice({"ask_user"}), question=TEXT),
        obj(operation=choice({"replan_remaining"}), steps=array(step(allowed))),
    ]
    if pending:
        ids = choice({s["id"] for s in pending})
        branches += [
            obj(
                operation=choice({"insert_after", "insert_before", "replace"}),
                step_id=ids,
                steps=array(step(allowed)),
            ),
            obj(operation=choice({"remove"}), step_id=ids),
        ]
    return "(?:" + "|".join(branches) + ")"


class JsonConstraint:
    """Mask malformed continuations. The runtime uses single-batch greedy decoding."""

    def __init__(self, tokenizer, pattern, prefix_length):
        self.tokenizer = tokenizer
        self.pattern = regex.compile(r"\s*" + pattern + r"\s*")
        self.prefix_length = prefix_length
        # Even very unlikely structural tokens must be reachable when the model
        # tries to copy a different schema. Include standalone ASCII characters.
        self.fallback = sorted(
            {t for n in range(32, 127) for t in tokenizer.encode(chr(n), add_special_tokens=False)}
        )
        self.special = set(tokenizer.all_special_ids)

    def __call__(self, input_ids, scores):
        ids = input_ids[0, self.prefix_length :].tolist()
        text = self.tokenizer.decode(
            ids, skip_special_tokens=False, clean_up_tokenization_spaces=False
        )
        if self.pattern.fullmatch(text):
            selected = self.tokenizer.eos_token_id
        else:
            # Fast path for the usual case. Re-decode the short prefix to handle
            # tokenizers that combine bytes across token boundaries.
            def valid(token):
                if token in self.special:
                    return False
                decoded = self.tokenizer.decode(
                    [*ids, token], skip_special_tokens=False, clean_up_tokenization_spaces=False
                )
                return decoded != text and self.pattern.fullmatch(decoded, partial=True) is not None

            candidates = scores[0].topk(min(48, scores.shape[1])).indices.tolist()
            selected = next((t for t in candidates if valid(t)), None)
            if selected is None:
                acceptable = [t for t in self.fallback if valid(t)]
                if not acceptable:
                    raise ValueError("No valid structured continuation")
                selected = acceptable[scores[0, acceptable].argmax().item()]
        masked = scores.new_full(scores.shape, -float("inf"))
        masked[0, selected] = 0
        return masked
