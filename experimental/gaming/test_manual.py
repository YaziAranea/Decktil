import struct
import subprocess
import unittest
from unittest.mock import Mock, patch

from manual import GamingSession, ManualPilot
from session import Pilot
from test_controller import report
from test_session import Focus, Output


class Window:
    current = 407
    native = False
    reason = 'test-window'
    panel_xid = None

    def target(self):
        return self.current

    editor = target

    def matches(self, xid):
        return self.target() == xid

    def native_visible(self):
        return self.native


class ManualTests(unittest.TestCase):
    def setUp(self):
        # Digital-only fixtures should not inherit a developer's pressure setting.
        self.enterContext(patch("bridge.trackpad_settings.load", return_value=5))
        self.window, self.output = Window(), Output()
        self.sent, self.warms = [], []
        self.manual = ManualPilot(self.window, self.sent.append, lambda xid: self.output,
                                  lambda: self.warms.append(True), transient=True)

    def chord(self, p, now=0):
        p.report(report(), now)
        p.report(report(guide=True, x=True), now+.01)
        p.report(report(), now+.08)

    def test_hidden_reports_keep_pressure_and_reset_the_chord_edge(self):
        p = self.manual
        p.report(report(guide=True, x=True), .02)  # Held at startup.
        pressed = bytearray(report(touch=3))
        struct.pack_into("<HH", pressed, 56, 1240, 1350)
        p.report(bytes(pressed), .024)
        last = report(guide=True)
        p.report(last, .028)
        p.report(bytes(64), .03)
        self.assertFalse(self.warms)
        self.assertIs(p.last_report, last)
        self.assertEqual(p.last_report_at, .028)
        self.assertEqual(p.previous_forces, (1240, 1350))
        self.assertIs(p.edge.x_down, False)
        p.report(report(guide=True, x=True), .032)
        self.assertEqual(self.warms, [True])
        p.report(report(), .036)
        self.assertEqual(p.release_at, .036)

    def test_first_press_warms_and_shows_after_release_then_toggles(self):
        p = self.manual
        self.chord(p)
        p.tick(.2)
        self.assertTrue(self.warms)
        self.assertFalse(self.sent)
        p.event({'op':'ready','xid':52}, .35)
        p.tick(.36)
        self.assertEqual(self.sent, [{'op':'show','owner':407,'token':1}])
        p.event({'op':'shown','token':1}, .37)
        p.event({'op':'text','text':'й','token':1}, .38)
        self.assertEqual(self.output.received, ['й'])
        self.chord(p, 1)
        self.assertIsNone(p.target)
        self.assertEqual(self.sent[-1], {'op':'hide'})

    def test_pressure_setting_survives_native_handoff_until_reopen(self):
        p = self.manual
        p.event({'op': 'ready', 'xid': 52}, 0)
        def tap(now):
            self.sent.clear()
            for i, force in enumerate((0, 800, 800, 800, 800, 0)):
                packet = bytearray(report(touch=3))
                struct.pack_into("<HH", packet, 56, force, force)
                p.report(bytes(packet), now + i * .004)
            return [e['values'][5] for e in self.sent if e['op'] == 'frame' and e['values'][5]]
        with patch("bridge.trackpad_settings.load", return_value=1) as load:
            self.assertTrue(p.open_for(407, .1))
            p.event({'op': 'shown', 'token': p.token}, .12)
            self.assertEqual(tap(.15), [3])
            load.return_value = 9
            p.pause_for_native(.2)
            p.resume_editor(.22)
            self.assertEqual(tap(.24), [3])
            load.assert_called_once()
            p.stop()
            self.assertTrue(p.open_for(407, .4))
            p.event({'op': 'shown', 'token': p.token}, .42)
            self.assertEqual(tap(.45), [])
            self.assertEqual(load.call_count, 2)

    def test_trigger_must_fully_release_after_native_keyboard_interruption(self):
        p = self.manual
        p.event({'op': 'ready', 'xid': 52}, 0)
        self.assertTrue(p.open_for(407, .2))
        p.report(report(touch=3), .23)
        p.event({'op': 'shown', 'token': p.token}, .24)
        p.report(report(touch=3, triggers=(11500, 0)), .25)
        self.assertEqual(self.sent[-1]['values'][5:7], (1, 1))
        p.pause_for_native(.26)
        p.report(report(touch=3, triggers=(5600, 0)), .265)
        p.resume_editor(.27)
        p.report(report(touch=3, triggers=(11000, 0), click=2), .274)
        self.assertEqual(self.sent[-1]['values'][5:7], (2, 3))
        p.report(report(touch=3, triggers=(4100, 0)), .28)
        p.report(report(touch=3, triggers=(11000, 0)), .285)
        self.assertEqual(self.sent[-1]['values'][5:7], (1, 1))

    def test_show_with_partial_trigger_still_accepts_fresh_press_on_other_side(self):
        p = self.manual
        p.event({'op': 'ready', 'xid': 52}, 0)
        self.assertTrue(p.open_for(407, .2))
        p.report(report(touch=3, triggers=(0, 12000)), .23)
        p.report(report(touch=3, triggers=(0, 4200)), .234)
        p.event({'op': 'shown', 'token': p.token}, .24)
        p.report(report(touch=3, triggers=(8200, 11000)), .244)
        self.assertEqual(self.sent[-1]['values'][5:7], (1, 3))
        p.report(report(touch=3, triggers=(0, 4199)), .25)
        p.report(report(touch=3, triggers=(0, 8200)), .254)
        self.assertEqual(self.sent[-1]['values'][5:7], (2, 2))

    def test_one_low_sample_at_show_does_not_replay_an_earlier_pressure_press(self):
        p = self.manual
        p.event({'op': 'ready', 'xid': 52}, 0)
        self.assertTrue(p.open_for(407, .2))
        for index, force in enumerate((1200, 610, 1200, 1100, 1200, 1300)):
            packet = bytearray(report(touch=1))
            struct.pack_into("<H", packet, 56, force)
            p.report(bytes(packet), .22 + index * .004)
            if index == 1:
                p.event({'op': 'shown', 'token': p.token}, .225)
        self.assertFalse(any(event['values'][5] for event in self.sent if event.get('op') == 'frame'))

    def test_mapping_timeout_releases_pending_cover_and_allows_next_open(self):
        from evdev_output import _verify_codes
        layout = Mock()
        layout.locale.return_value = 'en_US'
        self.manual.layout_factory = lambda guard: layout
        self.manual.event({'op': 'ready', 'xid': 52}, 0)
        self.manual.output = lambda owner: _verify_codes(':fixture')
        with patch('evdev_output.subprocess.run',
                   side_effect=subprocess.TimeoutExpired('xkbcomp', 2)):
            self.assertFalse(self.manual.open_for(407, 1, covering_inline=False))
        layout.close.assert_called_once()
        self.assertIsNone(self.manual.target)
        self.manual.output = lambda owner: self.output
        self.assertTrue(self.manual.open_for(407, 2))

    def test_changed_field_in_same_window_cannot_receive_previous_suggestion(self):
        panel = self.manual
        panel.event({'op': 'ready', 'xid': 52}, 0)
        self.assertTrue(panel.open_for(407, 1))
        panel.event({'op': 'shown', 'token': panel.token}, 1.1)
        original = ('page', 123, 'search', (1,))
        panel.observed_editor = lambda now: (407, original)
        panel.event({'op': 'text', 'text': 'hel', 'token': panel.token}, 1.2)
        pick = {'op': 'suggestion', 'word': 'hello', 'prefix': 'hel',
                'revision': panel.words.revision, 'token': panel.token}
        with patch('inline_state.sample', return_value=('editor', ('page', 123, 'search', (2,)))):
            panel.event(pick, 1.3)
        self.assertEqual(self.output.received, ['hel'])
        self.assertEqual(panel.words.text, '')
        self.assertTrue(panel.visible)
        panel.event({'op': 'text', 'text': 'hel', 'token': panel.token}, 1.4)
        with patch('inline_state.sample', return_value=('editor', original)):
            panel.event(dict(pick, revision=panel.words.revision), 1.5)
        self.assertEqual(self.output.received, ['hel', 'hel', 'lo '])

    def test_focus_change_during_evdev_completion_stops_remaining_strokes(self):
        p = self.manual
        p.event({'op': 'ready', 'xid': 52}, 0)
        self.assertTrue(p.open_for(407, 1))
        p.event({'op': 'shown', 'token': p.token}, 1.1)
        key = ('page', 123, 'search', (1,))
        other = ('page', 123, 'search', (2,))
        p.observed_editor = lambda now: (407, key)
        p.event({'op': 'text', 'text': 'hel', 'token': p.token}, 1.2)
        focused = [key]
        def strokes(value, guard):
            for char in value:
                if not guard():
                    return False
                self.output.received.append(char)
                focused[0] = other
            return True
        with patch.object(self.output, 'text', side_effect=strokes), \
                patch('inline_state.sample', side_effect=lambda _: ('editor', focused[0])):
            p.event({'op': 'suggestion', 'prefix': 'hel', 'word': 'hello',
                     'revision': p.words.revision, 'token': p.token}, 1.3)
        self.assertEqual(self.output.received, ['hel', 'l'])
        self.assertEqual(p.words.text, '')
        self.assertTrue(p.visible)

    def test_accessibility_completion_requires_its_exact_focused_entry(self):
        key = ('atspi', 407, 200, ':1.42', '/doc', '/input')
        expected = (407, key)
        with patch('accessible_inline.AccessibleInlineState.sample') as sample:
            for state in (None, ('other', None), ('inline', key), ('editor', (*key[:-1], '/other'))):
                sample.return_value = state
                self.assertFalse(self.manual.completion_field_matches(expected))
            sample.return_value = ('editor', key)
            self.assertTrue(self.manual.completion_field_matches(expected))
            sample.assert_called_with(407)

    def test_locale_change_discards_queued_completion_before_panel_ack(self):
        p = self.manual
        layout = Mock()
        locale = ["en_US"]
        layout.locale.side_effect = lambda: locale[0]
        layout.select.side_effect = lambda code: locale.__setitem__(0, code)
        p.layout_factory = lambda guard: layout
        p.event({"op": "ready", "xid": 52}, 0)
        self.assertTrue(p.open_for(407, 0))
        p.event({"op": "shown", "token": p.token}, .05)
        key = ("page", 17, "search", (1,))
        p.observed_editor = lambda now: (407, key)
        with patch("inline_state.sample", return_value=("editor", key)):
            for prefix, word, lang in (("war", "warm", "ru_RU"), ("вар", "варить", "en_US")):
                p.event({"op": "text", "token": p.token, "text": prefix}, 1)
                stale = {"op": "suggestion", "token": p.token, "prefix": prefix,
                         "word": word, "revision": p.words.revision}
                p.event({"op": "locale", "token": p.token, "locale": lang}, 1.1)
                p.event(stale, 1.2)
                self.assertEqual(self.output.received[-1], prefix)
                self.assertEqual(p.words.text, "")

    def test_back_cancels_warming_or_mapped_panel_and_discards_stale_callbacks(self):
        for stage in ("warming", "show-pending", "visible", "cover"):
            with self.subTest(stage=stage):
                self.setUp()
                p = self.manual
                self.chord(p)
                if stage != "warming":
                    p.event({"op": "ready", "xid": 52}, .2)
                    p.tick(.4)
                    if stage != "show-pending":
                        p.event({"op": "shown", "token": p.token}, .41)
                    if stage == "cover":
                        p.pause_for_native(.42)
                old = p.token
                packet = bytearray(report(touch=1, click=1))
                packet[8] |= 0x20
                p.report(bytes(packet), .45)
                self.assertIsNone(p.target)
                self.assertEqual(p.user_closed_owner, 407)
                p.event({"op": "ready", "xid": 52}, .5)
                p.tick(.7)
                self.assertFalse(p.visible or p.show_pending)
                self.chord(p, 1)
                p.tick(1.5)
                p.event({"op": "shown", "token": p.token}, 1.6)
                p.event({"op": "text", "token": old, "text": "stale"}, 1.7)
                p.event({"op": "hide", "token": old}, 1.7)
                p.event({"op": "text", "token": p.token, "text": "new"}, 1.8)
                self.assertEqual(self.output.received, ["new"])
                self.assertTrue(p.visible)

    def test_different_focus_native_keyboard_and_foreign_request_veto_before_show(self):
        for change in ('focus','window','external-request'):
            with self.subTest(change=change):
                self.setUp()
                p = self.manual
                p.event({'op':'ready','xid':52}, 0)
                self.chord(p)
                if change == 'focus':
                    self.window.current = 408
                elif change == 'window':
                    self.window.native = True
                else:
                    p.stock([(True, 58)], .12)
                p.tick(.5)
                self.assertFalse(self.sent)
                self.assertIsNone(p.target)

    def test_child_decline_cancels_pending_show(self):
        p = self.manual
        p.event({'op':'ready','xid':52}, 0)
        self.chord(p)
        p.tick(.5)
        p.event({'op':'hide','token':1}, .51)
        p.event({'op':'shown','token':1}, .52)
        self.assertFalse(p.visible)

    def test_language_key_requires_visible_panel_current_token_and_original_window(self):
        layout = Mock()
        layout.locale.return_value = 'ru_RU'
        p = self.manual
        p.layout_factory = lambda guard: layout
        p.event({'op': 'ready', 'xid': 52}, 0)
        self.chord(p)
        p.tick(.5)
        self.assertEqual(self.sent[-1]['locale'], 'ru_RU')
        press = {'op': 'locale', 'token': 1, 'locale': 'en_US'}
        p.event(press, .51)
        p.event({'op': 'shown', 'token': 1}, .52)
        p.event({**press, 'token': 0}, .53)
        layout.select.assert_not_called()
        layout.locale.return_value = 'en_US'
        p.event(press, .54)
        layout.select.assert_called_once_with('en_US')
        self.assertEqual(self.sent[-1], press)
        self.window.current = 408
        p.event(press, .55)
        self.assertIsNone(p.target)
        layout.close.assert_called_once()

    def router(self):
        self.library = Pilot(Focus(), self.sent.append, lambda cmd: True, output=lambda: self.output,
                             plane_available=lambda xid: True)
        p = GamingSession(self.library, self.manual)
        p.event({'op':'ready','xid':52}, 0)
        p.stock([], 0)
        return p

    def test_unavailable_log_at_press_still_opens_for_verified_steam_window(self):
        p = self.router()
        p.stock(None, 0)
        self.chord(p)
        p.stock(None, .2)
        p.tick(.5)
        self.assertIs(p.current, self.manual)
        self.assertEqual(self.sent, [{'op':'show','owner':407,'token':1}])

    def test_stale_foreign_osk_edge_does_not_disable_steam_ui(self):
        p = self.manual
        p.event({'op': 'ready', 'xid': 52}, 0)
        p.stock([(True, 413080)], 2)
        self.chord(p, 2.1)
        self.assertIsNone(p.target)
        self.chord(p, 8)
        p.tick(8.5)
        self.assertEqual(self.sent, [{'op':'show','owner':407,'token':1}])

    def test_silent_gamepad_ui_and_no_accessible_tree_can_open_manually(self):
        for accessible in (True, False):
            with self.subTest(accessible=accessible):
                self.setUp()
                p = self.router()
                if not accessible:
                    self.library.focus.current = None
                self.chord(p)
                p.tick(1.5)
                p.tick(1.8)
                self.assertEqual(self.sent, [{'op':'show','owner':407,'token':1}])
                self.assertIs(p.current,self.manual)

    def test_recently_verified_field_uses_manual_cover_route_for_guide_x(self):
        p = self.router()
        p.recent_editor = lambda now: (407, 1)
        self.chord(p)
        self.assertIs(p.current, self.manual)
        self.assertTrue(self.manual.waiting)

    def test_unidentified_open_native_keyboard_is_never_taken_over(self):
        p = self.router()
        self.chord(p)
        self.library.focus.keyboard = None
        p.stock([(True,769)], .1)
        p.tick(1.5)
        p.tick(2.0)
        self.assertFalse(self.sent)
