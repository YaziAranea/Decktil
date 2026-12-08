"""An optional Steam account preference must not disable the keyboard layouts."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class TrackpadScaleTests(unittest.TestCase):
    def test_layouts_survive_stale_or_unreadable_account_config(self):
        source = Path(__file__).resolve().parents[1] / "src" / "keyboard.py"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, XDG_RUNTIME_DIR=tmp):
            spec = importlib.util.spec_from_file_location("decktil_layout", source)
            keyboard = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(keyboard)

            userdata = Path(tmp) / ".steam/steam/userdata"
            healthy, unavailable, stale = [userdata / name / "config/localconfig.vdf"
                                         for name in ("1", "2", "3")]
            for config in (healthy, unavailable, stale):
                config.parent.mkdir(parents=True)
            healthy.write_text('"keyboard_trackpad_typing_scale" "1.75"\n')
            stale.symlink_to(stale.with_name("missing.vdf"))
            unavailable.mkdir()  # Cannot be opened as a preferences file.
            # A normal SteamOS desktop user cannot open another user's file.
            if os.geteuid() != 0:
                denied = userdata / "4/config/localconfig.vdf"
                denied.parent.mkdir(parents=True)
                denied.write_text('"keyboard_trackpad_typing_scale" "3.0"\n')
                denied.chmod(0)
            os.utime(healthy, (1, 1))
            keyboard.SYSTEM = Path(tmp) / "system"
            language = keyboard.SYSTEM / "fallback"
            language.mkdir(parents=True)
            (language / "main.qml").write_text("KeyboardLayout {\n    KeyboardRow {\n        HideKeyboardKey {}\n    }\n}\n")
            for expected in (1.75, 1.0):
                for gaming in (False, True):
                    with self.subTest(scale=expected, gaming=gaming):
                        keyboard.layout_root = Path(tmp) / f"layouts-{expected}-{gaming}"
                        keyboard.generate_layouts(gaming=gaming)
                        page = (keyboard.layout_root / "fallback/main.qml").read_text()
                        self.assertIn(f"typingScale: {expected}" + (";" if gaming else " "), page)
                        self.assertIn("DeckGameWordRow {" if gaming else "DeckWordRow {", page)
                healthy.unlink(missing_ok=True)
