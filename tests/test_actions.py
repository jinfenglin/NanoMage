"""Exercise the shared action schema and both adapters with no OS input."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from nanomage import windows
from nanomage.actions import EXAMPLES, KEYS, canonical, path_points, resolve
from nanomage.address import Browser
from nanomage.dashboard import Dashboard
from nanomage.desktop import Desktop, ScreenTarget
from nanomage.events import Event, Timeline
from nanomage.history import History
from nanomage.mage import parse_action
from nanomage.overlay import Overlay
from nanomage.queue_state import CommandQueue
from nanomage.runner import run_loop

BOUNDS = (-800, 30, 800, 500)
POINT = dict(x=0.3, y=0.4)


class SchemaTests(unittest.TestCase):
    def test_every_prompt_example_is_valid(self):
        for op, args in EXAMPLES.items():
            with self.subTest(op=op):
                action = parse_action(json.dumps(dict(op=op, **args)))
                self.assertEqual(resolve(action, BOUNDS)["op"], op)
                with self.assertRaises(ValueError):
                    resolve(dict(action, extra=True), BOUNDS)

    def test_shapes_and_aliases(self):
        self.assertEqual(parse_action('{"op":"scroll","x":0.5,"y":0.5,"dy":3}')["dx"], 0)
        self.assertEqual(resolve(dict(op="scroll", dx=-1, **POINT), BOUNDS)["dy"], 0)
        self.assertEqual(
            canonical(dict(op="click", button="middle", **POINT))["op"], "middle_click"
        )
        self.assertEqual(canonical(dict(op="press", key="Enter")), dict(op="key", key="return"))
        self.assertEqual(
            resolve(dict(op="hotkey", keys="CTRL+Shift+A"), BOUNDS)["keys"], ["ctrl", "shift", "a"]
        )
        for op in ("stroke", "circle", "ellipse", "drag"):
            cmd = resolve(dict(op=op, **EXAMPLES[op]), BOUNDS)
            points = list(path_points(cmd))
            self.assertTrue(points)
            self.assertTrue(all(-800 <= x < 0 and 30 <= y < 530 for x, y in points))
            if op in ("circle", "ellipse"):
                self.assertEqual(points[-1], cmd["point"])

    def test_invalid_commands(self):
        for bad in [
            dict(op="hotkey", keys=["shift", "cmd"]),
            dict(op="hotkey", keys=["ctrl", "ctrl", "a"]),
            dict(op="hotkey", keys=["x", "a"]),
            dict(op="hotkey", keys=["l"]),
            dict(op="wait", ms=True),
            dict(op="wait", ms=5001),
            dict(op="open_url", url="file:///tmp/test"),
            dict(op="open_url", url="https://u:p@example.org"),
            dict(op="open_url", url="https://localhost:999999/"),
            dict(op="open_app", app="chrome; rm"),
            dict(op="open_app", app="/bin/sh"),
            dict(op="pen", points=[[0.3, 0.4], [0.1, -1]]),
            dict(op="stroke", points=[[1, 1]]),
            dict(op="circle", radius=0.3, x=0.01, y=0.4),
            dict(op="scroll", dx=0, dy=0, **POINT),
            dict(op="scroll", dx=1, dy=False, **POINT),
            dict(op="type", text="Hi\n"),
            dict(op="key", key="cmd+v"),
            dict(op="hotkey", keys=[None]),
            dict(op="shell", text="anything"),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_action(json.dumps(bad))

    def test_render_and_clear_overlay(self):
        canvas = Overlay(BOUNDS)
        for op in ("pen", "marker", "label", "caption"):
            canvas.draw(resolve(dict(op=op, **EXAMPLES[op]), BOUNDS))
            self.assertIsNotNone(canvas.image.getbbox())
            canvas.draw(dict(op="clear"))
            self.assertIsNone(canvas.image.getbbox())

    def test_settings_and_public_feedback(self):
        session = Mock()
        panel = Dashboard(session)
        for target, execute, keyboard in [
            ("screen:4", True, True),
            (267, True, True),
            ("demo", True, False),
            ("screen:4", False, False),
        ]:
            panel.command(
                "start",
                dict(
                    target=target,
                    execute=execute,
                    steps=3,
                    allow_keyboard=True,
                    allow_address=True,
                    allow_launch=True,
                ),
            )
            args = session.start_background.call_args.args[0]
            self.assertEqual("--allow-keyboard" in args, keyboard)
            self.assertNotIn("--allow-launch", args)
            self.assertNotIn("--allow-address", args)
        with tempfile.TemporaryDirectory() as tmp:
            queue = CommandQueue(Path(tmp) / "queue")
            queue.create()
            job = queue.submit("Open")
            for kind, details in (
                ("proposal", dict(action={"op": "open_url", "url": "https://private.test"})),
                ("receipt", dict(status="dispatched")),
                ("verification", dict(verdict="uncertain")),
            ):
                queue.action(job, Event(kind, 0, dict(action_id="123", **details)))
            item = queue.snapshot()["jobs"][0]["actions"][0]
            self.assertEqual(
                item, dict(id="123", op="open_url", state="dispatched", verdict="uncertain")
            )


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.screen = ScreenTarget(9, lambda: [dict(id=9, bounds=BOUNDS, name="Display")])
        self.active = Browser(222, 30, (-800, 30, 700, 490), "Draft")
        self.screen.front_window = lambda: self.active
        self.screen.release_mouse = Mock()
        self.sent = []
        self.screen.capture = lambda: Image.new("RGB", (80, 50), (70 * len(self.sent), 0, 0))
        self.screen.dispatch = lambda command, send: send(lambda: self.sent.append(command))
        self.screen.launch = self.sent.append
        self.events = []
        self.t = self.enterContext(Timeline(on_event=self.events.append))
        self.model = Mock()
        self.model.summarize.return_value = "Visible"
        self.model.verify_result.return_value = "complete"
        self.history = self.enterContext(History(None, model=self.model, recognize=lambda _: []))

    def run_goal(self, *commands, goal="Do the task", **kwargs):
        self.model.next_action.side_effect = commands
        return run_loop(self.screen, self.t, self.history, goal, execute=True, settle=0, **kwargs)[
            "status"
        ]

    def test_hold_and_release(self):
        down = dict(op="mouse_down", **POINT)
        up = dict(op="mouse_up", x=0.6, y=0.4)
        self.assertEqual(self.run_goal(down, up), "model_reports_done")
        self.assertEqual([cmd["op"] for cmd in self.sent], ["mouse_down", "mouse_up"])
        self.screen.release_mouse.assert_not_called()
        receipts = [e.meta["action_id"] for e in self.events if e.kind == "receipt"]
        checks = [
            e.meta["action_id"]
            for e in self.events
            if e.kind == "verification" and "verdict" in e.meta
        ]
        self.assertEqual(receipts, checks)

    def test_failed_hold_releases(self):
        self.assertEqual(self.run_goal(dict(op="mouse_down", **POINT), dict(op="noop")), "noop")
        self.screen.release_mouse.assert_called_once()

    def test_cancelled_hold_releases(self):
        self.assertEqual(
            self.run_goal(dict(op="mouse_down", **POINT), stop_requested=lambda: bool(self.sent)),
            "interrupted",
        )
        self.screen.release_mouse.assert_called_once()

    def test_default_blocks_keyboard_launch_and_done(self):
        for cmd in (
            dict(op="hotkey", keys=["ctrl", "a"]),
            dict(op="open_app", app="editor"),
            dict(op="type", text="Do"),
        ):
            self.assertEqual(self.run_goal(cmd), "operation_blocked")
        self.assertEqual(self.run_goal(dict(op="done")), "goal_unconfirmed")
        self.assertFalse(self.sent)

    def test_launch_flag_cannot_grant_model_direct_launch(self):
        self.assertEqual(
            self.run_goal(
                dict(op="open_app", app="editor"), goal="Start a text editor", allow_launch=True
            ),
            "operation_blocked",
        )
        self.assertEqual(
            self.run_goal(
                dict(op="open_url", url="https://example.org"),
                goal="Visit example.org",
                allow_launch=True,
            ),
            "operation_blocked",
        )
        self.assertFalse(self.sent)

    def test_direct_launch_requires_manual_action(self):
        d = Desktop(self.screen, self.t, execute=True, allow_launch=True)
        cmd = dict(op="open_app", app="editor")
        with self.assertRaises(ValueError):
            d.perform("1", d.observe(), cmd, model="Mage-VL")
        self.assertFalse(self.sent)
        d.perform("2", d.observe(), cmd)
        self.assertEqual(self.sent, [cmd])

    def test_keyboard_recipient_and_changed_focus(self):
        self.assertEqual(
            self.run_goal(dict(op="key", key="tab"), allow_keyboard=True), "model_reports_done"
        )
        self.assertEqual(self.sent[0]["pid"], 30)

        def change(*args, **kw):
            self.active = Browser(
                self.active.window_id + 1, 30, self.active.bounds, "Another document"
            )
            return dict(op="type", text="text")

        self.assertEqual(
            self.run_goal(change(), goal="type text", allow_keyboard=False), "operation_blocked"
        )
        self.model.next_action.side_effect = change
        result = run_loop(
            self.screen,
            self.t,
            self.history,
            "Type text",
            allow_keyboard=True,
            execute=True,
            settle=0,
        )
        self.assertEqual(result["status"], "recipient_changed")
        self.assertEqual(len(self.sent), 1)

    def test_dashboard_and_off_display_are_blocked(self):
        for recipient in (
            None,
            Browser(4, 5, BOUNDS, "NanoMage · Control center"),
            Browser(4, 5, (5, 5, 400, 300), "Mail"),
        ):
            self.active = recipient
            self.assertEqual(
                self.run_goal(dict(op="key", key="tab"), allow_keyboard=True), "recipient_changed"
            )
        self.assertFalse(self.sent)

    def test_wait_is_interruptible(self):
        count = 0

        def guard():
            nonlocal count
            count += 1
            if count == 2:
                raise InterruptedError()

        d = Desktop(self.screen, self.t, execute=True, guard=guard)
        r = d.perform("w", d.observe(), dict(op="wait", ms=5000))
        self.assertEqual(r.meta["status"], "interrupted")
        self.assertFalse(self.sent)

    def test_keyboard_does_not_retarget_after_changed_frame(self):
        original = self.active

        def change(*args, **kwargs):
            self.active = Browser(99, 23, original.bounds, "Changed")
            self.screen.capture = lambda: Image.new("RGB", (80, 50), "red")
            return dict(op="key", key="tab")

        self.model.next_action.side_effect = change
        result = run_loop(
            self.screen, self.t, self.history, "Press tab", allow_keyboard=True, execute=True
        )
        self.assertEqual(result["status"], "recipient_changed")
        self.model.next_action.assert_called_once()
        self.assertFalse(self.sent)


class AdapterTests(unittest.TestCase):
    def test_windows_buttons_axes_and_hotkey_cleanup(self):
        api = Mock()
        api.GetAsyncKeyState.return_value = 0
        screen = ScreenTarget(4, lambda: [dict(id=4, bounds=BOUNDS, name="Display")])
        screen.release_mouse = lambda: windows.Window.release_mouse(screen)

        def move(x, y):
            def get(p):
                p._obj.x, p._obj.y = x, y
                return 1

            api.GetCursorPos.side_effect = get
            return 1

        api.SetCursorPos.side_effect = move
        events = []

        def send_input(count, ptr, size):
            if count > 1:
                return 1
            event = ptr._obj
            if event.type:
                events.append((event.payload.key.vk, event.payload.key.flags))
            else:
                events.append(event.payload.mouse.flags)
            return 1

        api.SendInput.side_effect = send_input

        def dispatch(cmd):
            windows.Window.dispatch(screen, cmd, lambda post, **opts: post())

        with patch.object(windows.win, "api", return_value=api):
            for op in ("middle_click", "scroll", "mouse_down", "mouse_up"):
                dispatch(
                    resolve(
                        dict(op=op, **POINT, **({"dx": 2, "dy": 3} if op == "scroll" else {})),
                        BOUNDS,
                    )
                )
            with self.assertRaises(OSError):
                dispatch(dict(op="hotkey", keys=["ctrl", "c"]))
        self.assertEqual(events, [32, 64, 0x0800, 0x1000, 2, 4, (17, 2)])
        self.assertFalse(KEYS - set(windows._KEYS))

    @unittest.skipUnless(sys.platform == "darwin", "Quartz adapter")
    def test_mac_mouse_paths(self):
        from nanomage import macos

        win = macos.MacWindow.__new__(macos.MacWindow)
        win.focused = lambda: True
        win._post = Mock()
        with patch.object(macos, "require_input"), patch.object(macos.time, "sleep"):
            for op in (
                "mouse_down",
                "move",
                "mouse_up",
                "middle_click",
                "circle",
                "ellipse",
                "stroke",
            ):
                win.dispatch(
                    resolve(dict(op=op, **EXAMPLES[op]), BOUNDS), lambda post, **opts: post()
                )
        self.assertGreater(win._post.call_count, 100)
        self.assertIsNone(win._held_point)
        self.assertFalse(KEYS - set(macos._KEYCODES))
