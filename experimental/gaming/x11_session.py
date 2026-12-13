#!/usr/bin/python3
"""Decktil's standalone keyboard for a KDE X11 desktop.

Steam continues to own the controller. The temporary keyboard profile is
acquired only for the lifetime of a panel bound to one foreground window.
"""
import json
import logging
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib, GLibUnix


def desktop_session():
    return (os.environ.get("XDG_SESSION_TYPE") == "x11" and os.environ.get("DISPLAY")
            and "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
            and not os.environ.get("GAMESCOPE_WAYLAND_DISPLAY"))


if __name__ == "__main__":
    if not desktop_session():
        sys.exit("Decktil X11 requires a KDE Plasma X11 desktop")
    # This file belongs to an immutable snapshot. Its copy of profile.py has
    # no user-specific Steam shortcut. Load the desktop copy before controller
    # imports the shared chord and bridge modules.
    from importlib.util import module_from_spec, spec_from_file_location
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    spec = spec_from_file_location("profile", data / "deck-plasma-keyboard/profile.py")
    profile = module_from_spec(spec)
    spec.loader.exec_module(profile)
    if not profile.KEYBOARD:
        sys.exit("Decktil Steam shortcut is not configured")
    sys.modules["profile"] = profile

from controller import deck_device, valid_report
from bridge import PREVIEW_RELEASE_SECONDS
from session import HID_SILENCE_SECONDS, Pilot
from chord import SteamChord, _steam_keyboard
import profile as mapping
from x11_field import editor
from x11_output import X11Output, active_window

LOG = logging.getLogger("decktil-x11")


class DesktopFocus:
    def __init__(self, bus):
        self.bus = bus
        self.client_ui = False

    def allowed(self):
        if self.client_ui:
            return False
        try:
            return (bool(mapping.steam_pid()) and not mapping.running_game()
                    and not self.bus.call_blocking("org.freedesktop.ScreenSaver", "/ScreenSaver",
                                                   "org.freedesktop.ScreenSaver", "GetActive", "", (),
                                                   timeout=.25))
        except (dbus.DBusException, OSError, ValueError):
            return False

    def editor(self):
        return active_window() if self.allowed() else None

    def owner(self):
        xid = self.editor()
        if xid is None:
            return None
        try:
            props = subprocess.check_output(
                ["xprop", "-id", str(xid), "_NET_WM_WINDOW_TYPE", "WM_CLASS"],
                stderr=subprocess.DEVNULL, timeout=.3).lower()
        except (OSError, subprocess.SubprocessError):
            return None
        # Never claim the shell, a lock surface or Steam's own fullscreen UI.
        if any(value in props for value in (b"_type_desktop", b"_type_dock", b"_type_notification",
                                            b'"kscreenlocker_greet"', b'"plasmashell"',
                                            b'"steam"', b'"steamwebhelper"')):
            return None
        return xid if active_window() == xid else None


class DesktopKeys(SteamChord):
    """Share the HID/Steam-log deduplication, without invoking KWin's input method."""
    def __init__(self, bus, desktop):
        super().__init__(bus)
        self.desktop = desktop
        self.enabled = True
        self.poll_desktop_actions(False)

    def _restore_mode(self):
        # X11 has no compositor keyboard policy. Never touch Wayland's record.
        pass

    def _state(self):
        desktop = self.desktop
        open_ = desktop.target is not None
        available = desktop.ready and (open_ or desktop.focus.owner() is not None)
        return {"available": available, "mode": 1, "visible": open_,
                "activeClientSupportsTextInput": available}

    def _request(self, show):
        self.want_open = show
        if show:
            self.desktop.request(time.monotonic())
        else:
            self.desktop.stop()


class Profile:
    """Serialize Steam profile changes, including a close during acquisition."""
    def __init__(self):
        self.job = None
        self.action = None
        self.owned = False
        self.retry = self.check_after = 0.

    def sync(self, wanted, stamp, now):
        if self.job is not None:
            code = self.job.poll()
            if code is None:
                return False
            self.owned = self.action != "leave" and code == 0
            self.job = None
            self.retry = now + .3 if code else 0.
            self.check_after = 0.
        if self.owned and wanted:
            if now < self.check_after:
                return True
            self.check_after = now + .15
            try:
                if mapping.valid(json.loads(mapping.STATE.read_text())):
                    return True
            except (OSError, ValueError, KeyError, TypeError):
                pass
            self.owned = False
        if now < self.retry:
            return False
        if wanted:
            args = (["enter-after-osk", str(stamp)] if stamp and 0 <= now - stamp <= 4
                    else ["enter"])
        else:
            if not self.owned and not mapping.STATE.exists():
                if now < self.check_after:
                    return False
                self.check_after = now + 1
                if mapping.orphaned_index() is None:
                    return False
            args = ["leave"]
        self.action = args[0]
        self.owned = False
        self.job = subprocess.Popen([sys.executable, "-Bs", mapping.__file__, *args],
                                    stdout=subprocess.DEVNULL)
        return False


class Desktop(Pilot):
    def __init__(self, bus, send, haptic_device=None):
        super().__init__(DesktopFocus(bus), send, None, output=X11Output, haptic_device=haptic_device)
        self.profile = Profile()
        self.keys = DesktopKeys(bus, self)
        self.deadline = self.open_after = self.next_field = self.native_until = 0.
        self.pinned = self.erasing = False

    def request(self, now):
        if self.target is not None or not self.ready or self.keys.client_ui:
            return
        self.target = self.focus.owner()
        if self.target is not None:
            self.open_after = now + .2
            self.deadline = now + 4.

    def stop(self, *, restore=False):
        if self.target is not None:
            self.keys.want_open = False
            self.keys.echo_until = time.monotonic() + .85
        self.pinned = self.erasing = False
        self.native_until = 0.
        super().stop()

    def device_lost(self):
        super().device_lost()
        self.keys.reset()

    def report(self, packet, now):
        if not valid_report(packet):
            return
        self.last_report_at = now
        self.last_report = packet
        guide, x_down = bool(packet[9] & 0x20), bool(packet[8] & 0x40)
        erase = self.keys.update(guide, x_down, bool(packet[8] & 0x20),
                                 panel_visible=self.target is not None)
        if self.visible and self.pinned and not self.keys.client_ui:
            # Only a fresh accepted X edge starts an erase. edit_echo can
            # outlive that press to suppress delayed Steam log events.
            self.erasing = x_down and not guide and (erase or self.erasing)
            if x_down and not self.erasing:
                packet = packet[:8] + bytes([packet[8] & ~0x40]) + packet[9:]
            values = self.frames.feed(packet, now)
            if values is not None:
                self.send({"op": "frame", "values": values})

    def prediction_field(self, now):
        return editor(self.target) if self.target is not None else None

    def completion_field_matches(self, field):
        return field is not None and field == editor(self.target)

    def update_words(self, field, *, inserted="", action=None, delivered_at=None, **_):
        # Never learn X11 text. Retain only the current field's typed suffix
        # if accessibility still identifies the same non-password editor
        # after delivery. A form may change fields inside one X11 window.
        if delivered_at is not None and field is not None and not self.completion_field_matches(field):
            field = None
        if self.words.update(field, inserted=inserted, action=action) and self.visible:
            self.send({"op": "prediction", "token": self.token,
                       "revision": self.words.revision, "text": self.words.text})

    def stock_took_focus(self, xid, now):
        # Only a genuine Steam keyboard in the wake of the user's own
        # shortcut can temporarily displace this owner. Never focus an app
        # ourselves, and never rebind to whatever happens to be in front.
        keys = self.keys
        stamp = keys.last_desktop_osk
        recent = keys.armed or now < keys.echo_until or (stamp and 0 <= now - stamp < 1.2)
        if not (recent and xid and xid != self.target and str(xid) == _steam_keyboard()):
            return False
        owner = self.target
        super().stop()
        self.target = owner
        self.pinned = self.erasing = False
        self.native_until = now + 1.4
        self.open_after = now + .1
        self.deadline = now + 4.
        keys._close_stock(now)
        return True

    def event(self, message, now):
        if message.get("op") in ("hidden", "hide") and message.get("token") == self.token:
            # Acknowledgments for a previous hide cannot cancel a newer
            # request that has not yet acquired its own panel token.
            if self.show_pending or self.visible:
                if not self.stock_took_focus(self.focus.editor(), now):
                    self.stop()
            return
        if message.get("op") in ("text", "action", "suggestion") and not self.pinned:
            return
        super().event(message, now)

    def tick(self, now):
        started = time.monotonic()
        keys = self.keys
        keys.poll_desktop_actions(self.ready and self.last_report is not None)
        self.focus.client_ui = keys.client_ui
        if self.target is not None:
            owner = self.focus.editor()
            if self.native_until and now < self.native_until and self.focus.allowed():
                if owner is None:
                    return  # KWin can briefly report no focus as the popup unmaps.
                if owner != self.target and str(owner) == _steam_keyboard():
                    keys._close_stock(now)
                    return
            elif self.native_until:
                self.stop()
            if self.target is not None and owner != self.target:
                if not self.native_until and self.stock_took_focus(owner, now):
                    return
                self.stop()
            self.native_until = 0.
            if self.show_pending and now >= self.shown_by or not self.pinned and now >= self.deadline:
                self.stop()
            if self.target is not None:
                keys.reconcile(True)
        # B must be released before unpinning, otherwise Steam could send
        # Escape or Backspace to the editor on the very same physical press.
        if keys.dismiss_b_held and now - keys.last_dismiss_report < .4:
            return
        if self.target is not None and self.sink is None:
            if (now < self.open_after or keys.x or self.last_report and self.last_report[9] & 0x20
                    or keys.stock_open and keys.last_desktop_osk and now - keys.last_desktop_osk < .8):
                return
        pinned = self.profile.sync(self.target is not None, keys.last_desktop_osk, now)
        if self.target is None:
            return
        if not pinned:
            if self.pinned:
                self.pinned = self.erasing = False
                self.deadline = now + 2.
                self.frames.reset()
                self.send({"op": "frame", "values": [0] * 10})
                self.update_words(None)
            return
        if not self.pinned and self.visible:
            # An interrupted panel stays mapped, so there is no new 'shown'
            # acknowledgment to prime the first edge. Only use a fresh sample
            # as a baseline. Never send the pre-acquisition frame to the panel.
            self.frames.reset()
            acquired = now + (time.monotonic() - started)
            if (self.last_report is not None and self.last_report_at is not None
                    and 0 <= acquired - self.last_report_at <= PREVIEW_RELEASE_SECONDS):
                self.frames.feed(self.last_report, acquired)
        self.pinned = True
        if self.sink is None:
            self.sink = self.output(self.target)
            self._show(now, owner=self.target)
            # Cold QML rendering can take several seconds on software X11.
            # Match the startup_timeout in panel.py without extending the
            # Steam profile acquisition timeout or affecting Gamescope.
            self.shown_by = now + 12.
        if self.visible and self.words.text and now >= self.next_field:
            self.next_field = now + .25
            self.update_words(self.prediction_field(now))


def notify_ready():
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"READY=1", address)


def main():
    logging.basicConfig(level=logging.INFO)
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    loop = GLib.MainLoop()
    panel = Path(__file__).resolve().with_name("panel.py")
    child = subprocess.Popen([sys.executable, "-Bs", str(panel), "--x11"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    os.set_blocking(child.stdin.fileno(), False)
    fd = watch = None
    flags = GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR
    pending = bytearray()
    failed = False

    def fail():
        nonlocal failed
        failed = True
        loop.quit()
        return False

    def send(message):
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode()
        try:
            if os.write(child.stdin.fileno(), data) != len(data):
                fail()
        except OSError:
            fail()

    desktop = Desktop(bus, send, lambda: fd)

    def panel_event(source, condition):
        try:
            data = os.read(source, 65536)
            if not data:
                return fail()
            pending.extend(data)
            while (end := pending.find(b"\n")) >= 0:
                event = json.loads(pending[:end])
                del pending[:end + 1]
                desktop.event(event, time.monotonic())
                if event.get("op") == "ready":
                    notify_ready()
            if len(pending) > 65536:
                return fail()
        except Exception:
            LOG.exception("Decktil X11 panel failed")
            return fail()
        return True

    def disconnect():
        nonlocal fd
        if fd is not None:
            os.close(fd)
            fd = None
        desktop.device_lost()

    def reports(source, condition):
        try:
            if condition & (GLib.IO_HUP | GLib.IO_ERR):
                raise OSError("Device disconnected")
            for _ in range(64):
                packet = os.read(source, 64)
                if not packet:
                    raise OSError("Device closed")
                desktop.report(packet, time.monotonic())
        except BlockingIOError:
            pass
        except OSError:
            disconnect()
            return False
        except Exception:
            LOG.exception("Decktil X11 input failed")
            return fail()
        return True

    next_device = opened_at = 0.

    def tick():
        nonlocal fd, watch, opened_at, next_device
        now = time.monotonic()
        try:
            if fd is not None and now - (desktop.last_report_at or opened_at) > HID_SILENCE_SECONDS:
                GLib.source_remove(watch)
                disconnect()
            if fd is None and now >= next_device:
                next_device = now + 2
                try:
                    path = deck_device()
                    if path is not None:
                        mode = os.O_NONBLOCK | os.O_CLOEXEC
                        try:
                            fd = os.open(path, os.O_RDWR | mode)
                        except PermissionError:
                            fd = os.open(path, os.O_RDONLY | mode)
                        opened_at = now
                        watch = GLib.io_add_watch(fd, GLib.PRIORITY_DEFAULT, flags, reports)
                except OSError:
                    pass
            desktop.tick(now)
        except Exception:
            LOG.exception("Decktil X11 session failed")
            return fail()
        return True

    GLib.io_add_watch(child.stdout.fileno(), GLib.PRIORITY_DEFAULT, flags, panel_event)
    GLib.timeout_add(60, tick)
    for sig in (signal.SIGINT, signal.SIGTERM):
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, loop.quit)
    try:
        loop.run()
    finally:
        disconnect()
        child.stdin.close()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        # The unit's ExecStopPost runs profile.py leave after this process
        # exits, including a crash or forced stop during an enter operation.
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
