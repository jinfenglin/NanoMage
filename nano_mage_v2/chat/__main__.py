"""Chat with either local model from the terminal or a browser."""

import argparse
import sys

from inference import MODELS
from . import Chat


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model", choices=MODELS, default="slow")
    cli.add_argument("--web", action="store_true", help="Run the local browser chat")
    cli.add_argument("--port", type=int, default=8787)
    cli.add_argument("prompt", nargs="?", help="Send one message and exit")
    args = cli.parse_args()
    if args.web:
        from .web import serve

        serve(args.port, args.model)
        return
    chat = Chat(args.model)
    if not args.prompt and sys.stdin.isatty():
        print("NanoMage · /fast, /slow, /new or /quit · Ctrl+C cancels a reply")
    while True:
        try:
            text = args.prompt or input("You › " if sys.stdin.isatty() else "")
            if not text.strip():
                continue
            if text in ("/quit", "/exit"):
                return
            if text == "/new":
                chat.reset()
            elif text in ("/fast", "/slow"):
                chat.select(text[1:])
            else:
                if not args.prompt:
                    print(f"{MODELS[chat.role]} › ", end="", flush=True)
                for part in chat.reply(text):
                    print(part, end="", flush=True)
                print()
        except EOFError:
            return
        except KeyboardInterrupt:
            print("\nCancelled.", file=sys.stderr)
        except (OSError, RuntimeError, ValueError) as exc:
            if args.prompt:
                sys.exit(str(exc))
            print(f"\n{exc}", file=sys.stderr)
        if args.prompt:
            return


if __name__ == "__main__":
    main()
