"""A window-scoped action interface. A dispatch receipt is not proof of success."""

import threading

from PIL import ImageChops

from .events import Event
from .media import video_event


def _point(action, bounds, prefix=""):
    result = []
    for axis, origin, length in zip(("x", "y"), bounds[:2], bounds[2:]):
        value = action.get(prefix + axis)
        if type(value) not in (float, int) or not 0 <= value <= 1:
            raise ValueError(f"{prefix}{axis} must be a normalized coordinate in [0, 1]")
        result.append(origin + round(value * (length - 1)))
    return tuple(result)


def resolve(action, bounds):
    """Validate a complete proposal and map normalized pixels to logical desktop points."""
    if not isinstance(action, dict):
        raise ValueError("An action must be a JSON object")
    op = action.get("op")
    fields = {
        "move": {"x", "y"},
        "click": {"x", "y"},
        "double_click": {"x", "y"},
        "right_click": {"x", "y"},
        "drag": {"x", "y", "to_x", "to_y"},
        "scroll": {"x", "y", "lines"},
        "type": {"text"},
        "key": {"key"},
    }
    if not isinstance(op, str) or op not in fields or set(action) != fields[op] | {"op"}:
        raise ValueError("Unknown action or invalid fields")
    if op == "type":
        text = action["text"]
        if not isinstance(text, str) or not 1 <= len(text) <= 256 or not text.isprintable():
            raise ValueError("Expected 1–256 printable characters")
        return dict(action)
    if op == "key":
        if action["key"] not in (
            "return",
            "tab",
            "escape",
            "backspace",
            "space",
            "left",
            "right",
            "up",
            "down",
        ):
            raise ValueError("Unsupported key")
        return dict(action)
    command = dict(op=op, point=_point(action, bounds))
    if op == "drag":
        command["end"] = _point(action, bounds, "to_")
    if op == "scroll":
        lines = action["lines"]
        if type(lines) is not int or not 1 <= abs(lines) <= 20:
            raise ValueError("Expected a signed scroll count of 1–20 lines")
        command["lines"] = lines
    return command


class Desktop:
    """Single consumer for actions. interrupt() may be called from the input thread."""

    def __init__(self, window, timeline, *, execute=False, guard=None):
        self.window = window
        self.timeline = timeline
        self.execute = execute
        self.guard = guard
        self._issued = set()
        self._epoch = 0
        self._lock = threading.Lock()
        self._observation = None

    def interrupt(self):
        with self._lock:
            self._epoch += 1
            event = Event("interrupt", self.timeline.elapsed(), {"epoch": self._epoch})
        return self.timeline.publish(event)

    def observe(self):
        epoch = self._epoch
        t = self.timeline.elapsed()
        image, meta = self.window()
        event = self.timeline.publish(video_event(image, t, epoch=epoch, **meta))
        self._observation = (event, image)
        return event

    def perform(self, action_id, frame, action, *, model=None):
        if not isinstance(action_id, str) or not action_id:
            raise ValueError("Provide a nonempty action ID")
        if self._observation is None or frame is not self._observation[0]:
            raise ValueError("Observe the target window before acting")
        command = resolve(action, frame.meta["bounds"])
        base = {"action_id": action_id, "frame": frame.seq, "epoch": frame.meta["epoch"]}
        if model:
            base["model"] = model
        self.timeline.publish(
            Event("proposal", self.timeline.elapsed(), {**base, "action": action})
        )

        def receipt(status):
            return self.timeline.publish(
                Event("receipt", self.timeline.elapsed(), {**base, "status": status})
            )

        if action_id in self._issued:
            return receipt("duplicate")
        self._issued.add(action_id)
        if frame.meta["epoch"] != self._epoch:
            return receipt("interrupted")
        if not self.execute:
            base["resolved"] = command
            return receipt("dry_run")

        previous = self._observation[1]
        self._observation = None  # Never reuse a frame after an attempted dispatch.
        try:
            image, meta = self.window()
        except Exception:
            receipt("capture_failed")
            raise
        if any(meta[k] != frame.meta[k] for k in ("window_id", "pid", "bounds")):
            return receipt("window_changed")
        if image.size != previous.size or ImageChops.difference(previous, image).getbbox():
            return receipt("screen_changed")
        if not self.window.focused():
            return receipt("unfocused")

        # Serialize each native event with interruption. Always release held buttons/keys.
        posted = False

        def send(post, *, release=False):
            nonlocal posted
            if not release and self.guard:
                self.guard()
            with self._lock:
                if not release and self._epoch != base["epoch"]:
                    raise InterruptedError()
                post()
                posted = True

        try:
            self.window.dispatch(command, send)
        except InterruptedError:
            return receipt("partial" if posted else "interrupted")
        except Exception:
            receipt("unknown")
            raise
        return receipt("dispatched")
