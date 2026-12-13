"""Test the shared QSettings file without reading or replacing the user's settings."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import appearance as store


QML = shutil.which("qml6") or shutil.which("qml") or "/usr/lib/qt6/bin/qml"
CUSTOM = {**store.PRESETS["lagoon"], "preset": "custom", "text": "#AABBCC"}


class ThemeStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / "config")))
        self.path = store._path()

    def test_legacy_file_and_partial_updates_are_independent(self):
        self.assertEqual(store.list_themes(), {})
        self.assertEqual(store.load_style(), store.STYLE_DEFAULTS)
        self.assertFalse(self.path.exists())
        store.save(CUSTOM, number_row=False)
        self.assertEqual(store.load_style(), store.STYLE_DEFAULTS)
        store.save(style={"radius": 0, "showHints": False, "leftPad": "#123abc"})
        store.save({"preset": "ember"})
        store.save(style={"depth": 100, "labelSize": 120, "hintSize": 75})
        self.assertEqual(store.load_style(), {
            "radius": 0, "showHints": False, "leftPad": "#123ABC", "rightPad": "#FFBB59",
            "depth": 100, "labelSize": 120, "hintSize": 75,
        })
        self.assertEqual(store.load()["preset"], "ember")
        self.assertFalse(store.number_row_visible())
        self.assertEqual(store.load_custom(), CUSTOM)

    def test_bad_style_never_partially_applies_palette_or_layout(self):
        store.save(CUSTOM, number_row=False)
        before = self.path.read_bytes()
        for changes in ({"radius": 19}, {"radius": 4.5}, {"radius": True}, {"depth": -1},
                        {"labelSize": 84}, {"hintSize": 126}, {"showHints": "false"},
                        {"leftPad": "#123"}, {"rightPad": "#FFFFFF\n[Appearance]"},
                        {"unexpected": 5}, ["not a mapping"]):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                store.save({"preset": "midnight"}, number_row=True, style=changes)
            self.assertEqual(self.path.read_bytes(), before)

    def test_malformed_values_fall_back_individually(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[Style]\nradius=999\nleftPad=#030303\nrightPad=bad\n"
                             "labelSize=90\nhintSize=abc\nshowHints=maybe\nother=keep\n")
        self.assertEqual(store.load_style(), dict(store.STYLE_DEFAULTS, leftPad="#030303", labelSize=90))
        store.save(style={"radius": 5})
        self.assertIn("other=keep", self.path.read_text())

    def test_save_and_remove_theme_do_not_switch_active_settings(self):
        store.save(CUSTOM, number_row=False, style={"depth": 37})
        store.save({"preset": "midnight"})
        palette, style = store.load(), store.load_style()
        name = store.save_theme("  Лёд и Sky 2  ", {"preset": "porcelain"}, {"radius": 18})
        self.assertEqual(name, "Лёд и Sky 2")
        stored = store.list_themes()[name]
        self.assertEqual(stored["palette"], dict(store.PRESETS["porcelain"], preset="custom"))
        self.assertEqual(stored["style"], dict(style, radius=18))
        stored["palette"]["text"] = "#000000"
        self.assertNotEqual(stored, store.list_themes()[name])
        self.assertEqual(store.load(), palette)
        self.assertEqual(store.load_style(), style)
        store.delete_theme("ЛЁД И sky 2")
        self.assertEqual(store.list_themes(), {})
        self.assertEqual(store.load(), palette)
        self.assertEqual(store.load_style(), style)
        self.assertEqual(store.load_custom(), CUSTOM)
        self.assertFalse(store.number_row_visible())

    def test_system_preview_stores_the_actual_resolved_colors(self):
        first = dict(store.PRESETS["default"], keyStart="#223344")
        store.save_theme("My KDE", first, {"showHints": False})
        store.save_theme("Breeze", dict(first, preset="default"), store.STYLE_DEFAULTS)
        store.save({"preset": "ember"}, style={"depth": 100})
        for entry in store.list_themes().values():
            self.assertEqual(entry["palette"], dict(first, preset="custom"))
            self.assertEqual(entry["style"]["depth"], 55)

    def test_limits_order_and_duplicate_protection(self):
        for name in ("", " ", "...", "АЗ\n[Style]", "[Custom]", "X" * 29, None):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "^name$"):
                store.save_theme(name, CUSTOM, {})
        names = ["Ё" * 28] + [f"Ночь {i}" for i in range(1, 12)]
        for name in names:
            store.save_theme(name, CUSTOM, {})
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "^duplicate$"):
            store.save_theme(" ночь 1 ", {"preset": "ember"}, {})
        with self.assertRaisesRegex(ValueError, "^limit$"):
            store.save_theme("Full", CUSTOM, {})
        with self.assertRaisesRegex(ValueError, "^missing$"):
            store.delete_theme("Unknown")
        self.assertEqual(self.path.read_bytes(), before)
        store.delete_theme(names[0])
        store.save_theme("Extra", CUSTOM, {})
        self.assertEqual(list(store.list_themes()), names[1:] + ["Extra"])

    def test_invalid_library_or_failed_replace_preserves_original(self):
        store.save_theme("Ель", CUSTOM, {})
        before = self.path.read_bytes()
        with patch.object(store.os, "replace", side_effect=OSError("read-only")):
            with self.assertRaises(OSError):
                store.delete_theme("Ель")
        self.assertEqual(self.path.read_bytes(), before)
        self.path.write_bytes(before + b"\n[invalid\n")
        with self.assertRaises(ValueError):
            store.save(style={"depth": 80})
        self.assertEqual(self.path.read_bytes(), before + b"\n[invalid\n")

    @unittest.skipUnless(Path(QML).is_file(), "requires Qt 6 QML")
    def test_qtcore_settings_reads_styles_and_unicode_names(self):
        store.save(CUSTOM, style={"radius": 0, "hintSize": 123, "showHints": False, "leftPad": "#A1B2C3"})
        store.save_theme("Лёд", CUSTOM, {})
        fixture = self.root / "check.qml"
        fixture.write_text("""import QtQml
import QtCore
QtObject {
    property Settings style: Settings {
        location: StandardPaths.writableLocation(StandardPaths.GenericConfigLocation) + "/decktil/appearance.ini"
        category: "Style"
    }
    property Settings saved: Settings { location: style.location; category: "SavedTheme1" }
    Component.onCompleted: Qt.callLater(function() {
        const ok = String(style.value("radius")) === "0" && String(style.value("showHints")) === "false"
            && String(style.value("leftPad")) === "#A1B2C3" && Number(style.value("hintSize")) === 123
            && saved.value("name") === "Лёд"
        Qt.exit(ok ? 0 : 1)
    })
}""", encoding="utf-8")
        env = dict(os.environ, HOME=str(self.root), XDG_RUNTIME_DIR=str(self.root), QT_QPA_PLATFORM="offscreen",
                   QT_QUICK_BACKEND="software", QT_FORCE_STDERR_LOGGING="1")
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(key, None)
        result = subprocess.run([QML, str(fixture)], env=env, text=True, capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
