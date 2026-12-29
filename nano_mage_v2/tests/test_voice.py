"""Voice activation and interruption with synthetic 16 kHz PCM only."""

import asyncio
import threading
import unittest
from unittest.mock import Mock, patch

from fast import FastLoop
from fast.desktop import Preview
from fast.session import AgentSession
from harness import Target
from streams import SpeechBuffer
from streams.speech import CHUNK_BYTES
from streams.wire import HEADER, MIC


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = asyncio.Queue()
        self.stamp = 0
        self.recognize = Mock(return_value="Press Command F")
        self.enterContext(
            patch(
                "fast.session.SpeechBuffer",
                side_effect=lambda **kw: SpeechBuffer(vad=lambda data, rate: any(data), **kw),
            )
        )

    async def send(self, kind, **data):
        self.events.put_nowait((kind, data))

    async def expect(self, kind):
        actual, data = await asyncio.wait_for(self.events.get(), 2)
        self.assertEqual(actual, kind, data)
        return data

    def start(self, *, push=False):
        adapter = Preview(Target("screen", 1, (0, 0, 128, 72)))
        self.loop = FastLoop(adapter, self.send)
        self.addCleanup(self.loop.close)
        self.session = AgentSession(self.send, self.loop, self.recognize, desktop=True, push=push)
        task = asyncio.create_task(self.session.listen())

        async def shutdown():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(shutdown)

    async def feed(self, sound=0, quiet=0):
        for value in [1] * sound + [0] * quiet:
            await self.session.packet(HEADER.pack(MIC, self.stamp) + bytes([value]) * CHUNK_BYTES)
            self.stamp += 0.2

    async def test_ambient_blip_does_not_cancel_but_speech_interrupts_and_shows_reason(self):
        self.start()
        self.loop.command("Test")
        await self.session.packet(HEADER.pack(MIC, 0) + bytes([1]) * 3200 + bytes(3200))
        self.stamp = 0.2
        self.assertEqual(self.loop.goal, "Test")
        await self.feed(2, 5)
        self.assertTrue((await self.expect("hearing"))["interrupted"])
        self.assertIsNone(self.loop.goal)
        self.assertIn("Whisper", (await self.expect("hearing"))["text"])
        ignored = await self.expect("heard")
        self.assertEqual(ignored["transcript"], "Press Command F")
        self.assertIn("Wake word", ignored["text"])
        self.assertIsNone(self.loop.goal)

    async def test_pause_after_wake_word_and_joined_punctuation(self):
        self.start()
        self.recognize.return_value = "Hey, Computer，press Command F."
        await self.feed(2, 3)
        await self.expect("hearing")
        self.recognize.assert_not_called()
        await self.feed(2, 5)
        await self.expect("hearing")
        event = await self.expect("command")
        self.assertEqual(event["source"], "voice")
        self.assertEqual(event["text"], "press Command F.")
        self.assertEqual(self.recognize.call_count, 1)

    async def test_continuous_audio_never_dispatches_fragments_or_restarts_until_quiet(self):
        self.start()
        self.recognize.return_value = "Computer, press command F"
        await self.feed(120)  # Three eight-second windows of uninterrupted audio.
        await self.expect("hearing")
        await self.expect("continuous")
        self.assertTrue(self.session.speech.blocked)
        self.assertEqual(self.loop.revision, 1)
        self.assertIsNone(self.loop.goal)
        self.assertFalse(self.session.speech.active)
        self.assertTrue(self.events.empty())
        await self.feed(quiet=5)
        await self.expect("quiet")
        self.assertFalse(self.session.speech.blocked)
        await self.feed(3, 5)
        await self.expect("hearing")
        await self.expect("hearing")
        command = await self.expect("command")
        self.assertEqual(command["text"], "press command F")
        self.assertTrue(self.events.empty())

    async def test_typing_during_continuous_sound_prevents_late_status_and_voice(self):
        self.start()
        await self.feed(10)
        await self.expect("hearing")
        await self.session.text("Find apples", "typed")
        await self.expect("command")
        await self.feed(40, 6)
        self.assertTrue(self.events.empty())
        self.assertEqual(self.loop.goal, "Find apples")
        self.recognize.assert_not_called()

    async def test_unaddressed_or_empty_speech_never_dispatches(self):
        self.start()
        for transcript in ["", "Computer.", "My computer, press F", "Computerized system"]:
            self.recognize.return_value = transcript
            await self.feed(2, 5)
            await self.expect("hearing")
            await self.expect("hearing")
            self.assertTrue((await self.expect("heard"))["text"])
            self.assertIsNone(self.loop.goal)
        with self.assertRaises(ValueError):
            await self.session.talk(True)

    async def test_push_only_captures_during_hold_and_waits_for_release(self):
        self.start(push=True)
        await self.feed(3, 5)
        self.assertTrue(self.events.empty())
        await self.session.talk(True)
        await self.expect("hearing")
        await self.feed(2, 5)
        await self.feed(2)
        self.assertTrue(self.session.pending.empty())
        self.assertIsNone(self.loop.goal)
        await self.session.talk(False)
        await self.expect("hearing")
        self.assertEqual((await self.expect("command"))["text"], "Press Command F")
        self.assertAlmostEqual(self.recognize.call_args.args[0].start, 1.6)
        await self.session.talk(False)
        await self.feed(3, 5)
        self.assertTrue(self.events.empty())

    async def test_push_cancel_timeout_and_silence_discard_recording(self):
        self.start(push=True)
        for cause in ("silence", "cancel", "timeout", "long"):
            await self.session.talk(True)
            await self.expect("hearing")
            if cause == "silence":
                await self.feed(quiet=2)
            else:
                await self.feed(40 if cause == "long" else 2)
            if cause == "cancel":
                await self.session.cancel()
            if cause == "timeout":
                self.session.deadline = 0
            await self.session.talk(False)
            await self.expect("cancelled" if cause == "cancel" else "heard")
            self.assertFalse(self.session.holding)
            self.assertIsNone(self.loop.goal)
            self.recognize.assert_not_called()

    async def test_cancel_during_asr_drops_late_result(self):
        self.start(push=True)
        release = threading.Event()
        self.recognize.side_effect = lambda phrase: release.wait(2) and "Open Find"
        await self.session.talk(True)
        await self.feed(2)
        await self.session.talk(False)
        await self.expect("hearing")
        await self.expect("hearing")
        await self.session.cancel()
        release.set()
        await self.expect("cancelled")
        await self.expect("skipped")
        self.assertIsNone(self.loop.goal)
