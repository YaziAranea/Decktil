import contextlib
import os
import unittest
from unittest.mock import Mock, call, patch

import x11_output as output


class DesktopSessionTests(unittest.TestCase):
    def test_no_fallback_to_wayland_or_gamescope_display(self):
        with patch.object(output.x, "_display") as connect:
            for session, extra in (("wayland", {}), ("", {}), ("x11", {"GAMESCOPE_WAYLAND_DISPLAY": "game"})):
                with self.subTest(session=session), patch.dict(
                        os.environ, dict(XDG_SESSION_TYPE=session, DISPLAY=":99", **extra), clear=True):
                    self.assertIsNone(output.active_window())
                    with self.assertRaises(RuntimeError):
                        output.X11Output(4).text("a", lambda: True)
            connect.assert_not_called()

    def test_active_window_must_have_actual_focus(self):
        with patch.object(output, "_display", return_value=contextlib.nullcontext(None)), \
                patch.object(output, "_owner", return_value=17), \
                patch.object(output.x, "_focused", side_effect=[89, False]):
            self.assertEqual(output.active_window(), 17)
            self.assertIsNone(output.active_window())

    def test_no_root_pointer_or_invalid_id(self):
        for invalid in (None, True, 0, 1, -1, 0x100000000):
            with self.subTest(xid=invalid), self.assertRaises(ValueError):
                output.X11Output(invalid)


class WaylandXClientTests(unittest.TestCase):
    def setUp(self):
        self.x = output.x
        self.enterContext(patch.dict(os.environ, DISPLAY=":fixture"))
        self.display = self.enterContext(patch.object(
            self.x, "_display", return_value=contextlib.nullcontext(None)))
        self.owner = self.enterContext(patch.object(self.x, "_owner", return_value=17))
        self.read_id = self.enterContext(patch.object(self.x, "_read_id", return_value=100))
        self.focus = self.enterContext(patch.object(self.x, "_focused", return_value=23))
        self.current = self.enterContext(patch.object(self.x, "_current", return_value=0))
        self.plan = self.enterContext(patch.object(self.x, "_xcharacters", return_value={"@": (11, 8193)}))
        self.send = self.enterContext(patch.object(self.x, "_send_xkey"))

    def test_exact_ewmh_process_and_child_focus(self):
        self.assertEqual(self.x.active_xid(100), 17)
        self.read_id.assert_called_once_with(None, 17, b"_NET_WM_PID", 6)
        self.assertIsNone(self.x.active_xid(101))
        self.focus.return_value = False
        self.assertIsNone(self.x.active_xid(100))
        self.owner.return_value = None
        self.assertIsNone(self.x.active_xid(100))
        self.display.side_effect = OSError()
        self.assertIsNone(self.x.active_xid(100))
        self.assertFalse(self.x.send_symbol(17, "@", lambda: True))
        self.send.assert_not_called()

    def test_symbol_rechecks_foreground_and_delivers_to_exact_child(self):
        guard = Mock(return_value=True)
        self.assertTrue(self.x.send_symbol(17, "@", guard))
        self.assertEqual(guard.call_count, 2)
        self.assertEqual(self.focus.call_args_list, [call(None, 17), call(None, 17)])
        self.send.assert_called_once_with(None, 23, 11, 8193)

    def test_unavailable_symbol_or_changed_target_sends_nothing(self):
        for symbol in ("\n", "", "@#", None):
            self.assertFalse(self.x.send_symbol(17, symbol, lambda: True))
        self.display.assert_not_called()
        self.assertFalse(self.x.send_symbol(17, "@", Mock(side_effect=[True, False])))
        self.focus.side_effect = [23, 27]
        self.assertFalse(self.x.send_symbol(17, "@", lambda: True))
        self.focus.side_effect = None
        self.current.side_effect = [0, 8192]
        self.assertFalse(self.x.send_symbol(17, "@", lambda: True))
        self.current.side_effect = None
        self.plan.side_effect = self.x.UnmappedKey
        self.assertFalse(self.x.send_symbol(17, "@", lambda: True))
        self.send.assert_not_called()

    def test_uncertain_partial_delivery_is_not_a_retryable_miss(self):
        self.send.side_effect = RuntimeError("recipient disappeared")
        with self.assertRaisesRegex(RuntimeError, "recipient disappeared"):
            self.x.send_symbol(17, "@", lambda: True)
        self.send.assert_called_once()


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.sink = output.X11Output(17)
        self.connect = self.enterContext(patch.object(
            output, "_display", return_value=contextlib.nullcontext(None)))
        self.owner = self.enterContext(patch.object(output, "_owner", return_value=17))
        self.focus = self.enterContext(patch.object(output.x, "_focused", return_value=21))
        self.current = self.enterContext(patch.object(output.x, "_current", return_value=0))
        self.send = self.enterContext(patch.object(output, "_send"))
        self.enterContext(patch.object(output.x, "_modmask", return_value=128))
        self.enterContext(patch.object(output.x, "_TEXT_CODES", (16, 47, 57)))
        self.enterContext(patch.object(output.x, "_keycode", return_value=22))
        self.enterContext(patch.object(output.x, "_symbol", side_effect=self.symbol))

    @staticmethod
    def symbol(display, code, state):
        if code == 14:
            return 0xff08, 0
        if code == 57:
            return 32, 0
        upper = bool(state & 1) != bool(state & 2)
        if state & 128:
            return 0x010020ac, 129  # euro sign on a third level
        if state >> 13 == 1:
            return (0x06ea if upper else 0x06ca), 3  # Cyrillic short i
        return ord(("Q" if upper else "q") if code == 16 else "v"), 3

    def test_multiple_groups_in_one_completion_without_a_global_switch(self):
        self.assertTrue(self.sink.text("Qй €", lambda: True))
        self.assertEqual(self.send.call_args_list, [
            call(None, 21, 24, 1), call(None, 21, 24, 1 << 13),
            call(None, 21, 65, 0), call(None, 21, 24, 128)])

    def test_paste_selects_clipboard_from_russian_without_pressing_control_globally(self):
        self.current.return_value = (1 << 13) | 2
        self.assertFalse(self.sink.paste(18, lambda: True))
        self.assertTrue(self.sink.paste(17, lambda: True))
        self.send.assert_called_once_with(None, 21, 55, 4)

    def test_action_uses_original_child_and_no_arbitrary_shortcuts(self):
        self.assertTrue(self.sink.action("backspace", lambda: True))
        self.send.assert_called_once_with(None, 21, 22, 0)
        with self.assertRaises(output.UnmappedKey):
            self.sink.action("super", lambda: True)

    def test_unavailable_character_never_types_a_partial_word(self):
        with self.assertRaises(output.UnmappedKey):
            self.sink.text("qß", lambda: True)
        for invalid in ("", "a\nb", "a" * 257, None):
            with self.assertRaises(ValueError):
                self.sink.text(invalid, lambda: True)
        self.send.assert_not_called()

    def test_close_and_caller_cancellation_do_not_open_the_display(self):
        self.assertFalse(self.sink.text("q", lambda: False))
        self.sink.close()
        self.assertFalse(self.sink.text("q", lambda: True))
        self.connect.assert_not_called()

    def test_focus_or_xkb_changes_stop_the_remaining_keys(self):
        for target, values in ((self.focus, [21, 21, 22]), (self.owner, [17, 19]),
                               (self.current, [0, 0, 8192])):
            with self.subTest(values=values):
                target.side_effect = values
                self.assertFalse(self.sink.text("qй", lambda: True))
                self.send.assert_called_once_with(None, 21, 24, 0)
                target.side_effect = None
                self.send.reset_mock()
        self.assertFalse(self.sink.text("qй", Mock(side_effect=[True, True, False])))
        self.send.assert_called_once_with(None, 21, 24, 0)


class TargetedEvents(unittest.TestCase):
    def test_event_pair_only_reaches_window_owner_without_propagation(self):
        with patch.object(output.x, "_root", return_value=9), \
                patch.object(output.x, "_connection", return_value=15), \
                patch.object(output.x, "_send_event", return_value=6) as send, \
                patch.object(output.x, "_request_check", return_value=None):
            output._send(None, 21, 24, 8193)
        for event, kind in zip(send.call_args_list, (2, 3), strict=True):
            connection, propagate, target, mask, wire = event.args
            self.assertEqual((connection, propagate, target, mask), (15, 0, 21, 0))
            values = output.x._KEY_EVENT.unpack(wire)
            self.assertEqual((values[0], values[1], values[4], values[5], values[11]), (kind, 24, 9, 21, 8193))


if __name__ == "__main__":
    unittest.main()
