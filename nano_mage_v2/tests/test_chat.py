import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from chat import Chat
from chat.web import application


class ChatTests(unittest.TestCase):
    def test_switch_models_keeps_pairs_and_new_chat_clears_them(self):
        with patch("chat.stream_chat", side_effect=[["Hel", "lo"], ["Two"], ["Three"]]) as send:
            chat = Chat()
            self.assertEqual(list(chat.reply(" First ")), ["Hel", "lo"])
            chat.select("fast")
            self.assertEqual("".join(chat.reply("Next")), "Two")
            role, messages = send.call_args.args
            self.assertEqual(role, "fast")
            self.assertEqual([m["content"] for m in messages[1:]], ["First", "Hello", "Next"])
            chat.reset()
            list(chat.reply("Other"))
            self.assertEqual(len(send.call_args.args[1]), 2)

    def test_interrupted_or_failed_turn_does_not_enter_history(self):
        chat = Chat()
        with patch("chat.stream_chat", return_value=iter(["partial", "more"])):
            stream = chat.reply("Question")
            self.assertEqual(next(stream), "partial")
            stream.close()
        with patch("chat.stream_chat", side_effect=RuntimeError("No service")):
            with self.assertRaises(RuntimeError):
                list(chat.reply("Question"))
        self.assertEqual(chat.history, [])

    def test_accepts_only_declared_roles_and_nonempty_input(self):
        with self.assertRaises(ValueError):
            Chat("other-host")
        with self.assertRaises(ValueError):
            list(Chat().reply("   "))

    def test_window_is_bounded_in_whole_turns(self):
        chat = Chat()
        with patch("chat.stream_chat", return_value=["answer"]):
            for i in range(14):
                list(chat.reply(str(i)))
        self.assertEqual(len(chat.history), 24)
        self.assertEqual(chat.history[0], dict(role="user", content="2"))

    def test_web_origin_and_stream(self):
        url = "http://127.0.0.1:8787"
        session = self.enterContext(TestClient(application(8787), base_url=url))
        for name in ("capture.js", "microphone.js"):
            self.assertEqual(session.get("/" + name).status_code, 200)

        def post(history, origin=url):
            return session.post(
                "/chat",
                headers={"Origin": origin},
                json=dict(history=history, model="fast", text="Hi"),
            )

        with patch("chat.stream_chat", return_value=["one", " two"]) as send:
            self.assertEqual(post([], "https://example.org").status_code, 403)
            self.assertEqual(post([["invalid"]]).status_code, 400)
            send.assert_not_called()
            response = post([["Hello", "你好"]])
            self.assertEqual(
                [json.loads(line) for line in response.iter_lines()],
                [{"text": "one"}, {"text": " two"}, {"done": True}],
            )
            self.assertEqual(send.call_args.args[1][2]["content"], "你好")
