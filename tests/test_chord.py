"""Exercise the two keyboard actions and the Steam popup race without a desktop."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import chord


class KeyboardActions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.enterContext(patch.object(chord.mapping, "ROOT", self.root))
        self.fullscreen = self.enterContext(patch.object(chord, "_fullscreen_steam", return_value=False))
        self.enterContext(patch.dict(os.environ, XDG_SESSION_TYPE="x11"))
        self.enterContext(patch.object(chord.dbus, "Interface", return_value=Mock()))
        self.enterContext(patch.object(chord.mapping, "running_game", return_value=False))
        self.enterContext(patch.object(chord.GLib, "timeout_add", return_value=10))
        self.now = self.enterContext(patch.object(chord.time, "monotonic", return_value=10.0))
        self.steam = self.enterContext(patch.object(chord, "_steam_request"))
        self.action = chord.SteamChord(Mock())
        self.action.enabled = True
        self.action.mode_record = self.root / "mode"
        self.state = {"available": True, "mode": 1, "visible": False, "activeClientSupportsTextInput": True}
        self.action._state = lambda: self.state.copy()
        self.action._desktop_x_enabled = Mock(return_value=True)
        self.action._allow_mouse_activation = Mock()
        self.action.update(False, False)

    def test_alone_x_opens_edits_then_ignores_steam_echo_after_empty_close(self):
        self.assertFalse(self.action.update(False, True))
        self.assertTrue(self.action.want_open)
        self.action._advance()
        self.action.panel.forceActivate.assert_called_once()
        self.state["visible"] = True
        self.action._advance()
        # Holding the opening press through activation cannot start erasing.
        self.assertFalse(self.action.update(False, True))
        self.action.update(False, False)
        self.action._desktop_opened()
        self.action._advance()
        self.assertTrue(self.action.update(False, True))
        self.assertIsNone(self.action.stage)
        self.assertFalse(self.action.update(False, True))
        self.action._desktop_opened()
        self.assertIsNone(self.action.stage)
        self.action._request(False)  # CloseOnEmpty accepted this edit edge.
        self.action.update(False, False)
        self.state["visible"] = False
        self.action._advance()
        self.action._desktop_opened()
        self.assertIsNone(self.action.stage)
        self.assertFalse(self.action.want_open)
        self.action.panel.forceActivate.assert_called_once()

    def test_steam_log_before_bare_x_does_not_erase_opening_press(self):
        self.action._desktop_opened()
        self.state["visible"] = True
        self.action._advance()
        self.assertFalse(self.action.update(False, True))
        self.assertTrue(self.action.want_open)
        self.action.update(False, False)
        self.now.return_value += 1
        self.action._desktop_opened()
        self.action._advance()
        self.assertTrue(self.action.update(False, True))

    def test_b_dismisses_without_forwarding_a_late_x_keyboard_request(self):
        self.state["visible"] = True
        self.assertTrue(self.action.update(False, True))
        self.assertFalse(self.action.update(False, True, True, panel_visible=True))
        self.action._advance()
        self.action.properties.Set.assert_called_once_with(
            chord.KEYBOARD_INTERFACE, "active", False, timeout=0.4)
        self.state["visible"] = False
        self.action._advance()
        self.now.return_value += 3
        self.action._desktop_opened()
        self.assertIsNone(self.action.stage)
        self.action.update(False, False, False)
        self.action._desktop_opened()
        self.assertIsNone(self.action.stage)
        self.assertFalse(self.action.update(False, True))
        self.assertEqual(self.action.stage, "activate")

    def test_second_x_during_cold_start_keeps_open_request(self):
        self.action.update(False, True)
        self.action.update(False, False)
        self.assertFalse(self.action.update(False, True))
        self.assertTrue(self.action.want_open)

    def test_physical_toggle_and_delayed_echo(self):
        for was_visible in (True, False):
            with self.subTest(was_visible=was_visible):
                self.state["visible"] = was_visible
                self.action.update(True, True)
                self.action.update(False, False)
                self.assertEqual(self.action.want_open, not was_visible)
                self.state["visible"] = not was_visible
                self.action._advance()
                self.action._desktop_opened()
                self.assertEqual(self.action.want_open, not was_visible)
                self.action._advance()

    def test_log_before_physical_toggle(self):
        self.action._desktop_opened()
        self.state["visible"] = True
        self.action._advance()
        self.now.return_value = 10.05
        self.action.update(True, True)
        self.assertTrue(self.action.want_open)

    def test_game_shortcut_yields_to_the_game_panel_even_before_registry_update(self):
        log = self.root / "logs/controller_ui.txt"
        log.parent.mkdir()
        log.write_bytes(b"")
        self.enterContext(patch.object(chord.mapping, "steam_pid", return_value=123))
        self.action.poll_desktop_actions()
        log.write_bytes(b"[01] OnFocusWindowChanged to game window type: AppID 3456200001, test\n")
        self.action.poll_desktop_actions()
        self.assertTrue(self.action.client_ui)
        self.action.update(True, True)
        self.assertIsNone(self.action.stage)
        self.steam.assert_not_called()
        self.action.update(False, False)
        with log.open("ab") as stream:
            stream.write(b"[02] " + chord.DESKTOP_FOCUS + b"\n")
        self.action.poll_desktop_actions()
        self.assertFalse(self.action.client_ui)
        self.action.update(True, True)
        self.assertEqual(self.action.stage, "activate")

    def test_same_batch_open_close_still_shows_plasma(self):
        log = self.root / "logs/controller_ui.txt"
        log.parent.mkdir()
        log.write_bytes(b"")
        with patch.object(chord.mapping, "ROOT", self.root), patch.object(chord.mapping, "steam_pid", return_value=123):
            self.action.poll_desktop_actions()
            log.write_bytes(b"[00] Set OSK active 1 and appid 413080\r\n[00] Set OSK active 0 and appid 769\r\n")
            self.action.poll_desktop_actions()
        self.assertTrue(self.action.want_open)
        self.assertFalse(self.action.stock_open)
        self.action._advance()
        self.action.panel.forceActivate.assert_called_once()
        self.steam.assert_called_once_with("close")
        self.assertEqual(self.action.last_desktop_osk, 10.0)

    def test_desktop_osk_survives_a_single_failed_kwin_query(self):
        log = self.root / "logs/controller_ui.txt"
        log.parent.mkdir()
        log.write_bytes(b"")
        self.enterContext(patch.object(chord.mapping, "steam_pid", return_value=123))
        self.action.poll_desktop_actions()
        log.write_bytes(b"[01] Set OSK active 1 and appid 413080\r\n")
        self.action._state = Mock(side_effect=[{}, self.state, {}, self.state])
        self.action.poll_desktop_actions()
        self.steam.assert_not_called()
        self.now.return_value += .045
        self.action.poll_desktop_actions()
        self.steam.assert_called_once_with("close")
        self.assertEqual(self.action.stage, "activate")
        self.action._advance()
        self.assertEqual(self.action.stage, "activate")
        self.action._advance()
        self.action.panel.forceActivate.assert_called_once()

    def test_failed_kwin_query_does_not_replay_a_stale_or_foreign_keyboard(self):
        log = self.root / "logs/controller_ui.txt"
        log.parent.mkdir()
        log.write_bytes(b"")
        self.enterContext(patch.object(chord.mapping, "steam_pid", return_value=123))
        self.action.poll_desktop_actions()
        for case in ("close", "disabled", "expired", "game", "forbidden", "reset", "second_failure", "client"):
            with self.subTest(case=case):
                self.action.reset()
                self.now.return_value += 1
                with log.open("ab") as stream:
                    stream.write(b"[01] Set OSK active 1 and appid 413080\n")
                first = dict(self.state, mode=0) if case == "disabled" else {}
                self.action._state = Mock(side_effect=[first, {} if case == "second_failure" else self.state,
                                                      self.state])
                self.action.poll_desktop_actions()
                self.now.return_value += .6 if case == "expired" else .045
                if case in ("close", "client"):
                    with log.open("ab") as stream:
                        stream.write(b"[02] Set OSK active 0 and appid 769\n" if case == "close" else
                                     b"[02] " + chord.CLIENT_FOCUS + b"\n")
                if case == "reset":
                    self.action.reset()
                with patch.object(chord.mapping, "running_game", return_value=case == "game"):
                    self.action.poll_desktop_actions(case != "forbidden")
                self.action.poll_desktop_actions()
                self.assertIsNone(self.action.stage)
                self.steam.assert_not_called()

    def test_foreign_keyboard_is_left_to_the_running_game(self):
        log = self.root / "logs/controller_ui.txt"
        log.parent.mkdir()
        log.write_bytes(b"")
        self.enterContext(patch.object(chord.mapping, "steam_pid", return_value=123))
        self.action.poll_desktop_actions()
        for app in (123, 0x91000011, 769):
            with log.open("ab") as stream:
                stream.write(f"[01] Set OSK active 1 and appid {app}\n".encode())
            self.action.poll_desktop_actions()
            self.assertFalse(self.action.stock_open)
            self.assertIsNone(self.action.stage)
            self.steam.assert_not_called()

    def test_visibility_retry_stops_on_second_miss_or_ownership_change(self):
        for case in ("disabled", "game", "client", "missing"):
            with self.subTest(case=case):
                self.action.client_ui = False
                self.action._request(True)
                recovered = dict(self.state, mode=0 if case == "disabled" else 1)
                self.action._state = Mock(side_effect=[{}, {} if case == "missing" else recovered])
                self.assertTrue(self.action._advance())
                self.action.client_ui = case == "client"
                with patch.object(chord.mapping, "running_game", return_value=case == "game"):
                    self.assertFalse(self.action._advance())
                self.assertIsNone(self.action.stage)
                self.action.panel.forceActivate.assert_not_called()

    def test_client_ui_focus_precedes_chord_and_ignores_guide_and_osk_profiles(self):
        log = self.root / "logs/controller_ui.txt"
        log.parent.mkdir()
        log.write_bytes(b"")
        self.enterContext(patch.object(chord.mapping, "steam_pid", return_value=123))
        self.action.poll_desktop_actions()
        with log.open("ab") as stream:
            stream.write(b"[01] " + chord.CLIENT_FOCUS + b"\r\n"
                         b"[02] Loaded Config for Last Resort Path for App ID 443510, Controller 15: chord_neptune.vdf\n")
        self.action.update(True, True)  # HID arrives before the next main-loop poll.
        self.assertTrue(self.action.client_ui)
        self.assertIsNone(self.action.stage)
        with log.open("ab") as stream:
            stream.write(b"[02] Set OSK active 1 and appid 769\r\n")
        self.action.poll_desktop_actions()
        self.action.reconcile(True)
        self.steam.assert_not_called()
        with log.open("ab") as stream:
            stream.write(b"[03] " + chord.DESKTOP_FOCUS + b"\r\n"
                         b"[04] OnFocusWindowChanged On Screen Keyboard Forcing to window type: KB ActionSet, AppID 769\n")
        self.action.update(False, False)
        self.action.update(True, True)
        self.assertFalse(self.action.client_ui)
        self.assertEqual(self.action.stage, "activate")

    def test_restart_in_steam_ui_and_first_press_before_focus_log(self):
        rows = ["[00] Set OSK active 1 and appid 769", "[00] " + chord.CLIENT_FOCUS.decode()]
        with patch.object(chord.mapping, "recent_log", return_value=iter(rows)):
            self.assertTrue(chord._initial_client_focus())
        self.state["activeClientSupportsTextInput"] = False
        self.fullscreen.return_value = True
        self.action.update(True, True)
        self.assertIsNone(self.action.stage)
        self.steam.assert_not_called()

    def test_alone_x_leaves_other_bindings_and_non_editors(self):
        self.state["activeClientSupportsTextInput"] = False
        self.action.update(False, True)
        self.assertIsNone(self.action.stage)
        self.action.update(False, False)
        self.state["activeClientSupportsTextInput"] = True
        self.action._desktop_x_enabled.return_value = False
        self.action.update(False, True)
        self.assertIsNone(self.action.stage)
        self.action.update(False, False)
        with patch.object(chord.mapping, "running_game", return_value=True):
            self.action.update(True, True)
        self.assertIsNone(self.action.stage)

    def test_first_panel_can_finish_loading_after_two_seconds(self):
        self.action._request(True)
        self.now.return_value = 12.4
        self.action._advance()
        self.assertEqual(self.action.stage, "activate")
        self.state["visible"] = True
        self.action._advance()
        self.assertIsNone(self.action.stage)
        self.action._request(False)
        self.assertAlmostEqual(self.action.deadline, 14.2)
        self.state["visible"] = False
        self.action._advance()
        self.action._request(True)
        self.assertAlmostEqual(self.action.deadline, 14.2)

    def test_steam_never_returns_on_overlapping_windows_or_timeout(self):
        self.action._request(True)
        with patch.object(chord, "_steam_keyboard", return_value="42"), \
                patch.object(chord.threading, "Thread") as thread, patch.object(chord.GLib, "idle_add") as idle:
            self.action.reconcile(True)
            self.action.reconcile(True)
            thread.assert_called_once()
            thread.call_args.kwargs["target"]()
            self.steam.assert_not_called()
            self.state["visible"] = True
            done, result = idle.call_args.args
            done(result)
            self.state["visible"] = False
        self.now.return_value = 15
        with self.assertLogs(chord.log, level="WARNING"):
            self.action._advance()
        self.steam.assert_called_once_with("close")
        self.action.properties.Set.assert_not_called()

    def test_late_popup_search_cannot_close_a_new_owners_keyboard(self):
        self.state["visible"] = True
        with patch.object(chord, "_steam_keyboard", return_value="42"), \
                patch.object(chord.threading, "Thread") as thread, patch.object(chord.GLib, "idle_add") as idle:
            for change in ("reset", "client_ui", "hidden", "expired", "game", "unavailable", "disabled"):
                with self.subTest(change=change):
                    self.now.return_value += 1
                    self.action.client_ui = False
                    self.action.stock_open = change in ("disabled", "unavailable")
                    self.state.update(available=change != "unavailable", mode=int(change != "disabled"))
                    self.action.reconcile(True)
                    thread.call_args.kwargs["target"]()
                    done, result = idle.call_args.args
                    if change == "reset":
                        self.action.reset()
                    elif change == "client_ui":
                        self.action.client_ui = True
                    elif change == "hidden":
                        self.action.reconcile(False)
                    elif change == "expired":
                        self.now.return_value += .6
                    with patch.object(chord.mapping, "running_game", return_value=change == "game"):
                        done(result)
                    self.steam.assert_not_called()
                    self.assertIsNone(self.action.window_probe)

    def test_default_x_binding(self):
        config = '''"controller_mappings" {
          "controller_type" "controller_neptune"
          "group" {"id" "3" "inputs" {"button_x" {"activators" {"Full_Press" {
             "bindings" {"binding" "controller_action SHOW_KEYBOARD, , "}}}}}}
          "group" {"id" "9" "inputs" {"button_x" {
              "activators" {"Full_Press" {"bindings" {"binding" "controller_action SHOW_KEYBOARD, , "}}}
          }}}
          "preset" {"id" "0" "group_source_bindings" {"9" "button_diamond active"}}
        }'''
        span = chord.mapping.keyboard_x_binding(config)
        self.assertEqual(config[slice(*span)], '"binding" "controller_action SHOW_KEYBOARD, , "')
        saved = self.root / "desktop"
        saved.write_text(config)
        derived = chord.mapping.inherited_template(saved)
        self.assertEqual(derived, config[:span[0]] + config[span[1]:])
        self.assertEqual(derived.count("SHOW_KEYBOARD"), 1)
        self.assertEqual(saved.read_text(), config)
        self.assertFalse(chord.mapping.keyboard_x_binding(config.replace("SHOW_KEYBOARD", "OTHER")))
        self.assertFalse(chord.mapping.keyboard_x_binding(config.replace("diamond active", "diamond inactive")))
        self.assertFalse(chord.mapping.keyboard_x_binding(config.replace("Full_Press", "Long_Press")))
        custom = config.replace('"bindings" {', '"bindings" {"binding" "key_press ESCAPE" ')
        saved.write_text(custom)
        self.assertEqual(chord.mapping.inherited_template(saved), custom)

    def test_temporary_profile_reserves_b_for_dismiss(self):
        config = '''"controller_mappings" { "controller_type" "controller_neptune"
          "group" {"id" "1" "inputs" {
              "button_b" {"activators" {"Full_Press" {"bindings" {"binding" "key_press ESCAPE, , "}}}}
              "button_a" {"activators" {"Full_Press" {"bindings" {"binding" "key_press ESCAPE, , "}}}}
          }}
          "preset" {"id" "0" "group_source_bindings" {"1" "button_diamond active"}}
        }'''
        source = self.root / "desktop"
        for key, press in (("ESCAPE", "Full_Press"), ("RETURN", "Full_Press"), ("BACKSPACE", "Long_Press")):
            layout = config.replace("ESCAPE", key).replace("Full_Press", press)
            source.write_text(layout)
            binding = f'"binding" "key_press {key}, , "'
            self.assertEqual(chord.mapping.inherited_template(source), layout.replace(binding, "", 1))
            self.assertEqual(source.read_text(), layout)


if __name__ == "__main__":
    unittest.main()
