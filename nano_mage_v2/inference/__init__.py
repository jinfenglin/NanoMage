"""Local model service for NanoMage v2."""

from .client import VideoResult, describe_video, stream_chat
from .runtime import MODELS, service

__all__ = ["MODELS", "VideoResult", "describe_video", "service", "stream_chat"]
