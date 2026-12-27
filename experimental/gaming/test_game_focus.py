"""Isolated ownership checks for manually invoked game keyboards."""

from contextlib import nullcontext
import os
import sys
import unittest
from unittest.mock import Mock, patch

import game_focus as game


APP = 0x90000001
SHORTCUT = APP << 32 | 0x02000000


class IdentityTests(unittest.TestCase):
    def test_shortcut_namespaces_and_non_game_ids(self):
        for encoded in (APP, APP - (1 << 32), SHORTCUT):
            self.assertEqual(game._appid(encoded), APP)
        for invalid in (0, 769, 443510, 413080, -1, SHORTCUT + 1, 769 << 32 | 0x02000000):
            with self.assertRaises(ValueError):
                game._appid(invalid)

    def test_tracking_is_process_specific_and_never_revives_an_exit(self):
        lines = [f"[2026-12-27 01:02:03] AppID {SHORTCUT} adding PID 42 as a tracked process"]
        with patch.object(game.mapping, "recent_log", return_value=lines), \
                patch.object(game.time, "strftime", return_value="2026-12-27 01:02:02") as cutoff:
            tracked = game._tracked_app.__wrapped__
            self.assertEqual(tracked(42, 1, 5, ()), APP)
            self.assertIsNone(tracked(4, 1, 5, ()))
            cutoff.return_value = "2026-12-27 01:02:04"
            self.assertIsNone(tracked(42, 1, 5, ()))
            lines.insert(0, f"[2026-12-27 01:02:05] AppID {SHORTCUT} no longer tracking PID 42, exit code 0")
            with self.assertRaises(ValueError):
                tracked(42, 1, 5, ())

    def test_guide_overlay_and_helper_do_not_replace_real_focus(self):
        lines = ["OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, 2381111111",
                 "OnFocusWindowChanged On Screen Keyboard Forcing to window type: KB ActionSet, AppID 769",
                 f"OnFocusWindowChanged to game window type: AppID {APP - (1 << 32)}, application"]
        with patch.object(game.mapping, "recent_log", return_value=lines):
            self.assertEqual(game._game_focus.__wrapped__(4, ()), APP)
            lines.insert(0, "OnFocusWindowChanged to window type: k_nGameIDControllerConfigs_Desktop, AppID 413080")
            self.assertIsNone(game._game_focus.__wrapped__(4, ()))

    def test_lock_check_uses_private_bus_and_distinguishes_missing_kde(self):
        with patch.object(game.dbus, "SessionBus") as account:
            conn = account.return_value
            conn.call_blocking.return_value = True
            self.assertFalse(game._unlocked(True))
            account.assert_called_once_with(private=True, mainloop=game.NULL_MAIN_LOOP)
            conn.close.assert_called_once()
            conn.call_blocking.return_value = False
            self.assertTrue(game._unlocked(False))


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.env = self.enterContext(patch.dict(os.environ, {
            "DISPLAY": ":0", "GAMESCOPE_WAYLAND_DISPLAY": "",
            "XDG_CURRENT_DESKTOP": "KDE", "XDG_SESSION_TYPE": "wayland",
        }))
        def fake(module, name, value):
            return self.enterContext(patch.object(module, name, return_value=value))
        self.steam = fake(game.mapping, "steam_pid", 64)
        self.unlocked = fake(game, "_unlocked", True)
        self.open = fake(game.x, "_display", nullcontext("display"))
        self.owner = fake(game.x, "_owner", 42)
        self.focus = fake(game.x, "_focused", 43)
        self.props = fake(game, "_Properties", Mock()).return_value
        self.props.game.return_value = (123, APP)
        self.props.gamescope.return_value = (42, APP, ":1")
        self.ticks = fake(game, "_process_start", 97)
        fake(game, "_stamp", ())
        self.tracker = fake(game, "_tracked_app", APP)
        self.control = fake(game, "_game_focus", APP)
        self.overlay = fake(game.overlay, "available", True)
        self.desktop = game.GameFocus(True)

    def test_capture_matches_original_window_only(self):
        target = self.desktop.capture()
        self.assertEqual(target, game.GameTarget(42, 123, APP, ":0", 97, 64))
        self.assertTrue(self.desktop.matches(target))
        for probe, value in [(self.unlocked, False), (self.owner, 99), (self.focus, False),
                             (self.ticks, 100), (self.steam, 33), (self.control, 500)]:
            previous = probe.return_value
            probe.return_value = value
            self.assertFalse(self.desktop.matches(target))
            probe.return_value = previous
        self.props.game.return_value = (127, APP)
        self.assertFalse(self.desktop.matches(target))

    def test_wine_window_without_property_needs_tracked_pid_and_focused_game(self):
        self.props.game.return_value = (123, None)
        self.assertEqual(self.desktop.capture().appid, APP)
        for wrong in (None, 77):
            self.tracker.return_value = wrong
            self.assertIsNone(self.desktop.capture())
            self.tracker.return_value = APP
            self.control.return_value = wrong
            self.assertIsNone(self.desktop.capture())
            self.control.return_value = APP
        self.props.game.return_value = (123, 77)
        self.assertIsNone(self.desktop.capture())

    def test_focus_transition_unreadable_process_and_mixed_session(self):
        self.owner.side_effect = [42, 66]
        self.assertIsNone(self.desktop.capture())
        self.owner.side_effect = None
        self.ticks.side_effect = PermissionError()
        self.assertIsNone(self.desktop.capture())
        self.ticks.side_effect = None
        with patch.dict(os.environ, GAMESCOPE_WAYLAND_DISPLAY="gamescope-0"):
            self.assertIsNone(self.desktop.capture())
        self.assertIsNone(game.GameFocus(False).capture())

    def test_gamescope_follows_the_verified_secondary_display(self):
        focus = game.GameFocus(False)
        focus.panel_xid = 50
        with patch.dict(os.environ, GAMESCOPE_WAYLAND_DISPLAY="gamescope-0"):
            self.assertEqual(focus.capture(), game.GameTarget(42, 123, APP, ":1", 97, 64))
            self.open.assert_called_with(":1")
            self.overlay.assert_called_once_with(50)
            self.owner.assert_not_called()
            self.props.gamescope.side_effect = [(42, APP, ":1"), (42, APP, ":0")]
            self.assertIsNone(focus.capture())
            self.overlay.return_value = False
            self.assertIsNone(focus.capture())


class ClientTests(unittest.TestCase):
    def test_steam_transients_modal_hidden_and_unfocused_are_excluded(self):
        client = object.__new__(game._Properties)
        client.connection = client.display = None
        client.atoms = {"_NET_WM_WINDOW_TYPE_NORMAL": 101, "_NET_WM_STATE_HIDDEN": 102, "_NET_WM_STATE_MODAL": 103}
        fields = {"_NET_WM_PID": 123, "WM_CLASS": b"app\0App\0", "_NET_WM_WINDOW_TYPE": (101,)}
        attrs = (game.C.c_uint8 * 32)()
        attrs[26] = 2
        with patch.object(game.overlay, "_attributes"), \
                patch.object(game.overlay, "_reply", side_effect=lambda *_: nullcontext(game.C.addressof(attrs))), \
                patch.object(game.x, "_focused", return_value=42) as focused, \
                patch.object(client, "read", return_value=fields):
            self.assertEqual(client.game(42), (123, None))
            for key, value in (("WM_CLASS", b"steamwebhelper\0steam\0"), ("STEAM_BIGPICTURE", 1),
                               ("STEAM_OVERLAY", 1), ("GAMESCOPE_EXTERNAL_OVERLAY", 1),
                               ("WM_TRANSIENT_FOR", 42), ("_NET_WM_STATE", (102,)), ("_NET_WM_STATE", (103,)),
                               ("_NET_WM_WINDOW_TYPE", (104,))):
                with patch.dict(fields, {key: value}), self.assertRaises(ValueError):
                    client.game(42)
            for attrs[26], attrs[27] in ((0, 0), (1, 0), (2, 1)):
                with self.assertRaises(ValueError):
                    client.game(42)
            attrs[27] = 0
            focused.return_value = False
            with self.assertRaises(ValueError):
                client.game(42)


class GamescopeTests(unittest.TestCase):
    def test_window_graphics_keyboard_and_display_must_agree(self):
        value = int.from_bytes(b":1\0\0", sys.byteorder)
        props = dict(GAMESCOPE_FOCUSED_WINDOW=42, GAMESCOPE_FOCUSED_APP=APP,
                     GAMESCOPE_FOCUSED_APP_GFX=APP, STEAM_GAMES_RUNNING=1,
                     GAMESCOPE_FOCUS_DISPLAY=(value,), GAMESCOPE_KEYBOARD_FOCUS_DISPLAY=(value,))
        with patch.object(game.x, "_root", return_value=1), patch.object(game.x, "_connection"), \
                patch.object(game._Properties, "read", return_value=props):
            root = game._Properties(None)
            self.assertEqual(root.gamescope(), (42, APP, ":1"))
            for key, bad in [("GAMESCOPE_FOCUSED_APP_GFX", 86), ("GAMESCOPE_FOCUSED_APP", 769),
                             ("STEAM_GAMES_RUNNING", 0), ("GAMESCOPE_KEYBOARD_FOCUS_DISPLAY", (value+256,))]:
                with patch.dict(props, {key: bad}), self.assertRaises(ValueError):
                    root.gamescope()


if __name__ == "__main__":
    unittest.main()
