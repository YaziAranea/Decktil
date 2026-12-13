"""KDE desktop selection, X11 update/restore and Wayland isolation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup
import x11_setup


class Detection(unittest.TestCase):
    def test_session_type_wins_over_toolkit_and_xwayland(self):
        kde = dict(XDG_CURRENT_DESKTOP="KDE:Plasma", DISPLAY=":81")
        for env, expected in (
                (dict(kde, XDG_SESSION_TYPE="wayland", GDK_BACKEND="x11"), "wayland"),
                (dict(XDG_CURRENT_DESKTOP="KDE", XDG_SESSION_TYPE="wayland"), "wayland"),
                (dict(kde, XDG_SESSION_TYPE="x11"), "x11"),
                (dict(kde, XDG_SESSION_TYPE="x11", DISPLAY=""), None),
                (dict(kde, XDG_SESSION_TYPE="x11", GAMESCOPE_WAYLAND_DISPLAY="gamescope-0"), None),
                (dict(kde, XDG_SESSION_TYPE="wayland", GAMESCOPE_WAYLAND_DISPLAY="gamescope-0"), None),
                (dict(kde, XDG_CURRENT_DESKTOP="GNOME", XDG_SESSION_TYPE="x11"), None),
                (dict(kde, XDG_SESSION_TYPE="tty"), None), (kde, None)):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                self.assertEqual(setup.desktop_backend(), expected)
                self.assertEqual(setup.desktop_session(), expected is not None)

    def test_wayland_never_loads_x11_adapter(self):
        with patch.dict(os.environ, dict(XDG_CURRENT_DESKTOP="KDE", DISPLAY=":81",
                                        XDG_SESSION_TYPE="wayland"), clear=True), \
                patch.object(setup, "x11_adapter", side_effect=AssertionError), \
                patch.object(setup, "installation", return_value=("missing", False, None)), \
                patch.object(setup, "fullscreen_installer"), patch.object(setup, "load_mode", return_value={}), \
                patch.object(setup.personal, "enabled", return_value=False), patch.object(setup.browser_config, "status", return_value={}):
            self.assertEqual(setup.status({})["desktop_backend"], "wayland")


class Installer(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(folder)
        self.enterContext(patch.dict(os.environ, dict(XDG_CURRENT_DESKTOP="KDE", DISPLAY=":81",
                                                       XDG_SESSION_TYPE="x11"), clear=True))
        self.enterContext(patch.object(os, "geteuid", return_value=1000))
        self.enterContext(patch.multiple(setup, DATA=root / "data", APP=root / "data/app",
                                       STATE_DIR=root / "state", MANIFEST=root / "state/install.json",
                                       UNIT=root / "units" / setup.UNIT_NAME, ROOT=root / "steam",
                                       TEMPLATE=root / "steam/template", HELPER=root / "app/helper"))
        self.pack = setup.fullscreen_installer()
        self.x = x11_setup.Desktop(setup)
        self.x.pack = self.pack
        self.enterContext(patch.object(setup, "x11_adapter", return_value=self.x))
        self.enterContext(patch.object(setup, "preflight"))
        self.enterContext(patch.object(setup, "unit_state", return_value=(False, True)))
        self.enterContext(patch.object(setup, "snapshot", side_effect=AssertionError("Wayland KWin call")))
        self.enterContext(patch.object(setup, "panel_state", side_effect=AssertionError("Wayland panel")))
        self.enterContext(patch.object(setup, "switch_mode", side_effect=AssertionError("Wayland switch")))
        self.enterContext(patch.object(setup, "store_mode", side_effect=AssertionError("Wayland settings")))
        self.id = 0x90000001
        self.install = self.enterContext(patch.object(setup, "installation", return_value=("manual", True, self.id)))
        setup.APP.mkdir(parents=True)
        (setup.APP / "profile.py").write_text(f"KEYBOARD = {self.id}\n")
        self.active = self.enabled = self.fail_once = False
        self.calls = []
        self.pack.systemctl = self.systemctl
        self.pack.unit_flags = lambda name: dict(active=self.active, enabled=self.enabled, failed=False)
        self.pack.prepare_release = self.release
        self.revision = 0
        self.before = {"enabled": False, "format": 1, "files": {}}

    def release(self, *, x11_base):
        self.assertEqual(x11_base, self.x.base)
        self.revision += 1
        target = f"releases/{self.revision:064x}"
        directory = x11_base / target / "experimental/gaming"
        directory.mkdir(parents=True)
        (directory / "x11_session.py").write_text("pass")
        return target

    def systemctl(self, action, *args):
        self.calls.append(action)
        if action != "daemon-reload":
            self.assertEqual(args[-1], x11_setup.NAME)
        if action == "enable":
            self.enabled = True
        elif action == "disable":
            self.enabled = False
            if "--now" in args:
                self.active = False
        elif action == "start":
            if self.fail_once:
                self.fail_once = False
                raise subprocess.CalledProcessError(1, ["systemctl", "start"])
            self.active = True
        elif action == "stop":
            self.active = False
        elif action == "is-enabled":
            self.assertTrue(self.enabled)
        elif action == "is-active":
            self.assertTrue(self.active)

    def test_install_update_switch_off_and_uninstall(self):
        self.assertEqual(setup.status(self.before)["mode"], "steam")
        for _ in range(2):
            setup.switch_all(self.before, "plasma")
            status = setup.status(self.before)
            self.assertEqual((status["desktop_backend"], status["mode"]), ("x11", "plasma"))
            self.assertNotIn("big_picture", status)
            self.assertIn("ConditionEnvironment=XDG_SESSION_TYPE=x11", self.x.unit.read_text())
            self.assertIn("Type=notify", self.x.unit.read_text())
            self.assertFalse(setup.MANIFEST.exists())
            self.assertFalse(self.x.pending.exists())
        self.assertFalse(setup.UNIT.exists())
        setup.switch_all(self.before, "steam")
        self.assertFalse(self.active or self.enabled)
        self.assertEqual(setup.status(self.before)["mode"], "steam")
        self.x.remove(self.before)
        self.assertFalse(self.x.unit.exists())
        self.assertIsNone(self.pack.current_release(self.x.base))
        self.assertEqual(setup.configured_shortcut(), self.id)

    def test_first_activation_verifies_the_steam_shortcut_without_enabling_wayland(self):
        self.install.return_value = ("managed", True, None)
        self.assertFalse(setup.status(self.before)["setup_complete"])
        with patch.object(setup, "lookup", return_value=self.id), patch.object(setup, "cmd") as command:
            setup.switch_all(self.before, "plasma")
            self.assertEqual([args.args[-1] for args in command.call_args_list], ["enter", "leave"])
        state = setup.load_manifest()
        self.assertTrue(state["x11_ready"])
        self.assertFalse(state["enabled"])
        self.assertEqual(setup.configured_shortcut(), self.id)

    def test_failure_after_switch_restores_previous_release(self):
        setup.switch_all(self.before, "plasma")
        old = self.pack.current_release(self.x.base)
        self.fail_once = True
        with self.assertRaises(subprocess.CalledProcessError):
            setup.switch_all(self.before, "plasma")
        self.assertEqual(old, self.pack.current_release(self.x.base))
        self.assertTrue(self.active and self.enabled)
        self.assertFalse(self.x.pending.exists())

    def test_no_ownership_on_failed_initial_activation(self):
        self.fail_once = True
        with self.assertRaises(subprocess.CalledProcessError):
            setup.switch_all(self.before, "plasma")
        self.assertFalse(self.active or self.enabled or self.x.unit.exists())
        self.assertIsNone(self.pack.current_release(self.x.base))

    def test_interrupted_activation_can_be_recovered(self):
        setup.switch_all(self.before, "plasma")
        self.x.pending.write_text(json.dumps(dict(installed=False, active=False, enabled=False, release=None)))
        self.assertTrue(setup.status(self.before)["recovery_pending"])
        setup.switch_all(self.before, "steam")
        self.assertFalse(self.x.pending.exists() or self.x.unit.exists())

    def test_protect_foreign_unit_and_active_wayland_service(self):
        with patch.object(setup, "unit_state", return_value=(True, True)), self.assertRaises(RuntimeError):
            setup.switch_all(self.before, "plasma")
        self.x.unit.parent.mkdir(parents=True)
        self.x.unit.write_text("another service")
        with self.assertRaises(RuntimeError):
            setup.switch_all(self.before, "plasma")
        self.assertEqual(self.x.unit.read_text(), "another service")
        self.assertEqual(self.calls, [])
