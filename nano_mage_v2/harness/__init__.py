"""NanoMage v2 desktop execution boundary. Importing this package does not start services."""

from .actions import resolve
from .core import Adapter, Receipt, Target
from .action_queue import ActionQueue

Harness = ActionQueue  # Existing one-step clients share the same FIFO.

__all__ = ["ActionQueue", "Adapter", "Harness", "Receipt", "Target", "resolve", "macos_harness"]


def macos_harness(*, screen=None, window=None, execute=False, allow_keyboard=False):
    """Create a queue for a selected macOS display or window."""
    import sys

    if sys.platform != "darwin":
        raise RuntimeError("The macOS harness requires macOS")
    try:
        from .macos import MacOS
    except ImportError as exc:
        raise RuntimeError("Install requirements-harness.txt to use the macOS harness") from exc

    return Harness(
        MacOS(screen=screen, window=window), execute=execute, allow_keyboard=allow_keyboard
    )
