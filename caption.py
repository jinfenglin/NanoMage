"""Print timestamped Mage-VL activity descriptions for a video, camera or live URL."""

import argparse
import math
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import cv2
from PIL import Image

from nanomage.mage import CACHE, MODEL, load_generator

SAMPLE = CACHE / "soccer-broadcast.mp4"
PROMPT = (
    "Describe what is happening in this video in one complete sentence. "
    "Mention actions or changes you can see. Use at most 25 words."
)


def ensure_macos_camera_access():
    """Wait for the macOS prompt before OpenCV tries to open the camera."""
    import AVFoundation as av
    from Foundation import NSDate, NSRunLoop

    device = av.AVCaptureDevice
    status = device.authorizationStatusForMediaType_(av.AVMediaTypeVideo)
    if status == av.AVAuthorizationStatusAuthorized:
        return
    if status == av.AVAuthorizationStatusRestricted:
        raise PermissionError(
            "macOS restricts camera access. Check Screen Time or your Mac's management policy."
        )

    settings = (
        "In System Settings > Privacy & Security > Camera, enable the app running this "
        "command (such as Terminal or VS Code), then quit and reopen that app."
    )
    if status == av.AVAuthorizationStatusNotDetermined:
        print("Waiting for camera permission. Click Allow in the macOS prompt.", file=sys.stderr)
        decision = Future()
        device.requestAccessForMediaType_completionHandler_(
            av.AVMediaTypeVideo, decision.set_result
        )
        # Keep the main run loop responsive while macOS displays the dialog.
        loop = NSRunLoop.currentRunLoop()
        deadline = time.monotonic() + 90
        while not decision.done():
            if time.monotonic() >= deadline:
                raise PermissionError(f"No response to the camera prompt. {settings}")
            loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
        if decision.result():
            return
    raise PermissionError(f"macOS denied camera access. {settings}")


def load_captioner(prompt, device):
    generate = load_generator(device)

    def describe(frames):
        answer = generate(frames, prompt, video=True)
        return " ".join(answer.split()) or "[empty response]"

    return describe


def windows(capture, live, seconds):
    """Sample at 1 Hz, matching Mage-VL's time tags for predecoded frames."""
    fps = capture.get(cv2.CAP_PROP_FPS)
    start = None
    last_second = -1
    frames = []
    index = 0
    while capture.grab():
        if live:
            now = time.monotonic()
            if start is None:
                start = now
            elapsed = now - start
        else:
            elapsed = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if not math.isfinite(elapsed) or (elapsed <= 0 and index):
                if not math.isfinite(fps) or fps <= 0:
                    raise ValueError("Video has neither frame timestamps nor a usable frame rate.")
                elapsed = index / fps
        index += 1
        second = int(elapsed)
        if second <= last_second:
            continue
        # Never treat frames separated by a stream outage as consecutive seconds.
        if frames and second > last_second + 1:
            yield first, frames
            frames = []
        last_second = second
        ok, frame = capture.retrieve()
        if not ok:
            raise ValueError(f"Could not decode the frame at {elapsed:.1f}s.")
        if not frames:
            first = second
            height, width = frame.shape[:2]
            scale = min(1, 512 / max(width, height))
            size = (max(1, round(width * scale)), max(1, round(height * scale)))
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
        frames.append(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
        if len(frames) == seconds:
            yield first, frames
            frames = []
    if not index:
        raise ValueError("The video source opened but supplied no frames.")
    if frames:
        yield first, frames


def run(capture, live, describe, seconds, limit):
    def emit(timestamp, frames):
        print(f"[{timestamp:02d}s] {describe(frames)}", flush=True)

    # Keep draining a live source during inference. Never queue stale windows.
    pending = None
    submitted = 0
    last_frame = None
    last_time = None
    with ThreadPoolExecutor(max_workers=1) as worker:
        for timestamp, frames in windows(capture, live, seconds):
            # Keep the 1 Hz cadence for one-second windows and short file tails.
            # A real adjacent sample supplies context, never a duplicated image.
            end = timestamp + len(frames) - 1
            if (
                len(frames) == 1
                and last_time == timestamp - 1
                and frames[0].size == last_frame.size
            ):
                frames = [last_frame, *frames]
                timestamp = last_time
            last_frame, last_time = frames[-1], end
            if len(frames) < 2:
                continue
            if pending is not None:
                if live and not pending.done():
                    print(f"Skipping {timestamp}s while Mage-VL is busy.", file=sys.stderr)
                    continue
                pending.result()
            pending = worker.submit(emit, timestamp, frames)
            submitted += 1
            if submitted == limit:
                break
        if pending is not None:
            pending.result()
        elif not submitted:
            raise ValueError("Video needs two consecutive sampled frames for Mage-VL.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source",
        nargs="?",
        default=str(SAMPLE),
        help="Video path, camera index (0), or live URL. Defaults to Microsoft's soccer clip.",
    )
    parser.add_argument("--seconds", type=int, default=4, help="Seconds per caption (default 4)")
    parser.add_argument("--limit", type=int, help="Stop after this many captions")
    parser.add_argument("--prompt", default=PROMPT, help="Question to ask about each window")
    parser.add_argument("--device", choices=["auto", "cuda", "mps", "cpu"], default="auto")
    args = parser.parse_args()
    if args.seconds < 1 or (args.limit is not None and args.limit < 1):
        parser.error("--seconds and --limit must be positive")
    if not (MODEL / "model-00002-of-00002.safetensors").is_file():
        parser.error("Run ./setup.sh to download Mage-VL first.")
    source = int(args.source) if args.source.isdecimal() else args.source
    live = isinstance(source, int) or "://" in source
    if not live and not Path(source).is_file():
        parser.error(f"Video file not found: {source}")
    backend = cv2.CAP_ANY
    if isinstance(source, int) and sys.platform == "darwin":
        try:
            ensure_macos_camera_access()
        except PermissionError as error:
            parser.exit(1, f"{error}\n")
        backend = cv2.CAP_AVFOUNDATION
    describe = load_captioner(args.prompt, args.device)
    capture = cv2.VideoCapture(source, backend)
    try:
        if not capture.isOpened():
            if isinstance(source, int):
                parser.exit(
                    1,
                    f"Could not open camera {source}. Check the camera connection, "
                    "close other camera apps or try a different camera index.\n",
                )
            parser.exit(1, "Could not open video. Check the file or stream URL.\n")
        print(
            f"Reading {'live stream' if live else 'video'} at 1 sample/s. Ctrl+C to stop.",
            file=sys.stderr,
        )
        run(capture, live, describe, args.seconds, args.limit)
    except ValueError as error:
        parser.error(str(error))
    finally:
        capture.release()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
