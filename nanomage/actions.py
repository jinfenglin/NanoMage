"""The action vocabulary shared by the model, CLI, runner and desktop adapters."""

import json
import math
import re
import sys
from urllib.parse import urlsplit

BUTTONS = {"click", "double_click", "right_click", "middle_click"}
DRAW = {"stroke", "circle", "ellipse"}
POINTER = BUTTONS | DRAW | {"move", "mouse_down", "mouse_up", "drag", "scroll"}
KEYBOARD = {"type", "key", "hotkey"}
# Explicit manual GUI commands only. These are never model capabilities.
LAUNCH = {"open_app", "open_url"}
OVERLAY = {"pen", "marker", "label", "caption", "clear"}
MESSAGES = {"ask", "reply"}
CONTROL = {"done", "noop"} | MESSAGES
MODIFIERS = {"cmd", "ctrl", "alt", "shift", "win"}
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
# Names resolve to fixed launch targets. Never evaluate model text as a shell command.
APPS = {
    "chrome": ("Google Chrome", "chrome.exe"),
    "edge": ("Microsoft Edge", "msedge.exe"),
    "firefox": ("Firefox", "firefox.exe"),
    "safari": ("Safari", None),
    "calculator": ("Calculator", "calc.exe"),
    "files": ("Finder", "explorer.exe"),
    "editor": ("TextEdit", "notepad.exe"),
    "notes": ("Notes", "notepad.exe"),
    "paint": ("Freeform", "mspaint.exe"),
    "word": ("Microsoft Word", "winword.exe"),
    "excel": ("Microsoft Excel", "excel.exe"),
    "powerpoint": ("Microsoft PowerPoint", "powerpnt.exe"),
    "vscode": ("Visual Studio Code", "Code.exe"),
}
APP_ALIASES = {
    "google chrome": "chrome",
    "microsoft edge": "edge",
    "finder": "files",
    "explorer": "files",
    "file explorer": "files",
    "textedit": "editor",
    "notepad": "editor",
    "freeform": "paint",
    "visual studio code": "vscode",
    "vs code": "vscode",
}
XY = {"x": 0.5, "y": 0.5}
EXAMPLES = {
    **{op: XY for op in BUTTONS | {"move", "mouse_down", "mouse_up"}},
    "drag": {**XY, "to_x": 0.7, "to_y": 0.6},
    "scroll": {**XY, "dx": 0, "dy": 3},
    "type": {"text": "literal text"},
    "key": {"key": "return"},
    "hotkey": {"keys": ["cmd" if sys.platform == "darwin" else "ctrl", "l"]},
    "wait": {"ms": 500},
    "open_app": {"app": "chrome"},
    "open_url": {"url": "https://example.com"},
    **{op: {"points": [[0.1, 0.2], [0.3, 0.4]]} for op in ("stroke", "pen", "marker")},
    "circle": {**XY, "radius": 0.1},
    "ellipse": {**XY, "rx": 0.2, "ry": 0.1},
    "label": {**XY, "text": "Label"},
    "caption": {"text": "Caption"},
    "clear": {},
    "done": {},
    "noop": {},
    "ask": {"text": "Which item do you mean?"},
    "reply": {"text": "My answer"},
}


def grammar(ops):
    return " ".join(
        json.dumps({"op": op, **EXAMPLES[op]}, separators=(",", ":")) for op in sorted(ops)
    )


def keyboard_reference():
    """Platform vocabulary for the model, independent of the goal or app."""
    if sys.platform == "darwin":
        shortcuts = "Keyboard reference for macOS: Spotlight search is Command+Space, Find is Command+F, switch apps is Command+Tab."
    else:
        shortcuts = "Keyboard reference for Windows: system search is Win+S, Find is Ctrl+F, switch apps is Alt+Tab."
    return (
        shortcuts + " Use hotkey for a shortcut, type for literal text, key for a single keystroke. "
        "Typing only enters text. To open a selected result press Return. "
        "Do not submit anything unless requested. "
        "Include each necessary input as a separate step."
    )


def input_format(ops):
    """Use placeholders instead of demonstrating a particular shortcut or destination."""
    formats = {
        "hotkey": {"keys": ["modifier", "main key"]},
        "key": {"key": "key name"},
        "type": {"text": "text to enter"},
    }
    return " ".join(
        json.dumps({"op": op, **formats.get(op, EXAMPLES[op])}, separators=(",", ":"))
        for op in sorted(ops - LAUNCH)
    )


def prompt_operations(goal, allowed):
    """Shorten the menu for direct operations. Never add a permission or select an action."""
    text = goal.strip().casefold().removeprefix("please ")
    if len(allowed) <= 2 or re.search(r"\b(then|until|after|before|and)\b", text):
        return allowed
    for pattern, ops in (
        (r"scroll", {"scroll"}),
        (r"(?:right|secondary)[ -]?click", {"right_click"}),
        (r"double[ -]?click", {"double_click"}),
        (r"middle[ -]?click", {"middle_click"}),
        (r"click", {"click"}),
        (r"(?:press|hit|hotkey|shortcut)", {"hotkey", "key"}),
        (r"drag", {"drag"}),
        (r"(?:move (?:the )?(?:mouse|pointer|cursor)|hover)", {"move"}),
        (r"(?:type|enter text)", {"click", "type"}),
        (r"(?:draw|sketch)", DRAW | {"pen", "marker"}),
        (r"(?:annotate|highlight|label|mark)", OVERLAY),
        (r"wait", {"wait"}),
    ):
        if re.match(pattern + r"\b", text):
            return ops & allowed
    return allowed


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
    if op == "open_app" and isinstance(a.get("app"), str):
        app = a["app"].casefold()
        a["app"] = APP_ALIASES.get(app, app)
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
            "primary": "cmd" if sys.platform == "darwin" else "ctrl",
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
    legacy = op == "scroll" and "lines" in a
    fields = {"x", "y", "lines"} if legacy else set(EXAMPLES.get(op, {}))
    if op not in EXAMPLES or set(a) != fields | {"op"}:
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
        if ("win" in keys and sys.platform == "darwin") or (
            "cmd" in keys and sys.platform == "win32"
        ):
            raise ValueError("Shortcut is for a different operating system")
    if op == "open_url":
        url = a["url"]
        _text(url, 2048)
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or "\\" in url
            or re.search(r"\s", url)
        ):
            raise ValueError("Expected an HTTP(S) URL without credentials")
        _ = parts.port
    if op == "open_app" and (
        not isinstance(a["app"], str)
        or a["app"] not in APPS
        or not APPS[a["app"]][int(sys.platform == "win32")]
    ):
        raise ValueError("Unsupported app")
    if op == "wait":
        _integer(a["ms"], 1, 5000)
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
        if not _fraction(rx) or not _fraction(ry):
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


def public_action(action):
    public = action.copy()
    for key in ("text", "url"):
        if key in public:
            public["characters"] = len(public.pop(key))
    return public
