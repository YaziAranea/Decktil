"""Targeted X11 desktop input. Never change the server keymap, focus or clipboard."""
from contextlib import contextmanager
import ctypes as C
import os
import struct
import time

import evdev_output as x
import overlay as xcb
from output import UnmappedKey


@contextmanager
def _display():
    name = os.environ.get("DISPLAY")
    if (not name or os.environ.get("XDG_SESSION_TYPE") != "x11"
            or os.environ.get("GAMESCOPE_WAYLAND_DISPLAY")):
        raise RuntimeError("A desktop X11 session is required")
    try:
        with x._display(name) as display:
            yield display
    except OSError as exc:
        raise RuntimeError("Cannot communicate with the X11 display") from exc


def _owner(display):
    """KWin's active top-level window, excluding root and pointer focus."""
    name = b"_NET_ACTIVE_WINDOW"
    connection = x._connection(display)
    cookie = xcb._atom(connection, 1, len(name), name)
    with xcb._reply(xcb._reply_atom, connection, cookie) as atom:
        key = C.c_uint32.from_address(atom + 8).value
    if not key:
        return None
    root = x._root(display)
    cookie = xcb._property(connection, 0, root, key, 33, 0, 1)  # XA_WINDOW
    with xcb._reply(xcb._reply_property, connection, cookie) as reply:
        if (C.c_uint8.from_address(reply + 1).value != 32
                or struct.unpack("=III", C.string_at(reply + 8, 12)) != (33, 0, 1)):
            return None
        xid = C.c_uint32.from_address(reply + 32).value
        return xid if xid > 1 and xid != root else None


def active_window():
    """Only report an active window when it still owns the X input focus."""
    try:
        with _display() as display:
            xid = _owner(display)
            return xid if xid and x._focused(display, xid) else None
    except (RuntimeError, ValueError):
        return None


def _characters(display, requested, base):
    # Bits 13–14 in an XKB key event select one of four layout groups for
    # this event alone. Start with the user's current group. Never lock it.
    result = {}
    altgr = x._modmask(display, 0xfe03)
    modifiers = (0, 1, altgr, altgr | 1) if altgr in (32, 128) else (0, 1)
    for group in sorted(range(4), key=lambda index: index != base >> 13):
        for mask in modifiers:
            state = (group << 13) | (base & 0xff) | mask
            for code in x._TEXT_CODES:
                symbol, consumed = x._symbol(display, code, state)
                scalar = x._unicode(symbol)
                if scalar and not mask & ~consumed and chr(scalar) in requested:
                    result.setdefault(chr(scalar), (code + 8, state))
                    if len(result) == len(requested):
                        return result
    raise UnmappedKey("Character unavailable in the configured X11 layouts")


def _send(display, target, code, state):
    root, connection = x._root(display), x._connection(display)
    timestamp = int(time.monotonic() * 1000) & 0xffffffff
    for event_type in (2, 3):
        event = x._KEY_EVENT.pack(event_type, code, 0, timestamp, root, target, 0,
                                  0, 0, 0, 0, state, 1, 0)
        # NoEventMask delivers to the window's own client, including toolkits
        # selecting XI2 rather than core keyboard events. Never propagate.
        error = x._request_check(connection, x._send_event(connection, 0, target, 0, event))
        if error:
            x._free(error)
            raise RuntimeError("The focused X11 client disappeared")


class X11Output:
    """Send a key pair only to the originally focused client or its child."""

    def __init__(self, xid):
        if type(xid) is not int or not 1 < xid <= 0xffffffff:
            raise ValueError("A specific X11 window is required")
        self.xid = xid

    def close(self):
        self.xid = None

    def _write(self, guard, plan):
        if not self.xid or not guard():
            return False
        with _display() as display:
            child = x._focused(display, self.xid)
            if not child:
                return False
            base = x._current(display)
            # Resolve the whole candidate before committing its first letter.
            strokes = plan(display, base)
            for code, state in strokes:
                if (not self.xid or not guard() or _owner(display) != self.xid
                        or x._focused(display, self.xid) != child or x._current(display) != base):
                    return False
                _send(display, child, code, state)
        return True

    def text(self, value, guard):
        if not isinstance(value, str) or not 0 < len(value) <= 256 or not value.isprintable():
            raise ValueError("Expected printable keyboard text")

        def plan(display, base):
            strokes = _characters(display, set(value), base)
            return [strokes[letter] for letter in value]

        return self._write(guard, plan)

    def action(self, name, guard):
        if name not in x._ACTIONS:
            raise UnmappedKey("Unsupported keyboard action")

        def plan(display, base):
            symbol = x._ACTIONS[name][2]
            code = x._keycode(display, symbol)
            if not code or x._symbol(display, code - 8, base)[0] != symbol:
                raise UnmappedKey("Action unavailable in the current keyboard layout")
            return [(code, base)]

        return self._write(guard, plan)

    def paste(self, owner, guard):
        # Shift+Insert can read PRIMARY on X11. Ctrl+V selects CLIPBOARD.
        def plan(display, base):
            code, state = _characters(display, {"v"}, base & ~2)["v"]
            return [(code, state | 4)]

        return owner == self.xid and self._write(guard, plan)
