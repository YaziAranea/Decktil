"""Type into the guarded Steam window through KWin's seat and its current XKB layout."""
import fcntl
import os
from pathlib import Path
import re
import sys
import subprocess
import time

import dbus
from evdev import UInput, UInputError, ecodes as E

from output import UnmappedKey

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import x11_symbols as x
from x11_symbols import (_KEY_EVENT, _connection, _display, _focused, _free, _keycode,
                         _modmask, _request_check, _root, _send_event, _send_xkey,
                         _symbol, _unicode)


# Match physical XKB names to the keys Decktil can send. Xwayland normally
# assigns each evdev code an offset of 8.
_NAMES = {E.KEY_GRAVE: "TLDE", E.KEY_BACKSLASH: "BKSL", E.KEY_SPACE: "SPCE",
          E.KEY_102ND: "LSGT", E.KEY_LEFTSHIFT: "LFSH", E.KEY_RIGHTALT: "RALT"}
for row, start, length in (("AE", E.KEY_1, 12), ("AD", E.KEY_Q, 12),
                           ("AC", E.KEY_A, 11), ("AB", E.KEY_Z, 10)):
    _NAMES.update({start + i: f"{row}{i + 1:02d}" for i in range(length)})
_ACTIONS = {"backspace": (E.KEY_BACKSPACE, "BKSP", 0xff08),
            "enter": (E.KEY_ENTER, "RTRN", 0xff0d), "delete": (E.KEY_DELETE, "DELE", 0xffff),
            "left": (E.KEY_LEFT, "LEFT", 0xff51), "right": (E.KEY_RIGHT, "RGHT", 0xff53),
            "up": (E.KEY_UP, "UP", 0xff52), "down": (E.KEY_DOWN, "DOWN", 0xff54)}
_TEXT_CODES = tuple(k for k in _NAMES if k not in (E.KEY_LEFTSHIFT, E.KEY_RIGHTALT))
_NAMES[E.KEY_INSERT] = "INS"
_NAMES.update({code: name for code, name, _ in _ACTIONS.values()})


def _current(display):
    try:
        return x._current(display)
    except x.UnmappedKey as error:
        raise UnmappedKey(str(error)) from error


def _xcharacters(display, requested, base):
    try:
        return x._xcharacters(display, requested, base)
    except x.UnmappedKey as error:
        raise UnmappedKey(str(error)) from error


def paste_to_xwindow(owner, guard, *, display_name=None):
    """Send Shift+Insert to the focused Xwayland child without changing seat state."""
    if not guard():
        return False
    with _display(display_name or os.environ["DISPLAY"]) as display:
        base = _current(display)
        code = _keycode(display, 0xff63)  # XK_Insert
        if not code or _symbol(display, code - 8, base | 1)[0] != 0xff63:
            raise UnmappedKey("Insert unavailable in the current keyboard layout")
        if not guard():
            return False
        child = _focused(display, owner)
        if not child:
            return False
        root, connection = _root(display), _connection(display)
        timestamp = int(time.monotonic() * 1000) & 0xffffffff
        # Both events explicitly name the original recipient and carry ShiftMask.
        # No physical modifier is pressed, even if the recipient closes mid-paste.
        for event_type, mask in ((2, 1), (3, 2)):
            event = _KEY_EVENT.pack(event_type, code, 0, timestamp, root, child, 0,
                                    0, 0, 0, 0, base | 1, 1, 0)
            error = _request_check(connection, _send_event(connection, 1, child, mask, event))
            if error:
                _free(error)
                raise UnmappedKey("Paste recipient unavailable")
        return True


def _strokes(display, requested, base):
    strokes = {}
    for name in requested.intersection(_ACTIONS):
        code, _, keysym = _ACTIONS[name]
        if _symbol(display, code, base)[0] == keysym:
            strokes[name] = (code,)
    modifiers = [(0, ())]
    if _symbol(display, E.KEY_LEFTSHIFT, base)[0] == 0xffe1 and _modmask(display, 0xffe1) == 1:
        modifiers.append((1, (E.KEY_LEFTSHIFT,)))
        # Chromium accepts Shift+Insert in both Russian and English, including
        # when the Latin V shortcut is unavailable in the active XKB group.
        if "paste" in requested and _symbol(display, E.KEY_INSERT, base | 1)[0] == 0xff63:
            strokes["paste"] = (E.KEY_LEFTSHIFT, E.KEY_INSERT)
    altgr = _modmask(display, 0xfe03)
    if altgr in (32, 128) and _symbol(display, E.KEY_RIGHTALT, base)[0] == 0xfe03:
        modifiers.append((altgr, (E.KEY_RIGHTALT,)))
        if (len(modifiers) == 3 and _symbol(display, E.KEY_RIGHTALT, base | 1)[0] == 0xfe03
                and _symbol(display, E.KEY_LEFTSHIFT, base | altgr)[0] == 0xffe1):
            modifiers.append((altgr | 1, (E.KEY_LEFTSHIFT, E.KEY_RIGHTALT)))
    for mask, keys in modifiers:
        if requested == strokes.keys():
            return strokes
        for code in _TEXT_CODES:
            sym, consumed = _symbol(display, code, base | mask)
            scalar = _unicode(sym)
            if scalar and not mask & ~consumed:
                char = chr(scalar)
                if char in requested:
                    strokes.setdefault(char, (*keys, code))
    if requested != strokes.keys():
        raise UnmappedKey("Key unavailable in the current keyboard layout")
    return strokes


def _verify_codes(display):
    try:
        result = subprocess.run(["xkbcomp", "-xkb", display, "-"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=2, check=False)
    except subprocess.TimeoutExpired as error:
        raise OSError("Xwayland keyboard map query timed out") from error
    names = {name: int(code) for name, code in re.findall(rb"<(\w+)>\s*=\s*(\d+);", result.stdout)}
    if result.returncode or any(names.get(name.encode()) != code + 8 for code, name in _NAMES.items()):
        raise OSError("Xwayland does not have the expected evdev keycodes")


class _WriteOnlyKeyboard(UInput):
    def _find_device(self, fd):
        # py-evdev normally opens /dev/input/eventN for reading and retries
        # for two seconds. SteamOS grants write access to uinput separately.
        return None


def _wait_for_kwin(device):
    manager = dbus.SessionBus().get_object("org.kde.KWin", "/org/kde/KWin/InputDevice", introspect=False)
    buffer = bytearray(64)
    # Linux uinput.h UI_GET_SYSNAME(64), _IOR('U', 44, char[64]).
    fcntl.ioctl(device.fd, 0x8040552c, buffer)
    sysname = buffer.split(b"\0", 1)[0].decode("ascii")
    if not re.fullmatch(r"input[0-9]+", sysname):
        raise OSError("uinput returned an invalid device name")
    events = {p.name for p in (Path("/sys/class/input") / sysname).glob("event[0-9]*")}
    deadline = time.monotonic() + .8
    while events.isdisjoint(manager.ListKeyboards(dbus_interface="org.kde.KWin.InputDeviceManager", timeout=.2)):
        if time.monotonic() >= deadline:
            raise OSError("KWin did not register the virtual keyboard")
        time.sleep(.025)


class EvdevOutput:
    def __init__(self, xid):
        if type(xid) is not int or not 1 < xid <= 0xffffffff:
            raise ValueError("A specific Xwayland window is required")
        self.xid = xid
        self.display = os.environ.get("DISPLAY")
        if not self.display:
            raise OSError("No Xwayland display")
        _verify_codes(self.display)
        # udev's keyboard classifier requires the complete first row of key bits.
        # Esc, Tab and Ctrl are advertised for detection and never sent.
        capabilities = sorted(set(_NAMES) | {E.KEY_ESC, E.KEY_TAB, E.KEY_LEFTCTRL})
        try:
            self.device = _WriteOnlyKeyboard({E.EV_KEY: capabilities}, name="Decktil Big Picture keyboard",
                                             phys="decktil-bigpicture/input0")
        except UInputError as error:
            raise OSError("Cannot open the virtual keyboard device") from error
        try:
            _wait_for_kwin(self.device)
        except dbus.DBusException as error:
            self.close()
            raise OSError("Cannot confirm virtual keyboard registration") from error
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.device is not None:
            self.device.close()
            self.device = None

    def _write(self, keys, guard):
        if self.device is None or not guard():
            return False
        with _display(self.display) as display:
            base = _current(display)
            try:
                strokes = _strokes(display, set(keys), base)
            except UnmappedKey:
                # The Russian group has no @ or #. A held alternative may
                # exist in another installed XKB group. Select that group
                # on the two X events only, never on the user's whole seat.
                # No uinput events have been written at this point.
                if not isinstance(keys, str) or len(keys) != 1 or keys.isalnum() or keys.isspace():
                    raise
                child = _focused(display, self.xid)
                if not child:
                    return False
                code, state = _xcharacters(display, {keys}, base)[keys]
                if (self.device is None or not guard() or _focused(display, self.xid) != child
                        or _current(display) != base):
                    return False
                _send_xkey(display, child, code, state)
                return True
            for key in keys:
                if not guard() or not _focused(display, self.xid):
                    return False
                if _current(display) != base:
                    raise UnmappedKey("Keyboard layout changed during input")
                self._stroke(strokes[key])
        return True

    def _stroke(self, keys):
        held = []
        try:
            for code in keys:
                self.device.write(E.EV_KEY, code, 1)
                held.append(code)
            self.device.syn()
        finally:
            try:
                for code in reversed(held):
                    self.device.write(E.EV_KEY, code, 0)
                self.device.syn()
            except OSError:
                self.close()  # Unregister the device if its key releases could not be delivered.
                raise

    def text(self, value, guard):
        if not isinstance(value, str) or not 0 < len(value) <= 256 or not value.isprintable():
            raise ValueError("Expected printable keyboard text")
        return self._write(value, guard)

    def paste(self, owner, guard):
        return owner == self.xid and self._write(("paste",), guard)

    def action(self, name, guard):
        if name not in _ACTIONS:
            raise UnmappedKey("Unsupported keyboard action")
        return self._write((name,), guard)
