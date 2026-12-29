#!/bin/sh
# Run inside the default WSL distribution, with the Windows checkout as cwd.
set -eu
export VIRTUAL_ENV="$HOME/.cache/nanomage-v2/sglang"
export PATH="$VIRTUAL_ENV/bin:$HOME/.local/bin:$PATH"
if [ "${1:-}" = setup ]; then
    if ! command -v uv >/dev/null; then
        echo "Install uv inside WSL, then run setup_grid_windows.py again." >&2
        exit 1
    fi
    if [ ! -x "$VIRTUAL_ENV/bin/python" ]; then
        uv venv --python 3.12 "$VIRTUAL_ENV"
    fi
    UV_HTTP_TIMEOUT=300 uv pip install --python "$VIRTUAL_ENV/bin/python" 'sglang==1.0.1' 'av==19.1.0'
    exec "$VIRTUAL_ENV/bin/python" -c 'import torch, sglang; print(torch.cuda.get_device_name(0))'
fi
exec "$VIRTUAL_ENV/bin/python" -u -m inference.cuda_worker
