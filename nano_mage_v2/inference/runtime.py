"""Manage two independent, authenticated, loopback-only SGLang servers."""

import json
import os
import platform
import secrets
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import requests

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / ".runtime"
PYTHON = PROJECT / ".venv/bin/python"
MODELS = {"fast": "Mage-VL", "slow": "Qwen3-4B-Instruct-2507"}
ROLES = tuple(MODELS)


def _request(server, path, *, body=None, timeout=2):
    # Never let an environment proxy or redirect see a frame or a private prompt.
    with requests.Session() as client:
        client.trust_env = False
        response = client.request(
            "GET" if body is None else "POST",
            f"http://127.0.0.1:{server['port']}{path}",
            headers={"Authorization": "Bearer " + server["key"]},
            allow_redirects=False,
            timeout=(1, timeout),
            json=body,
        )
        if response.status_code != 200:
            raise RuntimeError(f"SGLang {server['role']} returned HTTP {response.status_code}")
        return response.json()


def _running(server):
    try:
        data = _request(server, "/v1/models")
        return any(item["id"] == "nanomage-" + server["role"] for item in data["data"])
    except (requests.RequestException, RuntimeError, ValueError, KeyError, TypeError):
        return False


def _start_time(pid):
    # A process ID can be recycled after a machine restart.
    return subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    ).stdout.strip()


def _owned(server):
    pid = server["pid"]
    try:
        return (
            pid > 1
            and os.getpgid(pid) == pid
            and bool(server["started"])
            and (_start_time(pid) == server["started"])
        )
    except ProcessLookupError:
        return False


def _stop(server):
    if not _owned(server):
        return
    os.kill(server["pid"], signal.SIGTERM)
    deadline = time.monotonic() + 10
    while _owned(server):
        if time.monotonic() >= deadline:
            os.killpg(server["pid"], signal.SIGKILL)
            break
        time.sleep(0.15)


def _start(role, path):
    if not PYTHON.is_file():
        raise RuntimeError("Run python setup_sglang.py before using SGLang.")
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("PATH", "USER", "HOME", "LANG", "TMPDIR", "LC_ALL", "LOGNAME")
    }
    key = secrets.token_urlsafe(32)
    env.update(
        HF_HUB_OFFLINE="1",
        TOKENIZERS_PARALLELISM="false",
        SGLANG_USE_MLX="0",
        NANOMAGE_SERVER_KEY=key,
        SGLANG_ADMIN_API_KEY=secrets.token_urlsafe(32),
    )
    if role == "fast":
        env.update(
            SGLANG_EXTERNAL_MODEL_PACKAGE="inference.mage",
            SGLANG_EXTERNAL_MM_MODEL_ARCH="MageVLForConditionalGeneration",
            SGLANG_EXTERNAL_MM_PROCESSOR_PACKAGE="inference.mage",
        )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    log = ROOT / f"{role}-server.log"
    with os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
        proc = subprocess.Popen(
            [str(PYTHON), "-m", "inference.server", role, str(port)],
            env=env,
            cwd=PROJECT,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=True,
        )
    server = dict(role=role, port=port, key=key, pid=proc.pid, started=_start_time(proc.pid))
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            json.dump(server, out)
        deadline = time.monotonic() + 150
        while proc.poll() is None and time.monotonic() < deadline:
            if _running(server):
                return server
            time.sleep(0.4)
        raise RuntimeError(f"SGLang {role} startup failed. See {log}")
    except BaseException:
        if proc.poll() is None:
            _stop(server)
        path.unlink(missing_ok=True)
        raise


def service(role, operation="start"):
    if role not in ROLES or operation not in ("start", "status", "stop"):
        raise ValueError("Unknown SGLang service or operation")
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise RuntimeError("Managed SGLang currently requires Apple Silicon.")
    import fcntl

    ROOT.mkdir(parents=True, exist_ok=True)
    path = ROOT / f"{role}-server.json"
    with (ROOT / f"{role}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        server = json.loads(path.read_text()) if path.exists() else None
        if operation == "stop":
            if server:
                _stop(server)
                path.unlink(missing_ok=True)
            return None
        if server and _owned(server):
            if _running(server):
                return server
            if operation == "start":
                raise RuntimeError(
                    f"SGLang {role} is unresponsive. Run python -m inference restart."
                )
        if operation == "start":
            return _start(role, path)
        return None
