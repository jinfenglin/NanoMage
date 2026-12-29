"""Entrypoint for a private SGLang process in the isolated serving environment."""

import os
import sys


def main():
    from sglang.launch_server import (
        kill_process_tree,
        load_plugins,
        prepare_server_args,
        run_server,
    )

    role = sys.argv[1]
    from .runtime import ROOT, MODELS

    fast = role == "fast"
    model = ROOT / MODELS[role]
    if fast:
        # The trusted Mage processor calls AutoTokenizer without forwarding
        # trust_remote_code. Register just this checkout's local config.
        from transformers import AutoConfig

        config = AutoConfig.from_pretrained(model, trust_remote_code=True, local_files_only=True)
        AutoConfig.register(config.model_type, type(config), exist_ok=True)
    flags = [
        "--model-path",
        str(model),
        "--served-model-name",
        "nanomage-" + role,
        "--host",
        "127.0.0.1",
        "--port",
        sys.argv[2],
        "--api-key",
        os.environ.pop("NANOMAGE_SERVER_KEY"),
        "--device",
        "mps",
        "--disable-overlap-schedule",
        "--attention-backend",
        "torch_native",
        "--sampling-backend",
        "pytorch",
        "--grammar-backend",
        "llguidance",
        # Bound actual KV allocation by token count. Allow for the other
        # worker's weights when the MPS memory profiler samples both loads.
        "--mem-fraction-static",
        "0.65",
        "--context-length",
        "8192",
        "--max-total-tokens",
        "12288",
        "--max-running-requests",
        "1",
        "--log-level",
        "error",
    ]
    if fast:
        flags.extend(
            [
                "--trust-remote-code",
                "--chunked-prefill-size",
                "-1",
                "--skip-server-warmup",
                "--mm-processor-worker-num",
                "1",
            ]
        )
    load_plugins()
    try:
        run_server(prepare_server_args(flags))
    finally:
        kill_process_tree(os.getpid(), include_parent=False)


if __name__ == "__main__":
    main()
