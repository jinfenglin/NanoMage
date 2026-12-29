"""Accessibility helpers for matching, restoring and checking macOS input targets."""

import ApplicationServices as ax
import objc

from .verification import TextState


def read_ax(element, attribute):
    if element is not None:
        error, value = ax.AXUIElementCopyAttributeValue(element, attribute, None)
        if not error:
            return value


def ax_bounds(window):
    position = read_ax(window, ax.kAXPositionAttribute)
    size = read_ax(window, ax.kAXSizeAttribute)
    if position is None or size is None:
        return None
    pos_ok, origin = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)
    size_ok, extent = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
    if pos_ok and size_ok:
        return (*origin, *extent)


def same_bounds(left, right):
    return all(abs(a - b) <= 1 for a, b in zip(left, right, strict=True))


def system_text_focus():
    """Resolve the system keyboard focus without reading any field values."""
    try:
        if not ax.AXIsProcessTrusted():
            return None
        system = ax.AXUIElementCreateSystemWide()
        ax.AXUIElementSetMessagingTimeout(system, 0.15)
        field = read_ax(system, ax.kAXFocusedUIElementAttribute)
        if field is None:
            return None
        error, pid = ax.AXUIElementGetPid(field, None)
        if error or not pid:
            return None
        ax.AXUIElementSetMessagingTimeout(field, 0.15)
        role = read_ax(field, ax.kAXRoleAttribute)
        if role not in (ax.kAXTextFieldRole, ax.kAXComboBoxRole, ax.kAXTextAreaRole):
            return None
        if read_ax(field, ax.kAXSubroleAttribute) == ax.kAXSecureTextFieldSubrole:
            raise InterruptedError("secure_field")
        enabled = read_ax(field, ax.kAXEnabledAttribute)
        if enabled is not None and not enabled:
            return None
        window = read_ax(field, ax.kAXWindowAttribute)
        if window is None:
            app = ax.AXUIElementCreateApplication(pid)
            ax.AXUIElementSetMessagingTimeout(app, 0.15)
            window = read_ax(app, ax.kAXFocusedWindowAttribute)
        bounds = ax_bounds(window)
        if not bounds:
            return None
        return pid, bounds, field
    except InterruptedError:
        raise
    except (ImportError, objc.error, OSError, ValueError, TypeError, AttributeError):
        return None


def control_at(owner, point):
    """Identify a clicked field even if it has temporarily lost first responder."""
    if not ax.AXIsProcessTrusted():
        return None
    system = ax.AXUIElementCreateSystemWide()
    ax.AXUIElementSetMessagingTimeout(system, 0.15)
    error, element = ax.AXUIElementCopyElementAtPosition(system, *point, None)
    if error or element is None:
        return None
    error, pid = ax.AXUIElementGetPid(element, None)
    if error or pid != owner.pid:
        return None
    ax.AXUIElementSetMessagingTimeout(element, 0.15)
    if read_ax(element, ax.kAXRoleAttribute) not in (
        ax.kAXTextFieldRole,
        ax.kAXComboBoxRole,
        ax.kAXTextAreaRole,
    ):
        return None
    if read_ax(element, ax.kAXSubroleAttribute) == ax.kAXSecureTextFieldSubrole:
        raise InterruptedError("secure_field")
    enabled = read_ax(element, ax.kAXEnabledAttribute)
    if enabled is not None and not enabled:
        raise InterruptedError("field_disabled")
    bounds = ax_bounds(read_ax(element, ax.kAXWindowAttribute))
    if bounds and same_bounds(bounds, owner.bounds) and contains(element, point):
        return element


def contains(control, point):
    bounds = ax_bounds(control)
    if not bounds:
        return False
    x, y, w, h = bounds
    return x <= point[0] < x + w and y <= point[1] < y + h


def read_text(control):
    if read_ax(control, ax.kAXSubroleAttribute) == ax.kAXSecureTextFieldSubrole:
        raise InterruptedError("secure_field")
    value = read_ax(control, ax.kAXValueAttribute)
    if not isinstance(value, str):
        return None
    selection = read_ax(control, ax.kAXSelectedTextRangeAttribute)
    if selection is not None:
        ok, selection = ax.AXValueGetValue(selection, ax.kAXValueCFRangeType, None)
        if not ok:
            selection = None
    return TextState(str(value), tuple(selection) if selection is not None else None)


def _restorable_window(owner):
    """Resolve a single normal window without dismissing a sheet or dialog."""
    if not ax.AXIsProcessTrusted():
        raise InterruptedError("focus_lost")
    app = ax.AXUIElementCreateApplication(owner.pid)
    ax.AXUIElementSetMessagingTimeout(app, 0.15)
    matches = []
    for win in read_ax(app, ax.kAXWindowsAttribute) or ():
        bounds = ax_bounds(win)
        if bounds and same_bounds(bounds, owner.bounds):
            matches.append(win)
    if len(matches) != 1:
        raise InterruptedError("ambiguous_focus")
    window = matches[0]
    if (
        read_ax(window, ax.kAXMinimizedAttribute)
        or any(
            read_ax(child, ax.kAXRoleAttribute) == ax.kAXSheetRole
            for child in read_ax(window, ax.kAXChildrenAttribute) or ()
        )
        or read_ax(window, ax.kAXModalAttribute)
    ):
        raise InterruptedError("focus_lost")
    return app, window


def raise_window(owner, check):
    """A controller handoff may target another window in the same process."""
    app, window = _restorable_window(owner)
    check()
    if ax.AXUIElementPerformAction(window, ax.kAXRaiseAction):
        raise InterruptedError("Window could not be raised. Focus it manually.")
    # Some applications raise the window without making it the keyboard target.
    if read_ax(app, ax.kAXFocusedWindowAttribute) != window:
        check()
        if ax.AXUIElementSetAttributeValue(window, ax.kAXMainAttribute, True):
            raise InterruptedError("Window could not become active. Focus it manually.")
    if not read_ax(app, ax.kAXFrontmostAttribute):
        if read_ax(app, ax.kAXFocusedWindowAttribute) != window:
            raise InterruptedError("The target app selected a different window.")
        check()
        if ax.AXUIElementSetAttributeValue(app, ax.kAXFrontmostAttribute, True):
            raise InterruptedError("App could not become active. Focus it manually.")


def restore(expected, observed, send):
    """Keep field recovery stricter than the explicit controller handoff."""
    owner = expected.window
    app, window = _restorable_window(owner)

    def apply(element, name):
        if ax.AXUIElementSetAttributeValue(element, name, True):
            raise InterruptedError("focus_lost")

    if observed.window != owner:
        if (
            observed.window.pid == owner.pid
            or read_ax(app, ax.kAXFocusedWindowAttribute) != window
        ):
            raise InterruptedError("focus_lost")
        send(lambda: apply(app, ax.kAXFrontmostAttribute))
    elif expected.control is not None and observed.control is None:
        if read_ax(expected.control, ax.kAXWindowAttribute) != window:
            raise InterruptedError("focus_lost")
        send(lambda: apply(expected.control, ax.kAXFocusedAttribute))
