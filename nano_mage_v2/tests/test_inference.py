import base64
import io
import json
import os
import unittest
from unittest.mock import patch

import requests
from PIL import Image

from inference import MODELS, describe_video, service, stream_chat
from inference.runtime import _owned
from chat import Chat


class InferenceTests(unittest.TestCase):
    def test_reject_inconsistent_clips_before_loading_a_model(self):
        with patch("inference.client.service") as start:
            for times in ([0], [0, 0], [2, 1], [0, float("nan")]):
                with self.assertRaises(ValueError):
                    describe_video([None, None], times, "Question")
            start.assert_not_called()

    def test_video_values_and_order_reach_the_fast_worker(self):
        answer = {
            "text": "red",
            "meta_info": dict(
                finish_reason=dict(type="stop"),
                prompt_tokens=200,
                cached_tokens=101,
                completion_tokens=1,
            ),
        }
        with patch("inference.client.service") as start, patch(
            "inference.client._request", return_value=answer
        ) as send:
            frames = [Image.new("RGB", (12, 14), color) for color in ["red", "blue"]]
            result = describe_video(frames, [0, 0.175], "First color?", regex="red|blue")
        start.assert_called_once_with("fast")
        data = send.call_args.kwargs["body"]
        self.assertEqual(data["sampling_params"]["regex"], "red|blue")
        video = json.loads(data["video_data"][0])
        self.assertEqual(video["timestamps"], [0, 0.175])
        for original, encoded in zip(frames, video["frames"], strict=True):
            with Image.open(io.BytesIO(base64.b64decode(encoded))) as copy:
                self.assertEqual(original.tobytes(), copy.tobytes())
        self.assertEqual(result.cached_tokens, 101)

    def test_reused_pid_does_not_belong_to_the_server(self):
        with patch("os.getpgid", return_value=12), patch(
            "inference.runtime._start_time", return_value="later"
        ):
            self.assertFalse(_owned(dict(pid=12, started="earlier")))

    def test_reject_unknown_role_before_startup(self):
        with self.assertRaises(ValueError):
            service("arbitrary")

    def test_stream_preserves_tokens_and_requires_a_done_marker(self):
        with patch("inference.client.service", return_value={"port": 1234, "key": "secret"}), patch(
            "inference.client.requests.Session"
        ) as connection:
            client = connection.return_value.__enter__.return_value
            response = client.post.return_value.__enter__.return_value
            response.status_code = 200
            chunk = b'data: {"choices":[{"delta":{"content":"Hello"}}]}'
            response.iter_lines.return_value = [b"", chunk, b"data: [DONE]"]
            self.assertEqual(list(stream_chat("slow", [])), ["Hello"])
            self.assertFalse(client.trust_env)
            self.assertFalse(client.post.call_args.kwargs["allow_redirects"])
            self.assertNotIn("secret", str(client.post.call_args.kwargs["json"]))
            response.iter_lines.return_value = [chunk]
            with self.assertRaises(RuntimeError):
                list(stream_chat("slow", []))


@unittest.skipUnless(
    os.environ.get("NANOMAGE_LIVE") == "1", "requires installed local SGLang workers"
)
class SGLangTests(unittest.TestCase):
    def test_private_model_endpoints_and_reuse(self):
        with requests.Session() as session:
            session.trust_env = False
            for role in MODELS:
                server = service(role)
                self.assertEqual(server["pid"], service(role)["pid"])
                r = session.get(f"http://127.0.0.1:{server['port']}/v1/models", timeout=3)
                self.assertEqual(r.status_code, 401)

    def test_history_across_models(self):
        chat = Chat()
        self.assertTrue("".join(chat.reply("Remember the number 719. Reply only OK.")))
        chat.select("fast")
        self.assertIn("719", "".join(chat.reply("What was the number? Answer with only digits.")))

    def test_repeated_clip_and_changed_video(self):
        def ask(color, stamps):
            frames = [Image.new("RGB", (432, 240), color) for _ in stamps]
            return describe_video(
                frames,
                stamps,
                "Which color fills this screen? Answer red or green.",
                max_tokens=8,
                regex="(?:red|green)",
            )

        # A new timing value keeps the cache assertion independent of previous runs.
        import time

        t = 0.15 + (time.monotonic() % 1) / 10
        first = ask("red", [0, t])
        repeat = ask("red", [0, t])
        changed = ask("green", [0, t])
        retimed = ask("green", [0, t + 0.4])
        self.assertEqual(
            [r.text for r in (first, repeat, changed, retimed)], ["red", "red", "green", "green"]
        )
        self.assertGreater(repeat.cached_tokens, 100)
        self.assertLess(changed.cached_tokens, repeat.cached_tokens)
        self.assertLess(retimed.cached_tokens, repeat.cached_tokens)
