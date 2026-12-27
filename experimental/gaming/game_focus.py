"""Identify one focused Steam application without reading its title or text."""

import ctypes as C
from contextlib import closing, nullcontext
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re
import struct
import sys
import time

import dbus
from dbus.mainloop import NULL_MAIN_LOOP

import overlay
from focus import _trusted
import profile as mapping
import x11_symbols as x


@dataclass(frozen=True)
class GameTarget:
    xid: int
    pid: int
    appid: int
    display: str = ""
    start_ticks: int = 0
    steam_pid: int = 0


_DISPLAY = re.compile(r":[0-9]{1,3}(?:\.0)?")
_GAME_FOCUS = re.compile(r"OnFocusWindowChanged to game window type: AppID (-?\d+)(?:,|$)")
_PROCESS = re.compile(r"\] AppID (-?\d+) (adding|no longer tracking) PID (\d+)\b")
_NON_GAMES = {0, 0xffffffff, 769, 413080, 443510}
_CARDINAL, _WINDOW, _ATOM, _STRING = 6, 33, 4, 31


def _appid(value):
    # Non-Steam shortcuts appear as signed IDs in Steam Input and as
    # (ID << 32) | 0x02000000 in the Steam process tracker.
    value = int(value)
    if 0xffffffff < value <= 0xffffffffffffffff and value & 0xffffffff == 0x02000000:
        value >>= 32
    if not -(1 << 31) <= value <= 0xffffffff or value & 0xffffffff in _NON_GAMES:
        raise ValueError("Not a game AppID")
    return value & 0xffffffff


def _process_start(pid):
    path = Path("/proc") / str(pid)
    if pid <= 1 or path.stat().st_uid != os.getuid() or _trusted(pid):
        raise ValueError("Unexpected process")
    stat = (path / "stat").read_bytes().rsplit(b")", 1)[1].split()
    if stat[0] in (b"Z", b"X"):
        raise ValueError("Exited process")
    return int(stat[19])


def _stamp(name):
    stat = (mapping.ROOT / "logs" / name).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@lru_cache(maxsize=4)
def _tracked_app(pid, ticks, steam_pid, stamp):
    # Prefer Steam's own process records over inspecting process environments.
    # A recycled PID must never inherit an older game's authorization.
    started = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME) + ticks / os.sysconf("SC_CLK_TCK")
    earliest = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started - 1))
    for line in mapping.recent_log("gameprocess_log.txt"):
        if line[1:20] < earliest:
            break
        record = _PROCESS.search(line)
        if record and int(record[3]) == pid:
            if record[2] != "adding":
                raise ValueError("Steam stopped tracking this process")
            return _appid(record[1])
    return None


@lru_cache(maxsize=4)
def _game_focus(steam_pid, stamp):
    for line in mapping.recent_log("controller_ui.txt"):
        if "OnFocusWindowChanged" not in line:
            continue
        # OSK, Guide and our own temporary pin cover the game briefly.
        if "On Screen Keyboard Forcing" in line or "URL Forcing" in line:
            continue
        match = _GAME_FOCUS.search(line)
        return _appid(match[1]) if match else None
    return None


def _unlocked(desktop):
    # Called by both the input loop and the background profile worker.
    with closing(dbus.SessionBus(private=True, mainloop=NULL_MAIN_LOOP)) as bus:
        name = "org.freedesktop.ScreenSaver"
        if not desktop and not bus.call_blocking("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                                 "org.freedesktop.DBus", "NameHasOwner", "s", (name,), timeout=.15):
            # Gamescope does not normally host KDE's screen locker. Its
            # graphics and keyboard focus checks still have to pass.
            return True
        return not bus.call_blocking(name, "/ScreenSaver", name, "GetActive", "", (), timeout=.15)


class _Properties:
    """Batch reads on a private X connection. Do not spawn a process per atom."""

    def __init__(self, display):
        self.display = display
        self.connection = x._connection(display)
        self.atoms = {}

    def read(self, xid, names):
        c = self.connection
        queries = [(name, overlay._atom(c, 1, len(name), name.encode("ascii")))
                   for name in names if name not in self.atoms]
        for name, cookie in queries:
            with overlay._reply(overlay._reply_atom, c, cookie) as reply:
                self.atoms[name] = C.c_uint32.from_address(reply + 8).value
        queries = [(name, overlay._property(c, 0, xid, self.atoms[name], 0, 0, 128))
                   for name, kinds in names.items() if kinds and self.atoms[name]]
        result = {}
        for name, cookie in queries:
            with overlay._reply(overlay._reply_property, c, cookie) as reply:
                kind, rest, count = struct.unpack("=III", C.string_at(reply + 8, 12))
                if not kind:
                    continue
                width = C.c_uint8.from_address(reply + 1).value
                if kind not in names[name] or rest or count > 512:
                    raise ValueError("Unexpected window property")
                if kind == _STRING and width == 8:
                    result[name] = C.string_at(reply + 32, count)
                elif width == 32 and count <= 128:
                    if kind == _ATOM or name.endswith("_DISPLAY"):
                        result[name] = tuple((C.c_uint32 * count).from_address(reply + 32))
                    elif count == 1:
                        result[name] = C.c_uint32.from_address(reply + 32).value
                    else:
                        raise ValueError("Missing window identity")
                else:
                    raise ValueError("Unexpected property format")
        return result

    def game(self, xid):
        c = self.connection
        with overlay._reply(overlay._reply_attributes, c, overlay._attributes(c, xid)) as attrs:
            if C.c_uint8.from_address(attrs + 26).value != 2 or C.c_uint8.from_address(attrs + 27).value:
                raise ValueError("Unmapped or unmanaged client")
        fields = self.read(xid, {
            "_NET_WM_PID": (_CARDINAL,), "WM_CLASS": (_STRING,), "STEAM_GAME": (_CARDINAL,),
            "STEAM_OVERLAY": (_CARDINAL,), "STEAM_BIGPICTURE": (_CARDINAL,),
            "GAMESCOPE_EXTERNAL_OVERLAY": (_CARDINAL,), "WM_TRANSIENT_FOR": (_WINDOW,),
            "_NET_WM_WINDOW_TYPE": (_ATOM,), "_NET_WM_WINDOW_TYPE_NORMAL": (),
            "_NET_WM_STATE": (_ATOM,), "_NET_WM_STATE_HIDDEN": (), "_NET_WM_STATE_MODAL": (),
        })
        kinds = fields.get("_NET_WM_WINDOW_TYPE", ())
        states = fields.get("_NET_WM_STATE", ())
        classes = fields.get("WM_CLASS", b"").lower().split(b"\0")
        if (not any(classes) or {b"steam", b"steamwebhelper"} & set(classes)
                or any(fields.get(key) for key in ("STEAM_OVERLAY", "STEAM_BIGPICTURE",
                                                   "GAMESCOPE_EXTERNAL_OVERLAY", "WM_TRANSIENT_FOR"))
                or kinds and kinds[0] != self.atoms["_NET_WM_WINDOW_TYPE_NORMAL"]
                or any(self.atoms[key] in states for key in ("_NET_WM_STATE_HIDDEN", "_NET_WM_STATE_MODAL"))
                or not x._focused(self.display, xid)):
            raise ValueError("Window is not a focused game")
        return fields["_NET_WM_PID"], fields.get("STEAM_GAME")

    def gamescope(self):
        fields = self.read(x._root(self.display), {
            "GAMESCOPE_FOCUSED_WINDOW": (_CARDINAL, _WINDOW), "GAMESCOPE_FOCUSED_APP": (_CARDINAL,),
            "GAMESCOPE_FOCUSED_APP_GFX": (_CARDINAL,), "STEAM_GAMES_RUNNING": (_CARDINAL,),
            "GAMESCOPE_FOCUS_DISPLAY": (_CARDINAL,), "GAMESCOPE_KEYBOARD_FOCUS_DISPLAY": (_CARDINAL,),
        })
        app = _appid(fields["GAMESCOPE_FOCUSED_APP"])
        if fields["GAMESCOPE_FOCUSED_APP_GFX"] != app or not fields["STEAM_GAMES_RUNNING"]:
            raise ValueError("Gamescope has no exclusive game focus")
        names = []
        for prop in ("GAMESCOPE_FOCUS_DISPLAY", "GAMESCOPE_KEYBOARD_FOCUS_DISPLAY"):
            raw = fields[prop][0].to_bytes(4, sys.byteorder)
            name = raw.partition(b"\0")[0].decode("ascii")
            if not _DISPLAY.fullmatch(name):
                raise ValueError("Unrecognized Xwayland display")
            names.append(name)
        if names[0] != names[1]:
            raise ValueError("Keyboard belongs to another display")
        return fields["GAMESCOPE_FOCUSED_WINDOW"], app, names[0]


class GameFocus:
    """Bind a single manual keyboard invocation to the original game window."""

    def __init__(self, big_picture):
        self.big_picture = big_picture
        self.panel_xid = None

    def capture(self):
        try:
            name = os.environ.get("DISPLAY", "")
            if not _DISPLAY.fullmatch(name):
                return None
            if self.big_picture:
                if (os.environ.get("GAMESCOPE_WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") != "wayland"
                        or "KDE" not in os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")):
                    return None
            elif not os.environ.get("GAMESCOPE_WAYLAND_DISPLAY") or not overlay.available(self.panel_xid):
                return None
            steam = mapping.steam_pid()
            if not steam or not _unlocked(self.big_picture):
                return None
            with x._display(name) as primary:
                if self.big_picture:
                    xid, app, display = x._owner(primary), None, name
                else:
                    root = _Properties(primary)
                    xid, app, display = root.gamescope()
                if not xid or xid <= 1 or xid == self.panel_xid and name == display:
                    return None
                with (nullcontext(primary) if display == name else x._display(display)) as client:
                    pid, advertised = _Properties(client).game(xid)
                    ticks = _process_start(pid)
                    try:
                        tracked = _tracked_app(pid, ticks, steam, _stamp("gameprocess_log.txt"))
                    except FileNotFoundError:
                        tracked = None
                    if self.big_picture:
                        app = _game_focus(steam, _stamp("controller_ui.txt"))
                    # Wine windows can lack STEAM_GAME. Steam's PID tracking
                    # and a matching focused AppID are required in that case.
                    if (not app or not (tracked or advertised)
                            or (tracked and tracked != app) or (advertised is not None and _appid(advertised) != app)):
                        return None
                    if not x._focused(client, xid):
                        return None
                    if self.big_picture:
                        if x._owner(primary) != xid:
                            return None
                    elif root.gamescope() != (xid, app, display):
                        return None
                    return GameTarget(xid, pid, app, display, ticks, steam)
        except (dbus.DBusException, OSError, RuntimeError, ValueError, IndexError, KeyError):
            return None

    def matches(self, target):
        return isinstance(target, GameTarget) and self.capture() == target
