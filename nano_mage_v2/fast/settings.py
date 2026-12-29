"""Local desktop defaults. Every connection gets an immutable snapshot."""

from dataclasses import asdict, dataclass, field, fields
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from streams.cadence import TASK_FPS
from .context import MAX_TURNS
from .loop import MAX_FULL_REVIEWS, TURN_TIMEOUT
from .policy import MAX_BURST


SETTINGS_FILE = Path(__file__).resolve().parents[1] / ".runtime" / "desktop-settings.json"


def integer(default, minimum, maximum):
    return field(default=default, metadata={"min": minimum, "max": maximum})


@dataclass(frozen=True)
class DesktopSettings:
    max_actions: int = integer(6, 1, 12)
    max_burst: int = integer(MAX_BURST, 1, MAX_BURST)
    full_reviews: int = integer(MAX_FULL_REVIEWS, 1, 5)
    turn_timeout: int = integer(int(TURN_TIMEOUT), 30, 300)
    task_fps: int = integer(TASK_FPS, 5, 15)
    history_turns: int = integer(MAX_TURNS, 0, MAX_TURNS)
    focus_settle_ms: int = integer(40, 20, 100)
    prefill: bool = True

    def __post_init__(self):
        for item in fields(self):
            value = getattr(self, item.name)
            if type(value) is not item.type:
                raise ValueError(f"Invalid value for {item.name}.")
            if item.type is int:
                low, high = item.metadata["min"], item.metadata["max"]
                if not low <= value <= high:
                    raise ValueError(f"{item.name} must be between {low} and {high}.")

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or raw.keys() != {item.name for item in fields(cls)}:
            raise ValueError("Expected a complete set of desktop settings.")
        return cls(**raw)

    def payload(self):
        return {
            "values": asdict(self),
            "defaults": asdict(DesktopSettings()),
            "limits": {item.name: dict(item.metadata) for item in fields(self)},
        }


def load(path=SETTINGS_FILE):
    try:
        data = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return DesktopSettings()
    try:
        return DesktopSettings.parse(json.loads(data))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Saved settings are invalid. Open Settings and save new values.") from exc


def save(settings, path=SETTINGS_FILE):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        try:
            json.dump(asdict(settings), tmp, indent=2)
            tmp.write("\n")
            tmp.flush()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
