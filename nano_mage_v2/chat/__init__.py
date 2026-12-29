"""A text-only chat agent. History belongs to the conversation, not the model."""

from inference import MODELS, stream_chat

SYSTEM = (
    "You are NanoMage, a helpful conversational assistant. Answer in the user's language. "
    "You can discuss and explain things, but this chat has no tools or access to the user's desktop."
)


class Chat:
    def __init__(self, role="slow"):
        self.select(role)
        self.reset()

    def select(self, role):
        if role not in MODELS:
            raise ValueError("Choose fast or slow.")
        self.role = role

    def reset(self):
        self.history = []

    def reply(self, text):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Enter a message.")
        turn = {"role": "user", "content": text.strip()}
        messages = [{"role": "system", "content": SYSTEM}, *self.history, turn]
        chunks = []
        for chunk in stream_chat(self.role, messages):
            chunks.append(chunk)
            yield chunk
        answer = "".join(chunks)
        if not answer.strip():
            raise RuntimeError("The model returned an empty response.")
        # Interruptions and errors must not leave half a turn in the next prompt.
        self.history.extend((turn, {"role": "assistant", "content": answer}))
        self.history = self.history[-24:]
