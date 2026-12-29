"""Private Windows-to-WSL pipe for one persistent SGLang CUDA grid worker."""

import base64
import io
import json
from pathlib import Path
import queue
import subprocess
import threading

from PIL import Image

from fast.policy import MagePolicy
from streams import VideoClip


class CudaWorker:
    def __init__(self):
        self.policy = MagePolicy(infer=self.generate)
        self.lock = threading.Lock()
        self.lines = queue.Queue()
        self.proc = None

    def __enter__(self):
        root = Path(__file__).resolve().parents[1]
        self.proc = subprocess.Popen(
            ["wsl.exe", "--exec", "sh", "inference/sglang_wsl.sh"],
            cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        threading.Thread(target=self._read, daemon=True).start()
        try:
            if self._response(600) != {"ready": True}:
                raise RuntimeError("CUDA worker failed to initialize.")
            # Compile the vision and constrained decoding kernels before the
            # browser starts its clock. This probe has no input adapter.
            board = Image.new("RGB", (768, 768), "white")
            board.paste("red", (320, 320, 448, 448))
            clip = VideoClip((board, board), (0.0, 0.1))
            self.policy.decide(clip, "Click the red cell.", [], limit=1)
        except BaseException:
            self.close()
            raise
        return self

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.lines.put(line)
        finally:
            self.lines.put(None)

    def _response(self, timeout):
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            self.close()  # A late reply must never be consumed by the next round.
            raise RuntimeError("CUDA worker timed out. Restart the grid.") from None
        if line is None:
            raise RuntimeError("CUDA worker stopped. Check the server console and restart the grid.")
        result = json.loads(line)
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    def generate(self, clip, prompt, grammar):
        frames = []
        for image in clip.frames:
            buf = io.BytesIO()
            image.save(buf, format="PNG", compress_level=1)
            frames.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        request = dict(
            frames=frames, times=[t - clip.times[0] for t in clip.times],
            prompt=prompt, grammar=grammar,
        )
        # A prefill has no grammar and cannot produce an action. Never queue
        # speculative work behind an active decision.
        if not self.lock.acquire(blocking=grammar is not None):
            raise RuntimeError("CUDA worker busy")
        try:
            if self.proc.poll() is not None:
                raise RuntimeError("Restart the grid to reload the CUDA worker.")
            self.proc.stdin.write(json.dumps(request).encode("ascii") + b"\n")
            self.proc.stdin.flush()
            return self._response(115)["text"]
        finally:
            self.lock.release()

    def close(self):
        if self.proc is not None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()

    def __exit__(self, *exc):
        self.close()
