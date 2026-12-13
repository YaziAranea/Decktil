"""Offline tests for the handoff between the current and downloaded managers."""
import fcntl
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import release_fetch
    import start
    import updates


class StableReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "VERSION").write_text("v0.10.0+local\n")
        self.latest = self.enterContext(patch.object(release_fetch, "latest", return_value="v0.11.0"))
        self.fetch = self.enterContext(patch.object(release_fetch, "fetch"))
        self.runner = self.enterContext(patch.object(updates.subprocess, "run"))

    def test_numeric_versions_and_local_base(self):
        self.assertEqual(updates.installed(self.root), "v0.10.0")
        for candidate, older in [("v0.10.0", "v0.9.9"), ("v0.9.10", "v0.9.2"), ("v1.0.0", "v0.99.0")]:
            self.assertTrue(updates.newer(candidate, older))
            self.assertFalse(updates.newer(older, candidate))
            self.assertFalse(updates.newer(candidate, candidate))

    def test_refuses_downgrade_equal_or_changed_latest_before_download(self):
        for requested in ("v0.9.9", "v0.10.0", "v0.10.1", "v0.12.0"):
            with self.subTest(requested=requested):
                with self.assertRaises(release_fetch.ReleaseError) as error:
                    updates.upgrade(requested, self.root)
                self.assertEqual(error.exception.code, "changed")
        self.fetch.assert_not_called()
        self.runner.assert_not_called()

    def test_check_failed_does_not_start_installer(self):
        self.fetch.side_effect = release_fetch.ReleaseError("checksum")
        with self.assertRaisesRegex(release_fetch.ReleaseError, "checksum"):
            updates.upgrade("v0.11.0", self.root)
        self.runner.assert_not_called()

    def test_runs_new_installer_for_the_displayed_tag_and_removes_download(self):
        def download(tag, folder):
            self.assertEqual(tag, "v0.11.0")
            source = folder / "Decktil"
            source.mkdir()
            return source

        self.fetch.side_effect = download
        target = self.root / "new manager" / "manager.py"
        target.parent.mkdir()
        target.touch()
        self.runner.return_value = subprocess.CompletedProcess([], 0, f"Setup finished\n{target}\n", "")
        self.assertEqual(updates.upgrade("v0.11.0", self.root), target)
        folder = self.fetch.call_args.args[1]
        self.assertFalse(folder.exists())
        command = self.runner.call_args.args[0]
        self.assertIn(str(folder / "Decktil/start.py"), command)
        self.assertEqual(command[-2:], ["--upgrade-from", str(self.root)])

    def test_installer_errors_reach_the_interface(self):
        self.fetch.return_value = self.root
        for code in ("busy", "stale", "mixed", "recovery"):
            with self.subTest(code=code):
                self.runner.return_value = subprocess.CompletedProcess([], 1, "", f"log\n{code}\n")
                with self.assertRaises(release_fetch.ReleaseError) as error:
                    updates.upgrade("v0.11.0", self.root)
                self.assertEqual(error.exception.code, code)


class ManagerHandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.old = self.root / "old version"
        self.manager = self.root / "new version" / "manager.py"
        for folder, version in ((self.old, "v0.10.0+local"), (self.manager.parent, "v0.11.0")):
            folder.mkdir()
            (folder / "VERSION").write_text(version)
            (folder / "manager.py").touch()
        self.menu = self.root / "applications" / start.MENU_ID
        self.menu.parent.mkdir()
        self.before = self.entry(self.old / "manager.py")
        self.after = self.entry(self.manager)
        self.menu.write_bytes(self.before)
        self.status = dict(mode="plasma", desktop_backend="wayland", installation="manual",
                           recovery_pending=False, supported_session=True,
                           gaming_mode="enabled", big_picture="enabled")
        self.enterContext(patch.object(start.setup, "STATE_DIR", self.root))
        self.enterContext(patch.object(start.setup, "load_manifest", return_value={}))
        self.enterContext(patch.object(start.setup, "status", return_value=self.status))
        self.profile = self.enterContext(patch.object(start.setup, "module")).return_value
        self.profile.steam_pid.return_value = None
        self.switch = self.enterContext(patch.object(start.setup, "switch_all"))
        self.runner = self.enterContext(patch.object(start.subprocess, "run"))

    @staticmethod
    def entry(target):
        return ("[Desktop Entry]\nX-Deck-Plasma-Manager=true\nExec=/usr/bin/python3 "
                + start.setup.quoted(target) + "\n").encode()

    def apply(self):
        start.apply_update(self.old, self.manager, self.menu, self.after)

    def test_foreign_launcher_is_preserved(self):
        self.menu.write_bytes(b"[Desktop Entry]\nName=Other application\n")
        with self.assertRaises(RuntimeError):
            start.install_manager(self.manager.parent, self.root, previous=self.old)
        self.assertEqual(self.menu.read_bytes(), b"[Desktop Entry]\nName=Other application\n")
        self.switch.assert_not_called()

    def test_stale_manager_cannot_replace_newer_launcher(self):
        self.menu.write_bytes(self.after)
        with self.assertRaisesRegex(RuntimeError, "stale"):
            self.apply()
        self.assertEqual(self.menu.read_bytes(), self.after)
        self.switch.assert_not_called()

    def test_installer_rechecks_the_version(self):
        (self.manager.parent / "VERSION").write_text("v0.9.0")
        with self.assertRaisesRegex(RuntimeError, "stale"):
            self.apply()
        self.assertEqual(self.menu.read_bytes(), self.before)
        self.switch.assert_not_called()

    def test_setup_lock_contention_fails_without_waiting(self):
        with (self.root / "setup.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(RuntimeError, "busy"):
                self.apply()
        self.assertEqual(self.menu.read_bytes(), self.before)
        self.switch.assert_not_called()

    def test_steam_stays_selected(self):
        self.status.update(mode="steam", gaming_mode="disabled", big_picture="missing")
        self.apply()
        self.assertEqual(self.menu.read_bytes(), self.after)
        self.switch.assert_not_called()

    def test_rejects_mixed_recovery_or_unsupported_state(self):
        original = self.status.copy()
        for invalid in ({"mode": "mixed"}, {"mode": "steam"}, {"gaming_mode": "disabled"},
                        {"big_picture": "foreign"}, {"recovery_pending": True},
                        {"installation": "unmanaged"}, {"supported_session": False}):
            with self.subTest(invalid=invalid):
                self.status.update(original)
                self.status.update(invalid)
                with self.assertRaises(RuntimeError):
                    self.apply()
                self.assertEqual(self.menu.read_bytes(), self.before)
        self.switch.assert_not_called()

    def test_running_game_blocks_service_changes(self):
        self.profile.steam_pid.return_value = 1
        self.profile.running_game.return_value = True
        with self.assertRaisesRegex(RuntimeError, "running game"):
            self.apply()
        self.switch.assert_not_called()
        self.assertEqual(self.menu.read_bytes(), self.before)

    def test_menu_is_published_only_when_ready(self):
        def switch(state, choice, *, on_ready, known_runtime):
            self.assertEqual(choice, "plasma")
            self.assertEqual(self.menu.read_bytes(), self.before)
            on_ready()

        self.switch.side_effect = switch
        self.apply()
        self.switch.assert_called_once()
        self.assertEqual(self.menu.read_bytes(), self.after)

    def test_launcher_change_during_setup_is_not_overwritten(self):
        def switch(state, choice, *, on_ready, known_runtime):
            self.menu.write_bytes(b"external change")
            on_ready()

        self.switch.side_effect = switch
        with self.assertRaisesRegex(RuntimeError, "stale"):
            self.apply()
        self.assertEqual(self.menu.read_bytes(), b"external change")

    def test_failed_menu_write_leaves_old_launcher(self):
        self.switch.side_effect = lambda state, choice, *, on_ready, known_runtime: on_ready()
        with patch.object(start.setup, "save", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.apply()
        self.assertEqual(self.menu.read_bytes(), self.before)

    def test_failure_after_menu_commit_restores_previous_launcher(self):
        def fail(state, choice, *, on_ready, known_runtime):
            on_ready()
            self.assertEqual(self.menu.read_bytes(), self.after)
            raise RuntimeError("failed to finalize")

        self.switch.side_effect = fail
        for backend in ("wayland", "x11"):
            with self.subTest(backend=backend):
                self.status.update(desktop_backend=backend)
                if backend == "x11":
                    del self.status["big_picture"], self.status["gaming_mode"]
                with self.assertRaisesRegex(RuntimeError, "failed to finalize"):
                    self.apply()
                self.assertEqual(self.menu.read_bytes(), self.before)


if __name__ == "__main__":
    unittest.main()
