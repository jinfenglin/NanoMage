"""Install the microphone transcription dependencies and verify the local Whisper model."""

import hashlib
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEIGHTS = ROOT / ".runtime" / "ggml-base-q5_1.bin"
URL = (
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/"
    + WEIGHTS.name
)
SHA256 = "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898"


def main():
    env = ROOT / ".venv" / "bin"
    if not (env / "uv").is_file():
        raise SystemExit("Run python3.12 setup_sglang.py first.")
    subprocess.run(
        [
            env / "uv",
            "pip",
            "install",
            "--python",
            env / "python",
            "--system-certs",
            "-r",
            ROOT / "requirements-streams.txt",
        ],
        check=True,
    )
    WEIGHTS.parent.mkdir(exist_ok=True)
    source = WEIGHTS if WEIGHTS.exists() else WEIGHTS.with_suffix(".bin.part")
    if source != WEIGHTS:
        subprocess.run(["curl", "-fSL", "--retry", "3", "-o", str(source), URL], check=True)
    with source.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != SHA256:
            raise SystemExit(f"Whisper checksum failed. Move {source} aside and retry.")
    if source != WEIGHTS:
        source.rename(WEIGHTS)
    print("Whisper ready. Start the test with .venv/bin/python -m observe")


if __name__ == "__main__":
    main()
