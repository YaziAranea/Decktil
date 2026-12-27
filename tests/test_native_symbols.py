"""Only exercise disposable KWin group proxies and private runtime locks."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import native_symbols as symbols


class Keyboard:
    def __init__(self):
        self.groups = [("ru", "", "Russian"), ("us", "", "English")]
        self.active = 0
        self.writes = []

    def getLayoutsList(self, **kwargs):
        return self.groups

    def getLayout(self, **kwargs):
        return self.active

    def setLayout(self, index, **kwargs):
        self.active = int(index)
        self.writes.append(self.active)
        return True


class NativeTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=directory))
        self.timer = self.enterContext(patch.object(symbols.GLib, "timeout_add"))
        self.keyboard = Keyboard()
        self.bus = Mock()
        self.bus.get_name_owner.return_value = ":1.20"
        self.enterContext(patch.object(symbols.dbus, "Interface", return_value=self.keyboard))
        self.helper = symbols.NativeSymbols(self.bus)
        self.addCleanup(self.helper.restore)
        self.token = (":1.25", 1, 50)

    def prepare(self, symbol="@", guard=lambda: True):
        return self.helper.prepare(symbol, self.token, guard)

    def test_commit_ack_restores_the_original_group_and_old_timeout_is_inert(self):
        for active, symbol in ((0, "@"), (0, "#"), (1, "ё"), (1, "№")):
            self.keyboard.active = active
            self.keyboard.writes.clear()
            self.assertEqual(self.prepare(symbol), 2)
            self.assertEqual(self.keyboard.active, 1 - active)
            self.assertEqual(self.timer.call_args.args[0], 140)
            self.helper.committed(("other", 1, 50))
            self.assertEqual(self.timer.call_args.args[0], 140)
            self.helper.committed(self.token)
            delay, restore, token = self.timer.call_args.args
            self.assertEqual(delay, 16)
            restore(token)
            restore(token)
            self.assertEqual(self.keyboard.writes, [1 - active, active])

    def test_unavailable_ambiguous_and_unneeded_group_never_changes(self):
        for symbol in ("!", "№", "ё", "2", "."):
            self.assertEqual(self.prepare(symbol), 1)
        self.keyboard.groups.append(self.keyboard.groups[-1])
        self.assertEqual(self.prepare(), 1)
        self.keyboard.groups = self.keyboard.groups[:1]
        self.assertEqual(self.prepare(), 1)
        self.assertEqual(self.keyboard.writes, [])

    def test_focus_loss_before_and_after_set(self):
        self.assertEqual(self.prepare(guard=lambda: False), 0)
        self.assertEqual(self.keyboard.writes, [])
        self.assertEqual(self.prepare(guard=Mock(side_effect=[True, False])), 0)
        self.assertEqual(self.keyboard.writes, [1, 0])

    def test_external_layout_change_wins(self):
        self.assertEqual(self.prepare(), 2)
        self.keyboard.active = 0
        self.helper.restore(self.token)
        self.assertEqual(self.keyboard.writes, [1])
        self.assertEqual(self.prepare(), 2)
        self.keyboard.groups.reverse()
        self.helper.restore(self.token)
        self.assertEqual(self.keyboard.writes, [1, 1])

    def test_external_switch_before_borrowing_is_never_reverted(self):
        def guard():
            self.keyboard.active = 1
            return True
        self.assertEqual(self.prepare(guard=guard), 0)
        self.assertEqual(self.keyboard.writes, [])

    def test_timeout_and_lock_exclusion(self):
        self.assertEqual(self.prepare(), 2)
        other = symbols.NativeSymbols(self.bus)
        self.assertEqual(other.prepare("#", ("other", 1, 3), lambda: True), 1)
        self.assertEqual(self.prepare("#"), 0)
        _, restore, token = self.timer.call_args.args
        restore(token)
        self.assertEqual(self.keyboard.writes, [1, 0])

    def test_wrong_owner_does_not_switch(self):
        self.bus.get_name_owner.side_effect = [":1.20", ":1.21"]
        self.assertEqual(self.prepare(), 1)
        self.assertEqual(self.keyboard.writes, [])


if __name__ == "__main__":
    unittest.main()
