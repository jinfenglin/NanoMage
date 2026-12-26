"""Replay Microsoft's sample over loopback and check real Mage-VL captions."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import sys
import time
import unittest
from threading import Thread

import cv2

from caption import SAMPLE


class Replay(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.end_headers()
        video = cv2.VideoCapture(str(SAMPLE))
        try:
            # Send every third frame, paced by the clip's presentation timestamps.
            start = time.monotonic()
            for index in range(int(video.get(cv2.CAP_PROP_FRAME_COUNT))):
                if not video.grab():
                    break
                if index % 3:
                    continue
                ok, frame = video.retrieve()
                if not ok:
                    break
                ok, jpeg = cv2.imencode(".jpg", frame)
                if not ok:
                    break
                elapsed = video.get(cv2.CAP_PROP_POS_MSEC) / 1000
                time.sleep(max(0, start + elapsed - time.monotonic()))
                header = (
                    f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {jpeg.size}\r\n\r\n"
                )
                self.wfile.write(header.encode() + jpeg.tobytes() + b"\r\n")
        except ConnectionError:
            pass  # --limit closes the connection before the clip ends.
        finally:
            video.release()


class StreamTest(unittest.TestCase):
    def test_live_captions(self):
        self.assertTrue(SAMPLE.is_file(), "Run ./setup.sh to download the sample.")
        with HTTPServer(("127.0.0.1", 0), Replay) as server:
            Thread(target=server.handle_request, daemon=True).start()
            url = f"http://127.0.0.1:{server.server_port}/sample.mjpg"
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[1] / "caption.py"), url, "--limit", "3"],
                check=True,
                text=True,
                stdout=subprocess.PIPE,
                timeout=120,
            )
        print(result.stdout, end="")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertRegex(line, r"^\[\d+s\] \w")
        starts = [int(line.split("s]")[0][1:]) for line in lines]
        self.assertEqual(starts[0], 0)
        self.assertTrue(starts[0] < starts[1] < starts[2])


if __name__ == "__main__":
    unittest.main()
