"""Ephemeral, selection-aware text verification. Never put field values on receipts."""

from dataclasses import dataclass


@dataclass(frozen=True, repr=False)
class TextState:
    value: str
    selection: tuple[int, int] | None  # UTF-16 location and length, as in macOS AX

    def insert(self, text):
        if self.selection is None:
            # An empty field has only one possible insertion position.
            if self.value:
                return None
            start = length = 0
        else:
            start, length = self.selection
        raw = self.value.encode("utf-16-le")
        if min(start, length) < 0 or 2 * (start + length) > len(raw):
            return None
        try:
            left = raw[: 2 * start].decode("utf-16-le")
            right = raw[2 * (start + length) :].decode("utf-16-le")
        except UnicodeError:
            return None
        caret = start + len(text.encode("utf-16-le")) // 2
        return TextState(left + text + right, (caret, 0))
