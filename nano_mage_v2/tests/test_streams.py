"""Synthetic media only. The live option runs SGLang and Whisper without using devices."""

import asyncio
import io
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from observe.session import HEADER, MIC, SCREEN, Session, describe
from streams import FrameBuffer, SpeechBuffer, VideoClip
from streams.speech import CHUNK_BYTES, SAMPLE_RATE, Whisper

SPEAK = b"\x01\x04" * (CHUNK_BYTES // 2)
QUIET = bytes(CHUNK_BYTES)


def picture(color="black", size=(256, 144)):
    return Image.new("RGB", size, color)


def screen_packet(stamp, color="black"):
    data = io.BytesIO()
    picture(color).save(data, format="JPEG")
    return HEADER.pack(SCREEN, stamp) + data.getvalue()


def speech():
    return SpeechBuffer(vad=lambda frame, rate: any(frame))


class FrameTests(unittest.TestCase):
    def test_fresh_frames_static_suppression_and_return_to_start(self):
        buf = FrameBuffer()
        buf.push(0, picture())
        self.assertIsNone(buf.take(final=True))
        buf.push(1, picture())
        self.assertEqual(buf.take().times, (0, 1))
        buf.push(2, picture())
        self.assertIsNone(buf.take())
        buf.push(2.37, picture("white"))
        buf.push(3, picture())
        self.assertEqual(buf.take().times, (2, 2.37, 3))
        with self.assertRaises(ValueError):
            buf.push(3, picture())

    def test_backpressure_resize_and_final_flush(self):
        buf = FrameBuffer()
        for i in range(100):
            buf.push(i * 0.25, picture("white" if i % 2 else "black"))
        self.assertEqual(len(buf.frames), 24)
        clip = buf.take()
        self.assertLessEqual(len(clip.frames), 4)
        self.assertEqual(clip.times[-1], 99 * 0.25)
        buf.push(25, picture("blue", (100, 90)))
        self.assertIsNone(buf.take(final=True))
        buf.push(25.19, picture("green", (100, 90)))
        self.assertIsNone(buf.take())
        self.assertEqual(buf.take(final=True).times, (25, 25.19))

    def test_same_luminance_different_colors(self):
        buf = FrameBuffer()
        buf.push(0, picture("red"))
        buf.push(1, picture("red"))
        buf.take()
        buf.push(2, picture("green"))
        self.assertIsNotNone(buf.take())

    def test_model_gets_relative_capture_times_and_video_only(self):
        frames = (picture("red"), picture("green"))
        with patch("observe.session.describe_video", return_value=Mock(text="Changed.")) as model:
            self.assertEqual(describe(VideoClip(frames, (41.5, 42.25)), False), "Changed.")
            self.assertEqual(model.call_args.args[:2], (frames, [0, 0.75]))


class AudioTests(unittest.TestCase):
    def test_partials_final_silence_and_final_tail(self):
        buf = speech()
        pieces = []
        for i in range(12):
            pieces.extend(buf.feed(4 + i * 0.2, SPEAK if i < 9 else QUIET))
        self.assertEqual([p.final for p in pieces], [False, True])
        self.assertEqual(pieces[0].start, pieces[1].start)
        self.assertAlmostEqual(pieces[1].end, 6.3)
        self.assertIsNone(buf.finish())
        list(buf.feed(6.4, SPEAK))
        list(buf.feed(6.6, SPEAK[:1000]))
        self.assertEqual(buf.finish().pcm, SPEAK + SPEAK[:1000])

    def test_gaps_do_not_join_unrelated_audio_and_invalid_chunks_fail(self):
        buf = speech()
        for i in range(9):
            self.assertEqual(list(buf.feed(0.2 * i, QUIET)), [])
        list(buf.feed(2, SPEAK))
        list(buf.feed(2.2, SPEAK))
        (previous,) = buf.feed(5, SPEAK)
        self.assertAlmostEqual(previous.end, 2.4)
        self.assertLess(previous.start, 5)
        for stamp, data in ((5.1, SPEAK), (6, b"x"), (6, b""), (6, SPEAK * 2)):
            with self.assertRaises(ValueError):
                list(buf.feed(stamp, data))

    def test_continuous_speech_stays_bounded(self):
        buf = speech()
        events = [p for i in range(80) for p in buf.feed(i * 0.2, SPEAK) if p.final]
        self.assertEqual(len(events), 2)
        self.assertEqual([round(p.end - p.start) for p in events], [8, 8])


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_monitor_paces_video_independently_of_transcription(self):
        events = []

        async def send(event):
            events.append(event)

        with patch("observe.session.SpeechBuffer", side_effect=speech):
            session = Session(send, lambda p: "")
        await session.receive(screen_packet(0))
        await session.receive(screen_packet(1))
        for i in range(6):
            await session.receive(HEADER.pack(MIC, 1.1 + i * 0.2) + (SPEAK if i < 3 else QUIET))
        self.assertEqual(events, [dict(kind="capture_rate", fps=fps) for fps in (2, 8, 4)])

    async def test_audio_completes_during_video_decode_and_last_frame_survives(self):
        events = []
        started = threading.Event()
        release = threading.Event()
        voice_ready = asyncio.Event()

        async def send(event):
            if event["kind"] == "capture_rate":
                return
            events.append(event)
            if event["kind"] == "voice":
                voice_ready.set()

        def caption(clip, initial):
            if initial:
                started.set()
                release.wait(3)
            return "First" if initial else "Second"

        with patch("observe.session.SpeechBuffer", side_effect=speech):
            s = Session(send, lambda p: "Hello", caption)
        workers = [asyncio.create_task(s.watch()), asyncio.create_task(s.listen())]
        try:
            await s.receive(screen_packet(0))
            await s.receive(screen_packet(1, "red"))
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            for i in range(6):
                await s.receive(HEADER.pack(MIC, 1.1 + i * 0.2) + (SPEAK if i < 3 else QUIET))
            await asyncio.wait_for(voice_ready.wait(), 2)
            self.assertEqual(events[0]["kind"], "voice")
            self.assertAlmostEqual(events[0]["start"], 1.1)
            await s.receive(screen_packet(1.3, "blue"))
        finally:
            release.set()
            await s.finish()
            await asyncio.wait_for(asyncio.gather(*workers), 3)
        self.assertEqual([e["text"] for e in events], ["Hello", "First", "Second"])
        self.assertEqual(events[-1]["end"], 1.3)
        self.assertEqual(
            [e["text"] for e in sorted(events, key=lambda e: e["start"])],
            ["First", "Second", "Hello"],
        )

    async def test_mic_off_rejects_audio(self):
        session = Session(None)
        with self.assertRaises(ValueError):
            await session.receive(HEADER.pack(MIC, 0) + SPEAK)
        with self.assertRaises(ValueError):
            await session.receive(b"bad")


class WebTests(unittest.TestCase):
    def test_local_origin_only_and_screen_only_stop(self):
        from observe.__main__ import application
        from fastapi.testclient import TestClient
        from starlette.websockets import WebSocketDisconnect

        host = "127.0.0.1:8788"
        with TestClient(application(8788)) as client:
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect(
                    "/live", headers={"host": host, "origin": "https://example.org"}
                ):
                    pass
            headers = {"host": host, "origin": "http://" + host}
            with client.websocket_connect("/live?mic=false", headers=headers) as socket:
                self.assertEqual(socket.receive_json()["kind"], "ready")
                with client.websocket_connect("/live?mic=false", headers=headers) as duplicate:
                    self.assertEqual(duplicate.receive_json()["kind"], "error")
                socket.send_text("stop")
                self.assertEqual(socket.receive_json()["kind"], "done")


@unittest.skipUnless(os.environ.get("NANOMAGE_LIVE") == "1", "requires local Whisper weights")
class WhisperTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("say"), "requires macOS speech synthesis")
    def test_hands_free_command_after_sustained_fan_noise(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "command.wav")
            subprocess.run(
                [
                    "say",
                    "-v",
                    "Samantha",
                    "-o",
                    path,
                    "--data-format=LEI16@16000",
                    "Computer, press Command F.",
                ],
                check=True,
            )
            with wave.open(path) as audio:
                samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
        # Two complete eight-second windows of stationary fan-like sound,
        # followed by one phrase and another quiet interval with the same noise.
        rng = np.random.default_rng(123)
        noise = np.convolve(rng.normal(size=22 * SAMPLE_RATE), np.ones(32) / np.sqrt(32), "same")
        mixed = noise * (32767 * 10 ** (-35 / 20))
        start = 16 * SAMPLE_RATE
        mixed[start : start + len(samples)] += samples
        stream = mixed.clip(-32768, 32767).astype("<i2").tobytes()
        buf = SpeechBuffer(start_ms=140, silence_ms=900, hands_free=True)
        phrases = []
        for i in range(0, len(stream), CHUNK_BYTES):
            t = i / (2 * SAMPLE_RATE)
            phrases.extend(p for p in buf.feed(t, stream[i : i + CHUNK_BYTES]) if p.final)
            self.assertFalse(buf.blocked)
            if t < 16:
                self.assertFalse(buf.active)
        self.assertEqual(len(phrases), 1)
        words = Whisper()(phrases[0]).lower()
        self.assertIn("computer", words)
        self.assertIn("press", words)

    @unittest.skipUnless(shutil.which("say"), "requires macOS speech synthesis")
    def test_real_transcription_from_generated_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "speech.wav")
            subprocess.run(
                [
                    "say",
                    "-v",
                    "Samantha",
                    "-o",
                    path,
                    "--data-format=LEI16@16000",
                    "I am opening the browser and typing into the search bar.",
                ],
                check=True,
            )
            buf = SpeechBuffer()
            phrases = []
            with wave.open(path) as audio:
                while audio.tell() < audio.getnframes():
                    start = audio.tell() / SAMPLE_RATE
                    phrases.extend(buf.feed(start, audio.readframes(CHUNK_BYTES // 2)))
            if tail := buf.finish():
                phrases.append(tail)
            engine = Whisper()
            words = " ".join(engine(p) for p in phrases if p.final)
            self.assertIn("browser", words.lower())
            self.assertIn("search", words.lower())

    def test_silence_is_not_transcribed(self):
        engine = Whisper()
        buf = SpeechBuffer()
        for i in range(20):
            self.assertFalse(list(buf.feed(i * 0.2, QUIET)))
        self.assertIsNone(buf.finish())
        self.assertTrue(engine.model)
