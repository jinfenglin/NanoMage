"""The public boundary for model calls. No capture, UI, or action code."""

import base64
import io
import json
import math
from dataclasses import dataclass

import requests

from .runtime import _request, service


@dataclass(frozen=True)
class VideoResult:
    text: str
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int


def describe_video(frames, timestamps, prompt, *, max_tokens=128, regex=None):
    """Send a single timestamped clip to the fast model. Timestamps are in seconds."""
    times = list(timestamps)
    if (
        len(frames) < 2
        or len(times) != len(frames)
        or not all(math.isfinite(t) for t in times)
        or any(a >= b for a, b in zip(times, times[1:]))
    ):
        raise ValueError("Supply at least two frames with strictly increasing timestamps.")
    images = []
    for frame in frames:
        buf = io.BytesIO()
        frame.save(buf, format="PNG", compress_level=1)
        images.append(base64.b64encode(buf.getvalue()).decode("ascii"))
    sampling = {"temperature": 0, "max_new_tokens": max_tokens}
    if regex:
        sampling["regex"] = regex
    video = json.dumps({"frames": images, "timestamps": times})
    result = _request(
        service("fast"),
        "/generate",
        timeout=120,
        body={"text": prompt, "video_data": [video], "sampling_params": sampling},
    )
    meta = result["meta_info"]
    if meta["finish_reason"]["type"] not in ("stop", "length"):
        raise RuntimeError("Video generation interrupted")
    return VideoResult(
        result["text"].strip(),
        meta["prompt_tokens"],
        meta["cached_tokens"],
        meta["completion_tokens"],
    )


def stream_chat(role, messages, *, max_tokens=768, temperature=0.3):
    """Yield text deltas from SGLang's OpenAI-compatible chat API."""
    server = service(role)
    body = {
        "model": "nanomage-" + role,
        "messages": messages,
        "stream": True,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    with requests.Session() as client:
        client.trust_env = False
        with client.post(
            f"http://127.0.0.1:{server['port']}/v1/chat/completions",
            json=body,
            headers={"Authorization": "Bearer " + server["key"]},
            stream=True,
            timeout=(2, 120),
            allow_redirects=False,
        ) as response:
            if response.status_code == 400:
                raise ValueError("Request rejected. Try a shorter message or start a new chat.")
            if response.status_code != 200:
                raise RuntimeError(f"Chat server returned HTTP {response.status_code}")
            for line in response.iter_lines(chunk_size=1):
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    return
                event = json.loads(data)
                if event.get("error"):
                    raise RuntimeError("SGLang could not finish the reply.")
                for choice in event.get("choices", []):
                    content = choice["delta"].get("content")
                    if content:
                        yield content
                    if choice.get("finish_reason") == "length":
                        raise RuntimeError(
                            "Reply reached the token limit. Try a narrower question."
                        )
            raise RuntimeError("The model stopped before finishing its reply.")
