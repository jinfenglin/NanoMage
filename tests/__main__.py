"""Run the suite with the OpenCV and PyAV FFmpeg libraries in separate processes."""

from pathlib import Path
import subprocess
import sys


def main():
    directory = Path(__file__).resolve().parent
    modules = sorted(f"tests.{path.stem}" for path in directory.glob("test_*.py"))
    opencv = {"tests.test_camera", "tests.test_stream"}
    failed = False
    for use_opencv in (False, True):
        group = [module for module in modules if (module in opencv) == use_opencv]
        if group:
            result = subprocess.run(
                [sys.executable, "-m", "unittest", "-v", *group], cwd=directory.parent
            )
            failed |= result.returncode != 0
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
