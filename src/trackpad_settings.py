"""Store the shared trackpad press level for every Decktil keyboard mode."""

import configparser
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile


MIN_LEVEL = 1
DEFAULT_LEVEL = 5
MAX_LEVEL = 9


@dataclass(frozen=True)
class PressureThresholds:
    press: int
    rest: int
    release: int


# Raw Deck sensor units, not grams. Level five keeps the original pressure
# threshold. Leave room above a typical early switch edge for firm levels.
PRESSURE_LEVELS = (
    PressureThresholds(450, 360, 180),
    PressureThresholds(550, 430, 215),
    PressureThresholds(670, 520, 260),
    PressureThresholds(810, 620, 310),
    PressureThresholds(950, 700, 350),
    PressureThresholds(1450, 870, 435),
    PressureThresholds(2150, 1050, 525),
    PressureThresholds(3150, 1250, 625),
    PressureThresholds(4600, 1500, 750),
)


def _path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not base.is_absolute():
        base = Path.home() / ".config"
    return base / "decktil" / "trackpads.ini"


def load() -> int:
    """Keep the keyboard usable if the optional setting cannot be read."""
    try:
        path = _path()
        if not path.is_file():
            return DEFAULT_LEVEL
        settings = configparser.ConfigParser(interpolation=None)
        with path.open(encoding="utf-8") as stream:
            settings.read_file(stream)
        level = settings.getint("Trackpads", "pressureLevel")
    except (OSError, ValueError, configparser.Error):
        return DEFAULT_LEVEL
    return level if MIN_LEVEL <= level <= MAX_LEVEL else DEFAULT_LEVEL


def save(level: int) -> None:
    """Atomically replace the preference so readers never see a partial value."""
    if type(level) is not int or not MIN_LEVEL <= level <= MAX_LEVEL:
        raise ValueError("Invalid trackpad pressure level")
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    try:
        with temporary:
            temporary.write(f"[Trackpads]\npressureLevel={level}\n")
        os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)
