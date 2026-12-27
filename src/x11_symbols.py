"""Targeted X11/Xwayland symbols without changing the seat layout or clipboard."""
from contextlib import contextmanager
import ctypes as C
import os
import struct
import time


# The evdev key positions for TLDE, BKSL, SPCE, LSGT, AE, AD, AC and AB.
# Only printable keysyms are considered. No global keys are pressed.
_TEXT_CODES = (41, 43, 57, 86, *range(2, 14), *range(16, 28), *range(30, 41), *range(44, 54))


class UnmappedKey(ValueError):
    """The current XKB state cannot safely produce the requested symbol."""


def _bind(lib, name, result, *parameters):
    function = getattr(lib, name)
    function.restype = result
    function.argtypes = parameters
    return function


class _State(C.Structure):
    _fields_ = [("group", C.c_ubyte), ("locked_group", C.c_ubyte),
                ("base_group", C.c_ushort), ("latched_group", C.c_ushort),
                *[(name, C.c_ubyte) for name in ("mods", "base_mods", "latched_mods",
                  "locked_mods", "compat_state", "grab_mods", "compat_grab_mods",
                  "lookup_mods", "compat_lookup_mods")], ("ptr_buttons", C.c_ushort)]


_x = C.CDLL("libX11.so.6")
_p = C.c_void_p
_open = _bind(_x, "XOpenDisplay", _p, C.c_char_p)
_close = _bind(_x, "XCloseDisplay", C.c_int, _p)
_get_state = _bind(_x, "XkbGetState", C.c_int, _p, C.c_uint, C.POINTER(_State))
_focus = _bind(_x, "XGetInputFocus", C.c_int, _p, C.POINTER(C.c_ulong), C.POINTER(C.c_int))
_root = _bind(_x, "XDefaultRootWindow", C.c_ulong, _p)
_connection = _bind(C.CDLL("libX11-xcb.so.1"), "XGetXCBConnection", _p, _p)
_xcb = C.CDLL("libxcb.so.1")
_tree = _bind(_xcb, "xcb_query_tree", C.c_uint32, _p, C.c_uint32)
_tree_reply = _bind(_xcb, "xcb_query_tree_reply", _p, _p, C.c_uint32, _p)
_send_event = _bind(_xcb, "xcb_send_event_checked", C.c_uint32, _p, C.c_uint8, C.c_uint32, C.c_uint32, C.c_char_p)
_request_check = _bind(_xcb, "xcb_request_check", _p, _p, C.c_uint32)
_keycode = _bind(_x, "XKeysymToKeycode", C.c_ubyte, _p, C.c_ulong)
_KEY_EVENT = struct.Struct("=BBHIIIIhhhhHBB")  # xcb_key_press_event_t / xcb_key_release_event_t
_free = _bind(C.CDLL(None), "free", None, _p)
_lookup = _bind(_x, "XkbLookupKeySym", C.c_int, _p, C.c_ubyte, C.c_uint,
                C.POINTER(C.c_uint), C.POINTER(C.c_ulong))
_modmask = _bind(_x, "XkbKeysymToModifiers", C.c_uint, _p, C.c_ulong)
_unicode = _bind(C.CDLL("libxkbcommon.so.0"), "xkb_keysym_to_utf32", C.c_uint32, C.c_uint32)


@contextmanager
def _display(name):
    display = _open(os.fsencode(name))
    if not display:
        raise OSError("Cannot open the Xwayland display")
    try:
        yield display
    finally:
        _close(display)


def _parent(connection, window):
    # A focused child can disappear during a redraw. XCB returns a null reply
    # for BadWindow without running Xlib's default process-wide error handler.
    reply = _tree_reply(connection, _tree(connection, window), None)
    if not reply:
        return 0
    try:
        return C.c_uint32.from_address(reply + 12).value  # xcb_query_tree_reply_t.parent
    finally:
        _free(reply)


def _focused(display, xid):
    """Return the raw focused X window when it belongs to xid."""
    actual, revert = C.c_ulong(), C.c_int()
    if not _focus(display, C.byref(actual), C.byref(revert)):
        return False
    # Steam can give the search field's CEF child the raw X11 input focus.
    # Walk only from that child toward its root, never across to another client.
    window, root = actual.value, _root(display)
    connection = _connection(display)
    for _ in range(32):
        if window in (0, 1, root):
            return False
        if window == xid:
            return actual.value
        window = _parent(connection, window)
    return False


def _current(display):
    state = _State()
    if _get_state(display, 0x0100, C.byref(state)):  # XkbUseCoreKbd
        raise OSError("Cannot read the effective keyboard state")
    locks = (2 & _modmask(display, 0xffe5)) | (16 & _modmask(display, 0xff7f))  # Caps/Num Lock
    if (state.base_mods or state.latched_mods or state.latched_group
            or state.mods & ~locks or state.group > 3):
        raise UnmappedKey("Release keyboard modifiers before typing")
    return (state.group << 13) | state.mods


def _symbol(display, code, state):
    consumed, symbol = C.c_uint(), C.c_ulong()
    if not _lookup(display, code + 8, state, C.byref(consumed), C.byref(symbol)):
        return 0, 0
    return symbol.value, consumed.value


def _xcharacters(display, requested, base):
    # Bits 13–14 in an XKB key event select one of four layout groups for
    # this event alone. Start with the user's current group. Never lock it.
    result = {}
    altgr = _modmask(display, 0xfe03)
    modifiers = (0, 1, altgr, altgr | 1) if altgr in (32, 128) else (0, 1)
    for group in sorted(range(4), key=lambda index: index != base >> 13):
        for mask in modifiers:
            state = (group << 13) | (base & 0xff) | mask
            for code in _TEXT_CODES:
                symbol, consumed = _symbol(display, code, state)
                scalar = _unicode(symbol)
                if scalar and not mask & ~consumed and chr(scalar) in requested:
                    result.setdefault(chr(scalar), (code + 8, state))
                    if len(result) == len(requested):
                        return result
    raise UnmappedKey("Character unavailable in the configured X11 layouts")


def _send_xkey(display, target, code, state):
    root, connection = _root(display), _connection(display)
    timestamp = int(time.monotonic() * 1000) & 0xffffffff
    for event_type in (2, 3):
        event = _KEY_EVENT.pack(event_type, code, 0, timestamp, root, target, 0,
                                  0, 0, 0, 0, state, 1, 0)
        # NoEventMask delivers to the window's own client, including toolkits
        # selecting XI2 rather than core keyboard events. Never propagate.
        error = _request_check(connection, _send_event(connection, 0, target, 0, event))
        if error:
            _free(error)
            raise RuntimeError("The focused X11 client disappeared")


_atom = _bind(_xcb, "xcb_intern_atom", C.c_uint32, _p, C.c_uint8, C.c_uint16, C.c_char_p)
_atom_reply = _bind(_xcb, "xcb_intern_atom_reply", _p, _p, C.c_uint32, _p)
_property = _bind(_xcb, "xcb_get_property", C.c_uint32, _p, C.c_uint8, *([C.c_uint32] * 5))
_property_reply = _bind(_xcb, "xcb_get_property_reply", _p, _p, C.c_uint32, _p)


def _read_id(display, xid, name, kind):
    connection = _connection(display)
    atom = _atom_reply(connection, _atom(connection, 1, len(name), name), None)
    if not atom:
        return None
    try:
        key = C.c_uint32.from_address(atom + 8).value
    finally:
        _free(atom)
    if not key:
        return None
    reply = _property_reply(connection, _property(connection, 0, xid, key, kind, 0, 1), None)
    if not reply:
        return None
    try:
        if (C.c_uint8.from_address(reply + 1).value != 32
                or struct.unpack("=III", C.string_at(reply + 8, 12)) != (kind, 0, 1)):
            return None
        return C.c_uint32.from_address(reply + 32).value
    finally:
        _free(reply)


def _owner(display):
    xid = _read_id(display, _root(display), b"_NET_ACTIVE_WINDOW", 33)
    return xid if xid and xid > 1 else None


def active_xid(pid):
    """Match KWin's active client PID to the focused X11 top-level window."""
    name = os.environ.get("DISPLAY")
    if not name or not isinstance(pid, int) or not 1 < pid <= 0xffffffff:
        return None
    try:
        with _display(name) as display:
            xid = _owner(display)
            if (xid and _read_id(display, xid, b"_NET_WM_PID", 6) == pid
                    and _focused(display, xid)):
                return xid
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def send_symbol(xid, symbol, guard):
    """Return False only before delivery. Never retry an uncertain key event."""
    name = os.environ.get("DISPLAY")
    if (not name or not isinstance(xid, int) or not 1 < xid <= 0xffffffff
            or not isinstance(symbol, str) or len(symbol) != 1 or not symbol.isprintable()):
        return False
    sending = False
    try:
        if not guard():
            return False
        with _display(name) as display:
            child = _focused(display, xid)
            if not child:
                return False
            base = _current(display)
            code, state = _xcharacters(display, {symbol}, base)[symbol]
            if not guard() or _current(display) != base or _focused(display, xid) != child:
                return False
            sending = True
            _send_xkey(display, child, code, state)
            return True
    except (OSError, ValueError, RuntimeError):
        if sending:
            raise
        return False
