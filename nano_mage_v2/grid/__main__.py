import argparse
import sys
from contextlib import nullcontext

import uvicorn

from .server import application


def main():
    parser = argparse.ArgumentParser(description="Run the NanoMage voice grid locally.")
    parser.add_argument("--size", default="10x10", help="Rows x columns, each 2–30")
    parser.add_argument("--rounds", default=10, type=int)
    parser.add_argument("--port", default=8791, type=int)
    parser.add_argument(
        "--no-prefill", action="store_true", help="Run the grid without background visual encoding"
    )
    args = parser.parse_args()
    worker = None
    if sys.platform == "win32":
        from inference.cuda import CudaWorker

        worker = CudaWorker()
    try:
        rows, cols = map(int, args.size.lower().replace("×", "x").split("x"))
        app = application(
            args.port, rows, cols, args.rounds,
            prefill=not args.no_prefill,
            policy=worker.policy if worker else None,
        )
    except ValueError:
        parser.error("Use --size 2x2 to 30x30, --rounds 1 to 500 and a valid port.")
    if worker:
        print("Loading Mage-VL with SGLang on WSL CUDA...", flush=True)
    with worker or nullcontext():
        print(f"NanoMage voice grid · http://127.0.0.1:{args.port}", flush=True)
        uvicorn.run(
            app,
            host="127.0.0.1",
            port=args.port,
            ws_max_size=2**20,
            ws_max_queue=16,
            access_log=False,
            log_level="warning",
        )


if __name__ == "__main__":
    main()
