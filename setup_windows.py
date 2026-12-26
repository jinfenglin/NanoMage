"""Run with py -3.12 setup_windows.py [--cuda] from a Windows desktop."""

import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parent
MODEL = (
    "https://huggingface.co/microsoft/Mage-VL/resolve/d88b153285f1633a61b2f693c59c8576693af185/"
)
WHISPER = "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/"
EXAMPLES = "https://raw.githubusercontent.com/microsoft/Mage/ebe8581c2b28581ee204e94685b23dc5f65b3437/mage_vl/assets/examples/"


def verify(path, digest):
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise SystemExit(f"Checksum mismatch. Move {path} aside before retrying.")


def assets():
    for line in (ROOT / "assets.sha256").read_text().splitlines():
        digest, name = line.split()
        path = ROOT / ".cache" / name
        if path.exists():
            verify(path, digest)
            continue
        if name.startswith("Mage-VL/"):
            url = MODEL + path.name
        elif name == "ggml-base-q5_1.bin":
            url = WHISPER + name
        elif name == "soccer-broadcast.mp4":
            url = EXAMPLES + name
        else:
            raise ValueError(f"Unknown asset {name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".part")
        subprocess.run(
            [
                "curl.exe",
                "--fail",
                "--location",
                "--retry",
                "3",
                "--continue-at",
                "-",
                "--output",
                str(partial),
                url,
            ],
            check=True,
        )
        verify(partial, digest)
        partial.rename(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cuda", action="store_true", help="Install the PyTorch CUDA 13.0 build")
    parser.add_argument(
        "--skip-assets", action="store_true", help="Skip weights and sample video"
    )
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        parser.error("Use 64-bit Python 3.12 on Windows")
    folder = ROOT / ".venv"
    venv.create(folder, with_pip=True)
    python = str(folder / "Scripts" / "python.exe")
    pip = [python, "-m", "pip", "install"]
    requirements = ROOT / "requirements.txt"
    if args.cuda:
        packages = [
            line + "+cu130"
            for line in requirements.read_text().splitlines()
            if line.startswith(("torch==", "torchvision=="))
        ]
        subprocess.run(
            [*pip, *packages, "--index-url", "https://download.pytorch.org/whl/cu130"], check=True
        )
    subprocess.run([*pip, "-r", str(requirements)], check=True)
    if args.cuda:
        subprocess.run(
            [
                python,
                "-c",
                "import torch; print(torch.cuda.get_device_name(0)); torch.ones(1,device='cuda').sum().item()",
            ],
            check=True,
        )
    if not args.skip_assets:
        assets()
    print("NanoMage is ready. Run .venv\\Scripts\\python.exe -m nanomage windows")


if __name__ == "__main__":
    main()
