"""Set up the Windows grid frontend and fetch only its two pinned checkpoints."""

import subprocess
import sys
from pathlib import Path
import venv

import setup_sglang
import setup_streams


def main():
    if sys.platform != "win32" or sys.version_info < (3, 11):
        raise SystemExit("Run with Windows Python 3.11 or newer.")
    root = Path(__file__).resolve().parent
    env = root / ".venv"
    python = env / "Scripts/python.exe"
    if not python.exists():
        venv.create(env, with_pip=True)
    subprocess.run(
        [python, "-m", "pip", "install", "-r", root / "requirements-grid-windows.txt"],
        check=True,
    )
    subprocess.run(
        ["wsl.exe", "--exec", "sh", "inference/sglang_wsl.sh", "setup"],
        cwd=root, check=True,
    )
    setup_sglang.fetch(setup_streams.WEIGHTS, setup_streams.URL, setup_streams.SHA256)
    repo, revision = setup_sglang.MODELS["Mage-VL"]
    for line in (root / "weights.sha256").read_text().splitlines():
        digest, relative = line.split()
        if relative.startswith("Mage-VL/"):
            filename = relative.split("/")[1]
            setup_sglang.fetch(
                setup_sglang.CACHE / relative,
                f"https://huggingface.co/{repo}/resolve/{revision}/{filename}",
                digest,
            )
    print(r"Grid ready. Run .venv\Scripts\python.exe -m grid")


if __name__ == "__main__":
    main()
