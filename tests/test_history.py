"""Deterministic checks for compact logging, archive isolation and replay timing."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

from nanomage.events import Event, Timeline, read_events
from nanomage.history import History, read_log
from nanomage.media import audio_event, video_event
from nanomage.viewer import _assemble_audio, build_viewer


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.root / "test.jsonl"
        self.db = self.root / "test.sqlite"

    def test_ui_changes_only(self):
        ocr = Mock(
            side_effect=[
                [("Export ready", 0.4, 0.6), ("password abc123", 0.2, 0.7)],
                [("Preview", 0.3, 0.7)],
                [("Preview", 0.3, 0.7)],
            ]
        )
        with History(self.log, recognize=ocr) as log, Timeline(on_event=log.accept) as t:
            for i, color in enumerate(["white", "white", "black", "blue"]):
                t.publish(video_event(Image.new("RGB", (256, 128), color), i * 1_000_000, "test"))
            for i in range(1500):
                t.publish(audio_event(bytes(640), i * 20_000, "mic"))
        self.assertEqual(ocr.call_count, 3)
        events = list(read_log(self.log))
        self.assertEqual([e.kind for e in events], ["screen", "screen"])
        self.assertIn("Preview", events[-1].meta["text"])
        self.assertNotIn("abc123", self.log.read_text())
        self.assertLess(self.log.stat().st_size, 512)
        with self.assertRaises(FileExistsError):
            with History(self.log):
                pass

    def test_text_only_sqlite_and_separate_media(self):
        archive = self.root / "raw.sqlite"
        with History(self.db) as log, Timeline(archive, on_event=log.accept) as t:
            t.publish(audio_event(bytes(640), 0, "mic"))
            t.publish(
                Event("proposal", 1, dict(action_id="123", action=dict(op="type", text="secret")))
            )
            t.publish(Event("receipt", 2, dict(action_id="123", status="interrupted")))
            t.publish(Event("transcript", 3, dict(final=False, text="earlier partial")))
            t.publish(Event("transcript", 4, dict(final=True, text="stop")))
        result = list(read_events(self.db))
        self.assertEqual([r.kind for r in result], ["proposal", "receipt", "transcript"])
        self.assertTrue(all(not r.data for r in result))
        self.assertEqual(result[0].meta["characters"], 6)
        self.assertNotIn("secret", str(result))
        self.assertEqual(next(read_events(archive)).data, bytes(640))

    def test_speech_flush_including_tail(self):
        transcribe = Mock(return_value=[(0, "Open preview")])
        with History(self.log, transcribe=transcribe) as log:
            for i in range(407):
                log.accept(audio_event(bytes(640), i * 20000, "mic"))
        self.assertEqual([len(call.args[0]) for call in transcribe.call_args_list], [256000, 4480])
        self.assertEqual([e.source_us for e in read_log(self.log)], [0, 8_000_000])

    def test_audio_alignment(self):
        data = _assemble_audio(
            [(20_000, b"a" * 640), (42_000, b"b" * 640), (120_000, b"c" * 640)], 0
        )
        self.assertEqual(data, bytes(640) + b"a" * 640 + b"b" * 640 + bytes(1920) + b"c" * 640)

    def test_viewer_escapes_untrusted_screen_text_and_sorts_by_source(self):
        with Timeline(self.db) as t:
            t.publish(video_event(Image.new("RGB", (100, 60)), 30000, "file"))
            t.publish(audio_event(bytes(640), 0, "mic"))
            t.publish(Event("goal", 20000, {"text": "</script><script>alert(1)</script>"}))
        original = self.db.read_bytes()
        viewer = build_viewer(self.db)
        html = viewer.read_text()
        self.assertNotIn("<script>alert(1)", html)
        info = json.loads(html.split('id="index">')[1].split("</script>")[0])
        self.assertEqual([e["seq"] for e in info["events"]], [2, 3, 1])
        self.assertEqual(original, self.db.read_bytes())
        self.assertEqual(build_viewer(self.db), viewer)
        self.assertEqual(viewer.stat().st_mode & 0o077, 0)
        with self.assertRaises(FileExistsError):
            build_viewer(self.db, viewer)

    def test_text_viewer_and_empty_file(self):
        with History(self.log) as log:
            log.accept(Event("goal", 1, {"text": "Check export"}))
        result = build_viewer(self.log)
        self.assertIn("Check export", result.read_text())
        self.assertLess(result.stat().st_size, 50000)
        with Timeline(self.db):
            pass
        with self.assertRaises(ValueError):
            build_viewer(self.db)
        self.assertFalse(self.db.with_suffix(".html").exists())
