"""Exercise controller gestures in Qt Quick with a private, offscreen window."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

RUNNER = shutil.which("qmltestrunner") or "/usr/lib/qt6/bin/qmltestrunner"


@unittest.skipUnless(Path(RUNNER).is_file(), "requires Qt Quick Test")
class ControllerGestures(unittest.TestCase):
    def test_controller_selection(self):
        self.run_case("tst_alternates.qml")

    def test_trackpad_pointer_selection(self):
        self.run_case("tst_pointers.qml")

    def test_erase_never_sends_history_navigation(self):
        self.run_case("tst_erase.qml", QT_IM_MODULE="qtvirtualkeyboard",
                      QT_VIRTUALKEYBOARD_DESKTOP_DISABLE="1")

    @unittest.skipUnless(Path("/usr/share/plasma/keyboard/layouts/fallback/main.qml").is_file(),
                         "requires Plasma Keyboard layouts")
    def test_paste_breaks_personal_learning_sequence(self):
        source = Path(__file__).resolve().parents[1] / "src" / "keyboard.py"
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, XDG_RUNTIME_DIR=directory):
            keyboard = runpy.run_path(str(source))
            keyboard["generate_layouts"]()
            self.run_case("tst_paste.qml", QT_IM_MODULE="qtvirtualkeyboard",
                          QT_VIRTUALKEYBOARD_DESKTOP_DISABLE="1",
                          QT_VIRTUALKEYBOARD_LAYOUT_PATH=str(keyboard["layout_root"]))

    def run_case(self, filename, **extra):
        case = Path(__file__).with_name(filename)
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, "XDG_RUNTIME_DIR": directory, "QT_QPA_PLATFORM": "offscreen",
                   "QT_QUICK_BACKEND": "software", **extra}
            for name in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
                env.pop(name, None)
            result = subprocess.run([RUNNER, "-input", str(case)], env=env, capture_output=True,
                                    text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
