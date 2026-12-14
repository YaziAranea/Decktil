"""Check Decktil's shared pressure setting in an isolated configuration tree."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import trackpad_settings as settings


class TrackpadSettingsTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.home / "custom config"
        self.path = self.config / "decktil" / "trackpads.ini"
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.config)))

    def test_reading_the_default_creates_nothing(self):
        self.assertEqual(settings.load(), 5)
        self.assertFalse(self.config.exists())

    def test_all_levels_persist_without_touching_appearance(self):
        self.path.parent.mkdir(parents=True)
        theme = self.path.with_name("appearance.ini")
        theme.write_bytes(b"[Appearance]\npreset=graphite\n")
        for level in range(1, 10):
            settings.save(level)
            self.assertEqual(settings.load(), level)
        self.assertTrue(self.path.is_file())
        self.assertEqual(theme.read_bytes(), b"[Appearance]\npreset=graphite\n")

    def test_home_fallback_and_separate_config_roots(self):
        settings.save(9)
        with patch.dict(os.environ, XDG_CONFIG_HOME=""):
            self.assertEqual(settings.load(), 5)
            settings.save(1)
            self.assertTrue((self.home / ".config/decktil/trackpads.ini").is_file())
        with patch.dict(os.environ, XDG_CONFIG_HOME="relative"):
            self.assertEqual(settings.load(), 1)
        self.assertEqual(settings.load(), 9)

    def test_invalid_inputs_cannot_overwrite_a_saved_level(self):
        settings.save(3)
        for invalid in [None, True, False, 0, -1, 10, 2.0, "4"]:
            with self.subTest(level=invalid), self.assertRaises(ValueError):
                settings.save(invalid)
        self.assertEqual(settings.load(), 3)

    def test_invalid_and_unreadable_files_fall_back_without_rewriting(self):
        self.path.parent.mkdir(parents=True)
        for content in (b"\xff", b"broken", b"[Unknown]\npressureLevel=3\n", b"[Trackpads]\n",
                        b"[Trackpads]\npressureLevel=2.5", b"[Trackpads]\npressureLevel=0",
                        b"[Trackpads]\npressureLevel=10", b"[Trackpads]\npressureLevel=2\npressureLevel=3"):
            with self.subTest(content=content):
                self.path.write_bytes(content)
                self.assertEqual(settings.load(), 5)
                self.assertEqual(self.path.read_bytes(), content)
        settings.save(8)
        with patch.object(Path, "open", side_effect=PermissionError):
            self.assertEqual(settings.load(), 5)
        self.assertEqual(settings.load(), 8)

    def test_failed_replace_preserves_the_old_file_and_cleans_up(self):
        settings.save(7)
        with patch.object(settings.os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            settings.save(1)
        self.assertEqual(settings.load(), 7)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
