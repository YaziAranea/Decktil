"""Synthetic Steam logs and a fake URL dispatcher. No user session or devices."""
from pathlib import Path
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch, call

import game_profile as game


APP = 0x90000001
HELPER = 0x80000002
INDEX = 15
M = game.mapping
LAYOUT = '''"controller_mappings" {
    "controller_type" "controller_neptune"
    "preset" {
        "id" "0" "group_source_bindings" {
            "1" "left_trackpad active" "2" "right_trackpad active"
            "3" "left_trigger active" "4" "right_trigger active"
        }
    }
}
'''


class GameProfileTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.base),
            XDG_DATA_HOME=str(self.base), XDG_STATE_HOME=str(self.base), XDG_RUNTIME_DIR=str(self.base)))
        self.shortcut = self.base / "deck-plasma-keyboard/steam-shortcut.json"
        self.shortcut.parent.mkdir()
        self.shortcut.write_text(json.dumps({"appid": HELPER}))
        self.template = self.base / "template.vdf"
        self.desktop = self.base / "controller_base/desktop_neptune.vdf"
        self.desktop.parent.mkdir()
        self.desktop.write_text(LAYOUT)
        self.enterContext(patch.multiple(M, ROOT=self.base, TEMPLATE=self.template, RUNTIME=self.base,
                                         STATE=self.base / "desktop-state", KEYBOARD=None))
        self.template.write_text(M.inherited_template(self.desktop))
        self.pid = self.enterContext(patch.object(M, "steam_pid", return_value=os.getpid()))
        self.enterContext(patch.object(M, "steam_start", return_value="2000-01-01 00:00:00"))
        self.send = self.enterContext(patch.object(M, "force", side_effect=self.activate))
        self.clock = 10.
        self.enterContext(patch.object(game.time, "monotonic", side_effect=lambda: self.clock))
        self.enterContext(patch.object(game.time, "sleep", side_effect=self.wait))
        self.logs = self.base / "logs"
        self.logs.mkdir()
        self.log(f"Loaded Config for Local Selection Path for App ID 413080, Controller 15: {self.desktop}")
        self.activate(APP)
        self.assertTrue(game.remember_template())
        self.profile = game.GameProfile()
        self.guard = Mock(return_value=True)
        self.addCleanup(self.profile.release)

    def wait(self, delay):
        self.clock += delay

    def log(self, line, name="controller_ui.txt"):
        with (self.logs / name).open("a") as stream:
            print("[2026-01-01 00:00:00]", line, file=stream)

    def activate(self, appid):
        if appid == APP or not appid:
            appid = APP
            self.log(f"OnFocusWindowChanged to game window type: AppID {APP}")
        else:
            self.log(f"OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, {appid}")
        path = self.template if appid == HELPER else "controller_neptune.vdf"
        self.log(f"Loaded Config for Local Selection Path for App ID {appid}, Controller {INDEX}: {path}")
        signed = appid if appid < 2**31 else appid-2**32
        self.log(f"Queueing activation for controller: {INDEX} app: {signed}", "controller.txt")

    def overlay(self, origin):
        self.log(f"Set OSK active 1 and appid {origin}")
        self.log("OnFocusWindowChanged On Screen Keyboard Forcing to window type: KB ActionSet, AppID 769")
        self.log("Loaded Config for Last Resort Path for App ID 769, Controller 15: basicui_neptune.vdf")
        self.log("Queueing activation for controller: 15 app: 769", "controller.txt")

    def test_preflight_and_handoff_release_only_own_pin(self):
        original = self.template.read_bytes()
        self.overlay(APP)
        self.assertTrue(self.profile.can_acquire(APP))
        self.send.assert_not_called()
        self.assertFalse(self.profile.acquire(APP, self.guard))
        self.send.assert_not_called()
        self.log("Set OSK active 0 and appid 769")
        self.activate(APP)
        self.assertTrue(self.profile.acquire(APP, self.guard))
        self.assertTrue(self.profile.valid())
        self.assertTrue(self.profile.path.exists())
        self.assertFalse(self.profile.can_acquire(APP))
        self.profile.release()
        self.profile.release()
        self.assertFalse(self.profile.valid())
        self.assertFalse(self.profile.path.exists())
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
        self.assertEqual(self.template.read_bytes(), original)
        self.assertEqual(self.desktop.read_text(), LAYOUT)
        self.assertFalse(M.STATE.exists())

    def test_game_mode_can_use_a_verified_desktop_template(self):
        (self.logs / "controller_ui.txt").unlink()
        self.activate(APP)
        self.assertTrue(self.profile.can_acquire(APP))
        self.assertTrue(self.profile.acquire(APP, self.guard))
        self.profile.release()
        game._stamp().unlink()
        self.assertFalse(self.profile.can_acquire(APP))

    def test_changed_template_or_malformed_shortcut_never_forces(self):
        self.template.write_text(LAYOUT)
        self.assertFalse(game.remember_template())
        self.assertFalse(self.profile.can_acquire(APP))
        self.template.write_text(M.inherited_template(self.desktop))
        for content in ('', '{}', '{"appid": 42}', '{"appid":false}', '{"appid":"123"}'):
            self.shortcut.write_text(content)
            self.assertFalse(self.profile.acquire(APP, self.guard))
        self.send.assert_not_called()

    def test_guide_then_other_game_osk_never_enters(self):
        self.log("Loaded Config for Last Resort Path for App ID 443510, Controller 15: chord_neptune.vdf")
        self.log("Queueing activation for controller: 15 app: 443510", "controller.txt")
        self.assertTrue(self.profile.can_acquire(APP))
        self.overlay(42)
        self.assertFalse(self.profile.can_acquire(APP))
        self.assertFalse(self.profile.acquire(APP, self.guard))
        self.send.assert_not_called()

    def test_invalid_foreign_app_or_desktop_pin_never_enters(self):
        for app in [0, -1, 769, 443510, 413080, True, "123", 2**32, 42, HELPER]:
            self.assertFalse(self.profile.can_acquire(app))
        M.STATE.write_text("{}")
        self.assertFalse(self.profile.acquire(APP, self.guard))
        M.STATE.unlink()
        self.activate(42)
        self.assertFalse(self.profile.can_acquire(APP))
        self.send.assert_not_called()

    def test_foreign_controller_is_not_the_deck(self):
        self.log("Loaded Config for Local Selection Path for App ID 42, Controller 15: controller_xbox.vdf")
        self.assertFalse(self.profile.can_acquire(APP))
        self.send.assert_not_called()

    def test_second_instance_cannot_release_live_lease_but_recovers_a_crash(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))
        second = game.GameProfile()
        second.release()
        self.assertFalse(second.acquire(APP, self.guard))
        self.send.assert_called_once_with(HELPER)
        self.profile._owner.close()
        self.profile._owner = None
        second.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
        self.assertFalse(self.profile.path.exists())

    def test_overlay_can_mask_helper_on_release(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))
        self.overlay(HELPER)
        self.assertFalse(self.profile.valid())
        self.profile.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])

    def test_foreign_pin_wins(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))
        self.activate(42)
        self.assertFalse(self.profile.valid())
        self.profile.release()
        self.send.assert_called_once_with(HELPER)

    def test_disappearing_owner_cancels_before_and_after_pin(self):
        self.guard.side_effect = [True,False]
        self.assertFalse(self.profile.acquire(APP,self.guard))
        self.send.assert_not_called()
        self.guard.side_effect = [True,True,False]
        self.assertFalse(self.profile.acquire(APP,self.guard))
        self.assertEqual(self.send.call_args_list,[call(HELPER),call(0)])
        self.assertFalse(self.profile.path.exists())

    def test_unexpected_layout_rolls_back(self):
        def wrong(appid):
            self.activate(appid)
            if appid:
                self.log(f"Loaded Config for Local Selection Path for App ID {appid}, Controller 15: other.vdf")
        self.send.side_effect = wrong
        self.assertFalse(self.profile.acquire(APP,self.guard))
        self.assertEqual(self.send.call_args_list,[call(HELPER),call(0)])

    def test_new_steam_process_is_not_reset(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))
        self.pid.return_value = os.getppid()
        self.assertFalse(self.profile.valid())
        self.profile.release()
        self.send.assert_called_once_with(HELPER)
        self.assertFalse(self.profile.path.exists())

    def test_delayed_confirmation_after_cancellation_is_released(self):
        def delayed(seconds):
            self.wait(seconds)
            if M.forced_profile() is None:
                self.activate(HELPER)
        self.send.side_effect = lambda app: self.activate(0) if not app else None
        self.guard.side_effect = [True, True, False]
        with patch.object(game.time, "sleep", side_effect=delayed):
            self.assertFalse(self.profile.acquire(APP, self.guard))
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
        self.assertFalse(self.profile.path.exists())

    def test_x_or_b_output_in_default_diamond_set_refuses_handoff(self):
        for button in ("button_x", "button_b"):
            with self.subTest(button=button):
                layout = LAYOUT.replace('"preset"', """
                    "group" { "id" "9" "inputs" { "BUTTON" {
                      "activators" { "Full_Press" { "bindings" { "binding" "key_press ESCAPE" } } }
                    } } }
                    "preset" """).replace("BUTTON", button)
                self.template.write_text(layout.replace('"1" "left_trackpad active"',
                                                         '"9" "button_diamond active" "1" "left_trackpad inactive"')
                                         .replace(' active"', ' inactive"').replace('diamond inactive', 'diamond active'))
                with patch.object(M, "inherited_template", return_value=self.template.read_text()):
                    self.assertFalse(game.remember_template())
                self.assertFalse(self.profile.can_acquire(APP))
                alternate = self.template.read_text().replace('"id" "0"', '"id" "1"')
                alternate = alternate.replace('"preset"', '"preset" { "id" "0" } "preset"', 1)
                self.template.write_text(alternate)
                with patch.object(M, "inherited_template", return_value=alternate):
                    self.assertTrue(game.remember_template())
                self.assertTrue(self.profile.can_acquire(APP))

    def test_os_keyboard_must_actually_close_before_selection(self):
        self.overlay(APP)
        self.activate(APP)
        self.assertFalse(self.profile.acquire(APP, self.guard))
        self.send.assert_not_called()

    def test_replacement_during_last_guard_cannot_activate(self):
        def changed():
            if self.guard.call_count == 2:
                self.template.write_text(LAYOUT)
            return True
        self.guard.side_effect = changed
        self.assertFalse(self.profile.acquire(APP, self.guard))
        self.send.assert_not_called()

    def test_retry_release_if_steam_temporarily_failed(self):
        self.assertTrue(self.profile.acquire(APP,self.guard))
        self.send.side_effect = OSError()
        with self.assertLogs(game.LOG,level="WARNING"):
            self.profile.release()
        self.assertTrue(self.profile.path.exists())
        self.send.side_effect = self.activate
        self.profile.release()
        self.assertFalse(self.profile.path.exists())

    def test_transient_dispatch_error_is_retried_in_one_release(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))

        def dispatch(app):
            self.assertEqual(app, 0)
            if self.send.call_count == 2:
                raise OSError("Steam client temporarily unavailable")
            self.activate(app)

        self.send.side_effect = dispatch
        self.profile.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0), call(0)])
        self.assertFalse(self.profile.path.exists())
        self.assertTrue(self.profile.can_acquire(APP))

    def test_guide_masks_an_ignored_first_unpin(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))
        self.log(f"Queueing activation for controller: {INDEX} app: 443510", "controller.txt")

        def dispatch(app):
            self.assertTrue(self.profile.path.exists())
            if self.send.call_count == 3:
                self.activate(app)

        self.send.side_effect = dispatch
        self.profile.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0), call(0)])
        self.assertIsNone(M.forced_profile())
        self.assertFalse(self.profile.path.exists())

    def test_delayed_unpin_confirmation_does_not_repeat(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))

        def delayed(delay):
            self.wait(delay)
            self.assertTrue(self.profile.path.exists())
            self.activate(0)

        self.send.side_effect = None
        with patch.object(game.time, "sleep", side_effect=delayed):
            self.profile.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
        self.assertIsNone(M.forced_profile())
        self.assertFalse(self.profile.path.exists())

    def test_slow_launcher_does_not_start_another_timeout(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))

        def timeout(_):
            self.wait(3)
            raise subprocess.TimeoutExpired("steam", 3)

        self.send.side_effect = timeout
        with self.assertLogs(game.LOG, level="WARNING"):
            self.profile.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
        self.assertTrue(self.profile.path.exists())
        self.send.side_effect = self.activate

    def test_missing_logs_do_not_confirm_release_or_authorize_retries(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))

        def rotation(_):
            (self.logs / "controller_ui.txt").unlink()
            (self.logs / "controller.txt").unlink()

        self.send.side_effect = rotation
        with self.assertLogs(game.LOG, level="WARNING"):
            self.profile.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
        self.assertTrue(self.profile.path.exists())
        self.activate(APP)
        self.profile.release()
        self.assertFalse(self.profile.path.exists())
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])

    def test_late_automatic_selection_allows_a_new_game_panel(self):
        for mask in (443510, 769):
            with self.subTest(mask=mask):
                self.send.reset_mock()
                self.assertTrue(self.profile.acquire(APP, self.guard))
                self.log(f"Queueing activation for controller: {INDEX} app: {mask}", "controller.txt")
                self.send.side_effect = lambda _: self.log("OnFocusWindowChanged to overlay window")
                with self.assertLogs(game.LOG, level="WARNING"):
                    self.profile.release()
                self.assertTrue(self.profile.path.exists())
                self.assertFalse(self.profile.can_acquire(APP))

                # The controller first returns to the game, then the user
                # presses Guide+X again before Decktil checks eligibility.
                self.activate(APP)
                self.log(f"Queueing activation for controller: {INDEX} app: 443510", "controller.txt")
                self.assertTrue(self.profile.can_acquire(APP))
                self.assertTrue(self.profile.path.exists())
                self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
                self.activate(APP)
                self.send.side_effect = self.activate
                self.assertTrue(self.profile.acquire(APP, self.guard))
                self.profile.release()
                self.assertFalse(self.profile.path.exists())

    def test_stale_selection_without_focus_evidence_does_not_retire_lease(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))

        def partial_rotation(_):
            (self.logs / "controller_ui.txt").unlink()
            self.log(f"Loaded Config for Local Selection Path for App ID {APP}, Controller {INDEX}: controller_neptune.vdf")
            self.log(f"Queueing activation for controller: {INDEX} app: {APP}", "controller.txt")

        self.send.side_effect = partial_rotation
        with self.assertLogs(game.LOG, level="WARNING"):
            self.profile.release()
        self.assertFalse(self.profile.can_acquire(APP))
        self.assertTrue(self.profile.path.exists())
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
        self.activate(APP)
        self.assertTrue(self.profile.can_acquire(APP))

    def test_unconfirmed_unpin_keeps_lease_for_recovery(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))
        self.send.side_effect = None
        with self.assertLogs(game.LOG, level="WARNING"):
            self.profile.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER)] + [call(0)] * 3)
        self.assertTrue(self.profile.path.exists())
        self.assertFalse(self.profile.can_acquire(APP))
        self.send.side_effect = self.activate
        game.GameProfile().release()
        self.assertFalse(self.profile.path.exists())

    def test_replaced_lease_is_never_removed_or_retried(self):
        self.assertTrue(self.profile.acquire(APP, self.guard))
        saved = json.loads(self.profile.path.read_text())
        saved["app"] += 1
        self.send.side_effect = lambda _: M.atomic_text(self.profile.path, json.dumps(saved))
        self.profile.release()
        self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
        self.assertEqual(json.loads(self.profile.path.read_text()), saved)
        self.profile.path.unlink()

    def test_retry_aborts_on_steam_restart_or_transfer_of_ownership(self):
        for change in ("restart", "foreign", "desktop", "shortcut"):
            with self.subTest(change=change):
                self.send.reset_mock()
                self.activate(APP)
                self.assertTrue(self.profile.acquire(APP, self.guard))

                def transfer(_):
                    if change == "restart":
                        self.pid.return_value = os.getppid()
                    elif change == "foreign":
                        self.activate(42)
                    elif change == "desktop":
                        M.STATE.write_text("{}")
                    else:
                        self.shortcut.write_text(json.dumps({"appid": HELPER + 1}))

                self.send.side_effect = transfer
                self.profile.release()
                self.assertEqual(self.send.call_args_list, [call(HELPER), call(0)])
                self.pid.return_value = os.getpid()
                self.send.side_effect = self.activate
                M.STATE.unlink(missing_ok=True)
                self.shortcut.write_text(json.dumps({"appid": HELPER}))
                self.profile.path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
