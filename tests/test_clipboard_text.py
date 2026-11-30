"""Wayland selection handling for the desktop Paste key."""
import os
from pathlib import Path
import socket
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import clipboard_text as clipboard


class SelectionTests(unittest.TestCase):
    def selection(self, clipboard_id, mime):
        word = clipboard.WORD.pack
        primary = 0xff000001
        regular = 0xff000002
        registry = [(2, 0, word(i) + clipboard._string(name) + word(1))
                    for i, name in enumerate((b"wl_seat", b"ext_data_control_manager_v1"), 10)]
        events = [(6, 0, word(primary)), (primary, 0, clipboard._string(b"text/plain")),
                  (6, 3, word(primary)), (6, 0, word(regular)), (regular, 0, clipboard._string(mime)),
                  (6, 1, word(regular if clipboard_id else 0))]
        stream, peer = socket.socketpair()
        with stream, peer, patch.object(clipboard, "_events", side_effect=(registry, events)):
            return clipboard._selection(stream, time.monotonic() + 1)

    def test_selection_uses_only_current_clipboard(self):
        for active, mime, expected in ((True, b"text/plain; charset=UTF-8", True),
                                       (True, b"image/png", False), (False, b"text/plain", False)):
            with self.subTest(active=active, mime=mime):
                value = self.selection(active, mime)
                self.assertEqual(value, (0xff000002, mime) if expected else None)

    def test_reacquires_current_offer_after_replaced_source_closes_pipe(self):
        offers = [(41, b"text/plain"), (42, b"text/plain")]
        with patch.dict(os.environ, XDG_RUNTIME_DIR="/private-test-runtime"), \
                patch.object(socket, "socket"), patch.object(clipboard, "_selection", side_effect=offers), \
                patch.object(clipboard, "_receive", side_effect=("", "новый")) as transfer:
            self.assertEqual(clipboard.current_text(), "новый")
        self.assertEqual([call.args[1] for call in transfer.call_args_list], offers)

    def test_receive_reads_exact_utf8_and_rejects_invalid_or_oversized_offers(self):
        def receive(payload, limit):
            class Owner:
                def sendmsg(self, message, ancillary):
                    level, kind, fds = ancillary[0]
                    self.fd = fds[0]
                    self.message = message[0]
                    self.header = (level, kind)
                    os.write(self.fd, payload)

            owner = Owner()
            with patch.object(clipboard, "MAX_BYTES", limit):
                result = clipboard._receive(owner, (9, b"text/plain"), time.monotonic() + 1)
            self.assertEqual(owner.header, (socket.SOL_SOCKET, socket.SCM_RIGHTS))
            self.assertEqual(owner.message, clipboard._request(9, 0, clipboard._string(b"text/plain")))
            return result

        self.assertEqual(receive("ёж\n🙂".encode(), 100), "ёж\n🙂")
        self.assertEqual(receive(b"", 0), "")
        for value, limit in ((b"big", 2), (b"a\0b", 5), (b"\xff", 5)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                receive(value, limit)
