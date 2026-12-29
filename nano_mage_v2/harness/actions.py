"""Strict, target-relative operations adapted from NanoMage v1."""

import math
import sys

BUTTONS = {"click", "double_click", "right_click", "middle_click"}
DRAW = {"stroke", "circle", "ellipse"}
POINTER = BUTTONS | DRAW | {"move", "drag", "scroll"}
KEYBOARD = {"type", "key", "hotkey"}
OVERLAY = {"pen", "marker", "label", "caption", "clear"}
MODIFIERS = {"cmd", "ctrl", "alt", "shift"}
if sys.platform == "win32":
    MODIFIERS.add("win")
KEYS = set("abcdefghijklmnopqrstuvwxyz0123456789-=[];',./`\\") | {
    "return",
    "tab",
    "escape",
    "backspace",
    "delete",
    "space",
    "left",
    "right",
    "up",
    "down",
    "home",
    "end",
    "pageup",
    "pagedown",
    *(f"f{i}" for i in range(1, 13)),
}

XY = {"x", "y"}
FIELDS = {
    **{op: XY for op in BUTTONS | {"move"}},
    "drag": XY | {"to_x", "to_y"},
    "scroll": XY | {"dx", "dy"},
    "stroke": {"points"},
    "circle": XY | {"radius"},
    "ellipse": XY | {"rx", "ry"},
    "type": {"text"},
    "key": {"key"},
    "hotkey": {"keys"},
    "pen": {"points"},
    "marker": {"points"},
    "label": XY | {"text"},
    "caption": {"text"},
    "clear": set(),
}


def canonical(action):
    if not isinstance(action, dict) or not isinstance(action.get("op"), str):
        raise ValueError("Expected an action object")
    a = action.copy()
    op = a["op"]
    if op == "scroll" and ("dx" in a or "dy" in a):
        a.setdefault("dx", 0)
        a.setdefault("dy", 0)
    if op == "press":
        a["op"] = "key"
    if op == "click" and "button" in a:
        button = a.pop("button")
        if button not in ("left", "middle", "right"):
            raise ValueError("Unknown mouse button")
        if button != "left":
            a["op"] = button + "_click"
    if op == "hotkey" and isinstance(a.get("keys"), str):
        a["keys"] = a["keys"].split("+")
    if a["op"] in ("hotkey", "key"):
        keys = a.get("keys") if a["op"] == "hotkey" else [a.get("key")]
        if (
            not isinstance(keys, list)
            or not 1 <= len(keys) <= 5
            or any(not isinstance(k, str) for k in keys)
        ):
            raise ValueError("Expected key names")
        aliases = {
            "command": "cmd",
            "control": "ctrl",
            "option": "alt",
            "enter": "return",
            "esc": "escape",
            "primary": "cmd",
        }
        keys = [aliases.get(k.lower(), k.lower()) for k in keys]
        if a["op"] == "key":
            a["key"] = keys[0]
        else:
            a["keys"] = keys
    return a


def _fraction(value):
    if type(value) not in (float, int) or not 0 <= value <= 1:
        raise ValueError("Expected a normalized coordinate in [0, 1]")
    return value


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Expected an integer between {low} and {high}")


def _text(value, limit=256):
    if not isinstance(value, str) or not 1 <= len(value) <= limit or not value.isprintable():
        raise ValueError(f"Expected 1–{limit} printable characters")


def resolve(action, bounds):
    a = canonical(action)
    op = a["op"]
    # Keep model plans portable. Resolve the primary modifier at the native boundary.
    if sys.platform == "win32" and op == "hotkey":
        a["keys"] = ["ctrl" if key == "cmd" else key for key in a["keys"]]
    legacy = op == "scroll" and "lines" in a
    fields = {"x", "y", "lines"} if legacy else FIELDS.get(op, set())
    if op not in FIELDS or set(a) != fields | {"op"}:
        raise ValueError("Unknown action or invalid fields")
    left, top, w, h = bounds

    def point(x, y):
        return left + round(_fraction(x) * (w - 1)), top + round(_fraction(y) * (h - 1))

    if "text" in a:
        _text(a["text"])
    if op in KEYBOARD - {"type"}:
        keys = a.get("keys", [a.get("key")])
        if (
            keys[-1] not in KEYS
            or (op == "hotkey" and not keys[:-1])
            or not set(keys[:-1]) <= MODIFIERS
            or len(set(keys)) != len(keys)
        ):
            raise ValueError("Expected modifiers and one supported key")
    if op in {"pen", "marker", "stroke"}:
        pts = a["points"]
        if (
            not isinstance(pts, list)
            or not 2 <= len(pts) <= 64
            or any(not isinstance(p, list) or len(p) != 2 for p in pts)
        ):
            raise ValueError("Expected 2–64 coordinate pairs")
        path = [point(*p) for p in pts]
        return dict(op=op, point=path[0], path=path)
    if "x" not in a:
        return a
    result = dict(op=op, point=point(a["x"], a["y"]))
    if op == "label":
        result["text"] = a["text"]
    if op == "drag":
        result["end"] = point(a["to_x"], a["to_y"])
    if op == "scroll":
        if legacy:
            _integer(a["lines"], -20, 20)
            if not a["lines"]:
                raise ValueError("Specify a nonzero scroll distance")
            result["lines"] = a["lines"]
        else:
            for axis in ("dx", "dy"):
                _integer(a[axis], -20, 20)
            if not a["dx"] and not a["dy"]:
                raise ValueError("Specify a nonzero scroll distance")
            result.update(dx=a["dx"], dy=a["dy"])
    if op in {"circle", "ellipse"}:
        rx, ry = (a["radius"],) * 2 if op == "circle" else (a["rx"], a["ry"])
        if min(w, h) < 2 or not _fraction(rx) or not _fraction(ry):
            raise ValueError("Radius must be positive")
        # A circle uses the shorter side. Ellipse radii are fractions of each axis.
        rx *= min(w - 1, h - 1) if op == "circle" else w - 1
        ry *= min(w - 1, h - 1) if op == "circle" else h - 1
        cx, cy = result["point"]
        path = [
            (
                cx + round(rx * math.cos(i * math.pi / 24)),
                cy + round(ry * math.sin(i * math.pi / 24)),
            )
            for i in range(49)
        ]
        if any(not (left <= x < left + w and top <= y < top + h) for x, y in path):
            raise ValueError("Shape extends outside target")
        result.update(point=path[0], path=path)
    return result


def path_points(command):
    """Interpolate native drag segments while retaining every user-specified vertex."""
    path = command.get("path") or [command["point"], command["end"]]
    for p, q in zip(path, path[1:]):
        steps = 12 if len(path) == 2 else min(8, max(1, round(math.dist(p, q) / 12)))
        for i in range(1, steps + 1):
            yield tuple(round(a + (b - a) * i / steps) for a, b in zip(p, q))
