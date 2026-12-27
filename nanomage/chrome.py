"""Locate small Chrome controls in the original capture before reducing the whole window."""

import re

import numpy as np
from PIL import Image, ImageDraw


def has_focus_ring(toolbar):
    """Require two thin, contrasting borders around the field on an unchanged toolbar."""
    if toolbar.height < 90 or toolbar.width < 400:
        return False
    strip = toolbar.crop((toolbar.width // 3, 0, 2 * toolbar.width // 3, toolbar.height))
    rows = np.median(np.asarray(strip.resize((240, 180))), axis=1)
    lines = []
    for y in range(42, 105):
        outside, inside = rows[y - 4], rows[y + 4]
        if (
            abs(rows[y] - outside).max() > 42
            and abs(rows[y] - inside).max() > 42
            and abs(outside - inside).max() < 25
        ):
            lines.append(y)
    return any(
        24 <= bottom - top <= 43 and abs(rows[top] - rows[bottom]).max() < 28
        for top in lines
        if top <= 66
        for bottom in lines
    )


def _address_center(image):
    """Find a single inset address field below the tab strip, in logical points."""
    if image.width < 640 or image.height < 120:
        return None
    # Look for two long opposite edges. Exclude the left navigation controls,
    # both to avoid clicking them and to reject full-width page dividers.
    rows = np.asarray(image.crop((0, 0, image.width, 115)), dtype=np.int16)
    x = image.width // 2
    band = rows[:, x - 105 : x + 105]
    delta = np.diff(band, axis=0)
    strength = np.median(abs(delta).max(axis=2), axis=1)
    edges = np.flatnonzero(strength >= 6) + 1
    candidates = []
    for top in edges:
        if not 42 <= top <= 66:
            continue
        for bottom in edges:
            if not 24 <= bottom - top <= 43:
                continue
            if np.median(abs(band[top - 3] - band[bottom + 3])) > 5:
                continue
            if np.median(abs(band[top + 4] - band[bottom - 4])) > 5:
                continue
            if any(
                np.median(abs(rows[y, :80] - rows[y - 1, :80]).max(axis=1)) >= 5
                for y in (top, bottom)
            ):
                continue
            # Require an inset fill or focus outline against the surroundings.
            if np.median(abs(band[top : top + 3] - band[top - 3]).max(axis=(0, 2))) < 6:
                continue
            candidates.append(int((top + bottom) // 2))
    if not candidates or max(candidates) - min(candidates) > 3:
        return None
    return x, round(sum(candidates) / len(candidates))


def address_candidate(clip, browser):
    """Return a proposed point and marked video for a second, explicit VLM decision."""
    left, top, width, height = clip.last.meta["bounds"]
    x, y, w, h = browser.bounds
    if not browser.matches(clip.last.meta) or w < 640 or h < 300:
        return None
    size = min(w, max(950, round(0.32 * w))), min(h, 430)
    images = []
    for event in clip.events:
        im = event.image()
        sx, sy = im.width / width, im.height / height
        region = (
            round((x - left) * sx),
            round((y - top) * sy),
            round((x - left + size[0]) * sx),
            round((y - top + size[1]) * sy),
        )
        images.append(im.crop(region).resize(size))
    point = _address_center(images[-1])
    if not point or _address_center(images[-2]) != point:
        return None
    cx, cy = point
    for im in images:
        ImageDraw.Draw(im).ellipse((cx - 9, cy - 9, cx + 9, cy + 9), outline="red", width=4)
    return (
        dict(op="click", x=(x - left + cx) / (width - 1), y=(y - top + cy) / (height - 1)),
        images,
    )


def intent(meta, goal):
    """Only handle explicit, single-action requests in a selected Chrome window."""
    if meta.get("source") != "window" or meta.get("app") != "Google Chrome":
        return None
    text = " ".join(goal.casefold().split()).strip(" .!")
    text = (
        text.removeprefix("please ").removesuffix(" in that window").removesuffix(" in this window")
    )
    if re.fullmatch(
        r"(?:(?:open|create|start) )?(?:a )?new (?:chrome )?tab(?: in (?:chrome|the browser))?",
        text,
    ):
        return "new_tab"
    if re.fullmatch(
        r"(?:(?:open|create|start) )?(?:a )?new (?:gemini (?:chat|conversation)|"
        r"(?:chat|conversation) (?:in|on|for|with) (?:google )?gemini)",
        text,
    ):
        return "gemini_chat"
    return None


def _tab_button(strip):
    """Find one isolated, axis-aligned plus in the tab strip, excluding × and favicons."""
    gray = np.asarray(strip.convert("L"), dtype=np.int16)
    # Chrome's plus is ~10 logical points wide. Test both dark and light themes.
    patches = np.lib.stride_tricks.sliding_window_view(gray, (17, 17))
    center = patches[:, :, 8, 8]
    background = patches[:, :, 0, 0]
    rows, cols = np.nonzero(abs(center - background) >= 75)
    outside = abs(np.arange(17) - 8) > 2
    corners = outside[:, None] & outside[None, :]
    found = []
    for row, col in zip(rows, cols):
        # Exclude the window management buttons and the edges of the tab strip.
        x, y = int(col) + 8, int(row) + 8
        if x < 90 or not 13 <= y <= 28:
            continue
        tile = patches[row, col]
        delta = abs(tile - background[row, col])
        if max(delta[0].max(), delta[-1].max(), delta[:, 0].max(), delta[:, -1].max()) > 30:
            continue
        mask = delta > 52
        # An unbroken horizontal and vertical stroke, with four clear quadrants.
        if not (mask[8, 5:12].all() and mask[5:12, 8].all()):
            continue
        if not (8 <= mask[8].sum() <= 14 and 8 <= mask[:, 8].sum() <= 14):
            continue
        if mask[corners].any():
            continue
        if found and max(abs(x - found[0][0]), abs(y - found[0][1])) > 3:
            return None
        found.append((x, y))
    if found:
        return tuple(round(sum(axis) / len(axis)) for axis in zip(*found))


def _rows(sidebar):
    """Separate lines of contrasting text and icons, in logical window coordinates."""
    gray = np.asarray(sidebar.convert("L"))
    ink = np.flatnonzero(np.ptp(gray, axis=1) > 55)
    for run in np.split(ink, np.where(np.diff(ink) > 3)[0] + 1):
        if not 8 <= len(run) <= 24:
            continue
        y = int((run[0] + run[-1]) // 2)
        if y < 14 or y + 14 >= gray.shape[0]:
            continue
        columns = np.flatnonzero(np.ptp(gray[y - 11 : y + 12], axis=0) > 45)
        if columns.size:
            yield y, np.split(columns, np.where(np.diff(columns) > 5)[0] + 1)


def _new_chat(sidebar, read_label, stopped):
    header = None
    match = None
    for y, groups in _rows(sidebar):
        if stopped():
            return None
        left = int(groups[0][0])
        if header is None:
            if not (80 <= y <= 195 and left < 40 and 35 <= groups[-1][-1] - left <= 105):
                continue
            if read_label((0, y - 14, 155, y + 14)).casefold() == "gemini":
                header = y
            continue
        if y - header > 145:
            break
        # The expanded sidebar has an icon, a gap and a label on the same row.
        if len(groups) < 2 or left > 35 or not 35 <= groups[1][0] <= 85:
            continue
        x = int(groups[1][0])
        if read_label((x - 10, y - 13, min(sidebar.width, x + 133), y + 13)).casefold() in {
            "new chat",
            "new conversation",
            "发起新对话",
            "新对话",
            "發起新對話",
            "新對話",
        }:
            if match is not None:
                return None
            match = (x + int(groups[-1][-1])) // 2, y
    return match


def locate(frame, control, read_label, stopped, *, clip=None):
    _, _, width, height = frame.meta["bounds"]
    if width < 350 or height < 250:
        return None
    image = frame.image()

    def crop(w, h):
        return image.crop(
            (0, 0, round(w * image.width / width), round(h * image.height / height))
        ).resize((w, h), Image.Resampling.LANCZOS)

    if control == "new_tab":
        point = _tab_button(crop(width, 40))
    elif control == "gemini_chat":
        sidebar = crop(190, min(height, 350))

        def label(box):
            if clip is None:
                return read_label(sidebar.crop(box))
            crops = []
            for event in clip.events:
                im = event.image()
                area = tuple(
                    round(v * (im.width / width if i % 2 == 0 else im.height / height))
                    for i, v in enumerate(box)
                )
                crops.append(im.crop(area).resize((box[2] - box[0], box[3] - box[1])))
            return read_label(clip, crops)

        point = _new_chat(sidebar, label, stopped)
    else:
        return None
    if point is not None:
        return dict(op="click", x=point[0] / (width - 1), y=point[1] / (height - 1))
