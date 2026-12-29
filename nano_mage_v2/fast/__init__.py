"""Fast desktop control. This package uses only the video model, never a slow planner."""

from .loop import FastLoop
from .policy import Decision, MagePolicy, Review

__all__ = ["FastLoop", "Decision", "MagePolicy", "Review"]
