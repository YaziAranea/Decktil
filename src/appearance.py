"""Store Decktil's keyboard palette in an INI file readable by QtCore.Settings."""

from collections.abc import Mapping
import configparser
from contextlib import contextmanager, suppress
import fcntl
import os
from pathlib import Path
import re
import tempfile
import time
import unicodedata


COLORS = ("backgroundStart", "backgroundEnd", "keyStart", "keyEnd", "text", "accent")
DIRECTIONS = ("vertical", "horizontal", "flow")
STYLE_DEFAULTS = {
    "radius": 10, "depth": 55, "labelSize": 100, "hintSize": 100,
    "leftPad": "#52C9FF", "rightPad": "#FFBB59", "showHints": True,
}
STYLE_LIMITS = {"radius": (0, 18), "depth": (0, 100), "labelSize": (85, 120), "hintSize": (75, 125)}
MAX_THEMES = 12
MAX_THEME_NAME = 28
# Keep user-supplied text in UTF-8 values, never in QSettings keys or group names.
_SLOTS = tuple(f"SavedTheme{i}" for i in range(1, MAX_THEMES + 1))


def _palette(background_start, background_end, key_start, key_end, text, accent, direction):
    return dict(zip((*COLORS, "direction"), (background_start, background_end, key_start,
                                            key_end, text, accent, direction)))


# The default swatch represents Breeze Dark in previews; the keyboard follows the actual KDE theme.
PRESETS = {
    "default": _palette("#31363B", "#31363B", "#454B50", "#454B50", "#FCFCFC", "#3DAEE9", "vertical"),
    "porcelain": _palette("#EBE5DB", "#CDD3DC", "#FFFCF6", "#F2F0EF", "#252B36", "#2857BA", "vertical"),
    "midnight": _palette("#121B31", "#2D2847", "#39435B", "#2F304B", "#F5F4FF", "#AFA6FF", "vertical"),
    "lagoon": _palette("#112F38", "#164E51", "#28585D", "#23434D", "#F2FFFA", "#78E7C0", "horizontal"),
    "aurora": _palette("#0B2936", "#261941", "#115865", "#593E86", "#F0FEFF", "#59F5D7", "flow"),
    "iris": _palette("#23173D", "#421933", "#463B7C", "#853959", "#FFF6FF", "#FFADCE", "flow"),
    "carbon": _palette("#080A0D", "#16191E", "#292C31", "#202328", "#FAFAFA", "#CCF259", "vertical"),
    "matcha": _palette("#D5DCBF", "#93C2BF", "#FFFCE6", "#B4F4E7", "#173631", "#13665B", "flow"),
    "ember": _palette("#321D27", "#513025", "#66424A", "#50313A", "#FFF3E8", "#FFB270", "horizontal"),
}


def readable_ink(palette):
    """Choose black or white by its worst contrast across the key and panel gradients."""
    def channels(key):
        value = palette[key]
        return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def linear(value):
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    luminances = []
    for surface in ("key", "background"):
        start, end = channels(surface + "Start"), channels(surface + "End")
        # Each RGB channel interpolates before conversion to relative luminance.
        # Opposing channel changes can make the middle darker than either end.
        for step in range(65):
            position = step / 64
            rgb = (linear(a + (b - a) * position) for a, b in zip(start, end))
            red, green, blue = rgb
            luminances.append(0.2126 * red + 0.7152 * green + 0.0722 * blue)
    black_contrast = (min(luminances) + 0.05) / 0.05
    white_contrast = 1.05 / (max(luminances) + 0.05)
    return "#000000" if black_contrast >= white_contrast else "#FFFFFF"


def _path():
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "decktil" / "appearance.ini"


def _read(path, *, for_update=False):
    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = str
    try:
        with path.open(encoding="utf-8") as stream:
            config.read_file(stream)
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError, configparser.Error) as error:
        # The keyboard can fall back to defaults, but a write must not silently
        # replace a malformed or unreadable library with an empty one.
        if for_update:
            raise ValueError("Не удалось прочитать настройки оформления") from error
        config.clear()
    return config


def _color(value):
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
        raise ValueError("Цвет должен быть записан в формате #RRGGBB")
    return value.upper()


def _validated(config):
    if not hasattr(config, "get"):
        raise ValueError("Ожидалась палитра клавиатуры")
    preset = config.get("preset")
    if isinstance(preset, str) and preset in PRESETS:
        return {"preset": preset, **PRESETS[preset]}
    if preset != "custom":
        raise ValueError("Неизвестная тема клавиатуры")
    result = {"preset": preset}
    for field in COLORS:
        result[field] = _color(config.get(field))
    if config.get("direction") not in DIRECTIONS:
        raise ValueError("Неизвестное направление градиента")
    result["direction"] = config["direction"]
    return result


def _active_palette(config):
    with suppress(KeyError, ValueError):
        return _validated(config["Appearance"])
    return _validated({"preset": "default"})


def load():
    return _active_palette(_read(_path()))


def load_custom():
    config = _read(_path())
    with suppress(KeyError, ValueError):
        return _validated({**config["Custom"], "preset": "custom"})
    return None


def number_row_visible():
    try:
        return _read(_path()).getboolean("Layout", "numberRow", fallback=True)
    except ValueError:
        return True


@contextmanager
def _editing():
    """Serialize read-modify-replace across all manager windows."""
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (path.parent / ".appearance.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        settings = _read(path, for_update=True)
        yield settings
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as file:
            temporary = Path(file.name)
            try:
                settings.write(file, space_around_delimiters=False)
                file.flush()
                if path.exists():
                    # QSettings compares timestamps at millisecond resolution.
                    stamp = max(time.time_ns(), path.stat().st_mtime_ns + 1_000_000)
                    os.utime(temporary, ns=(stamp, stamp))
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)


def _style_value(key, value):
    if key in STYLE_LIMITS:
        low, high = STYLE_LIMITS[key]
        if type(value) is int and low <= value <= high:
            return value
    elif key == "showHints" and type(value) is bool:
        return value
    elif key in ("leftPad", "rightPad"):
        return _color(value)
    raise ValueError("Некорректный параметр оформления")


def _style_changes(values):
    if not isinstance(values, Mapping):
        raise ValueError("Ожидались параметры оформления")
    return {key: _style_value(key, value) for key, value in values.items()}


def _style_from(section):
    result = STYLE_DEFAULTS.copy()
    for key in result:
        if key not in section:
            continue
        value = section[key]
        with suppress(ValueError):
            if key in STYLE_LIMITS:
                value = int(value)
            elif key == "showHints":
                value = configparser.ConfigParser.BOOLEAN_STATES.get(value.lower())
            result[key] = _style_value(key, value)
    return result


def _write_style(section, values):
    for key, value in values.items():
        section[key] = str(value).lower() if type(value) is bool else str(value)


def load_style():
    settings = _read(_path())
    return _style_from(settings["Style"] if "Style" in settings else {})


_KEEP_PALETTE = object()


def save(config=_KEEP_PALETTE, *, number_row=None, style=None):
    """Apply only the changed sections and style keys in a single transaction."""
    selected = _validated(config) if config is not _KEEP_PALETTE else None
    changes = _style_changes(style) if style is not None else {}
    with _editing() as settings:
        if number_row is not None:
            if not settings.has_section("Layout"):
                settings.add_section("Layout")
            settings.set("Layout", "numberRow", "true" if number_row else "false")
        if changes:
            if "Style" not in settings:
                settings.add_section("Style")
            _write_style(settings["Style"], changes)
        if selected is None:
            selected = _active_palette(settings)
        else:
            settings["Appearance"] = selected
            if selected["preset"] == "custom":
                settings["Custom"] = selected
    return selected


def _theme_name(value):
    if not isinstance(value, str):
        raise ValueError("name")
    name = unicodedata.normalize("NFC", value.strip(" "))
    if (not 1 <= len(name) <= MAX_THEME_NAME or not re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9 ._-]+", name)
            or not any(ch.isalnum() for ch in name)):
        raise ValueError("name")
    return name


def _themes(settings):
    for slot in settings.sections():
        if slot in _SLOTS:
            section = settings[slot]
            with suppress(KeyError, ValueError):
                name = _theme_name(section["name"])
                palette = _validated({**section, "preset": "custom"})
                yield slot, name, {"palette": palette, "style": _style_from(section)}


def list_themes():
    """Return independent snapshots in save order, skipping broken entries."""
    return {name: theme for _, name, theme in _themes(_read(_path()))}


def save_theme(name, palette, style):
    """Save a reusable palette and style without switching the active keyboard."""
    name = _theme_name(name)
    if not isinstance(palette, Mapping):
        raise ValueError("Ожидалась палитра клавиатуры")
    # Store resolved colors, even if a later version changes a built-in theme.
    base = _validated(palette) if "preset" in palette else {}
    colors = _validated({**base, **palette, "preset": "custom"})
    changes = _style_changes(style)
    with _editing() as settings:
        if any(key.casefold() == name.casefold() for _, key, _ in _themes(settings)):
            raise ValueError("duplicate")
        slot = next((key for key in _SLOTS if key not in settings), None)
        if slot is None:
            raise ValueError("limit")
        settings[slot] = {"name": name, **colors}
        current = _style_from(settings["Style"] if "Style" in settings else {})
        _write_style(settings[slot], {**current, **changes})
    return name


def delete_theme(name):
    name = _theme_name(name)
    with _editing() as settings:
        for slot, key, _ in _themes(settings):
            if key.casefold() == name.casefold():
                settings.remove_section(slot)
                return
        raise ValueError("missing")
