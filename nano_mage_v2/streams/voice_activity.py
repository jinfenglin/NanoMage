"""Local Silero voice detection for the hands-free desktop input."""

from functools import lru_cache
from importlib.metadata import PackageNotFoundError, distribution


@lru_cache(maxsize=1)
def _model():
    # Use the bundled 16 kHz ONNX model directly to avoid loading PyTorch in chat.
    try:
        import onnxruntime as ort

        path = distribution("silero-vad").locate_file("silero_vad/data/silero_vad_16k_op15.onnx")
    except (ImportError, PackageNotFoundError) as exc:
        raise RuntimeError("Run python3.12 setup_streams.py to enable hands-free voice.") from exc
    options = ort.SessionOptions()
    options.inter_op_num_threads = options.intra_op_num_threads = 1
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


class Silero:
    """Reblock 20 ms microphone frames into the model's 512-sample windows."""

    def __init__(self):
        import numpy as np

        self.model = _model()
        self.rate = np.array(16000, dtype=np.int64)
        self.samples = np.empty((1, 64 + 512), dtype=np.float32)
        self.state = np.empty((2, 1, 128), dtype=np.float32)
        self.reset()

    def reset(self):
        self.samples.fill(0)
        self.state.fill(0)
        self.pending = b""
        self.speaking = False

    def __call__(self, frame, rate):
        import numpy as np

        if rate != 16000:
            raise ValueError("Voice input must be sampled at 16 kHz.")
        self.pending += frame
        while len(self.pending) >= 1024:
            self.samples[0, 64:] = np.frombuffer(self.pending, dtype="<i2", count=512) / 32768.0
            self.pending = self.pending[1024:]
            confidence, self.state = self.model.run(
                None, {"input": self.samples, "state": self.state, "sr": self.rate}
            )
            self.samples[:, :64] = self.samples[:, -64:]
            # Hysteresis keeps quieter syllables within an ongoing utterance.
            self.speaking = float(confidence[0, 0]) >= (0.35 if self.speaking else 0.55)
        return self.speaking
