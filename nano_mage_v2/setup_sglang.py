"""Install the pinned Apple Silicon SGLang build and verify both checkpoints."""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".runtime"
REV = "b12e564a58f3148edc671f78a926a1946b13e85a"
SOURCE_SHA = "6bf362aa2f85812d9cab45ccf3eeef274ab2b29a00927f17a0cd06fa8bc02337"
MODELS = {
    "Mage-VL": ("microsoft/Mage-VL", "d88b153285f1633a61b2f693c59c8576693af185"),
    "Qwen3-4B-Instruct-2507": (
        "Qwen/Qwen3-4B-Instruct-2507",
        "cdbee75f17c01a7cc42f958dc650907174af0554",
    ),
}


def fetch(path, url, digest, seed=None):
    """A seed cache is only a source of verified files. No symlinks to it are retained."""
    path.parent.mkdir(parents=True, exist_ok=True)
    source = path if path.is_file() else path.with_name(path.name + ".part")
    if source != path:
        if seed and seed.is_file():
            subprocess.run(["cp", "-c", str(seed), str(source)], check=True)
        else:
            print(f"Downloading {path.name}", flush=True)
            with urllib.request.urlopen(url, timeout=180) as response, source.open("wb") as out:
                shutil.copyfileobj(response, out, 1024 * 1024)
    with source.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
            raise SystemExit(f"Unexpected checksum for {source}. Move it aside before retrying.")
    if source != path:
        source.rename(path)


def runtime(seed):
    archive = CACHE / "sglang.tar.gz"
    fetch(
        archive,
        f"https://codeload.github.com/sgl-project/sglang/tar.gz/{REV}",
        SOURCE_SHA,
        seed / "sglang/upstream.tar.gz" if seed else None,
    )
    tree = CACHE / f"sglang-{REV}"
    if not tree.exists():
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp, tarfile.open(archive) as package:
            package.extractall(tmp, filter="data")
            src = Path(tmp) / tree.name
            shutil.copyfile(src / "python/pyproject_other.toml", src / "python/pyproject.toml")
            # Upstream checks a model-specific Metal registry in addition to
            # loading external MM plugins. Add only our tested Mage adapter.
            hook = src / "python/sglang/srt/arg_groups/validation_hook.py"
            original = hook.read_text()
            match = '_MPS_MULTIMODAL_ARCHITECTURES = frozenset({"UnlimitedOCRV2ForCausalLM"})'
            if original.count(match) != 1:
                raise RuntimeError("Unrecognized SGLang MPS registry")
            hook.write_text(
                original.replace(match, match[:-2] + ', "MageVLForConditionalGeneration"})')
            )
            src.rename(tree)
    env = ROOT / ".venv"
    python = env / "bin/python"
    uv = env / "bin/uv"
    if not python.exists():
        venv.create(env, with_pip=True)
    if not uv.exists():
        subprocess.run([python, "-m", "pip", "install", "uv==0.14.0"], check=True)
    subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--system-certs",
            "--python",
            python,
            "-c",
            ROOT / "requirements-sglang.txt",
            "-e",
            str(tree / "python") + "[srt_mps]",
        ],
        env={**os.environ, "SGLANG_BUILD_RUST_EXTS": "none"},
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seed-cache", type=Path, help="Optional existing NanoMage cache to clone on APFS"
    )
    seed = parser.parse_args().seed_cache
    if sys.platform != "darwin" or platform.machine() != "arm64" or sys.version_info[:2] != (3, 12):
        parser.error("This build targets macOS on Apple Silicon with Python 3.12.")
    runtime(seed)
    for line in (ROOT / "weights.sha256").read_text().splitlines():
        digest, relative = line.split()
        model, filename = relative.split("/")
        repo, revision = MODELS[model]
        src = seed / ("" if model == "Mage-VL" else "sglang") / relative if seed else None
        fetch(
            CACHE / relative,
            f"https://huggingface.co/{repo}/resolve/{revision}/{filename}",
            digest,
            src,
        )
    print("Models verified. Start both with .venv/bin/python -m inference start")


if __name__ == "__main__":
    main()
