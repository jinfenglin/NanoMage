"""Keyboard recipient management shared by native adapters."""

from .manager import FocusBackend, FocusContext, FocusManager, Recipient
from .verification import TextState

__all__ = ["FocusBackend", "FocusContext", "FocusManager", "Recipient", "TextState"]
