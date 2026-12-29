"""Optional local SGLang integration test. No screen access or native input."""

import asyncio
import os
from pathlib import Path
import unittest

from PIL import Image, ImageDraw, ImageFont

from fast import FastLoop, MagePolicy
from harness import Target
from streams import VideoClip


class Editor:
    """A disposable text editor that only understands Find and text insertion."""

    target = Target("screen", 1, (0, 0, 768, 432))

    def __init__(self):
        path = Path("/System/Library/Fonts/Supplemental/Arial.ttf")
        self.font = (
            ImageFont.truetype(path, 22) if path.exists() else ImageFont.load_default(size=22)
        )
        self.query = None
        self.actions = []

    def frame(self):
        image = Image.new("RGB", self.target.bounds[2:], "white")
        d = ImageDraw.Draw(image)
        d.rectangle((0, 0, 768, 42), fill="#182444")
        d.text(
            (20, 8),
            "Text Editor       File    Edit    View    Search",
            font=self.font,
            fill="white",
        )
        for i, text in enumerate(
            ("NanoMage test document", "1  Apples", "2  Blueberries", "3  Oranges")
        ):
            d.text((40, 90 + i * 60), text, fill="black", font=self.font)
        if self.query is not None:
            d.rounded_rectangle((277, 51, 762, 144), 9, fill="#d6def1", outline="#979ab1")
            d.text((297, 67), "Find", font=self.font, fill="black")
            d.rectangle((380, 60, 710, 106), fill="white", outline="blue", width=3)
            d.line((388, 68, 388, 99), fill="blue", width=2)
            d.text(
                (404, 69),
                self.query or "Search document",
                font=self.font,
                fill="black" if self.query else "#909090",
            )
            d.text((390, 110), "Match case    Whole words", font=self.font, fill="#555")
        return image

    def bind(self, command):
        return self.target

    def dispatch(self, command, binding, send):
        def commit():
            self.actions.append(command)
            if command.get("keys") == ["cmd", "f"]:
                self.query = ""
            if self.query is not None and command["op"] == "type":
                self.query += command["text"]

        send(commit)

    def close(self):
        pass

    def current(self, target):
        return target == self.target

    async def validate(self, image, action, target):
        if image.tobytes() != self.frame().tobytes():
            raise InterruptedError("Stale view")


@unittest.skipUnless(os.environ.get("NANOMAGE_LIVE") == "1", "requires local Mage-VL")
class FastIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def test_verified_query_requires_matching_selection_before_return(self):
        # The native edit was already confirmed. Present two identical frames
        # so the reviewer has to reason about selection rather than pixel changes.
        policy = MagePolicy()
        font = Editor().font
        for label, expected in (
            ("Google Chrome", "keep"),
            ("Calendar", "uncertain"),
            (None, "uncertain"),
        ):
            image = Image.new("RGB", (768, 432), "#2772a0")
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((115, 120, 645, 173), 12, fill="white")
            draw.text((160, 134), "chrome", font=font, fill="black")
            draw.rounded_rectangle((115, 178, 645, 298), 12, fill="white")
            if label:
                draw.rectangle((126, 190, 625, 232), fill="#245ac7")
                draw.text(
                    (150, 199), label + "                Application", font=font, fill="white"
                )
            else:
                draw.text((160, 215), "Loading...", font=font, fill="black")
            with self.subTest(label=label):
                review = policy.review_edit(
                    VideoClip((image, image.copy()), (0, 0.25)),
                    "open chrome browser",
                    dict(op="type", text="chrome"),
                    [],
                    (dict(op="key", key="return"),),
                    4,
                )
                self.assertEqual(review.status, expected, review.evidence)

    async def test_chrome_launch_after_spotlight_verification(self):
        await self._browser_trial("open chrome browser", 3)

    async def test_browser_launch_with_live_budget_and_pending_recheck(self):
        await self._browser_trial("Open Chrome browser", 6)

    async def test_results_expand_while_the_model_is_reviewing_the_query(self):
        await self._browser_trial("Open Chrome browser", 6, delayed_results=True)

    async def test_loading_then_search_results_before_return(self):
        await self._browser_trial("open chrome browser", 6, loading_results=True)

    async def _browser_trial(
        self, goal, budget, *, delayed_results=False, loading_results=False
    ):
        # Render each state only after the matching input arrives at this in-memory desktop.
        desktop = Editor()
        font = (
            ImageFont.truetype(desktop.font.path, 18)
            if hasattr(desktop.font, "path")
            else desktop.font
        )
        image = Image.new("RGB", (768, 432), "#2772a0")
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 768, 26), fill="white")
        draw.text(
            (18, 2),
            "Finder      File      Edit      View      Go      Window",
            font=font,
            fill="black",
        )
        states = [image.copy()]
        for label in ("Spotlight Search", "Google Chrome"):
            draw.rounded_rectangle((115, 120, 645, 173), 12, fill="white")
            draw.text((160, 134), label, font=font, fill="black")
            if label == "Google Chrome":
                draw.rounded_rectangle((115, 178, 645, 298), 12, fill="white")
                draw.rectangle((126, 190, 625, 232), fill="#245ac7")
                draw.text(
                    (150, 199),
                    "Google Chrome                         Application",
                    font=font,
                    fill="white",
                )
            states.append(image.copy())
        image = Image.new("RGB", (768, 432), "white")
        draw = ImageDraw.Draw(image)
        draw.text(
            (14, 2),
            "Chrome     File    Edit    View    History    Bookmarks",
            font=font,
            fill="black",
        )
        draw.rectangle((0, 32, 768, 100), fill="#d4e2f7")
        draw.text((35, 39), "New Tab", font=font, fill="black")
        draw.text((80, 75), "Search Google or type a URL", font=font, fill="black")
        draw.text((312, 202), "Google", font=font, fill="#4285f4")
        states.append(image)
        if loading_results:
            ready_image = states[2].copy()
            for view in (ready_image, states[2]):
                draw = ImageDraw.Draw(view)
                draw.rounded_rectangle((115, 120, 645, 173), 12, fill="white")
                draw.text((160, 134), "chrome", font=font, fill="black")
            draw = ImageDraw.Draw(states[2])
            draw.arc((600, 130, 628, 158), 0, 270, fill="#245ac7", width=4)
            draw.rounded_rectangle((115, 178, 645, 298), 12, fill="white")
            draw.text((160, 215), "Loading...", font=font, fill="black")
        # Only respond to operations supported by this simulated UI. The
        # policy receives ordinary video, with no access to the fixture's state.
        state = 0
        desktop.frame = lambda: states[state]

        def dispatch(command, binding, send):
            def commit():
                nonlocal state
                desktop.actions.append(command)
                if command.get("keys") == ["cmd", "space"]:
                    state = 1 if state == 0 else 0
                elif state == 1 and command.get("text", "").casefold() in {
                    "chrome",
                    "google chrome",
                }:
                    state = 2
                elif state == 2 and (not loading_results or expanded):
                    x, y = command.get("point", (-1, -1))
                    if command.get("key") == "return" or (
                        command["op"] == "click" and 126 <= x <= 625 and 190 <= y <= 232
                    ):
                        state = 3

            send(commit)

        desktop.dispatch = dispatch
        checks = []
        expanded = False

        async def send(kind, **event):
            nonlocal expanded
            if kind == "clock":
                stamp = event["id"] * 2
                loop.clock(event["id"], stamp)
                for delta in (0.1, 0.4):
                    loop.frame(stamp + delta, desktop.frame())
            elif kind == "check":
                checks.append(event["status"])
                if loading_results and state == 2 and not expanded:
                    states[2] = ready_image
                    expanded = True
                if (
                    delayed_results
                    and state == 2
                    and event["status"] == "progress"
                    and not expanded
                ):
                    # The review used the earlier layout. More results arrived
                    # before the controller could act on that review.
                    expanded = True
                    states[2] = states[2].copy()
                    results = ImageDraw.Draw(states[2])
                    results.rounded_rectangle((115, 270, 645, 360), 10, fill="white")
                    results.text((150, 308), "Other results", font=font, fill="black")
                    loop.frame(loop.frames[-1][0] + 0.2, desktop.frame())

        loop = FastLoop(
            desktop, send, live=True, guard=desktop, max_actions=budget, prefill=False
        )
        self.addCleanup(loop.close)
        loop.command(goal)
        async with asyncio.timeout(100):
            await loop._turn(loop.revision)
        self.assertEqual(state, 3, (desktop.actions, checks))
        self.assertEqual(
            [status for status in checks if status not in ("pending", "uncertain")],
            ["progress"] * (3 if delayed_results else 2) + ["done"],
        )
        self.assertEqual(len(desktop.actions), 3)
        self.assertFalse(loop.queue.waiting)

    async def test_two_steps_with_real_visual_verification(self):
        editor = Editor()
        checks = []
        clock = asyncio.get_running_loop().time
        start = clock()

        async def send(kind, **event):
            if kind == "clock":
                loop.clock(event["id"], clock() - start)
            if kind == "check":
                checks.append(event["status"])

        loop = FastLoop(editor, send, live=True, guard=editor, max_actions=2)

        async def stream():
            while not loop.closed:
                loop.frame(clock() - start, editor.frame())
                await asyncio.sleep(0.24)

        capture = asyncio.create_task(stream())
        try:
            loop.command("Press Command+F to open Find, then type apples")
            async with asyncio.timeout(90):
                await loop._turn(loop.revision)
        finally:
            loop.close()
            await capture
        self.assertEqual(editor.query, "apples", editor.actions)
        self.assertEqual([a["op"] for a in editor.actions], ["hotkey", "type"])
        self.assertEqual(checks, ["progress", "done"])
