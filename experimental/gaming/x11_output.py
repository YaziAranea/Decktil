"""Targeted X11 desktop input. Never change the server keymap, focus or clipboard."""
from contextlib import contextmanager
import os

from evdev_output import _ACTIONS, _current, _xcharacters as _characters
import x11_symbols as x
from x11_symbols import _owner, _send_xkey as _send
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


def active_window():
    """Only report an active window when it still owns the X input focus."""
    try:
        with _display() as display:
            xid = _owner(display)
            return xid if xid and x._focused(display, xid) else None
    except (RuntimeError, ValueError):
        return None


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
            base = _current(display)
            # Resolve the whole candidate before committing its first letter.
            strokes = plan(display, base)
            for code, state in strokes:
                if (not self.xid or not guard() or _owner(display) != self.xid
                        or x._focused(display, self.xid) != child or _current(display) != base):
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
        if name not in _ACTIONS:
            raise UnmappedKey("Unsupported keyboard action")

        def plan(display, base):
            symbol = _ACTIONS[name][2]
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
