"""Exercise live controller routing while Steam temporarily owns its OSK profile."""
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from gi.repository import GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import bridge


class DesktopOskHandoff(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pin = {"pid": 42, "index": 7}
        state = root / "pin"
        state.write_text(json.dumps(pin))
        template = root / "template.vdf"
        self.enterContext(patch.multiple(bridge.mapping, STATE=state, TEMPLATE=template,
                                         KEYBOARD=0x80001234))
        self.valid = self.enterContext(patch.object(bridge.mapping, "valid", return_value=False))
        self.enterContext(patch.object(bridge.mapping, "steam_pid", return_value=42))
        self.game = self.enterContext(patch.object(bridge.mapping, "running_game", return_value=False))
        self.app = self.enterContext(patch.object(bridge.mapping, "active_app", return_value=769))
        self.enterContext(patch.object(bridge.mapping, "selected_path", return_value=template))
        self.displaced = self.enterContext(patch.object(bridge.mapping, "osk_displaced", return_value=True))
        self.clock = self.enterContext(patch("time.monotonic", return_value=10.45))
        a = self.adapter = object.__new__(bridge.Bridge)
        a.paste_focus_epoch = 0
        a.focus_window = None
        a.symbol_holds = {}
        a.codex_panel_limit = 0
        a.CodexPanelLimitChanged = Mock()
        a.profile_open_after = 0.0
        a.profile_waiting = False
        a.preview_baseline = None
        a.watch = 0
        a.ready = a.visible = True
        a.locked = a.in_game = False
        a.chord = Mock(last_desktop_osk=10, stage=None, armed=False, stock_open=False, echo_until=0,
                       client_ui=False, dismiss_b_held=False)
        a.chord.update.return_value = False
        a.chord._state.return_value = dict(visible=True, available=True, active=True, mode=1,
                                          activeClientSupportsTextInput=True)
        a.fd = 101
        a.steam_pid = 42
        a.verified_pin = pin.copy()
        a.route_until = 0
        a.desktop_erase_until = 0.0
        a.last_frame = a.last_down = None
        a.erase_serial = None
        a.erase_release_deadline = 0.0
        a.frame_serial = a.held_triggers = a.preloaded = a.last_send = 0
        a.field_return = Mock()
        a.Frame = Mock()
        a.CancelRepeat = Mock()
        a.PersonalChanged = Mock()
        a.feedback = Mock()
        a.force_samples = [None, None]
        a.click_timers = set()
        a.recent_frames = {}

    def test_live_edge_and_ack_during_recovery_are_not_replayed(self):
        a = self.adapter
        a.validate_profile()
        self.assertFalse(a.ready)  # The background pin recovery must still run.
        self.assertTrue(a.can_route())
        rd, wr = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, rd)
        self.addCleanup(os.close, wr)
        for trigger in (False, True, True, False):
            data = bytearray(64)
            data[:4] = bytes((1, 0, 9, 64))
            data[10] = 2 << 3
            struct.pack_into("<HH", data, 44, 0, 12000 if trigger else 0)
            os.write(wr, data)
            a.read_reports(rd, GLib.IO_IN)
        presses = [call.args for call in a.Frame.call_args_list if call.args[5] & 3]
        self.assertEqual([row[5] for row in presses], [2])
        serial = presses[0][9]
        a.Feedback(serial, 2, 0)
        a.Feedback(serial, 2, 0)
        a.feedback.play.assert_called_once_with(101, 2, 0, 0, [0, 0])
        self.clock.return_value = 11.3
        self.assertFalse(a.can_route())

    def test_requires_same_pin_same_foreground_and_recent_stock_request(self):
        a = self.adapter
        pin = a.verified_pin
        scenarios = [("no prior pin", None, 769, False, 10, True, True),
                     ("different index", {"pid": 42, "index": 8}, 769, False, 10, True, True),
                     ("game", pin, 769, True, 10, True, True),
                     ("other active profile", pin, 443510, False, 10, True, True),
                     ("expired", pin, 769, False, 8, True, True),
                     ("unrelated Steam UI", pin, 769, False, 10, False, True),
                     ("no Wayland editor", pin, 769, False, 10, True, False)]
        for name, owned, app, game, stamp, stock, editor in scenarios:
            with self.subTest(name=name):
                a.ready, a.verified_pin = True, owned
                self.app.return_value, self.game.return_value = app, game
                self.displaced.return_value = stock
                a.chord.last_desktop_osk = stamp
                a.chord._state.return_value["activeClientSupportsTextInput"] = editor
                a.validate_profile()
                self.assertFalse(a.can_route())

    def test_editor_deactivation_ends_handoff(self):
        a = self.adapter
        a.validate_profile()
        a.chord._state.return_value["active"] = False
        a.editor_changed()
        self.assertFalse(a.can_route())
        self.assertIsNone(a.verified_pin)
        a.PersonalChanged.assert_called_once_with()

    def physical_reports(self):
        a = self.adapter
        # Run the actual shortcut classifier and report decoder together.
        state = a.chord._state.return_value
        with patch.dict(os.environ, XDG_SESSION_TYPE="x11"), patch.object(bridge.dbus, "Interface"):
            a.chord = bridge.SteamChord(Mock())
        a.chord.enabled = True
        a.chord.poll_desktop_actions = Mock()
        a.chord._state = lambda: state
        a.chord._desktop_x_enabled = Mock(return_value=True)
        a.chord._request = Mock()
        rd, wr = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, rd)
        self.addCleanup(os.close, wr)
        a.fd = rd
        def report(x=False, *, b=False, guide=False, pad=False, touches=None, clicks=0,
                   triggers=(0, 0), force=(0, 0), xy=(0, 0, 0, 0), queued=False):
            data = bytearray(64)
            data[:4] = bytes((1, 0, 9, 64))
            data[8] = (0x40 if x else 0) | (0x20 if b else 0)
            data[9] = 0x20 if guide else 0
            if touches is None:
                touches = clicks = int(pad)
            data[10] = (touches << 3) | (clicks << 1)
            struct.pack_into("<hhhh", data, 16, *xy)
            struct.pack_into("<HH", data, 44, *triggers)
            struct.pack_into("<HH", data, 56, *force)
            os.write(wr, data)
            if not queued:
                a.read_reports(rd, GLib.IO_IN)
        return report

    def test_hidden_panel_drains_queue_and_preserves_shortcut_edges(self):
        a = self.adapter
        report = self.physical_reports()
        a.visible = a.ready = False
        a.chord._state()["visible"] = False
        a.last_down = 1
        a.preview_baseline = (10.0, 1, 1, 1)
        a.erase_serial = 123
        with patch.object(a, "can_route", side_effect=AssertionError("hidden pad routing")):
            report(touches=3, queued=True)
            report(x=True, guide=True, queued=True)
            report()
            a.chord._request.assert_called_once_with(True)
            self.assertFalse(a.chord.x)
            self.assertFalse(a.chord.armed)
            self.assertIsNone(a.last_down)
            self.assertIsNone(a.preview_baseline)
            self.assertIsNone(a.erase_serial)
            a.CancelRepeat.assert_called_once_with()
            a.Frame.assert_not_called()
            reader = a.report_reader
            self.assertEqual(a.read_reports(a.fd, GLib.IO_IN), GLib.SOURCE_CONTINUE)
            self.assertIs(a.report_reader, reader)
            self.assertEqual(reader.fileno(), a.fd)
        a.ready = a.visible = True
        report(pad=True)
        report()
        report(pad=True)
        self.assertEqual([c.args[5] & 3 for c in a.Frame.call_args_list if c.args[5] & 3], [1])

    def test_report_reader_distinguishes_empty_queue_from_disconnect(self):
        a = self.adapter
        rd, wr = os.pipe2(os.O_NONBLOCK)
        a.fd = rd
        a.popup_guard = Mock()
        a.panel_epoch = 0
        a.sync_profile = Mock()
        self.assertEqual(a.read_reports(rd, GLib.IO_IN), GLib.SOURCE_CONTINUE)
        self.assertEqual(a.fd, rd)
        os.close(wr)
        self.assertEqual(a.read_reports(rd, GLib.IO_IN), GLib.SOURCE_REMOVE)
        self.assertIsNone(a.report_reader)
        self.assertIsNone(a.fd)
        a.sync_profile.assert_called_once_with()

    def test_xwayland_hold_only_goes_to_the_original_editor_once(self):
        a = self.adapter
        a.panel_epoch, a.symbol_xid, a.symbol_holds = 2, 91, {}
        a.focus_window = ("original", 123, False)
        report = self.physical_reports()
        report()
        with patch.object(a, "_input_method_sender", side_effect=lambda name: name == "panel"), \
                patch.object(bridge.x11_symbols, "active_xid", return_value=91) as owner, \
                patch.object(bridge.x11_symbols, "send_symbol", return_value=True) as send:
            report(pad=True)
            frame = a.Frame.call_args.args
            self.assertEqual(frame[5] & 33, 33)
            report()
            serial = frame[9]
            for side, tag, text, sender in [(1, serial, "@", "other"), (2, serial, "@", "panel"),
                                            (1, serial + 1, "@", "panel"), (1, serial, "@#", "panel")]:
                a.Alternate(side, tag, text, sender=sender)
            send.assert_not_called()
            a.Alternate(1, serial, "@", sender="panel")
            a.Alternate(1, serial, "@", sender="panel")
            send.assert_called_once()
            self.assertEqual(send.call_args.args[:2], (91, "@"))
            self.assertTrue(send.call_args.args[2]())
            owner.return_value = 92
            self.assertFalse(send.call_args.args[2]())
            send.reset_mock()
            for key, value in (("locked", True), ("visible", False), ("ready", False),
                               ("panel_epoch", 3), ("paste_focus_epoch", 5),
                               ("in_game", True), ("focus_window", ("new", 123, False))):
                owner.return_value = 91
                report(pad=True)
                tag = a.Frame.call_args.args[9]
                report()
                with patch.object(a, key, value):
                    a.Alternate(1, tag, "#", sender="panel")
                a.Alternate(1, tag, "#", sender="panel")
                send.assert_not_called()

    def test_native_text_input_and_unidentified_targets_are_not_x11(self):
        a = self.adapter
        a.focus_window = ("original", 123, False)
        with patch.object(bridge.x11_symbols, "active_xid", return_value=91) as owner:
            for state in ({"activeClientSupportsTextInput": True}, {}):
                a._symbol_target(state)
                self.assertIsNone(a.symbol_xid)
            owner.assert_not_called()
            a._symbol_target({"activeClientSupportsTextInput": False})
            self.assertEqual(a.symbol_xid, 91)
            a.focus_window = None
            a._symbol_target({"activeClientSupportsTextInput": False})
            self.assertIsNone(a.symbol_xid)

    def test_early_switch_never_overrides_a_firm_setting(self):
        a = self.adapter
        report = self.physical_reports()
        for thresholds in bridge.PRESSURE_LEVELS:
            with self.subTest(press=thresholds.press):
                a.thresholds = thresholds
                a.last_down = a.last_frame = None
                a.Frame.reset_mock()
                report(touches=3, force=(80, 80))
                for value in (thresholds.press - 1, 0, thresholds.press - 1):
                    report(touches=3, clicks=3, force=(value, value))
                self.assertFalse(any(c.args[5] for c in a.Frame.call_args_list))
                report(touches=3, clicks=3, force=(thresholds.press, 100))
                report(touches=3, clicks=3, force=(thresholds.press + 10, 100), triggers=(0, 12000))
                report(touches=3, clicks=3, force=(thresholds.press, thresholds.press))
                report()
                self.assertEqual([c.args[5] & 3 for c in a.Frame.call_args_list if c.args[5] & 3], [1, 2])

    def test_first_zero_sample_cannot_bypass_a_firm_threshold(self):
        a = self.adapter
        a.thresholds = bridge.PRESSURE_LEVELS[-1]
        report = self.physical_reports()
        report()
        report(touches=3, clicks=3)
        for _ in range(4):
            report(touches=3, clicks=3, force=(1300, 0))
        # Only the right pad has never produced pressure data.
        self.assertEqual([c.args[5] for c in a.Frame.call_args_list if c.args[5]], [2])
        report(touches=3, clicks=3, force=(a.thresholds.press, 0))
        self.assertEqual(a.Frame.call_args.args[5], 1)

    def test_rings_show_progress_towards_the_current_threshold(self):
        progress = [bridge.display_force(450, t) for t in bridge.PRESSURE_LEVELS]
        self.assertEqual(progress[0], 31)
        self.assertLess(progress[-1], progress[4])
        self.assertLess(progress[4], progress[0])
        self.assertEqual(progress, sorted(progress, reverse=True))

    def test_force_changes_apply_only_to_the_next_panel(self):
        a = self.adapter
        a.panel_epoch = 0
        a.visible = False
        a.props, a.popup_guard = Mock(), Mock()
        a.job = object()  # Exercise the actual hide/reset without starting Steam.
        state = a.props.GetAll.return_value = dict(available=True, mode=1, visible=True)
        report = self.physical_reports()
        def tap():
            a.Frame.reset_mock()
            report()
            for _ in range(4):
                report(touches=3, force=(800, 800))
            report()
            return [c.args[5] & 3 for c in a.Frame.call_args_list if c.args[5] & 3]
        with patch.object(bridge.trackpad_settings, "load", return_value=1) as load:
            a.visibility()
            self.assertEqual(tap(), [3])
            load.return_value = 9
            a.visibility()
            self.assertEqual(tap(), [3])
            load.assert_called_once()
            state["visible"] = False
            a.visibility()
            self.assertIsNone(a.last_down)
            state["visible"] = True
            a.visibility()
            a.ready = True
            self.assertEqual(tap(), [])
            self.assertEqual(load.call_count, 2)

    def test_soft_taps_rearm_under_resting_thumbs_and_skip_swipes(self):
        report = self.physical_reports()
        report()
        for x in range(0, 2400, 240):
            report(touches=1, force=(1100, 0), xy=(x, 0, 0, 0))
        for _ in range(2):
            report(touches=3, force=(580, 590))
        for _ in range(3):
            for force in (1050, 1250, 1100, 610, 1300, 620, 610):
                report(touches=3, force=(force, force))
        frames = [c.args for c in self.adapter.Frame.call_args_list]
        self.assertEqual([r[5] & 3 for r in frames if r[5] & 3], [3, 3, 3])
        self.assertEqual(frames[-1][6], 0)

    def test_preview_pressure_dip_cannot_select_a_key_after_the_pin(self):
        report = self.physical_reports()
        complete = self.start_enter()
        report(touches=3, force=(1300, 0))
        report(touches=3, force=(580, 0))
        complete()
        for _ in range(4):
            report(touches=3, force=(1300, 1100))
        reports = [c.args[5] & 3 for c in self.adapter.Frame.call_args_list]
        self.assertEqual([mask for mask in reports if mask], [2])

    def test_initial_partial_trigger_must_relax_before_first_letter(self):
        report = self.physical_reports()
        for force in (5500, 11000, 0, 11000):
            report(touches=1, triggers=(force, 0))
        self.assertEqual([c.args[5] for c in self.adapter.Frame.call_args_list if c.args[5]], [1])

    def test_silent_stream_reopens_only_the_bridge_handle_and_forgets_holds(self):
        a = self.adapter
        a.watch, a.last_report_at, a.panel_epoch = 17, 10., 2
        a.last_down = 1
        a.popup_guard, a.visibility = Mock(), Mock()
        a.validate_profile = Mock()
        with patch.object(bridge.time, "clock_gettime", return_value=12.1), \
                patch.object(bridge.GLib, "source_remove") as remove, \
                patch.object(bridge.GLib, "io_add_watch", return_value=19), \
                patch.object(bridge, "deck_device", return_value="/dev/mockpad"), \
                patch.object(bridge.os, "open", return_value=105) as attach, \
                patch.object(bridge.os, "close") as detach:
            a.maintenance()
            a.maintenance()
        remove.assert_called_once_with(17)
        detach.assert_called_once_with(101)
        attach.assert_called_once()
        self.assertEqual((a.fd, a.watch), (105, 19))
        self.assertFalse(a.can_route())
        self.assertIsNone(a.last_down)

    def test_big_picture_closes_pending_plasma_and_leaves_native_pads(self):
        a = self.adapter
        a.game_running = False
        a.panel_epoch = 0
        a.popup_guard = Mock()
        a.sync_profile = Mock()
        a.props = Mock()
        a.props.GetAll.return_value = dict(visible=True, available=True, mode=1)
        a.chord.client_ui = True
        a.poll_desktop_actions()
        a.chord._hide_panel.assert_called_once()
        a.popup_guard.set_enabled.assert_called_with(False)
        a.chord.reconcile.assert_not_called()
        self.assertTrue(a.in_game)
        self.assertFalse(a.can_route())
        a.visibility()  # A late visibleChanged from the prior desktop activation.
        self.assertEqual(a.chord._hide_panel.call_count, 2)
        a.chord.client_ui = False
        a.props.GetAll.return_value["visible"] = False
        a.poll_desktop_actions()
        self.assertFalse(a.in_game)
        a.popup_guard.set_enabled.assert_called_with(True)

    def test_physical_erase_is_single_edge_released_without_touch(self):
        a = self.adapter
        report = self.physical_reports()
        # A first report with X already down has no editing edge.
        report(True)
        report()
        for x in (True, True, False, True, False):
            report(x)
        frames = [call.args for call in a.Frame.call_args_list]
        bit = bridge.ERASE_BUTTON
        self.assertEqual([(row[5], row[6]) for row in frames],
                         [(0, 0), (bit, bit), (0, 0), (bit, bit), (0, 0)])
        a.CloseOnEmpty(frames[1][9])  # First tap has been superseded by the second.
        a.chord._request.assert_not_called()
        a.CloseOnEmpty(frames[3][9])
        a.chord._request.assert_called_once_with(False)
        a.CloseOnEmpty(frames[3][9])
        a.chord._request.assert_called_once_with(False)
        a.Frame.reset_mock()
        report(True, guide=True); report(False)
        self.assertEqual(a.chord._request.call_args.args, (False,))
        a.chord._desktop_x_enabled.return_value = False
        report(True); report(False)
        self.assertFalse(any(call.args[5] for call in a.Frame.call_args_list))

    def test_b_stops_held_x_and_releases_mouse_without_editing_again(self):
        a = self.adapter
        report = self.physical_reports()
        a.sync_profile = Mock()
        report()
        report(True)
        serial = a.erase_serial
        a.Frame.reset_mock()
        report(True, b=True, pad=True)
        a.chord._request.assert_called_once_with(False)
        a.CancelRepeat.assert_called_once_with()
        a.field_return.arm.assert_called_once_with()
        a.Frame.assert_called_once_with(0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        a.CloseOnEmpty(serial)
        self.assertIsNone(a.erase_serial)
        a.visible = False
        report(True, b=True)
        a.sync_profile.assert_not_called()
        report(True)
        a.sync_profile.assert_called_once_with()
        report(True)
        a.chord._request.assert_called_once_with(False)

    def test_hidden_profile_releases_after_b_up_or_loss_of_reports(self):
        a = self.adapter
        report = self.physical_reports()
        a.job = None
        a.panel_epoch = 1
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        report()
        report(b=True)
        a.visible = False
        a.sync_profile()
        start.assert_not_called()
        report(b=True)
        report()
        self.assertEqual(start.call_args.args[0][-1], "leave")
        start.reset_mock()
        a.job = None
        a.visible = True
        report(b=True)
        a.visible = False
        self.clock.return_value += 1
        a.sync_profile()
        self.assertEqual(start.call_args.args[0][-1], "leave")

    def test_disconnect_during_held_erase_releases_profile_without_waiting_for_poll(self):
        a = self.adapter
        report = self.physical_reports()
        a.job = None
        a.panel_epoch = 0
        a.popup_guard = Mock()
        report()
        report(True, pad=True)
        serial = a.erase_serial
        self.assertIsNotNone(serial)
        rd, wr = os.pipe2(os.O_NONBLOCK)
        os.close(wr)
        a.fd = rd
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        self.assertEqual(a.read_reports(rd, GLib.IO_HUP), GLib.SOURCE_REMOVE)
        self.assertIsNone(a.fd)
        self.assertFalse(a.can_route())
        a.CancelRepeat.assert_called_once_with()
        a.CloseOnEmpty(serial)
        a.chord._request.assert_not_called()
        self.assertEqual([call.args[0][-1] for call in start.call_args_list], ["leave"])

    def test_first_pin_waits_for_steam_osk_to_settle_and_then_routes_both_pads(self):
        a = self.adapter
        a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
        a.ready = a.visible = False
        a.verified_pin = None
        a.game_running = False
        a.props = Mock()
        a.props.GetAll.return_value = a.chord._state.return_value
        a.popup_guard = Mock()
        a.chord.last_desktop_osk = None
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        timeout = self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        job = start.return_value
        job.poll.return_value = job.returncode = 0
        job.communicate.return_value = (None, "")

        self.clock.return_value = 10.00
        a.visibility()  # HID opened Plasma before the Steam OSK log arrived.
        start.assert_not_called()
        self.assertTrue(a.profile_waiting)
        self.clock.return_value = 10.04
        a.chord.last_desktop_osk = 10.04
        a.chord.stock_open = True
        a.poll_desktop_actions()
        self.clock.return_value = 10.09
        a.poll_desktop_actions()  # No pin while Steam's own popup is still open.
        start.assert_not_called()
        a.chord.stock_open = False
        a.poll_desktop_actions()
        self.assertEqual(start.call_args.args[0][-2:], ["enter-after-osk", "10.04"])
        self.valid.return_value = True
        timeout.call_args.args[1]()
        self.assertTrue(a.can_route())

        read, write = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, read)
        self.addCleanup(os.close, write)
        for left, right in [(0, 0), (12000, 0), (0, 0), (0, 12000)]:
            packet = bytearray(64)
            packet[:4] = bytes((1, 0, 9, 64))
            packet[10] = 3 << 3
            struct.pack_into("<HH", packet, 44, left, right)
            os.write(write, packet)
        a.read_reports(read, GLib.IO_IN)
        self.assertEqual([call.args[5] & 3 for call in a.Frame.call_args_list if call.args[5] & 3], [1, 2])

    def test_lost_steam_osk_close_cannot_delay_pin_indefinitely(self):
        a = self.adapter
        a.job, a.panel_epoch, a.retry = None, 0, 0
        a.ready, a.verified_pin = False, None
        a.chord.stock_open = True
        a.game_running = False
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        a.sync_profile()
        start.assert_not_called()
        self.clock.return_value = 10.85
        a.poll_desktop_actions()
        self.assertEqual(start.call_args.args[0][-2:], ["enter-after-osk", "10"])

    def test_both_pointers_move_before_pin_without_committing_held_presses(self):
        a = self.adapter
        a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
        a.ready, a.verified_pin, a.game_running = False, None, False
        a.chord.stock_open = True
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        timeout = self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        job = start.return_value
        job.poll.return_value = job.returncode = 0
        job.communicate.return_value = (None, "")
        read, write = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, read)
        self.addCleanup(os.close, write)

        def sample(x, held=True, touches=3):
            packet = bytearray(64)
            packet[:4] = bytes((1, 0, 9, 64))
            packet[10] = (touches << 3) | (2 if held else 0)  # Left pad click.
            struct.pack_into("<hhhh", packet, 16, x, -800, -x, 900)
            struct.pack_into("<HH", packet, 44, 0, 12000 if held else 0)  # R2.
            struct.pack_into("<HH", packet, 56, 2800 if held else 0, 0)
            os.write(write, packet)
            self.clock.return_value += .02
            a.read_reports(read, GLib.IO_IN)

        a.sync_profile()
        start.assert_not_called()
        sample(900)
        self.assertEqual(a.Frame.call_args.args[:9], (900, -800, -900, 900, 3, 0, 0, 0, 0))
        sample(0, False, 0)
        self.assertEqual(a.Frame.call_args.args[:9], (0,) * 9)
        a.chord.stock_open = False
        a.poll_desktop_actions()
        start.assert_called_once()
        sample(4000)
        self.assertEqual(a.Frame.call_args.args[:9], (4000, -800, -4000, 900, 3, 0, 0, 0, 0))
        self.assertFalse(a.recent_frames)
        serial = a.Frame.call_args.args[9]
        self.valid.return_value = True
        timeout.call_args.args[1]()
        self.assertTrue(a.ready)
        self.assertFalse(a.profile_waiting)
        a.Feedback(serial, 3, 3)
        a.feedback.play.assert_not_called()
        sample(4000)
        sample(4000, False)
        self.assertFalse(any(row.args[5] for row in a.Frame.call_args_list))
        sample(4000)
        sample(4000)
        self.assertEqual([row.args[5] for row in a.Frame.call_args_list if row.args[5]], [3])

    def test_first_live_report_can_click_only_after_a_recent_neutral_sample(self):
        a = self.adapter
        a.game_running = False
        report = self.physical_reports()
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        timeout = self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        job = start.return_value
        job.poll.return_value = job.returncode = 0
        job.communicate.return_value = (None, "")
        self.valid.return_value = True
        for held, age, presses in ((False, .004, [1]), (True, .004, []), (False, .10, [])):
            with self.subTest(held=held, age=age):
                a.stop_input()
                a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
                a.sync_profile()
                report()
                report(pad=held)
                self.clock.return_value += age
                timeout.call_args.args[1]()
                self.assertTrue(a.ready)
                a.Frame.reset_mock()
                report(pad=True)
                report(pad=True)
                report()
                self.assertEqual([c.args[5] for c in a.Frame.call_args_list if c.args[5]], presses)

    def start_enter(self):
        a = self.adapter
        a.stop_input()
        a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
        a.game_running = False
        self.valid.return_value = True
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        timeout = self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        job = start.return_value
        job.poll.return_value = job.returncode = 0
        job.communicate.return_value = (None, "")
        a.sync_profile()
        return timeout.call_args.args[1]

    def test_held_trigger_blocks_only_its_side_through_the_first_live_report(self):
        a = self.adapter
        report = self.physical_reports()
        complete = self.start_enter()
        report(touches=3, triggers=(12000, 0))
        report(touches=3, triggers=(5500, 0))
        complete()
        report(touches=3, clicks=2, triggers=(5500, 0))
        report(touches=3, clicks=2, triggers=(12000, 0))
        report(touches=3)
        report(touches=3, triggers=(12000, 0))
        self.assertEqual([c.args[5] for c in a.Frame.call_args_list if c.args[5]], [2, 1])

    def test_transient_loss_of_contact_never_repeats_a_held_click(self):
        a = self.adapter
        report = self.physical_reports()
        report()
        report(pad=True)
        report(touches=0, clicks=1)
        report(pad=True)
        report()
        report(pad=True)
        self.assertEqual([c.args[5] for c in a.Frame.call_args_list if c.args[5]], [1, 1])

    def test_hid_reports_already_in_the_pipe_when_enter_completes_are_preview_only(self):
        a = self.adapter
        report = self.physical_reports()
        complete = self.start_enter()
        a.watch = 1
        report()
        report(pad=True, queued=True)
        report(queued=True)
        report(pad=True, queued=True)
        complete()
        self.assertTrue(a.ready)
        report(pad=True)
        report()
        self.assertFalse(any(c.args[5] for c in a.Frame.call_args_list))
        report(pad=True)
        self.assertEqual(a.Frame.call_args.args[5], 1)

    def test_window_change_ends_an_osk_handoff_even_when_the_new_window_can_type(self):
        a = self.adapter
        a.validate_profile()
        self.assertTrue(a.can_route())
        a.popup_guard = Mock()
        a.popup_guard.bus.get_name_owner.return_value = ":1.10"
        a.focus_window = ("one", 32, True)
        a.FocusWindow("two", 93, False, sender=":1.10")
        self.assertFalse(a.can_route())
        self.assertIsNone(a.verified_pin)

    def test_completed_enter_does_not_activate_after_steam_took_the_profile_back(self):
        a = self.adapter
        complete = self.start_enter()
        self.valid.return_value = False
        complete()
        self.assertFalse(a.can_route())
        self.assertTrue(a.profile_waiting)
        self.assertIsNone(a.verified_pin)
        a.feedback.begin.assert_not_called()

    def test_completed_enter_cannot_accept_a_malformed_or_stale_pin(self):
        a = self.adapter
        for data in ("[]", "{}", '{"pid":42,"index":null}', '{"pid":57,"index":7}'):
            with self.subTest(data=data):
                complete = self.start_enter()
                bridge.mapping.STATE.write_text(data)
                complete()
                self.assertFalse(a.can_route())
                self.assertTrue(a.profile_waiting)
                self.assertIsNone(a.verified_pin)

    def test_failed_spawn_leaves_the_poll_alive_with_a_retry_deadline(self):
        a = self.adapter
        a.stop_input()
        a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
        a.game_running = False
        with patch.object(bridge.subprocess, "Popen", side_effect=OSError("busy")) as start:
            a.sync_profile()
            self.assertFalse(a.can_route())
            self.assertTrue(a.profile_waiting)
            a.poll_desktop_actions()
            start.assert_called_once()
            self.clock.return_value += .25
            a.poll_desktop_actions()
            self.assertEqual(start.call_count, 2)

    def test_preview_never_routes_when_closing_hidden_locked_in_game_or_displaced(self):
        a = self.adapter
        a.ready, a.verified_pin, a.profile_waiting = False, None, True
        report = self.physical_reports()
        for obj, prop, value in ((a, "visible", False), (a, "locked", True),
                                 (a, "in_game", True), (a.chord, "stage", "dismiss"),
                                 (a, "verified_pin", {"pid": 42, "index": 7})):
            with self.subTest(prop=prop), patch.object(obj, prop, value):
                report(pad=True)
                a.Frame.assert_not_called()
        report(pad=True)
        self.assertEqual(a.Frame.call_args.args[4:7], (1, 0, 0))
        report(b=True, pad=True)
        self.assertEqual(a.Frame.call_args.args, (0,) * 10)

    def test_first_failed_pin_retries_on_fast_poll_and_persistent_failures_back_off(self):
        a = self.adapter
        a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
        a.ready, a.verified_pin, a.game_running = False, None, False
        a.chord.last_desktop_osk = None
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        timeout = self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        job = start.return_value
        job.poll.return_value = job.returncode = 1
        job.communicate.return_value = (None, "Steam changed profiles")
        a.sync_profile()
        timeout.call_args.args[1]()
        self.clock.return_value += .09
        a.poll_desktop_actions()
        start.assert_called_once()
        self.clock.return_value += .045
        a.poll_desktop_actions()
        self.assertEqual(start.call_count, 2)
        timeout.call_args.args[1]()
        self.clock.return_value += .5
        a.poll_desktop_actions()
        self.assertEqual(start.call_count, 2)
        self.clock.return_value += .51
        a.poll_desktop_actions()
        self.assertEqual(start.call_count, 3)

    def test_failed_enter_after_hide_requests_immediate_release(self):
        a = self.adapter
        a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
        a.ready, a.verified_pin = False, None
        a.chord.last_desktop_osk = None
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        timeout = self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        job = start.return_value
        job.poll.return_value = job.returncode = 1
        job.communicate.return_value = (None, "Steam changed profiles")
        a.sync_profile()
        a.visible = False
        a.panel_epoch += 1
        a.sync_profile()
        self.assertEqual([call.args[0][-1] for call in start.call_args_list], ["enter"])
        timeout.call_args.args[1]()
        self.assertEqual([call.args[0][-1] for call in start.call_args_list], ["enter", "leave"])

    def test_hidden_panel_cancels_deferred_pin_and_cannot_reacquire(self):
        a = self.adapter
        a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
        a.ready = a.visible = False
        a.verified_pin = None
        a.game_running = False
        a.props = Mock()
        state = a.props.GetAll.return_value = a.chord._state.return_value
        a.popup_guard = Mock()
        a.chord.last_desktop_osk = None
        a.next_mouse_check = 0
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        self.enterContext(patch.object(bridge.mapping, "orphaned_index", return_value=None))
        bridge.mapping.STATE.unlink()
        a.visibility()
        start.assert_not_called()
        self.assertTrue(a.profile_waiting)
        state["visible"] = False
        self.clock.return_value += .05
        a.visibility()
        self.assertFalse(a.profile_waiting)
        self.clock.return_value += 1
        a.poll_desktop_actions()
        start.assert_not_called()

    def test_profile_job_rechecks_latest_visibility_after_reopen(self):
        a = self.adapter
        a.job, a.panel_epoch, a.retry, a.enter_error = None, 0, 0, ""
        a.chord.last_desktop_osk = None
        a.visible = False
        a.next_mouse_check = 0
        start = self.enterContext(patch.object(bridge.subprocess, "Popen"))
        clock = self.enterContext(patch.object(bridge.GLib, "timeout_add"))
        job = start.return_value
        job.poll.return_value = job.returncode = 0
        job.communicate.return_value = (None, "")
        self.valid.return_value = True
        for cycle in range(3):
            a.sync_profile()
            self.assertEqual(start.call_args.args[0][-1], "leave")
            finished_leaving = clock.call_args.args[1]
            a.panel_epoch += 1
            a.visible = True
            a.sync_profile()  # Cannot acquire until the earlier leave has completed.
            finished_leaving()
            self.assertEqual(start.call_args.args[0][-1], "enter")
            finished_entering = clock.call_args.args[1]
            finished_entering()
            self.assertTrue(a.can_route())
            a.panel_epoch += 1
            a.visible = False

    def test_pointer_reentry_rechecks_hidden_desktop_and_support_for_text(self):
        a = self.adapter
        a.visible = False
        a.chord.b = False
        state = a.chord._state.return_value
        state.update(visible=False, active=False)
        a.job = None
        self.assertFalse(a.reopen_browser_field())  # The Desktop lease has not been restored.
        bridge.mapping.STATE.unlink()
        a.job = object()
        self.assertFalse(a.reopen_browser_field())  # Steam can still be finishing the release.
        a.chord._request.assert_not_called()
        a.job = None
        self.assertTrue(a.reopen_browser_field())
        a.chord._request.assert_called_once_with(True)
        a.chord._request.reset_mock()
        state["activeClientSupportsTextInput"] = False
        self.assertFalse(a.reopen_browser_field())
        state["activeClientSupportsTextInput"] = True
        for obj, flag in [(a, "visible"), (a, "locked"), (a, "in_game"),
                          (a.chord, "b"), (a.chord, "client_ui")]:
            with patch.object(obj, flag, True):
                self.assertFalse(a.reopen_browser_field())
        a.chord._request.assert_not_called()

    def test_b_needs_a_new_bare_edge_on_a_visible_desktop_panel(self):
        a = self.adapter
        report = self.physical_reports()
        report(b=True)
        report()
        report(b=True, guide=True)
        report(b=True)
        a.visible = False
        report()
        report(b=True)
        a.visible = True
        report(b=True)
        report()
        a.chord._request.assert_not_called()
        report(b=True)
        a.chord._request.assert_called_once_with(False)

    def test_modifier_and_profile_changes_cannot_rearm_a_held_press(self):
        a = self.adapter
        report = self.physical_reports()
        report()
        report(True)
        serial = a.erase_serial
        self.assertIsNotNone(serial)
        a.last_down = a.last_frame = None  # New helper pin starts a pad baseline.
        report(True)
        self.assertEqual(a.Frame.call_args.args[5:7], (0, bridge.ERASE_BUTTON))
        report(True, guide=True)
        report(True)
        self.assertEqual(a.Frame.call_args.args[5:7], (0, 0))
        a.CloseOnEmpty(serial)
        a.chord._request.assert_not_called()
        report()
        report(True)
        a.last_down = a.last_frame = None
        report()
        self.assertAlmostEqual(a.erase_release_deadline, self.clock.return_value + .4)

    def test_fresh_x_during_verified_desktop_acquisition_does_not_bind_pads(self):
        a = self.adapter
        report = self.physical_reports()
        a.ready = False
        a.job = None
        a.profile_waiting = True
        self.enterContext(patch.object(bridge.mapping, "desktop_source", return_value=(7, Path("vdf"))))
        self.app.return_value = bridge.mapping.DESKTOP
        report()
        report(True, pad=True)
        serial = a.erase_serial
        self.assertIsNotNone(serial)
        self.assertEqual(a.Frame.call_args.args[4:7], (0, bridge.ERASE_BUTTON, bridge.ERASE_BUTTON))
        report(False, pad=True)
        self.assertEqual(a.Frame.call_args.args[4:7], (0, 0, 0))
        a.CloseOnEmpty(serial)
        a.chord._request.assert_called_once_with(False)
        self.app.return_value = bridge.mapping.STEAM_UI
        a.Frame.reset_mock()
        report(True, pad=True)
        a.Frame.assert_not_called()
        self.assertIsNone(a.erase_serial)

    def test_accessibility_confirmation_expires_with_erase_or_panel(self):
        a = self.adapter
        a.panel_epoch = 2
        a.focus_window = ("win-a", 27, True)
        a.popup_guard = Mock(active=True)
        a.popup_guard.bus.get_name_owner.return_value = ":1.10"
        a.erase_serial = 17
        a.erase_release_deadline = float("inf")
        reply = Mock()
        with patch.object(bridge, "check_empty_async") as lookup:
            a.ConfirmEmpty(17, True, reply, Mock())
            self.assertEqual(lookup.call_args.args[:2], (27, True))
            finish = lookup.call_args.args[2]
            finish(True)
            reply.assert_called_once_with(True)
            a.panel_epoch += 1
            finish(True)
            reply.assert_called_with(False)
            a.panel_epoch -= 1
            a.erase_serial += 1
            finish(True)
            reply.assert_called_with(False)
            a.ConfirmEmpty(17, True, reply, Mock())
            lookup.assert_called_once()

    def test_compact_limit_only_from_kwin_for_focused_codex(self):
        a = self.adapter
        a.popup_guard = Mock(active=True)
        a.popup_guard.bus.get_name_owner.return_value = ":1.42"
        a.focus_window = ("codex-id", 7, True)
        for sender, wid, value in ((":untrusted", "codex-id", 200), (":1.42", "old-id", 200),
                                   (":1.42", "codex-id", 149), (":1.42", "codex-id", 9000)):
            a.SetCodexPanelLimit(wid, value, sender=sender)
            self.assertEqual(a.CodexPanelLimit(), 0)
        a.CodexPanelLimitChanged.assert_not_called()
        a.SetCodexPanelLimit("codex-id", 200, sender=":1.42")
        self.assertEqual(a.CodexPanelLimit(), 200)
        a.CodexPanelLimitChanged.assert_called_once_with()
        a.SetCodexPanelLimit("codex-id", 200, sender=":1.42")
        a.CodexPanelLimitChanged.assert_called_once_with()
        a.FocusWindow("chrome-id", 8, False, sender=":1.42")
        a.SetCodexPanelLimit("chrome-id", 244, sender=":1.42")
        self.assertEqual(a.CodexPanelLimit(), 0)
        self.assertEqual(a.CodexPanelLimitChanged.call_count, 2)

    def test_window_change_authenticates_kwin_and_invalidates_old_press(self):
        a = self.adapter
        a.focus_window = ("one", 32, True)
        a.erase_serial = 18
        a.popup_guard = Mock()
        a.popup_guard.bus.get_name_owner.return_value = ":1.10"
        a.FocusWindow("two", 93, False, sender=":1.0")
        self.assertEqual(a.focus_window, ("one", 32, True))
        self.assertEqual(a.erase_serial, 18)
        a.FocusWindow("two", 32, False, sender=":1.10")
        self.assertEqual(a.focus_window, ("two", 32, False))
        self.assertIsNone(a.erase_serial)

    def test_empty_close_stays_with_current_editor_and_recent_x(self):
        a = self.adapter
        a.erase_serial = 17
        a.erase_release_deadline = 10.5
        self.clock.return_value = 10.6
        a.CloseOnEmpty(17)  # Delayed reply after release.
        a.chord._request.assert_not_called()
        a.erase_release_deadline = float("inf")
        a.chord._state.return_value["activeClientSupportsTextInput"] = False
        a.editor_changed()
        a.CancelRepeat.assert_called_once_with()
        a.chord._state.return_value["activeClientSupportsTextInput"] = True
        a.CloseOnEmpty(17)  # A different editor acquired focus.
        a.chord._request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
