"""Scoped desktop input. A dispatch receipt is not proof of success."""

import threading
import time

from PIL import ImageChops

from .actions import CONTROL, KEYBOARD, LAUNCH, OVERLAY, POINTER, resolve
from .events import Event
from .overlay import Overlay
from .media import video_event


class ScreenTarget:
    """Pin one display for a session. Foreground application changes are expected."""

    def __init__(self, screen_id, enumerate_screens):
        self.id = screen_id
        self._screens = enumerate_screens
        target = next((s for s in self._screens() if s["id"] == screen_id), None)
        if not target:
            raise ValueError(
                "Display unavailable. Refresh targets or run 'python -m nanomage screens'."
            )
        self.bounds = target["bounds"]
        self.app = target["name"]

    def focused(self):
        return any(s["id"] == self.id and s["bounds"] == self.bounds for s in self._screens())

    def __call__(self):
        if not self.focused():
            raise RuntimeError("Display disconnected or moved. Choose the display again.")
        image = self.capture()
        if not self.focused():
            raise RuntimeError("Display changed during capture")
        return image, dict(source="screen", screen_id=self.id, bounds=self.bounds, app=self.app)

    def check_point(self, command):
        if command["op"] not in POINTER:
            raise ValueError("Expected a pointer operation")
        left, top, width, height = self.bounds
        if not self.focused():
            raise InterruptedError("Display changed")
        for x, y in (
            command["point"],
            command.get("end", command["point"]),
            *command.get("path", ()),
        ):
            if not (left <= x < left + width and top <= y < top + height):
                raise InterruptedError("Point outside the selected display")


def same_target(a, b):
    return all(a.get(k) == b.get(k) for k in ("source", "window_id", "pid", "screen_id", "bounds"))


def possible_caret(previous, current, bounds):
    """A narrow vertical change can justify waiting for an exact match, never input."""
    if previous.size != current.size:
        return False
    box = ImageChops.difference(previous, current).getbbox()
    if not box:
        return False
    x, y, right, bottom = box
    scale = current.width / bounds[2]
    return right - x <= 2 * scale and 6 * scale <= bottom - y <= 36 * scale


def _fresh(previous, current, meta, command, *, browser=None):
    if current.size != previous.size:
        return False
    diff = ImageChops.difference(previous, current)
    if meta["source"] != "screen":
        return diff.getbbox() is None
    if browser is not None and command["op"] in KEYBOARD:
        # The keyboard recipient has been pinned and rechecked. A Dock animation
        # or another window outside that browser cannot change its input target.
        if not browser.matches(meta):
            return False
        left, top, width, height = meta["bounds"]
        sx, sy = current.width / width, current.height / height
        x, y, w, h = browser.bounds
        diff = diff.crop(
            (
                round((x - left) * sx),
                round((y - top) * sy),
                round((x + w - left) * sx),
                round((y + h - top) * sy),
            )
        )
    # Allow incidental changes such as the menu bar clock away from the target.
    # Require exact local agreement and reject broad changes anywhere else.
    points = command.get("path") or [command[k] for k in ("point", "end") if k in command]
    for x, y in points:
        left, top, w, h = meta["bounds"]
        px, py = round((x - left) * current.width / w), round((y - top) * current.height / h)
        r = max(32, round(40 * current.width / w))
        if diff.crop((px - r, py - r, px + r + 1, py + r + 1)).getbbox():
            return False
    return (
        diff.convert("L").resize((160, 90)).point(lambda x: 255 if x > 10 else 0).histogram()[255]
        < 24
    )


class Desktop:
    """Single consumer for actions. interrupt() may be called from the input thread."""

    def __init__(
        self,
        window,
        timeline,
        *,
        execute=False,
        guard=None,
        allow_keyboard=False,
        allow_launch=False,
    ):
        self.window = window
        self.timeline = timeline
        self.execute = execute
        self.guard = guard
        self.allow_keyboard = allow_keyboard
        self.allow_launch = allow_launch
        self.overlay = None
        self.held = False
        self.recipient = None
        self._system_from = None
        self._text_control = None
        self._issued = set()
        self._epoch = 0
        self._lock = threading.Lock()
        self._observation = None

    def close(self):
        if self.held:
            self.window.release_mouse()
            self.held = False
        if self.overlay:
            self.overlay.close()
            self.overlay = None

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
        self.bind(event, image)
        return event

    def bind(self, event, image):
        """Pin the final raw frame of the clip that grounded this exact decision."""
        self._observation = (event, image)
        self._text_control = None
        if self.execute and self.allow_keyboard and event.meta["source"] == "screen":
            self.recipient = self.window.front_window()
            if self.recipient and self._system_from and hasattr(self.window, "focused_text_control"):
                self._text_control = self.window.focused_text_control(self.recipient)
        self._observed_epoch = event.meta.get("epoch", self._epoch)

    def text_focus_issue(self, *, recheck=False):
        """A system shortcut can be swallowed while the original app remains active."""
        if not self._system_from:
            return None
        current = self.recipient
        if not current or (current.pid, current.window_id) == self._system_from:
            return "focus_not_transferred"
        if hasattr(self.window, "focused_text_control"):
            if self._text_control is None:
                return "text_focus_unconfirmed"
            if recheck and self.window.focused_text_control(current) != self._text_control:
                return "text_control_changed"
        return None

    def perform(
        self,
        action_id,
        frame,
        action,
        *,
        model=None,
        refresh=None,
        browser=None,
        focus_check=None,
        current=None,
        message_pending=None,
    ):
        if not isinstance(action_id, str) or not action_id:
            raise ValueError("Provide a nonempty action ID")
        if self._observation is None or frame is not self._observation[0]:
            raise ValueError("Observe the target window before acting")
        command = resolve(action, frame.meta["bounds"])
        op = command["op"]
        screen = frame.meta["source"] == "screen"
        keyboard = op in KEYBOARD
        if keyboard and screen and not self.allow_keyboard:
            raise ValueError("Display keyboard input requires explicit authorization")
        # The control panel holds focus after a typed submission. Only an OS
        # shortcut can be sent from there, never text or an app shortcut.
        system_candidate = (
            screen
            and browser is None
            and op == "hotkey"
            and self.recipient is not None
            and self.recipient.is_dashboard
            and hasattr(self.window, "system_shortcut")
        )
        if (
            op in CONTROL
            or (op in LAUNCH and (model is not None or not self.allow_launch))
            or (op in LAUNCH | OVERLAY and not screen)
        ):
            raise ValueError("Action unavailable for this target")
        if (op == "mouse_up" and not self.held) or (self.held and op not in {"move", "mouse_up"}):
            raise ValueError("Invalid mouse button sequence")
        if keyboard and browser and not browser.matches(frame.meta):
            raise ValueError("Browser outside the selected target")
        base = {"action_id": action_id, "frame": frame.seq, "epoch": self._observed_epoch}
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
        if self._observed_epoch != self._epoch:
            return receipt("interrupted")
        if current and not current():
            return receipt("plan_changed")
        if not self.execute:
            base["resolved"] = command
            return receipt("dry_run")

        previous = self._observation[1]
        self._observation = None  # Never reuse a frame after an attempted dispatch.
        try:
            image, meta = refresh() if refresh else self.window()
        except Exception:
            receipt("capture_failed")
            raise
        if not same_target(meta, frame.meta):
            return receipt("window_changed")
        if not self.window.focused():
            return receipt("unfocused")

        # The dashboard exception only changes which shortcuts are permitted.
        # Registered shortcuts can also start in an ordinary foreground app.
        registered = system_candidate or (
            screen and op == "hotkey" and hasattr(self.window, "system_shortcut")
            and self.window.system_shortcut(command["keys"]) is True
        )

        def recipient_issue():
            if focus_check is not None and not focus_check():
                return "starting_window_changed"
            if not keyboard:
                return None
            if browser is not None:
                expected, current = browser, self.window.front_browser()
            elif screen:
                expected, current = self.recipient, self.window.front_window()
            else:
                return None
            if expected is None:
                return "no_foreground_window"
            if expected.is_dashboard and not system_candidate:
                return "dashboard_focused"
            if not system_candidate and not expected.matches(frame.meta):
                return "outside_display"
            if current is None or current.pid != expected.pid:
                return "focus_lost"
            if current.window_id != expected.window_id:
                return "front_window_changed"
            if current.bounds != expected.bounds:
                return "bounds_changed"
            if current.title != expected.title:
                return "title_changed"
            if registered:
                if system_candidate and self.window.front_browser() != expected:
                    return "dashboard_focused"
                if self.window.system_shortcut(command["keys"]) is not True:
                    return "shortcut_unavailable"
            if screen and op == "type":
                return self.text_focus_issue(recheck=True)
            return None

        if issue := recipient_issue():
            base["reason"] = issue
            return receipt("browser_changed" if browser else "recipient_changed")
        if registered:
            command["system_shortcut"] = True
            base["scope"] = "system"
        elif keyboard and screen:
            target = browser or self.recipient
            base["recipient_pid"] = target.pid
            base["recipient_window"] = target.window_id
            if hasattr(self.window, "recipient_name"):
                name = self.window.recipient_name(target)
                if isinstance(name, str) and name:
                    base["recipient_app"] = name
        if op != "wait" and not _fresh(
            previous,
            image,
            meta,
            command,
            browser=None if system_candidate else browser or self.recipient,
        ):
            return receipt("screen_changed")

        # Serialize each native event with interruption. Always release held buttons/keys.
        posted = False
        sent = 0
        verify_text = (
            op == "type"
            and self._text_control is not None
            and hasattr(self.window, "check_typed_text")
        )

        def send(post, *, release=False):
            nonlocal posted, sent
            if not release and message_pending and message_pending():
                raise InterruptedError("interrupted" if posted else "plan_changed")
            if not release and self.guard:
                self.guard()
            with self._lock:
                if not release and self._epoch != base["epoch"]:
                    raise InterruptedError("interrupted")
                if not release and (issue := recipient_issue()):
                    raise InterruptedError(issue)
                if not release and not posted and current and not current():
                    raise InterruptedError("plan_changed")
                # A text key-down commit reports submitted code points. Actual
                # field contents still require verification from video.
                count = post()
                posted = True
                if op == "type" and not release and type(count) is int:
                    sent += count
                    base.update(characters_sent=sent, characters_total=len(command["text"]))

        try:
            if op == "wait":
                until = time.monotonic() + command["ms"] / 1000
                while (remaining := until - time.monotonic()) > 0:
                    if message_pending and message_pending():
                        return receipt("plan_changed")
                    if self.guard:
                        self.guard()
                    if self._epoch != base["epoch"]:
                        raise InterruptedError()
                    time.sleep(min(0.04, remaining))
            elif op in OVERLAY:
                if self.overlay is None:
                    self.overlay = Overlay(frame.meta["bounds"])
                send(lambda: self.overlay.show(command))
            elif op in LAUNCH:
                send(lambda: self.window.launch(command))
            else:
                if keyboard and screen and not registered:
                    command["pid"] = (browser or self.recipient).pid
                if op == "mouse_down":
                    self.held = True
                if verify_text:
                    start = self.window.insertion_start(self._text_control)
                self.window.dispatch(command, send)
                if verify_text:
                    base["field_check"] = self.window.check_typed_text(
                        target, self._text_control, start, command["text"]
                    )
                if op == "mouse_up":
                    self.held = False
        except InterruptedError as error:
            reason = str(error)
            if reason == "plan_changed" and not posted:
                return receipt(reason)
            base["reason"] = (
                reason
                if reason
                in {
                    "escape_pressed",
                    "modifier_held",
                    "interrupted",
                    "timeout",
                    "hold_timeout",
                    "focus_lost",
                    "front_window_changed",
                    "title_changed",
                    "bounds_changed",
                    "recipient_changed",
                    "starting_window_changed",
                    "no_foreground_window",
                    "dashboard_focused",
                    "outside_display",
                    "shortcut_unavailable",
                    "focus_not_transferred",
                    "text_focus_unconfirmed",
                    "text_control_changed",
                    "display_changed",
                }
                else "native_interrupted"
            )
            return receipt("partial" if posted else "interrupted")
        except Exception:
            receipt("unknown")
            raise
        if registered:
            target = browser or self.recipient
            self._system_from = (target.pid, target.window_id)
        elif op in KEYBOARD or op in {"click", "double_click", "right_click", "middle_click"}:
            self._system_from = None
        return receipt("dispatched")
