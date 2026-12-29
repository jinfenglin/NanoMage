"""Start, inspect or stop the local model services."""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

from .runtime import MODELS, service


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("start", "status", "stop", "restart"))
    cli.add_argument("role", choices=(*MODELS, "both"), nargs="?", default="both")
    args = cli.parse_args()
    roles = list(MODELS) if args.role == "both" else [args.role]

    def manage(role):
        if args.action == "restart":
            service(role, "stop")
        server = service(role, "start" if args.action == "restart" else args.action)
        state = (
            "stopped"
            if not server
            else f"ready on 127.0.0.1:{server['port']} (PID {server['pid']})"
        )
        print(f"{role} · {MODELS[role]} · {state}", flush=True)

    try:
        with ThreadPoolExecutor(max_workers=len(roles)) as pool:
            list(pool.map(manage, roles))
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
