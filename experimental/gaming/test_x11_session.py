"""Desktop keyboard handoff tests. No input is sent to the host desktop."""
import json
import os
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from controller import ERASE_BUTTON
from test_controller import report
from test_session import Output
import x11_session as x11


class SessionTests(unittest.TestCase):
    def test_only_real_kde_x11_session(self):
        session = dict(XDG_SESSION_TYPE="x11", XDG_CURRENT_DESKTOP="KDE", DISPLAY=":10")
        for change, accepted in (({}, True), ({"XDG_SESSION_TYPE": "wayland"}, False),
                                 ({"DISPLAY": ""}, False), ({"XDG_CURRENT_DESKTOP": "GNOME"}, False),
                                 ({"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}, False)):
            with patch.dict(os.environ, {**session, **change}, clear=True):
                self.assertEqual(bool(x11.desktop_session()), accepted)

    def test_service_notifies_systemd(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            addr = tmp + "/notify"
            sock.bind(addr)
            sock.settimeout(1)
            with patch.dict(os.environ, NOTIFY_SOCKET=addr):
                x11.notify_ready()
            self.assertEqual(sock.recv(64), b"READY=1")

    def test_partial_session_is_not_a_desktop(self):
        bus = Mock()
        focus = x11.DesktopFocus(bus)
        with patch.object(x11.mapping, "running_game", return_value=False) as game, \
                patch.object(x11.mapping, "steam_pid", return_value=123), \
                patch.object(x11, "active_window", return_value=81), \
                patch.object(x11.subprocess, "check_output", return_value=b'WM_CLASS = "Text"') as props:
            bus.call_blocking.return_value = False
            self.assertEqual(focus.owner(), 81)
            for value in (b"_NET_WM_WINDOW_TYPE_DESKTOP", b'_NET_WM_WINDOW_TYPE_DOCK',
                          b'WM_CLASS = "steam", "Steam"', b'WM_CLASS = "kscreenlocker_greet"'):
                props.return_value = value
                self.assertIsNone(focus.owner())
            bus.call_blocking.return_value = True
            self.assertIsNone(focus.editor())
            bus.call_blocking.side_effect = x11.dbus.DBusException()
            self.assertIsNone(focus.editor())
            bus.call_blocking.side_effect = None
            bus.call_blocking.return_value = False
            game.return_value = True
            self.assertIsNone(focus.editor())
            game.return_value = False
            focus.client_ui = True
            self.assertIsNone(focus.editor())


class ProfileTests(unittest.TestCase):
    def test_release_wins_if_panel_closed_while_entering(self):
        profile = x11.Profile()
        with patch.object(x11.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = None
            self.assertFalse(profile.sync(True, 1., 1.5))
            self.assertEqual(popen.call_args[0][0][-2:], ["enter-after-osk", "1.0"])
            self.assertFalse(profile.sync(False, None, 1.6))
            self.assertEqual(popen.call_count, 1)
            popen.return_value.poll.return_value = 0
            self.assertFalse(profile.sync(False, None, 1.7))
            self.assertEqual(popen.call_args[0][0][-1], "leave")

    def test_profile_revalidated_and_reacquired(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(x11.mapping, "STATE", Path(tmp) / "pin"), \
                patch.object(x11.mapping, "valid", return_value=True) as valid, \
                patch.object(x11.subprocess, "Popen") as popen:
            x11.mapping.STATE.write_text(json.dumps({"index": 3, "pid": 1}))
            profile = x11.Profile()
            popen.return_value.poll.return_value = 0
            self.assertFalse(profile.sync(True, None, 0))
            self.assertTrue(profile.sync(True, None, .1))
            valid.return_value = False
            self.assertFalse(profile.sync(True, None, .4))
            self.assertEqual(popen.call_count, 2)
            self.assertEqual(popen.call_args[0][0][-1], "enter")


class DesktopTests(unittest.TestCase):
    def setUp(self):
        # Digital-only fixtures should not inherit a developer's pressure setting.
        self.enterContext(patch("bridge.trackpad_settings.load", return_value=5))
        self.enterContext(patch.dict(os.environ, XDG_SESSION_TYPE="x11"))
        self.enterContext(patch("chord.dbus.Interface"))
        self.enterContext(patch("chord.SteamChord.poll_desktop_actions"))
        self.enterContext(patch("chord.SteamChord.reconcile"))
        self.enterContext(patch("chord.SteamChord._desktop_x_enabled", return_value=True))
        self.close_native = self.enterContext(patch("chord._steam_request"))
        self.native = self.enterContext(patch.object(x11, "_steam_keyboard", return_value=None))
        self.enterContext(patch.object(x11.mapping, "running_game", return_value=False))
        self.editor = self.enterContext(patch.object(x11, "editor", return_value=(91, "field")))
        self.output = Output()
        self.sent = []
        self.desktop = d = x11.Desktop(Mock(), self.sent.append)
        d.focus.allowed = Mock(return_value=True)
        d.focus.owner = Mock(return_value=91)
        d.focus.editor = Mock(return_value=91)
        d.profile.sync = Mock(side_effect=lambda wanted, *_: wanted)
        d.output = Mock(return_value=self.output)
        self.now = time.monotonic()
        d.event({"op": "ready", "xid": 22}, self.now)
        d.report(report(), self.now)

    def show(self, guide=False):
        d, now = self.desktop, self.now
        d.report(report(guide=guide, x=True), now + .01)
        d.report(report(), now + .05)
        d.tick(now + .3)
        self.assertEqual(self.sent[-1], {"op": "show", "token": d.token, "owner": 91})
        d.event({"op": "shown", "token": d.token}, now + .4)
        self.assertTrue(d.visible)

    def test_guide_toggle_does_not_erase_and_b_release_does_not_leak(self):
        self.show(True)
        d = self.desktop
        d.report(report(guide=True, x=True), self.now + .6)
        self.assertIsNone(d.target)
        self.assertEqual(self.sent[-1], {"op": "hide"})
        d.report(report(), self.now + .65)
        d.tick(self.now + .7)
        self.assertFalse(d.profile.sync.call_args.args[0])
        self.now += 1
        self.show()
        b = bytearray(report())
        b[8] = 0x20
        d.report(b, self.now + .41)
        self.assertIsNone(d.target)
        d.tick(time.monotonic() + .01)
        self.assertTrue(d.profile.sync.call_args.args[0])
        d.report(report(), self.now + .44)
        d.tick(self.now + .5)
        self.assertFalse(d.profile.sync.call_args.args[0])
        self.assertEqual(self.output.received, [])

    def test_stock_popup_can_only_return_to_the_same_owner(self):
        self.show(True)
        d = self.desktop
        self.native.return_value = "701"
        d.focus.editor.return_value = 701
        token = d.token
        d.event({"op": "hide", "token": token}, self.now + .5)
        self.assertFalse(d.visible)
        self.close_native.assert_called_once_with("close")
        self.assertEqual(d.target, 91)
        d.event({"op": "hidden", "token": token}, self.now + .55)
        d.event({"op": "text", "text": "a", "token": token}, self.now + .58)
        self.assertFalse(self.output.received)
        d.focus.editor.return_value = 91
        d.tick(self.now + .71)
        self.assertEqual(self.sent[-1], {"op": "show", "token": token + 1, "owner": 91})
        d.event({"op": "shown", "token": d.token}, self.now + .72)
        self.assertTrue(d.visible)
        d.focus.editor.return_value = 701
        d.tick(self.now + .74)
        self.assertEqual(d.target, 91)
        d.focus.editor.return_value = 88
        d.tick(self.now + .76)
        self.assertIsNone(d.target)
        self.assertFalse(d.profile.sync.call_args.args[0])

    def test_stock_popup_timeout_releases_mouse(self):
        self.show()
        d = self.desktop
        self.native.return_value = "701"
        d.focus.editor.return_value = 701
        d.tick(self.now + .45)
        d.tick(self.now + 2.1)
        self.assertIsNone(d.target)
        self.assertFalse(d.profile.sync.call_args.args[0])

    def test_missing_layout_does_not_close_panel(self):
        from output import UnmappedKey
        self.show()
        d = self.desktop
        self.output.text = Mock(side_effect=UnmappedKey("unavailable"))
        d.event({"op": "text", "token": d.token, "text": "я"}, self.now + .6)
        self.assertFalse(d.words.text)
        self.assertTrue(d.visible)

    def test_held_x_and_two_pads(self):
        self.show()
        d = self.desktop
        d.report(report(x=True), self.now + .6)
        self.assertEqual(self.sent[-1]["values"][5:7], (ERASE_BUTTON, ERASE_BUTTON))
        d.report(report(x=True), self.now + .75)
        self.assertEqual(self.sent[-1]["values"][5:7], (0, ERASE_BUTTON))
        d.report(report(touch=3, triggers=(12000, 10000)), self.now + .8)
        self.assertEqual(self.sent[-1]["values"][5:7], (3, 3))

    def test_changed_steam_x_binding_after_erase_cannot_delete(self):
        self.show()
        d = self.desktop
        d.report(report(x=True), self.now + .5)
        self.assertEqual(self.sent[-1]["values"][5], ERASE_BUTTON)
        d.report(report(), self.now + .6)
        d.keys._desktop_x_enabled.return_value = False
        d.report(report(x=True), self.now + .7)
        d.report(report(x=True), self.now + 1.)
        self.assertEqual(self.sent[-1]["values"][5:7], (0, 0))

    def test_profile_interruption_forgets_context_and_cancels_held_keys(self):
        self.show()
        d = self.desktop
        d.event({"op": "text", "token": d.token, "text": "cat"}, self.now + .5)
        d.report(report(x=True), self.now + .55)
        d.profile.sync.side_effect = None
        d.profile.sync.return_value = False
        d.tick(self.now + .6)
        self.assertFalse(d.pinned)
        self.assertFalse(d.words.text)
        self.assertIn({"op": "frame", "values": [0] * 10}, self.sent)
        self.assertEqual([msg["text"] for msg in self.sent if msg["op"] == "prediction"], ["cat", ""])
        d.profile.sync.return_value = True
        d.tick(self.now + .7)
        d.report(report(x=True), self.now + .8)
        self.assertEqual(self.sent[-1]["values"][5:7], (0, 0))

    def test_first_fresh_press_after_profile_recovery_is_delivered_once(self):
        self.show()
        d = self.desktop
        d.profile.sync.side_effect = None
        for index, packet in enumerate((report(touch=3, click=1, triggers=(0, 12000)),
                                        report(touch=3, click=2, triggers=(12000, 0)))):
            now = self.now + 1 + index
            d.profile.sync.return_value = False
            d.tick(now)
            self.assertFalse(d.pinned)
            self.sent.clear()
            d.report(packet, now + .08)
            d.report(report(touch=3), now + .096)
            d.profile.sync.return_value = True
            d.tick(now + .1)
            self.assertTrue(d.visible and d.pinned)
            self.assertFalse(self.sent)
            d.report(packet, now + .104)
            d.report(packet, now + .108)
            d.report(report(), now + .11)
            self.assertEqual([msg["values"][5] for msg in self.sent], [3, 0])

    def test_recovery_never_replays_held_or_stale_inputs(self):
        self.show()
        d = self.desktop
        d.profile.sync.side_effect = None
        pressed = report(touch=3, click=1, triggers=(0, 12000))
        for index, (last, age, elapsed) in enumerate(((pressed, .004, 0), (report(), .06, 0),
                                                      (report(), .004, .08), (report(guide=True), .004, 0))):
            with self.subTest(index=index):
                now = self.now + index + 1
                d.profile.sync.return_value = False
                d.tick(now)
                self.sent.clear()
                d.report(last, now + .1 - age)
                d.profile.sync.return_value = True
                with patch.object(x11.time, "monotonic", side_effect=[now, now + elapsed]):
                    d.tick(now + .1)
                self.assertTrue(d.visible and d.pinned)
                self.assertFalse(self.sent)
                d.report(pressed, now + .2)
                d.report(pressed, now + .21)
                d.report(report(), now + .22)
                self.assertFalse(any(msg["values"][5] for msg in self.sent))
                d.report(pressed, now + .23)
                self.assertEqual(self.sent[-1]["values"][5:7], (3, 3))

    def test_partially_held_trigger_does_not_retrigger_or_block_other_pad(self):
        self.show()
        d = self.desktop
        d.report(report(touch=3, triggers=(11500, 0)), self.now + .5)
        d.profile.sync.side_effect = None
        d.profile.sync.return_value = False
        d.tick(self.now + .54)
        d.report(report(touch=3, triggers=(5600, 0)), self.now + .596)
        d.profile.sync.return_value = True
        d.tick(self.now + .6)
        d.report(report(touch=3, click=2, triggers=(11000, 0)), self.now + .604)
        self.assertEqual(self.sent[-1]["values"][5:7], (2, 3))
        d.report(report(touch=3), self.now + .612)
        d.report(report(touch=3, triggers=(11000, 0)), self.now + .62)
        self.assertEqual(self.sent[-1]["values"][5:7], (1, 1))

    def test_reject_stale_event_and_other_window(self):
        self.show()
        d = self.desktop
        d.event({"op": "text", "text": "A", "token": d.token-1}, self.now + .5)
        self.assertEqual(self.output.received, [])
        d.event({"op": "text", "text": "я", "token": d.token}, self.now + .51)
        self.assertEqual(self.output.received, ["я"])
        d.focus.editor.return_value = 102
        d.event({"op": "text", "text": "Б", "token": d.token}, self.now + .6)
        self.assertEqual(self.output.received, ["я"])
        self.assertIsNone(d.target)
        d.tick(self.now + .65)
        self.assertFalse(d.profile.sync.call_args.args[0])

    def test_private_fields_are_never_predicted_or_learned(self):
        self.show()
        d = self.desktop
        self.editor.return_value = None
        d.event({"op": "text", "text": "ab", "token": d.token, "generation": "old"}, self.now + .5)
        self.assertEqual(self.output.received, ["ab"])
        self.assertFalse(d.words.text)
        self.assertFalse(d.pending_learning)
        self.assertFalse(any(message["op"] == "prediction" for message in self.sent))

    def test_no_prediction_when_recipient_changes_during_delivery(self):
        self.show()
        d = self.desktop
        def change_field(value, guard):
            self.assertTrue(guard())
            self.editor.return_value = None
            return True
        self.output.text = change_field
        d.event({"op": "text", "token": d.token, "text": "a"}, self.now + .5)
        self.assertFalse(d.words.text)
        self.assertFalse(any(message["op"] == "prediction" for message in self.sent))

    def test_suggestion_not_delivered_in_other_field(self):
        self.show()
        d = self.desktop
        d.event({"op": "text", "text": "he", "token": d.token}, self.now + .5)
        suggestion = {"op": "suggestion", "word": "hello", "prefix": "he",
                      "token": d.token, "revision": d.words.revision}
        self.editor.return_value = (91, "other")
        d.event(suggestion, self.now + .51)
        d.tick(self.now + .6)
        self.assertFalse(d.words.text)
        self.assertEqual(self.output.received, ["he"])

    def test_lock_disconnect_and_unresponsive_panel_release_profile(self):
        self.show()
        d = self.desktop
        d.focus.editor.return_value = None
        d.tick(self.now + .5)
        self.assertIsNone(d.target)
        self.assertFalse(d.profile.sync.call_args.args[0])
        d.focus.editor.return_value = 91
        self.now += 1
        self.show()
        d.device_lost()
        d.tick(self.now + .5)
        self.assertFalse(d.profile.sync.call_args.args[0])
        d.report(report(), self.now + .6)
        d.report(report(x=True), self.now + .7)
        d.report(report(), self.now + .8)
        d.tick(self.now + 1)
        self.assertTrue(d.show_pending)
        d.tick(self.now + 4)
        self.assertTrue(d.show_pending)
        d.tick(self.now + 14)
        self.assertIsNone(d.target)
        self.assertFalse(d.profile.sync.call_args.args[0])
