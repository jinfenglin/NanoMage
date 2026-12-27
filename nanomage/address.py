"""Scope a browser address-bar action to a literal user request and one window."""

import re
from dataclasses import dataclass


def address_text(goal):
    """Extract the literal from a standalone command. Never use text from the model."""
    if not goal.isprintable():
        return None
    match = re.fullmatch(
        r"(?:please +)?type +(.+?) +(?:in|into) +(?:the +)?(?:browser(?:'s)? +)?"
        r"(?:url(?: +(?:bar|field))?|address +(?:bar|field)|omnibox)[.!]?",
        goal.strip(),
        re.I,
    )
    if not match:
        return None
    text = match[1]
    if (text[0], text[-1]) in [('"', '"'), ("'", "'"), ("“", "”")]:
        text = text[1:-1]
    elif re.search(r"\bthen\b", text, re.I):
        return None
    return text if text.strip() and len(text) <= 256 else None


@dataclass(frozen=True)
class Browser:
    window_id: int
    pid: int
    bounds: tuple
    title: str

    @property
    def is_dashboard(self):
        return "nanomage · control center" in self.title.casefold()

    def inside(self, bounds):
        x, y, w, h = self.bounds
        left, top, width, height = bounds
        return left <= x and top <= y and x + w <= left + width and y + h <= top + height

    def same_window(self, other):
        return bool(
            other
            and not other.is_dashboard
            and self.window_id == other.window_id
            and self.pid == other.pid
            and self.bounds == other.bounds
        )

    def navigation_result(self, target, front):
        """Read-only after Return. Chrome may put its link status above the page."""
        if self.same_window(front):
            return front
        if not front or front.pid != self.pid or front.title:
            return None
        x, y, w, h = self.bounds
        left, top, width, height = front.bounds
        if not (
            0 < height <= 48
            and 0 < width <= w
            and abs(top + height - (y + h)) <= 4
            and (abs(left - x) <= 4 or abs(left + width - (x + w)) <= 4)
        ):
            return None
        owner = target.browser_at((x + w // 2, y + 10))
        return owner if self.same_window(owner) else None

    def matches(self, meta):
        if self.is_dashboard:
            return False
        if meta["source"] == "window":
            return (
                self.window_id == meta["window_id"]
                and self.pid == meta["pid"]
                and self.bounds == tuple(meta["bounds"])
            )
        return meta["source"] == "screen" and self.inside(meta["bounds"])

    def same_popup(self, current):
        # Chrome grows/shrinks the list as suggestions arrive. The anchor is fixed.
        return bool(
            current
            and not self.title
            and not current.title
            and (self.pid, self.window_id) == (current.pid, current.window_id)
            and self.bounds[:3] == current.bounds[:3]
        )

    def toolbar_visible_above_popup(self, target, front):
        """A geometry check only. It cannot authorize a key press."""
        x, y, w, h = self.bounds
        if not (
            front
            and front.pid == self.pid
            and front.window_id != self.window_id
            and not front.title
            and front.inside(self.bounds)
            # Chrome's transparent popup border can start 25 points below the
            # window origin, above the visible bottom edge of the address bar.
            and y + min(20, h // 3) <= front.bounds[1] < y + min(150, h * 0.6)
            and front.bounds[2] >= 0.5 * w
            and front.bounds[0] <= x + w // 2 < front.bounds[0] + front.bounds[2]
        ):
            return False
        return target.browser_at((x + w // 2, y + 10)) == self

    def toolbar(self, event):
        """Keep the browser toolbar legible on large displays and Retina captures."""
        if not self.matches(event.meta):
            raise ValueError("Browser outside the video target")
        left, top, width, height = event.meta["bounds"]
        x, y, w, h = self.bounds
        image = event.image()
        sx, sy = image.width / width, image.height / height
        region = image.crop(
            (
                round((x - left) * sx),
                round((y - top) * sy),
                round((x - left + w) * sx),
                round((y - top + min(180, h)) * sy),
            )
        )
        region.thumbnail((1800, 240))
        return region

    def page_header(self, event):
        """Retain the address and rendered site header, excluding unrelated tabs and apps."""
        if not self.matches(event.meta):
            raise ValueError("Browser outside the video target")
        left, top, width, height = event.meta["bounds"]
        x, y, w, h = self.bounds
        image = event.image()
        sx, sy = image.width / width, image.height / height
        region = image.crop(
            (
                round((x - left) * sx),
                round((y - top + min(40, h // 5)) * sy),
                round((x - left + min(w, 1024)) * sx),
                round((y - top + min(h, 440)) * sy),
            )
        )
        region.thumbnail((1024, 440))
        return region
