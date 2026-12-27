"""Exercise game handoff using only fake applications, controller reports and Steam."""
from concurrent.futures import Future
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from game_overlay import GameOverlay
from game_focus import GameTarget
from test_controller import report
from test_session import Output


class Worker:
    def __init__(self):
        self.blocked, self.queue = False, []

    def submit(self, f, *args):
        future = Future()
        if self.blocked:
            self.queue.append((future, f, args))
        else:
            future.set_result(f(*args))
        return future

    def flush(self):
        self.blocked = False
        for future, f, args in self.queue:
            future.set_result(f(*args))
        self.queue.clear()

    def shutdown(self, wait):
        self.flush()


class GameTests(unittest.TestCase):
    def setUp(self):
        self.start()
        self.addCleanup(lambda: self.g.shutdown())

    def start(self, desktop=True):
        self.owner = GameTarget(712, 52, 0xa8000021, ':2', 678, 81)
        self.focus = Mock()
        self.focus.capture.return_value = self.owner
        self.focus.matches.side_effect = lambda t: t == self.focus.capture.return_value
        self.profile = Mock()
        self.profile.can_acquire.return_value = self.profile.valid.return_value = True
        self.profile.acquire.side_effect = lambda ident, guard: guard() and ident == self.owner.appid
        self.worker, self.messages = Worker(), []
        self.output = Output()
        self.request = Mock(return_value=True)
        self.normal = SimpleNamespace(target=None)
        self.g = GameOverlay(desktop, self.messages.append, Mock(), lambda _: self.output,
                             self.request, focus=self.focus, profile=self.profile, worker=self.worker)
        self.assertFalse(self.g.event({'op':'ready','xid':22}, 0))
        self.profile.release.assert_called_once()
        self.profile.release.reset_mock()
        self.assertFalse(self.frame(0))

    def frame(self, now, **kwargs):
        return self.g.report(report(**kwargs), now, self.normal)

    def chord(self):
        self.assertTrue(self.frame(.1, guide=True, x=True))
        self.assertTrue(self.frame(.12, guide=True))
        self.assertTrue(self.frame(.15))

    def handoff(self, signed=False):
        self.chord()
        self.g.stock([(True, self.owner.appid - (2**32 if signed else 0))], .2)
        self.g.tick(.3)
        self.request.assert_called_once_with('close')
        self.assertFalse(self.messages)
        self.g.stock([(False, 769)], .35)
        self.g.tick(.4)

    def shown(self):
        msg = self.messages[-1]
        self.assertEqual(msg['op'],'show')
        self.assertTrue(msg['private'])
        self.assertTrue(self.g.event({'op':'shown','token':msg['token']},.45))
        return msg['token']

    def test_signed_shortcut_paired_with_native_release_and_b(self):
        self.handoff(signed=True)
        token = self.shown()
        self.assertEqual(self.messages[0]['owner'], self.owner.xid)
        self.frame(.46, touch=3)
        self.frame(.47, touch=3, click=1, triggers=(0, 14000))
        self.assertEqual(self.messages[-1]['values'][5:7], (3, 3))
        self.frame(.48)
        self.g.event({'op':'text','text':'@','token':token},.49)
        self.assertEqual(self.output.received,['@'])
        self.assertFalse(self.g.panel.words.text)
        b = bytearray(report())
        b[8] |= 0x20
        self.g.report(bytes(b), .5, self.normal)
        self.assertEqual(self.messages[-1]['op'],'hide')
        self.profile.release.assert_not_called()
        self.frame(.51)
        self.profile.release.assert_called_once()
        self.assertFalse(self.g.busy)
        self.assertTrue(self.g.event({'op':'text','text':'#','token':token},.6))
        self.assertEqual(self.output.received,['@'])

    def test_second_chord_closes_without_forwarding_x(self):
        self.handoff()
        self.shown()
        self.frame(.5,guide=True,x=True)
        self.frame(.54)
        self.assertFalse(self.g.busy)
        self.assertEqual(self.output.received,[])
        self.profile.release.assert_called_once()

    def test_gamescope_secondary_display_and_silent_manual_chord(self):
        self.g.shutdown()
        self.start(desktop=False)
        self.chord()
        self.g.tick(.35)
        self.assertFalse(self.messages)
        self.g.tick(.8)
        self.shown()
        self.assertNotIn('owner',self.messages[0])
        self.assertEqual(self.output.paste_display, ':2')
        self.request.assert_not_called()
        self.g.device_lost()
        self.profile.release.assert_called_once()

    def test_overlay_is_never_opened_by_a_native_request_alone(self):
        self.g.stock([(True,self.owner.appid)], .02)
        self.g.tick(.04)
        self.assertFalse(self.messages)
        self.request.assert_not_called()
        self.chord()
        self.g.tick(.3)
        self.request.assert_called_once_with('close')

    def test_foreign_osk_or_user_close_is_respected(self):
        for events in (None, [(True,769)], [(True,990)], [(True,self.owner.appid),(False,769)]):
            self.chord()
            self.g.stock(events, .2)
            self.g.tick(.45)
            self.assertFalse(self.g.busy)
            self.request.assert_not_called()
            self.profile.acquire.assert_not_called()
            self.g.stock([], .5)
            self.g.recent = None

    def test_unverified_window_or_controller_never_steals_chord(self):
        self.focus.capture.return_value = None
        self.assertFalse(self.frame(.1,x=True,guide=True))
        self.frame(.12)
        self.focus.capture.return_value = self.owner
        self.profile.can_acquire.return_value = False
        self.assertFalse(self.frame(.2,x=True,guide=True))
        self.profile.acquire.assert_not_called()
        self.request.assert_not_called()

    def test_focus_changed_during_acquisition_cannot_receive_input(self):
        self.worker.blocked = True
        self.handoff()
        self.focus.capture.return_value = None
        self.worker.flush()
        self.g.tick(.5)
        self.profile.release.assert_called_once()
        self.request.assert_called_once_with('close')
        self.assertFalse(self.messages)

    def test_acquisition_failure_restores_only_the_same_game(self):
        self.profile.acquire.side_effect = lambda appid, guard: False
        self.handoff()
        self.assertFalse(self.g.busy)
        self.assertEqual([c.args[0] for c in self.request.call_args_list], ['close', 'open'])
        self.assertFalse(self.messages)

    def test_loss_of_controller_profile_blocks_a_queued_character(self):
        self.handoff()
        token = self.shown()
        self.profile.valid.return_value = False
        self.g.event({'op':'text','text':'@','token':token},.5)
        self.assertFalse(self.output.received)
        self.profile.release.assert_called_once()
        self.assertFalse(self.g.busy)

    def test_no_keyboard_ready_does_not_close_native(self):
        self.g.panel.ready = False
        self.chord()
        self.g.stock([(True,self.owner.appid)],.2)
        self.g.tick(.45)
        self.g.tick(6.)
        self.request.assert_not_called()
        self.assertFalse(self.g.busy)
