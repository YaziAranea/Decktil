"""Briefly borrow an existing KWin group only for key-only Wayland clients."""
import fcntl
import os
import stat

import dbus
from gi.repository import GLib

INTERFACE = "org.kde.KeyboardLayouts"
# Symbols absent from the standard Russian group and present in US, or vice
# versa. Unknown language pairs keep the original compositor behavior.
US_ONLY = frozenset("@#$^&[]{}~`<>'")
RU_ONLY = frozenset("ёЁъЪ№")
ERRORS = (OSError, ValueError, dbus.DBusException)


def _target(groups, current, symbol):
    language = groups[current][0]
    wanted = ("us" if language == "ru" and symbol in US_ONLY else
              "ru" if language == "us" and symbol in RU_ONLY else None)
    matches = [i for i, row in enumerate(groups) if row[0] == wanted]
    return matches[0] if len(matches) == 1 else None


def _lock():
    # Coordinate with Decktil's fullscreen keyboard and desktop layout sync.
    path = os.environ.get("XDG_RUNTIME_DIR", "")
    if not os.path.isabs(path):
        raise ValueError("Missing session directory")
    fd = os.open(os.path.join(path, 'decktil-bigpicture-layout.lock'),
                 os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_CREAT, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Unexpected layout lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


class NativeSymbols:
    """Only one switch may be outstanding, even during rapid two-pad input."""

    def __init__(self, bus):
        self.bus = bus
        self.lease = None

    def _keyboard(self):
        owner = self.bus.get_name_owner("org.kde.keyboard")
        if owner != self.bus.get_name_owner("org.kde.KWin"):
            raise ValueError("Layout service does not belong to KWin")
        # A compositor replacement must never inherit the pending restore.
        obj = self.bus.get_object(owner, "/Layouts", introspect=False)
        return dbus.Interface(obj, INTERFACE)

    @staticmethod
    def _state(keyboard):
        rows = tuple(map(tuple, keyboard.getLayoutsList(timeout=.12)))
        current = int(keyboard.getLayout(timeout=.12))
        if not 0 <= current < len(rows) <= 4 or any(len(row) != 3 for row in rows):
            raise ValueError("Invalid KWin layout list")
        return rows, current

    def prepare(self, symbol, token, guard):
        # Return 0 to discard, 1 for an ordinary Qt commit and 2 for a
        # commit which needs an acknowledgment from the input method.
        if self.lease:
            return 0
        if symbol not in US_ONLY and symbol not in RU_ONLY:
            return 1
        try:
            keyboard = self._keyboard()
            groups, active = self._state(keyboard)
            target = _target(groups, active, symbol)
            if target is None:
                return 1
            fd = _lock()
        except ERRORS:
            return 1
        try:
            if not guard() or self._state(keyboard) != (groups, active):
                return 0
            self.lease = token, keyboard, groups, active, target, fd
            if (keyboard.setLayout(dbus.UInt32(target), timeout=.12)
                    and self._state(keyboard) == (groups, target) and guard()):
                GLib.timeout_add(140, self.restore, token)
                return 2
        except ERRORS:
            pass
        finally:
            if self.lease is None:
                os.close(fd)
        self.restore(token)
        return 0

    def restore(self, token=None):
        if not self.lease or token is not None and token != self.lease[0]:
            return GLib.SOURCE_REMOVE
        _, keyboard, groups, active, target, fd = self.lease
        self.lease = None
        try:
            # Never override a later language switch or a changed layout list.
            if self._state(keyboard) == (groups, target):
                keyboard.setLayout(dbus.UInt32(active), timeout=.12)
        except ERRORS:
            pass
        finally:
            os.close(fd)
        return GLib.SOURCE_REMOVE

    def committed(self, token):
        if self.lease and token == self.lease[0]:
            # Commit and acknowledgment use distinct Wayland and D-Bus
            # connections. Allow the compositor to consume the queued glyph.
            GLib.timeout_add(16, self.restore, token)
