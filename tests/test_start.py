"""Check that the app-menu launcher survives removal of the downloaded archive."""
import runpy
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import start


class MenuInstallTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = root / "unpacked release"
        self.data = root / "app data"
        self.source.mkdir()
        for name in (start.LAUNCHER, "VERSION", "release_fetch.py", "updates.py",
                     "appearance_page.py", "browser_config.py", "controller_recovery.py",
                     "setup.py", "x11_setup.py", "steam_shortcuts.py", "INSTALL.md", "LICENSE"):
            shutil.copyfile(start.SOURCE / name, self.source / name)
        shutil.copytree(start.SOURCE / "src", self.source / "src", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(start.SOURCE / "experimental/gaming", self.source / "experimental/gaming",
                        ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        (self.source / "manager.py").write_text("# first version\n")

    def test_all_keyboard_files_have_a_manual_upgrade_path(self):
        self.assertEqual(set(start.setup.RUNTIME_FILES), set(start.setup.MANUAL_BASELINES) | {"profile.py"})

    def test_reopen_and_update_from_download(self):
        first, menu = start.install_manager(self.source, self.data)
        self.assertEqual(start.install_manager(self.source, self.data), (first, menu))
        self.assertIn(f'Exec=/usr/bin/python3 "{first}"', menu.read_text())
        (self.source / "manager.py").write_text("# second version\n")
        second, new_menu = start.install_manager(self.source, self.data)
        self.assertNotEqual(first, second)
        self.assertEqual(menu, new_menu)
        shutil.rmtree(self.source)
        self.assertEqual(first.read_text(), "# first version\n")
        self.assertIn(f'Exec=/usr/bin/python3 "{second}"', menu.read_text())
        self.assertTrue((second.parent / "src/words/ru.txt.gz").is_file())
        self.assertEqual(second.with_name("controller_recovery.py").read_bytes(),
                         (start.SOURCE / "controller_recovery.py").read_bytes())
        # Exercise the actual Gaming Mode builder after removing the release folder.
        gaming = second.parent / "experimental/gaming"
        snapshot = self.data / "gaming snapshot"
        snapshot.mkdir()
        runpy.run_path(str(gaming / "install-pilot.py"))["build"](snapshot)
        self.assertTrue((snapshot / "experimental/gaming/panel.qml").is_file())
        self.assertTrue((snapshot / "src/DeckGameWordRow.qml").is_file())
        self.assertTrue((snapshot / "src/trackpad_settings.py").is_file())
        self.assertTrue((snapshot / "src/native_symbols.py").is_file())
        for name in ("game_focus.py", "game_profile.py", "game_overlay.py"):
            self.assertEqual((snapshot / "experimental/gaming" / name).read_bytes(), (gaming / name).read_bytes())
        self.assertFalse((snapshot / "experimental/gaming/x11_session.py").exists())
        self.assertTrue(second.with_name("x11_setup.py").is_file())
        x11 = self.data / "x11 snapshot"
        x11.mkdir()
        runpy.run_path(str(gaming / "install-pilot.py"))["build"](x11, x11=True)
        self.assertEqual((x11 / "src/trackpad_settings.py").read_bytes(),
                         (snapshot / "src/trackpad_settings.py").read_bytes())
        for name in ("x11_session.py", "x11_output.py", "x11_field.py"):
            self.assertEqual((x11 / "experimental/gaming" / name).read_bytes(), (gaming / name).read_bytes())
        for unit in ("decktil-bigpicture.service", "decktil-gaming-pilot.service"):
            self.assertTrue((gaming / unit).is_file())

    def test_reopening_download_repairs_missing_installed_manager_module(self):
        manager, menu = start.install_manager(self.source, self.data)
        module = manager.with_name("appearance_page.py")
        module.unlink()
        self.assertEqual(start.install_manager(self.source, self.data), (manager, menu))
        self.assertEqual(module.read_bytes(), (self.source / module.name).read_bytes())

    def test_previous_manual_release_requires_an_intact_manager_and_matching_files(self):
        manager, _ = start.install_manager(self.source, self.data)
        prior = manager.parent
        active = self.source.parent / "runtime"
        shutil.copytree(prior / "src", active)
        with patch.multiple(start.setup, DATA=self.data, APP=active, PACKAGE=self.source):
            known = start.previous_runtime(prior)
            self.assertEqual(set(known), set(start.setup.RUNTIME_FILES))
            new = self.source / "src/DeckAppearance.qml"
            new.write_text(new.read_text() + "\n// next release\n")
            self.assertEqual(set(start.setup.manual_runtime_updates(known)), {"DeckAppearance.qml"})
            (active / "DeckAppearance.qml").write_text("// my local changes")
            with self.assertRaisesRegex(RuntimeError, "modified file"):
                start.setup.manual_runtime_updates(known)
            (prior / "src/DeckAppearance.qml").write_text("// my local changes")
            self.assertEqual(start.previous_runtime(prior), {})

    def test_invalid_version_does_not_replace_working_menu(self):
        _, menu = start.install_manager(self.source, self.data)
        previous = menu.read_bytes()
        (self.source / "VERSION").write_text("unfinished")
        with self.assertRaisesRegex(ValueError, "VERSION"):
            start.install_manager(self.source, self.data)
        self.assertEqual(menu.read_bytes(), previous)

    def test_incomplete_download_preserves_working_menu(self):
        manager, menu = start.install_manager(self.source, self.data)
        previous = menu.read_bytes()
        (self.source / "src/DeckSelector.qml").unlink()
        with self.assertRaises(FileNotFoundError):
            start.install_manager(self.source, self.data)
        self.assertEqual(menu.read_bytes(), previous)
        self.assertTrue(manager.is_file())

    def test_partial_gaming_download_preserves_working_menu(self):
        manager, menu = start.install_manager(self.source, self.data)
        (self.source / "experimental/gaming/search_space.py").unlink()
        with self.assertRaises(FileNotFoundError):
            start.install_manager(self.source, self.data)
        self.assertIn(str(manager), menu.read_text())

    def test_unrelated_menu_entry_is_preserved(self):
        menu = self.data / "applications" / start.MENU_ID
        menu.parent.mkdir(parents=True)
        menu.write_text("existing entry")
        with self.assertRaises(RuntimeError):
            start.install_manager(self.source, self.data)
        self.assertEqual(menu.read_text(), "existing entry")
