"""Timestamped input streams. Time is in seconds since the start of capture."""

from .screen import FrameBuffer, VideoClip
from .speech import Phrase, SpeechBuffer

__all__ = ["FrameBuffer", "VideoClip", "Phrase", "SpeechBuffer"]
