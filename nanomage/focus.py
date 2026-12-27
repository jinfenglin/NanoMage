"""Bounded recovery between decisions. Never redirect an in-flight native action."""

import time


class FocusRecovery:
    def __init__(self, target, owner, screen):
        self.target = target
        self.owner = owner
        self.screen = screen
        self.stamp = target.input_stamp()
        self.raised = False
        self.dismissed = False
        self.resumed = False
        self.expect_suggestions = False
        self.text = None
        self.title_transition = False

    def dispatched(self, browser, action, *, title_transition=False):
        self.resumed = False
        self.title_transition = title_transition
        if browser:
            self.owner = browser
        self.expect_suggestions = (
            action["op"] == "type"
            or action.get("keys") in (["cmd", "l"], ["ctrl", "l"])
            or (browser is not None and action["op"] == "click")
        )
        self.text = action.get("text")
        self.dismissed = False

    def check_activity(self):
        if self.stamp is None or self.target.input_stamp() != self.stamp:
            raise InterruptedError("user_intervened")

    def check(self, check_stop):
        """Return a recovery event only after the original window is confirmed."""
        target, owner = self.target, self.owner
        if self.resumed:
            self.check_activity()
        if self.screen:
            if not target.focused() or (owner and not owner.inside(target.bounds)):
                raise InterruptedError("display_changed")
            if owner is None:
                return  # Unpinned screen goals can intentionally switch apps.
        elif target.focused():
            return
        front = target.front_window()
        if self.title_transition and owner.same_window(front) and target.focused():
            return  # Re-pin the new title only after collecting post-action video.
        if front == owner and (self.screen or target.focused()):
            return

        def guard():
            check_stop()
            self.check_activity()
            if self.screen and not target.focused():
                raise InterruptedError("display_changed")

        guard()
        failure = "browser_changed" if self.screen else "focus_lost"
        if front is None:
            # Window-server and application activation can briefly disagree.
            until = time.monotonic() + 0.15
            while front is None and time.monotonic() < until:
                time.sleep(0.02)
                guard()
                front = target.front_window()
            if front == owner and target.focused():
                self.resumed = True
                return "Window focus returned"
        if owner.is_dashboard or not front or front == owner:
            raise InterruptedError(failure)
        if front.pid == owner.pid:
            if (
                self.dismissed
                or not self.expect_suggestions
                or not hasattr(target, "dismiss_address_popup")
                or not owner.toolbar_visible_above_popup(target, front)
            ):
                raise InterruptedError(failure)
            self.dismissed = True
            if not target.dismiss_address_popup(owner, front, self.text, guard):
                raise InterruptedError(failure)
            event = "Dismissed address suggestions"
        else:
            if self.raised or not hasattr(target, "request_focus"):
                raise InterruptedError(failure)
            self.raised = True
            if not target.request_focus(owner, front, guard=guard):
                raise InterruptedError(failure)
            event = "Restored window focus"

        # OS acceptance is asynchronous. Never chase a third window or repeat Escape.
        deadline = time.monotonic() + 0.8
        while True:
            guard()
            current = target.front_window()
            if current == owner and target.focused():
                guard()
                self.resumed = True
                return event
            if time.monotonic() >= deadline or (
                current not in (None, owner, front) and not front.same_popup(current)
            ):
                raise InterruptedError(failure)
            time.sleep(0.02)
