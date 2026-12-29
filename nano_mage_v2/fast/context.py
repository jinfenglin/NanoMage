"""A tab's recent dialogue. No media, native handles, queue or retry permissions."""

from dataclasses import dataclass
import json

MAX_TURNS = 12
# Keep room for video, the current goal, action evidence and generation. This
# is a serialized text budget, not an estimate of a particular tokenizer.
MAX_BYTES = 3600


@dataclass(eq=False)
class Turn:
    user: str
    answer: str | None = None


class ConversationWindow:
    def __init__(self, pairs=()):
        if not isinstance(pairs, (list, tuple)) or len(pairs) > MAX_TURNS:
            raise ValueError("Invalid conversation history")
        self.turns = []
        for pair in pairs:
            if (
                not isinstance(pair, (list, tuple))
                or len(pair) != 2
                or not all(isinstance(s, str) for s in pair)
            ):
                raise ValueError("Invalid conversation turn")
            self.finish(self.begin(pair[0]), pair[1])

    def begin(self, user):
        # An Ask may finish before the task it refers to. Preserve submission order.
        turn = Turn(user)
        self.turns.append(turn)
        return turn

    def finish(self, turn, answer):
        if turn is None or turn.answer is not None:
            return
        turn.answer = answer
        closed = [t for t in self.turns if t.answer is not None]
        if len(closed) > MAX_TURNS:
            self.turns.remove(closed[0])

    def clear(self):
        self.turns.clear()

    def pairs(self):
        """Return a chronological snapshot. Trim older complete pairs first."""
        result = []
        remaining = MAX_BYTES
        for turn in reversed(self.turns):
            if turn.answer is None:
                continue
            pair = (turn.user, turn.answer)
            while True:
                size = len(json.dumps(pair, ensure_ascii=False).encode("utf-8")) + 2
                if size <= remaining:
                    break
                if result:
                    return result
                # Keep the short half intact when a single reply is very long.
                user, answer = pair
                if len(answer) > len(user):
                    answer = answer[: len(answer) // 2] + "…"
                else:
                    user = user[: len(user) // 2] + "…"
                pair = user, answer
            result.insert(0, pair)
            remaining -= size
        return result
