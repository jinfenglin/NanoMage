"""Load desktop APIs only when a native command needs them."""

import sys


def backend():
    if sys.platform == "win32":
        from . import windows

        return windows
    if sys.platform == "darwin":
        from . import macos

        return macos
    raise RuntimeError("Native window access requires Windows 10/11 or macOS 14+")


def review_window():
    if sys.platform == "win32":
        from .windows_ui import review_window as open_demo
    else:
        from .demo import review_window as open_demo

    return open_demo()
