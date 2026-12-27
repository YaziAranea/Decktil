import io
import os
import unittest
from unittest.mock import Mock, patch

from output import GamescopeOutput

from session import GLib, Pilot, drain_reports, watch_device
from test_controller import report


class Focus:
    current = 'original'
    keyboard = False
    search_confirmed = False

    def editor(self):
        return self.current

    def inline(self, editor):
        return self.keyboard if editor == self.current else None

    def clear_to_wait(self, editor):
        return self.search_confirmed and editor == self.current


class Output:
    def __init__(self):
        self.received = []
        self.closed = False

    def text(self, value, guard):
        if guard():
            self.received.append(value)
            return True
        return False

    def close(self):
        self.closed = True


class ReportReaderTests(unittest.TestCase):
    def test_reopen_after_disconnection_and_silence_uses_fresh_reader(self):
        auto, pilot = Mock(), Mock()
        flags = GLib.IO_IN | GLib.IO_ERR | GLib.IO_HUP
        context = GLib.MainContext.default()
        lost = []

        def event(source, condition, read):
            if condition & (GLib.IO_ERR | GLib.IO_HUP):
                lost.append(source)
                return False
            drain_reports(read, auto, pilot)
            return True

        for i, disconnected in enumerate((True, False, True)):
            rd, wr = os.pipe2(os.O_NONBLOCK)
            fd, watch = watch_device(f'/proc/self/fd/{rd}', flags, event)
            os.close(rd)
            try:
                sequence = [report(touch=i), report(touch=i, click=i), report()]
                os.write(wr, b''.join(sequence))
                for _ in range(16):
                    context.iteration(False)
                    if pilot.report.called:
                        break
                self.assertEqual([c.args[0] for c in pilot.report.call_args_list], sequence)
                self.assertEqual(auto.report.call_args_list, pilot.report.call_args_list)
                auto.report.reset_mock()
                pilot.report.reset_mock()
                if disconnected:
                    os.close(wr)
                    wr = None
                    for _ in range(16):
                        context.iteration(False)
                        if lost:
                            break
                    self.assertEqual(lost, [fd])
                    lost.clear()
                else:
                    GLib.source_remove(watch)
                os.fstat(fd)
            finally:
                if context.find_source_by_id(watch) is not None:
                    GLib.source_remove(watch)
                os.close(fd)
                if wr is not None:
                    os.close(wr)

    def test_idle_burst_limit_and_disconnect(self):
        rd, wr = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, rd)
        auto, pilot = Mock(), Mock()
        first, second = report(), report(guide=True, x=True)
        try:
            with io.FileIO(rd, 'rb', closefd=False) as reader:
                drain_reports(reader.read, auto, pilot)
                pilot.report.assert_not_called()
                os.write(wr, first + bytes(64) + second)
                drain_reports(reader.read, auto, pilot)
                self.assertEqual([c.args[0] for c in pilot.report.call_args_list], [first, second])
                self.assertEqual(auto.report.call_args_list, pilot.report.call_args_list)
                auto.report.reset_mock()
                pilot.report.reset_mock()
                burst = iter([first] * 64 + [second, None])
                drain_reports(lambda _: next(burst), auto, pilot)
                self.assertEqual(pilot.report.call_count, 64)
                self.assertEqual(next(burst), second)
            os.fstat(rd)  # Closing the reader must not close the borrowed fd.
        finally:
            os.close(wr)
        with io.FileIO(rd, 'rb', closefd=False) as reader:
            with self.assertRaisesRegex(OSError, 'Device closed'):
                drain_reports(reader.read, auto, pilot)


class SessionTests(unittest.TestCase):
    def setUp(self):
        # Digital-only fixtures should not inherit a developer's pressure setting.
        self.enterContext(patch("bridge.trackpad_settings.load", return_value=5))
        self.focus, self.out = Focus(), Output()
        self.panel, self.steam = [], []
        self.plane_free = True
        self.p = Pilot(self.focus, self.panel.append, self.request, output=lambda: self.out,
                       plane_available=lambda xid: xid == 43 and self.plane_free)
        self.p.event({'op': 'ready', 'xid': 43}, 0)

    def request(self, action):
        self.steam.append(action)
        return True

    def chord(self, at=0):
        self.p.report(report(), at)
        self.p.report(report(guide=True, x=True), at + .01)
        self.p.report(report(), at + .02)

    def test_unsupported_vertical_arrow_keeps_v1_panel_typing(self):
        self.handoff()
        self.p.event({'op': 'shown', 'token': self.p.token}, .23)
        wire = object.__new__(GamescopeOutput)
        wire.version = 1
        wire._socket = Mock()
        wire._commit = Mock(return_value=True)
        self.p.sink = wire
        for key in ('up', 'down'):
            self.p.event({'op': 'action', 'action': key, 'token': self.p.token}, .25)
        wire._commit.assert_not_called()
        self.assertTrue(self.p.visible)
        self.p.event({'op': 'text', 'text': 'x', 'token': self.p.token}, .26)
        wire._commit.assert_called_once()

    def handoff(self):
        self.chord()
        self.focus.keyboard = True
        self.p.stock([(True, 769)], .1)
        self.p.tick(.11)
        self.assertEqual(self.steam, ['close'])
        self.assertFalse(self.panel)
        self.focus.keyboard = False
        self.p.stock([(False, 769)], .2)
        self.p.tick(.21)
        self.assertEqual(self.panel, [{'op': 'show', 'token': 1}])
        self.p.event({'op': 'shown', 'token': 1}, .22)

    def test_output_is_bound_to_show_token_and_original_field(self):
        self.handoff()
        self.p.event({'op': 'text', 'text': 'old', 'token': 0}, .23)
        self.p.event({'op': 'text', 'text': 'ф', 'token': 1}, .24)
        self.focus.current = 'new field'
        self.p.event({'op': 'text', 'text': 'wrong target', 'token': 1}, .25)
        self.assertEqual(self.out.received, ['ф'])
        self.assertTrue(self.out.closed)
        self.assertEqual(self.panel[-1], {'op': 'hide'})
        self.assertEqual(self.steam, ['close'])

    def test_paste_is_a_single_shortcut_for_the_current_show_and_editor(self):
        self.handoff()
        wire = object.__new__(GamescopeOutput)
        wire._socket = Mock()
        wire._last_commit = 0.
        self.p.sink = wire
        deliveries = []
        def deliver(owner, guard):
            if not guard():
                return False
            deliveries.append(owner)
            return True
        with patch('evdev_output.paste_to_xwindow', side_effect=deliver):
            self.p.event({'op': 'action', 'action': 'paste', 'token': 0}, .23)
            self.assertFalse(deliveries)
            self.p.event({'op': 'action', 'action': 'paste', 'token': 1}, .24)
            self.focus.current = 'other window'
            self.p.event({'op': 'action', 'action': 'paste', 'token': 1}, .25)
            self.assertEqual(deliveries, ['original'])
        wire._socket.sendall.assert_not_called()
        self.assertFalse(self.p.visible)

    def test_paste_after_ime_text_waits_for_normal_map_and_rechecks_focus(self):
        wire = object.__new__(GamescopeOutput)
        wire._last_commit = 1.
        guard = Mock(return_value=True)
        def moved(_):
            guard.return_value = False
        with patch('output.time.monotonic', return_value=1.01), patch('output.time.sleep', side_effect=moved) as wait:
            self.assertFalse(wire.paste(43, guard))
            self.assertAlmostEqual(wait.call_args.args[0], .12)

    def test_unknown_popup_never_receives_a_close_request(self):
        self.chord()
        self.p.stock([(True, 769)], .1)
        self.focus.keyboard = None
        self.p.tick(.11)
        self.p.tick(2)
        self.assertFalse(self.panel or self.steam)
        self.assertFalse(self.out.received)
        self.assertIsNone(self.p.sink)

    def test_first_confirmed_search_chord_waits_for_real_open_before_connecting_output(self):
        self.focus.keyboard = None
        self.focus.search_confirmed = True
        self.chord()
        self.assertEqual(self.p.gate.stage, 'await_open')
        self.assertIsNone(self.p.sink)
        self.assertFalse(self.steam)
        self.focus.keyboard = True
        self.p.stock([(True, 769)], .1)
        self.p.tick(.11)
        self.assertIs(self.p.sink, self.out)
        self.assertEqual(self.steam, ['close'])

    def test_restore_original_keyboard_if_panel_fails_to_show(self):
        self.chord()
        self.focus.keyboard = True
        self.p.stock([(True, 769)], .1)
        self.p.tick(.11)
        self.focus.keyboard = False
        self.p.stock([(False, 769)], .2)
        self.p.tick(.21)
        self.p.tick(3)
        self.assertEqual(self.steam, ['close', 'open'])
        self.assertTrue(self.out.closed)

    def test_focused_game_and_first_unknown_stock_state_keep_native_keyboard(self):
        self.focus.keyboard = None
        self.chord()
        self.assertIsNone(self.p.target)
        self.p.stock([(False, 769)], 1)
        self.focus.current = None
        self.chord(2)
        self.assertIsNone(self.p.target)
        self.assertFalse(self.panel or self.steam)

    def test_second_chord_closes_both_only_for_same_confirmed_inline_keyboard(self):
        self.handoff()
        self.chord(1)
        self.assertFalse(self.p.visible)
        self.assertTrue(self.out.closed)
        self.focus.keyboard = True
        self.p.stock([(True, 769)], 1.1)
        self.p.tick(1.11)
        self.focus.keyboard = False
        self.p.stock([(False, 769)], 1.2)
        self.p.tick(1.21)
        self.assertIsNone(self.p.target)
        self.assertEqual(self.steam, ['close', 'close'])
        self.assertEqual([item['op'] for item in self.panel if item['op'] != 'frame'], ['show', 'hide'])

    def test_game_request_after_toggle_keeps_its_native_dialog(self):
        self.handoff()
        self.chord(1)
        self.p.stock([(True, 87)], 1.1)
        self.p.tick(1.2)
        self.assertIsNone(self.p.target)
        self.assertEqual(self.steam, ['close'])

    def test_steam_open_before_physical_close_chord_is_consumed_once(self):
        self.handoff()
        self.focus.keyboard = True
        self.p.stock([(True, 769)], 1)
        self.assertFalse(self.p.visible)
        self.assertEqual(self.steam, ['close'])
        self.chord(1.02)
        self.p.tick(1.05)
        self.assertEqual(self.steam, ['close', 'close'])
        self.focus.keyboard = False
        self.p.stock([(False, 769)], 1.1)
        self.p.tick(1.11)
        self.assertIsNone(self.p.target)
        self.assertEqual(self.p.token, 1)

    def test_reordered_chord_requires_same_inline_editor_and_fresh_native_open(self):
        for field, appid, delay, inline in (
            ('another field', 769, .02, True), ('original', 10, .02, True),
            ('original', 769, .4, True), ('original', 769, .02, None),
        ):
            with self.subTest(field=field, appid=appid, delay=delay, inline=inline):
                self.setUp()
                self.handoff()
                self.focus.keyboard = inline
                self.p.stock([(True, appid)], 1)
                self.focus.current = field
                self.chord(1 + delay)
                self.p.tick(1 + delay + .05)
                self.p.tick(4)
                self.assertEqual(self.steam, ['close'])
                self.assertIsNone(self.p.target)

    def test_first_pad_click_after_shown_is_delivered_and_disconnect_releases_overlay(self):
        self.handoff()
        self.p.report(report(touch=1, click=1), .23)
        self.assertEqual(self.panel[-1]['values'][5:7], (1, 1))
        self.p.device_lost()
        self.assertFalse(self.p.visible)
        self.assertIsNone(self.p.last_report_at)
        self.assertIsNone(self.p.sink)
        self.assertEqual(self.panel[-1], {'op': 'hide'})
        self.assertEqual(self.steam, ['close'])
        self.p.report(report(guide=True, x=True), 3)
        self.assertIsNone(self.p.target)

    def test_competing_plane_before_dismiss_keeps_steam_and_after_show_restores_it(self):
        self.chord()
        self.plane_free = False
        self.focus.keyboard = True
        self.p.stock([(True, 769)], .1)
        self.p.tick(.11)
        self.assertFalse(self.steam or self.panel)
        self.assertIsNone(self.p.target)
        self.focus.keyboard = False
        self.p.stock([(False, 769)], .2)
        self.chord(.3)
        self.assertIsNone(self.p.target)
        self.plane_free = True
        self.handoff()
        self.plane_free = False
        self.p.tick(2)
        self.assertEqual(self.steam, ['close', 'open'])
        self.assertEqual(self.panel[-1], {'op': 'hide'})
