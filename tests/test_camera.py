"""Test macOS camera permission handling without accessing a physical camera."""

import io
import sys
import unittest
from contextlib import redirect_stderr
from threading import Timer
from unittest.mock import patch

import caption


@unittest.skipUnless(sys.platform == "darwin", "macOS camera permissions")
class CameraAccessTest(unittest.TestCase):
    def setUp(self):
        import AVFoundation as av

        self.av = av
        device = self.enterContext(patch.object(av, "AVCaptureDevice"))
        self.status = device.authorizationStatusForMediaType_
        self.request = device.requestAccessForMediaType_completionHandler_
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))

    def test_waits_for_first_approval(self):
        self.status.return_value = self.av.AVAuthorizationStatusNotDetermined
        replies = []

        def approve(reply):
            replies.append(True)
            reply(True)

        self.request.side_effect = lambda media, reply: Timer(0.2, approve, [reply]).start()
        caption.ensure_macos_camera_access()
        self.request.assert_called_once()
        self.assertEqual(replies, [True])
        self.assertIn("Click Allow", self.errors.getvalue())

    def test_known_decisions_do_not_prompt(self):
        self.status.return_value = self.av.AVAuthorizationStatusAuthorized
        caption.ensure_macos_camera_access()
        self.status.return_value = self.av.AVAuthorizationStatusDenied
        with self.assertRaisesRegex(PermissionError, "System Settings"):
            caption.ensure_macos_camera_access()
        self.status.return_value = self.av.AVAuthorizationStatusRestricted
        with self.assertRaisesRegex(PermissionError, "restricts"):
            caption.ensure_macos_camera_access()
        self.request.assert_not_called()

    def test_declining_stops_before_model_or_camera(self):
        self.status.return_value = self.av.AVAuthorizationStatusNotDetermined
        self.request.side_effect = lambda media, reply: reply(False)
        with (
            patch.object(sys, "argv", ["caption.py", "0"]),
            patch.object(caption.Path, "is_file", return_value=True),
            patch.object(caption, "load_captioner") as load,
            patch.object(caption.cv2, "VideoCapture") as capture,
            self.assertRaises(SystemExit) as error,
        ):
            caption.main()
        self.assertEqual(error.exception.code, 1)
        self.assertIn("Privacy & Security", self.errors.getvalue())
        load.assert_not_called()
        capture.assert_not_called()
