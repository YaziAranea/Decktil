"""Exercise the real packaged dictionaries and Qt worker without a live editor."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "src"
QML = shutil.which("qml6") or "/usr/lib/qt6/bin/qml"


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        spec = importlib.util.spec_from_file_location("layout", SOURCE / "keyboard.py")
        self.kb = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.root)):
            spec.loader.exec_module(self.kb)

    def test_cached_models_recover_from_corruption_and_mode_changes(self):
        self.kb.write_worker(self.root, "ru", False)
        for name in ("DeckData.mjs", "DeckQuick.js"):
            path = self.root / name
            saved = path.read_bytes()
            path.write_bytes(saved[:-210])
            self.kb.write_worker(self.root, "ru", False)
            self.assertEqual(path.read_bytes(), saved)
        with patch.object(self.kb, "dictionary_text", side_effect=AssertionError("cache missed")):
            self.kb.write_worker(self.root, "ru", False)
        self.kb.write_worker(self.root, "en", True)
        self.assertIn("spellCheck = false", (self.root / "DeckData.mjs").read_text())
        self.assertIn('export const inflections = ""', (self.root / "DeckData.mjs").read_text())

    @unittest.skipUnless(Path(QML).is_file(), "Qt 6 QML runner required")
    def test_live_worker_ignores_outdated_context(self):
        for name in ("DeckSuggestions.qml", "DeckPrediction.js", "DeckGrammar.js"):
            shutil.copyfile(SOURCE / name, self.root / name)
        for code in ("ru", "en"):
            with self.subTest(code=code):
                self.kb.write_worker(self.root, code, False)
                case = self.root / "worker.qml"
                template = Path(__file__).with_name("worker.qml").read_text()
                case.write_text(template.replace("LANG_RU", str(code == "ru").lower()))
                result = subprocess.run(
                    [QML, str(case)], capture_output=True, text=True, timeout=25,
                    env=dict(PATH=os.defpath, HOME=str(self.root), XDG_RUNTIME_DIR=str(self.root),
                             QT_QPA_PLATFORM="offscreen", QT_FORCE_STDERR_LOGGING="1", QT_QUICK_BACKEND="software", LANG="C.UTF-8"))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
