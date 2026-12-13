"""Only verified, ordinary editors receive temporary X11 predictions."""
from contextlib import nullcontext
import unittest
from unittest.mock import patch, Mock

import controller  # Initialize the shared src imports as the supervisor does.
import x11_field


class PredictionField(unittest.TestCase):
    def setUp(self):
        self.pid = self.enterContext(patch.object(x11_field.subprocess, "check_output", return_value=b"123"))
        self.call = Mock(return_value={"text-input-type": "text"})
        self.bus = self.enterContext(patch.object(x11_field, "accessibility_calls", return_value=nullcontext(self.call)))
        self.entry = self.enterContext(patch.object(x11_field, "focused_entry", return_value=(":1.3", "/edit")))

    def test_same_window_distinct_fields(self):
        first = x11_field.editor(7)
        self.assertEqual(first, (7, 123, ":1.3", "/edit"))
        self.entry.return_value = (":1.3", "/other")
        self.assertNotEqual(first, x11_field.editor(7))
        self.assertTrue(all(call.args[2] == "GetAttributes" for call in self.call.call_args_list))

    def test_sensitive_unknown_and_inaccessible(self):
        for attrs in ({"password": "true"}, {"type": "password"}, {"text-input-type": "email"},
                      {"text-input-type": "password"}, {"protected": "1"}):
            self.call.return_value = attrs
            self.assertIsNone(x11_field.editor(7))
        self.entry.side_effect = ValueError("Ambiguous")
        self.assertIsNone(x11_field.editor(7))
        self.bus.return_value = nullcontext(None)
        self.assertIsNone(x11_field.editor(7))
        self.pid.side_effect = TimeoutError()
        self.assertIsNone(x11_field.editor(7))
        self.assertIsNone(x11_field.editor(None))
