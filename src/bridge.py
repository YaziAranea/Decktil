#!/usr/bin/python3
"""Route Deck pad positions to the open Plasma input method in Desktop Mode."""
from dataclasses import dataclass
import io
import json
import logging
import math
import os
from pathlib import Path
import signal
import sqlite3
import struct
import subprocess
import sys
import threading
import time

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib, GLibUnix

from clipboard_text import current_text
from chord import SteamChord
from field_return import BrowserFieldReturn, check_empty_async
from haptics import TrackpadFeedback
from popup import SteamPopupGuard
import personal
import trackpad_settings
import x11_symbols
from native_symbols import NativeSymbols
import profile as mapping

INTERFACE = "local.deck.PlasmaKeyboard"
VK = "org.kde.kwin.VirtualKeyboard"
log = logging.getLogger("deck-plasma-keyboard")
PRESS_SAMPLE_SECONDS = .008
OSK_INPUT_SECONDS = 1.2
PROFILE_SETTLE_SECONDS = .045
PROFILE_OSK_GRACE_SECONDS = .50
PREVIEW_RELEASE_SECONDS = .025
HID_SILENCE_SECONDS = 2.0
ERASE_BUTTON = 16  # Frame bit reserved for physical X on an open panel.


@dataclass
class InputFrame:
    time: float
    touches: int
    pressed: int
    held: int
    preload: int
    force: list[int]


def deck_device():
    for entry in Path("/sys/class/hidraw").glob("hidraw*"):
        device = (entry / "device").resolve()
        if ("HID_ID=0003:000028DE:00001205" in (device / "uevent").read_text()
                and (device.parent / "bInterfaceNumber").read_text().strip() == "02"):
            return Path("/dev") / entry.name
    return None


def trigger_mask(report, previous):
    left, right = struct.unpack_from("<HH", report, 44)
    mask = 0
    for bit, value, digital in ((1, left, 2), (2, right, 1)):
        threshold = 4200 if previous & bit else 8200
        if value >= threshold or report[8] & digital:
            mask |= bit
    return mask


PRESSURE_LEVELS = trackpad_settings.PRESSURE_LEVELS
DEFAULT_PRESSURE = PRESSURE_LEVELS[trackpad_settings.DEFAULT_LEVEL - 1]


def configured_pressure():
    # Sample once per panel, never during a gesture or in the 250 Hz HID loop.
    return PRESSURE_LEVELS[trackpad_settings.load() - 1]


class PadPressure:
    """Recognize a light press without turning a passing thumb into a click."""
    STABLE_REPORTS = 3  # About 8 ms from first to third on the built-in Deck.
    MAX_TRAVEL = 1100  # Allow a small tremor, but reject a deliberate slide.

    def __init__(self, thresholds=DEFAULT_PRESSURE):
        self.thresholds = thresholds
        self.missing = 0
        self.physical_down = False
        self.accepted_click = False
        self.pending_click = False
        self.has_pressure = False
        self.zero_samples = 0
        self.release()

    def release(self):
        self.down = self.dragged = False
        self.samples = self.resting = 0
        self.origin = (0, 0)
        self.previous = (0, 0)
        self.motion = (0, 0)

    def update(self, touched, force, position, baseline, trigger, click):
        # The Deck can assert the switch before the selected pressure. Keep
        # checking while it is held, then latch a single accepted press. Only
        # controllers with no pressure samples at all use a switch by itself.
        if touched and force:
            self.has_pressure = True
        # A very quick tap can report its peak one sample after the switch
        # opens. Never carry this allowance across a break in contact.
        trailing_peak = self.pending_click and not click and touched and force >= self.thresholds.press
        if not click:
            self.accepted_click = False
            self.zero_samples = 0
        elif baseline or force >= self.thresholds.press:
            self.accepted_click = True
        elif not self.has_pressure:
            # On firm settings allow a leading switch bit two more reports
            # to acquire its first pressure value before using digital fallback.
            self.zero_samples += 1
            if self.thresholds.press <= DEFAULT_PRESSURE.press or self.zero_samples >= self.STABLE_REPORTS:
                self.accepted_click = True
        self.pending_click = bool(click and touched and not self.accepted_click)
        physical = bool(trigger or self.accepted_click or trailing_peak)
        return self.feed(touched, force, position, baseline, physical) or physical

    def feed(self, touched, force, position, baseline, physical_down):
        physical_release = self.physical_down and not physical_down
        self.physical_down = physical_down
        if baseline and force > self.thresholds.rest:
            # A first sample may be a held thumb between contacts. Wait for
            # relaxation instead of turning the returning contact into a tap.
            self.down = True
        if not touched:
            # One missing contact bit is common during a firm press.
            if (self.missing and force <= self.thresholds.rest) or (physical_release and force <= self.thresholds.release):
                self.release()
            self.samples = self.resting = 0
            self.missing += 1
            return self.down
        self.missing = 0
        # Full release is immediate. Two relaxed samples rearm a resting
        # thumb without turning a single pressure dip into a second letter.
        self.resting = self.resting + 1 if force <= self.thresholds.rest else 0
        if force <= self.thresholds.release or self.resting >= 2:
            self.release()
        elif (physical_down or physical_release) and force >= self.thresholds.press:
            # A switch or trigger can complete the same press before its
            # pressure samples settle, including a squeeze arriving in the
            # very same report as trigger release. Require relaxation first.
            self.down = True
        elif not self.down and not self.dragged:
            if force < self.thresholds.press:
                self.samples = 0
            else:
                if not self.samples:
                    self.origin = position
                    self.previous = position
                    self.motion = (0, 0)
                delta = (position[0] - self.previous[0], position[1] - self.previous[1])
                drifting = any(abs(d) >= 200 and abs(old) >= 200 and (d > 0) == (old > 0)
                               for d, old in zip(delta, self.motion))
                self.motion, self.previous = delta, position
                if (abs(position[0] - self.origin[0]) > self.MAX_TRAVEL
                        or abs(position[1] - self.origin[1]) > self.MAX_TRAVEL
                        or (drifting and self.samples >= self.STABLE_REPORTS)):
                    self.dragged = True  # Wait for relaxation before rearming.
                else:
                    self.samples += 1
                    # Give directional movement one more report to settle.
                    self.down = self.samples >= self.STABLE_REPORTS and not drifting
        return self.down

    def holds_through_dropout(self, force):
        # Preserve an existing long press for at most two missing contact
        # reports. This never supplies a coordinate or a new selection.
        return self.down and 0 < self.missing <= 2 and force > self.thresholds.rest


def preload_mask(forces, touches, held, previous, thresholds=DEFAULT_PRESSURE):
    """One soft detent while pressing into each trackpad, rearmed on relaxation."""
    mask = 0
    for side, force in enumerate(forces):
        bit = 1 << side
        threshold = thresholds.rest + 1 if previous & bit else thresholds.press
        if touches & bit and (force >= threshold or held & bit):
            mask |= bit
    return mask


def display_force(raw, thresholds=DEFAULT_PRESSURE):
    # Fill the on-screen ring as the thumb approaches the selected threshold.
    return round(31 * min(1.0, max(0, raw) / thresholds.press))


class Bridge(dbus.service.Object):
    thresholds = DEFAULT_PRESSURE
    symbol_xid = None
    key_only = False
    native_symbols = None
    report_reader = None

    def __init__(self, bus):
        self.name = dbus.service.BusName(INTERFACE, bus, do_not_queue=True)
        super().__init__(self.name, "/Pads")
        self.paste_pending = False
        self.paste_focus_epoch = 0
        self.chord = SteamChord(bus)
        self.field_return = BrowserFieldReturn(bus, self.reopen_browser_field)
        self.popup_guard = SteamPopupGuard(bus)
        self.focus_window = None
        self.symbol_holds = {}
        self.native_symbols = NativeSymbols(bus)
        self.codex_panel_limit = 0
        self.props = self.chord.properties
        self.fd = None
        self.last_report_at = None
        self.steam_pid = None
        self.watch = 0
        self.visible = False
        self.locked = False
        self.ready = False
        self.verified_pin = None
        self.route_until = 0.0
        self.panel_epoch = 0
        self.job = None
        self.retry = 0.0
        self.profile_open_after = 0.0
        self.profile_waiting = False
        self.preview_baseline = None
        self.next_mouse_check = 0.0
        self.enter_error = ""
        self.last_frame = None
        self.last_send = 0.0
        self.last_down = None
        self.erase_serial = None
        self.erase_release_deadline = 0.0
        self.desktop_erase_until = 0.0
        self.held_triggers = 0
        self.preloaded = 0
        self.pressure = (PadPressure(self.thresholds), PadPressure(self.thresholds))
        self.feedback = TrackpadFeedback()
        self.frame_serial = 0
        self.recent_frames = {}
        self.force_samples = [None, None]
        self.click_timers = set()
        bus.add_signal_receiver(self.visibility, signal_name="visibleChanged",
                                dbus_interface=VK, bus_name="org.kde.KWin", path="/VirtualKeyboard")
        for changed in ("activeClientSupportsTextInputChanged", "activeChanged"):
            bus.add_signal_receiver(self.editor_changed, signal_name=changed, dbus_interface=VK,
                                    bus_name="org.kde.KWin", path="/VirtualKeyboard")
        bus.add_signal_receiver(self.lock_changed, signal_name="ActiveChanged",
                                dbus_interface="org.freedesktop.ScreenSaver",
                                bus_name="org.freedesktop.ScreenSaver", path="/ScreenSaver")
        try:
            lock = bus.get_object("org.freedesktop.ScreenSaver", "/ScreenSaver", introspect=False)
            self.locked = bool(lock.GetActive(dbus_interface="org.freedesktop.ScreenSaver", timeout=.5))
        except dbus.DBusException:
            pass
        self.game_running = self.in_game = False
        self.maintenance()
        GLib.timeout_add(45, self.poll_desktop_actions)
        GLib.timeout_add(900, self.maintenance)

    @dbus.service.signal(INTERFACE, signature="iiiiiiiiii")
    def Frame(self, lx, ly, rx, ry, touches, pressed, held, left_force, right_force, serial):
        """Positions, contacts, edges (low bits click, next two preload), held, pressure, serial."""

    @dbus.service.signal(INTERFACE, signature="")
    def CancelRepeat(self):
        """Cancel an active erase gesture on Wayland editor deactivation."""

    @dbus.service.signal(INTERFACE, signature="")
    def PersonalChanged(self):
        """Invalidate personal suggestions and outstanding learning events."""

    @dbus.service.method(INTERFACE, in_signature="", out_signature="")
    def PersonalSettingsChanged(self):
        self.PersonalChanged()

    @dbus.service.method(INTERFACE, in_signature="", out_signature="s")
    def PersonalSession(self):
        return "" if self.locked or self.in_game else personal.session()

    @dbus.service.method(INTERFACE, in_signature="sssss", out_signature="")
    def LearnWord(self, generation, locale, prev2, prev1, word):
        if self.visible and not self.locked and not self.in_game:
            try:
                personal.learn(generation, locale, prev2, prev1, word)
            except (OSError, sqlite3.Error):
                pass  # Typing continues with the built-in dictionary on storage errors.

    @dbus.service.method(INTERFACE, in_signature="ssss", out_signature="as")
    def PersonalSuggestions(self, locale, prev2, prev1, prefix):
        if self.visible and not self.locked and not self.in_game:
            try:
                return personal.suggestions(locale, prev2, prev1, prefix)
            except (OSError, sqlite3.Error):
                pass
        return []

    def _input_method_sender(self, sender):
        if not sender:
            return False
        try:
            daemon = self.popup_guard.bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus", introspect=False)
            pid = daemon.GetConnectionUnixProcessID(sender, dbus_interface="org.freedesktop.DBus", timeout=.4)
            proc = Path("/proc") / str(pid)
            kwin = daemon.GetConnectionUnixProcessID("org.kde.KWin", dbus_interface="org.freedesktop.DBus", timeout=.4)
            parent = next((row.split()[1] for row in (proc / "status").read_text().splitlines()
                           if row.startswith("PPid:")), "")
            return parent == str(kwin) and (proc / "exe").samefile("/usr/bin/plasma-keyboard")
        except (OSError, dbus.DBusException):
            return False

    def _symbol_target(self, state):
        # For key-only clients KWin synthesizes physical key events. Use
        # targeted XKB events for Xwayland and KWin itself for native clients.
        self.symbol_xid = None
        self.key_only = False
        if (self.visible and not self.locked and not self.in_game and self.focus_window
                and not state.get("activeClientSupportsTextInput", True)):
            self.symbol_xid = x11_symbols.active_xid(self.focus_window[1])
            self.key_only = self.symbol_xid is None

    @dbus.service.method(INTERFACE, in_signature="iis", out_signature="i", sender_keyword="sender")
    def Alternate(self, side, serial, symbol, sender=None):
        """Deliver one printable choice from a hold to its original editor."""
        if side not in (1, 2) or len(symbol) != 1 or not symbol.isprintable():
            return 0
        saved = self.symbol_holds.get(side)
        if not saved or serial != saved[0] or not self._input_method_sender(sender):
            return 0
        _, epoch, xid, window = self.symbol_holds.pop(side)

        def current():
            return (self.visible and self.ready and not self.locked and not self.in_game
                    and self.symbol_xid == xid and self.focus_window == window
                    and epoch == (self.panel_epoch, self.paste_focus_epoch)
                    and x11_symbols.active_xid(window[1]) == xid)

        try:
            if current() and not mapping.running_game():
                if xid is not None:
                    x11_symbols.send_symbol(xid, str(symbol), current)
                elif self.key_only and not self.chord._state().get("activeClientSupportsTextInput", True):
                    return self.native_symbols.prepare(str(symbol), (sender, side, serial), current)
        except (RuntimeError, OSError, ValueError):
            # Delivery may already have started. Never replay into another field.
            log.debug("Keyboard alternate unavailable")
        return 0

    @dbus.service.method(INTERFACE, in_signature="ii", out_signature="", sender_keyword="sender")
    def AlternateCommitted(self, side, serial, sender=None):
        self.native_symbols.committed((sender, side, serial))

    @dbus.service.method(INTERFACE, in_signature="", out_signature="s", sender_keyword="sender",
                         async_callbacks=("reply", "error"))
    def PasteClipboard(self, reply, error, sender=None):
        # Only the actual Plasma input method may receive selection contents on this bus.
        if self.paste_pending or not self.visible or self.locked or self.in_game or not sender:
            reply("")
            return
        if not self._input_method_sender(sender):
            reply("")
            return
        epoch = (self.panel_epoch, self.paste_focus_epoch)
        self.paste_pending = True

        def finish(text):
            self.paste_pending = False
            current = (self.panel_epoch, self.paste_focus_epoch)
            reply(text if epoch == current and self.visible and not self.locked and not self.in_game else "")
            return GLib.SOURCE_REMOVE

        def read():
            GLib.idle_add(finish, current_text())

        threading.Thread(target=read, name="decktil-clipboard", daemon=True).start()

    def current_erase(self, serial):
        now = time.monotonic()
        return (self.erase_serial == int(serial) and self.visible and not self.locked and not self.in_game
                and now <= self.erase_release_deadline and self.recovery_editor()
                and (self.can_route() or (now < self.desktop_erase_until and self.acquiring_from_desktop())))

    @dbus.service.method(INTERFACE, in_signature="sib", out_signature="", sender_keyword="sender")
    def FocusWindow(self, window_id, pid, codex, sender=None):
        if sender != self.popup_guard.bus.get_name_owner("org.kde.KWin"):
            return
        window = (str(window_id), int(pid), bool(codex)) if window_id and pid > 0 else None
        if self.focus_window != window:
            self.paste_focus_epoch += 1
            self.focus_window = window
            self._symbol_target(self.chord._state() if self.visible else {})
            self.update_codex_panel_limit(0)
            self.preview_baseline = None
            if not self.ready and self.verified_pin is not None:
                # A temporary route through Steam's OSK belongs to one editor.
                self.stop_input()
            else:
                self.cancel_erase()

    @dbus.service.signal(INTERFACE, signature="")
    def CodexPanelLimitChanged(self):
        """Refresh the desktop keyboard's layout for the focused app."""

    def update_codex_panel_limit(self, height):
        if height != self.codex_panel_limit:
            self.codex_panel_limit = height
            self.CodexPanelLimitChanged()

    @dbus.service.method(INTERFACE, in_signature="si", out_signature="", sender_keyword="sender")
    def SetCodexPanelLimit(self, window_id, height, sender=None):
        if sender != self.popup_guard.bus.get_name_owner("org.kde.KWin"):
            return
        if self.focus_window and self.focus_window[0] == window_id and self.focus_window[2]:
            value = int(height)
            self.update_codex_panel_limit(value if 150 <= value <= 4096 else 0)

    @dbus.service.method(INTERFACE, in_signature="", out_signature="i")
    def CodexPanelLimit(self):
        return self.codex_panel_limit if self.popup_guard.active and not (self.locked or self.in_game) else 0

    @dbus.service.method(INTERFACE, in_signature="ib", out_signature="b", async_callbacks=("reply", "error"))
    def ConfirmEmpty(self, serial, paragraph_marker, reply, error):
        window = self.focus_window
        if not window or not self.popup_guard.active or not self.current_erase(serial):
            reply(False)
            return
        epoch = self.panel_epoch

        def finish(empty):
            reply(bool(empty and self.popup_guard.active and window == self.focus_window
                       and epoch == self.panel_epoch and self.current_erase(serial)))
            return False

        check_empty_async(window[1], bool(window[2] and paragraph_marker), finish)

    @dbus.service.method(INTERFACE, in_signature="i", out_signature="")
    def CloseOnEmpty(self, serial):
        if not self.current_erase(serial):
            return
        self.erase_serial = None
        self.chord._request(False)

    @dbus.service.method(INTERFACE, in_signature="iii", out_signature="")
    def Feedback(self, serial, clicked, hovered):
        # Confirm only the edges that this layout actually resolved to enabled keys.
        # Drop duplicate or late replies, especially across a hide or layout switch.
        frame = self.recent_frames.pop(int(serial), None)
        if not frame or not self.can_route() or not self.visible or self.locked or self.in_game:
            return
        age = time.monotonic() - frame.time
        if age > .3:
            return
        click = clicked & frame.pressed
        hover = hovered & frame.touches & ~frame.held
        preload = (hovered >> 2) & frame.preload
        sampling = any(click & (1 << side) and sample is frame
                       for side, sample in enumerate(self.force_samples))
        if not sampling or age >= PRESS_SAMPLE_SECONDS:
            self.feedback.play(self.fd, click, hover, preload, frame.force)
            return
        # At the digital edge a gentle and a firm squeeze can both read the
        # same threshold. Allow two more 250 Hz samples before confirming
        # the accepted key. Each press owns its peak, even across rapid taps.
        self.feedback.play(self.fd, 0, hover, preload, frame.force)
        def confirm():
            self.click_timers.discard(timer)
            if self.can_route() and self.visible and not self.locked and not self.in_game:
                self.feedback.play(self.fd, click, 0, 0, frame.force)
            return GLib.SOURCE_REMOVE
        timer = GLib.timeout_add(max(1, math.ceil((PRESS_SAMPLE_SECONDS - age) * 1000)), confirm)
        self.click_timers.add(timer)

    def cancel_erase(self):
        # A released X may still be checking whether the editor is empty.
        if self.erase_serial is not None or self.last_down:
            self.CancelRepeat()
        self.erase_serial = None
        self.desktop_erase_until = 0.0

    def stop_input(self):
        if self.native_symbols is not None and self.native_symbols.lease:
            self.native_symbols.restore()
        self.cancel_erase()
        if self.last_frame is not None:
            self.Frame(0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        self.last_frame = self.last_down = None
        self.preview_baseline = None
        self.recent_frames.clear()
        self.symbol_holds = {}
        self.force_samples = [None, None]
        for timer in self.click_timers:
            GLib.source_remove(timer)
        self.click_timers.clear()
        self.ready = False
        self.verified_pin = None
        self.route_until = 0.0

    def can_route(self):
        return self.ready or time.monotonic() < self.route_until

    def acquiring_from_desktop(self):
        # KWin can show the panel before the first profile activation finishes.
        # A fresh X in this interval still belongs to the verified desktop
        # keyboard binding or to the very helper being acquired.
        if (self.job is None and not self.profile_waiting) or not self.steam_pid:
            return False
        try:
            index, _ = mapping.desktop_source()
            return (self.steam_pid == mapping.steam_pid() and not mapping.running_game()
                    and (mapping.active_app(index) == mapping.DESKTOP or
                         mapping.valid({"index": index, "pid": self.steam_pid})))
        except (OSError, RuntimeError, ValueError):
            return False

    def recovery_editor(self, state=None):
        if state is None:
            state = self.chord._state()
        return all(state.get(k) for k in ("visible", "active", "available", "mode",
                                           "activeClientSupportsTextInput"))

    def reopen_browser_field(self):
        # The browser observer verifies the same field and a fresh pointer
        # return. Recheck the desktop session just before activating KWin.
        # A crossing while the old profile is releasing (e.g. an external
        # mouse moved just after B) must not instantly recapture the pads.
        if (self.locked or self.in_game or self.fd is None or self.visible or
                self.job is not None or mapping.STATE.exists() or
                self.chord.b or not self.chord.enabled):
            return False
        self.chord.poll_desktop_actions()
        try:
            if self.chord.client_ui or mapping.running_game():
                return False
        except OSError:
            return False
        state = self.chord._state()
        required = ("available", "mode", "activeClientSupportsTextInput")
        if state.get("visible") or not all(state.get(key) for key in required):
            return False
        self.chord._request(True)
        return True

    def editor_changed(self):
        self.paste_focus_epoch += 1
        state = self.chord._state() if self.visible else {}
        self._symbol_target(state)
        self.preview_baseline = None
        if self.visible and not self.recovery_editor(state):
            self.PersonalChanged()
            self.cancel_erase()
            if not self.ready and self.verified_pin:
                self.stop_input()

    def close_device(self):
        self.update_codex_panel_limit(0)
        self.field_return.cancel()
        self.panel_epoch += 1
        self.popup_guard.set_enabled(False)
        self.report_reader = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.chord.reset()
        self.last_report_at = None
        self.stop_input()

    def read_reports(self, fd, condition):
        try:
            if condition & (GLib.IO_HUP | GLib.IO_ERR):
                raise OSError("Deck disconnected")
            # Read each HID packet once, without buffering or taking ownership
            # of the descriptor used for haptics. An empty queue returns None.
            if self.report_reader is None or self.report_reader.fileno() != fd:
                self.report_reader = io.FileIO(fd, "rb", closefd=False)
            read = self.report_reader.read
            for _ in range(64):
                report = read(64)
                if report is None:
                    break
                if not report:
                    raise OSError("Deck disconnected")
                if len(report) != 64 or report[:4] != b"\x01\x00\x09\x40":
                    continue
                self.last_report_at = time.clock_gettime(time.CLOCK_BOOTTIME)
                if self.locked or self.in_game:
                    continue
                x_down = bool(report[8] & 0x40)
                guide_down = bool(report[9] & 0x20)
                b_down = bool(report[8] & 0x20)
                dismiss_was_held = self.chord.dismiss_b_held
                erase_edge = self.chord.update(guide_down, x_down, b_down, panel_visible=self.visible)
                if self.chord.dismiss_b_held:
                    if not dismiss_was_held:
                        self.stop_input()
                        self.field_return.arm()
                    continue
                if dismiss_was_held:
                    self.sync_profile()
                    continue
                if self.chord.client_ui:
                    if self.update_input_owner():
                        self.visibility()
                    continue
                # Always process shortcuts and releases above, even while hidden.
                # No pad preview, timer or profile lookup is needed until KWin
                # shows the panel. Clear any old press before a new baseline.
                if not self.visible:
                    self.cancel_erase()
                    self.last_down = self.preview_baseline = None
                    continue
                held_erase = self.erase_serial is not None and self.erase_release_deadline == float("inf")
                if held_erase and guide_down:
                    self.cancel_erase()
                elif held_erase and not x_down:
                    # Codex can publish its empty-paragraph state after key-up.
                    self.erase_release_deadline = time.monotonic() + .4
                closing = (self.chord.stage or self.chord.armed) and not self.chord.want_open
                route_pads = self.can_route()
                if erase_edge:
                    self.erase_serial = None  # Supersede any delayed reply from the previous tap.
                    self.desktop_erase_until = 0.0
                    if not route_pads and self.visible and not closing and self.acquiring_from_desktop():
                        self.desktop_erase_until = time.monotonic() + OSK_INPUT_SECONDS
                # Plasma can be visible while Steam is still handing the pads
                # over. Show fresh contacts immediately, but never queue a
                # click or release a gesture from an earlier verified pin.
                preview = (not route_pads and time.monotonic() >= self.desktop_erase_until)
                if not preview:
                    self.preview_baseline = None
                if closing or preview:
                    self.cancel_erase()
                    self.last_down = None
                    if closing or not self.profile_waiting or self.verified_pin is not None:
                        self.preview_baseline = None
                        continue
                    # Each side can establish its own release baseline. A
                    # previous down bit only suppresses a held control until
                    # release, never generates a click or starts a hold.
                    triggers = trigger_mask(report, 3)
                    switches = (report[10] >> 1) & 3
                    contacts = (report[10] >> 3) & 3
                    now = time.monotonic()
                    if not self.preview_baseline or now - self.preview_baseline[0] > PREVIEW_RELEASE_SECONDS:
                        self.pressure = (PadPressure(self.thresholds), PadPressure(self.thresholds))
                    loads = 0
                    for side, force in enumerate(struct.unpack_from("<HH", report, 56)):
                        bit = 1 << side
                        if self.pressure[side].update(contacts & bit, force, (0, 0), True,
                                                      triggers & bit, switches & bit):
                            loads |= bit
                    self.preview_baseline = (now, loads, triggers, loads)
                touches = ((report[10] >> 3) & 3) if route_pads or preview else 0
                if preview and not touches and (self.last_frame is None or not self.last_frame[4]):
                    continue
                clicks = ((report[10] >> 1) & 3) if route_pads else 0
                previous = self.last_down
                prior_triggers = self.held_triggers if previous is not None else 3
                self.held_triggers = trigger_mask(report, prior_triggers) if route_pads else 0
                # A trigger, pressure and a switch share one press cycle per side;
                # only the actual trigger state controls its analog hysteresis.
                # Losing capacitive contact for one report is not a release
                # of a physical click. Only a touched pad can select a key.
                coords = struct.unpack_from("<hhhh", report, 16)
                raw_force = struct.unpack_from("<HH", report, 56) if route_pads else (0, 0)
                down = 0
                hold_grace = 0
                if route_pads:
                    if previous is None:
                        self.pressure = (PadPressure(self.thresholds), PadPressure(self.thresholds))
                    for side, pad in enumerate(self.pressure):
                        bit = 1 << side
                        point = coords[side * 2:side * 2 + 2]
                        if pad.update(touches & bit, raw_force[side], point, previous is None,
                                      self.held_triggers & bit, clicks & bit):
                            down |= bit
                            if self.last_frame and self.last_frame[5] & bit and pad.holds_through_dropout(raw_force[side]):
                                hold_grace |= bit
                self.last_down = down
                press = (down & ~previous) & touches if previous is not None else 0
                if x_down and not guide_down and not preview:
                    if erase_edge and self.recovery_editor():
                        press |= ERASE_BUTTON
                    if press & ERASE_BUTTON or held_erase:
                        down |= ERASE_BUTTON
                        self.last_down = down
                if press and not self.ready and not self.recovery_editor():
                    self.stop_input()
                    continue
                # A brief detent marks the start of pressure. Only a confirmed
                # selection earns the stronger click.
                prior_load = self.preloaded if previous is not None else 0
                self.preloaded = preload_mask(raw_force, touches, down, prior_load, self.thresholds)
                preload = self.preloaded & ~prior_load & ~down if previous is not None else 0
                force = tuple(display_force(value, self.thresholds) if touches & (1 << side) else 0
                              for side, value in enumerate(raw_force))
                held = down & (touches | hold_grace | ERASE_BUTTON)
                frame = (*coords, touches, held, *force) if touches or held else (0,) * 8
                now = time.monotonic()
                for side, sample in enumerate(self.force_samples):
                    if sample is None:
                        continue
                    bit = 1 << side
                    if not down & touches & bit or press & bit or now - sample.time > PRESS_SAMPLE_SECONDS:
                        self.force_samples[side] = None
                    else:
                        sample.force[side] = max(sample.force[side], raw_force[side])
                elapsed = now - self.last_send
                # A language or symbols switch replaces the QML layout under
                # stationary fingers. Refresh the preview without another click.
                # Send every release, including a rapid lift/re-touch of the
                # same key. Rate-limit only movement and visual pressure.
                state_changed = self.last_frame is None or frame[4:6] != self.last_frame[4:6]
                if press or preload or state_changed or (frame != self.last_frame and elapsed >= 1 / 60) or ((touches or down & ERASE_BUTTON) and elapsed >= .1):
                    self.frame_serial = self.frame_serial % 0x3fffffff + 1
                    serial = self.frame_serial
                    if press & ERASE_BUTTON:
                        self.erase_serial = serial
                        self.erase_release_deadline = float("inf")
                    self.recent_frames.pop(serial - 48, None)
                    if serial == 1:
                        self.recent_frames.clear()
                    info = InputFrame(now, touches, press, down, preload, list(raw_force))
                    if route_pads:
                        self.recent_frames[serial] = info
                    for side in (0, 1):
                        if press & (1 << side) and (clicks & (1 << side) or raw_force[side] >= self.thresholds.press):
                            self.force_samples[side] = info
                    mask = press | (preload << 2)
                    if press & 3 and (self.symbol_xid or self.key_only) and self.ready:
                        # Bit 5 tells this specific hold to use the guarded
                        # key-only route. Ordinary taps still use Plasma.
                        mask |= 32
                        for bit in (1, 2):
                            if press & bit:
                                self.symbol_holds[bit] = (serial, (self.panel_epoch, self.paste_focus_epoch),
                                                          self.symbol_xid, self.focus_window)
                    self.Frame(*frame[:5], mask, *frame[5:], serial)
                    self.last_send, self.last_frame = now, frame
        except OSError:
            self.close_device()
            self.watch = 0
            self.sync_profile()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def lock_changed(self, locked):
        self.panel_epoch += 1
        self.locked = bool(locked)
        self.PersonalChanged()
        if self.locked:
            self.update_codex_panel_limit(0)
            self.field_return.cancel()
            self.popup_guard.set_enabled(False)
        self.chord.reset()
        self.sync_profile()

    def visibility(self):
        was_visible = self.visible
        try:
            state = self.props.GetAll(VK, timeout=.4)
            self.visible = bool(state.get("visible"))
        except dbus.DBusException:
            state = {}
            self.visible = False
        if self.visible != was_visible:
            self._symbol_target(state)
        if self.visible and not was_visible:
            self.thresholds = configured_pressure()
            self.preview_baseline = None
            self.field_return.cancel()
            self.profile_open_after = time.monotonic() + PROFILE_SETTLE_SECONDS
            self.retry = 0.0
            self.enter_error = ""
        if self.visible != was_visible:
            self.panel_epoch += 1
            self.PersonalChanged()
        if self.visible and self.chord.client_ui and not self.locked:
            # A preceding KWin activation can finish after Steam took focus.
            try:
                self.chord._hide_panel()
            except dbus.DBusException:
                pass
        self.popup_guard.set_enabled(bool(self.chord.enabled and self.fd is not None
                                         and not self.locked and not self.in_game
                                         and state.get("available") and state.get("mode")))
        if not (self.locked or self.in_game):
            self.chord.reconcile(self.visible)
        self.sync_profile()

    def _read_pin(self):
        pin = json.loads(mapping.STATE.read_text())
        if (not isinstance(pin, dict) or type(pin.get("pid")) is not int
                or pin["pid"] != self.steam_pid or type(pin.get("index")) is not int
                or pin["index"] < 0):
            raise ValueError("Invalid Steam controller profile state")
        return pin

    def _enter_result(self, error, after_osk):
        if error and error != self.enter_error:
            log.info("%s", error)
        delay = .12 if not self.enter_error or after_osk else 1
        self.retry = time.monotonic() + delay if error else 0.0
        self.enter_error = error

    def sync_profile(self):
        wanted = self.visible and self.fd is not None and not self.locked and not self.in_game
        # Keep the 45 ms poll active through the retry deadline. Otherwise
        # a failed pin can wait up to another 900 ms for maintenance().
        self.profile_waiting = wanted and not self.ready
        if not wanted:
            self.stop_input()
        # Rebinding a still-held B to the desktop Escape/Backspace could send
        # it to the browser. Release the helper on key-up; a silent or detached
        # HID must not strand the mouse in the helper profile.
        if self.job is not None or (self.chord.dismiss_b_held and
                                    time.monotonic() - self.chord.last_dismiss_report < .4):
            return
        if wanted and not self.ready:
            now = time.monotonic()
            if now < self.retry or (self.chord.stage and not self.chord.want_open):
                return
            stamp = self.chord.last_desktop_osk
            # HID can open Plasma first; Steam may then briefly take profile
            # 769 for its own keyboard. Wait a single poll for its opening,
            # then proceed as soon as it closes. Bound a lost close event.
            acquire_after = self.profile_open_after
            if stamp is not None and self.chord.stock_open:
                acquire_after = max(acquire_after, stamp + PROFILE_OSK_GRACE_SECONDS)
            if now < acquire_after:
                return
            if stamp and now - stamp <= 4:
                action = ["enter-after-osk", str(stamp)]
            else:
                action = ["enter"]
        elif not wanted and (mapping.STATE.exists() or self.mouse_profile_stranded()):
            action = ["leave"]
        else:
            return
        entering = action[0].startswith("enter")
        try:
            p = subprocess.Popen([sys.executable, mapping.__file__, *action],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace")
        except OSError as error:
            # An uncaught exception drops the GLib poll source permanently.
            if entering:
                self._enter_result(str(error), action[0] == "enter-after-osk")
            else:
                log.warning("Steam profile release could not start: %s", error)
            return
        self.job = p
        epoch = self.panel_epoch
        def complete():
            if p.poll() is None:
                return GLib.SOURCE_CONTINUE
            error = p.communicate()[1].strip()
            if p.returncode and not error:
                error = f"Steam profile helper exited with status {p.returncode}"
            # GLib can dispatch this timer before the HID watch in the same
            # iteration. Consume already queued reports under the old routing
            # policy, so even a complete tap cannot leak across acquisition.
            if (entering and not p.returncode and self.watch and self.fd is not None
                    and self.panel_epoch == epoch and self.visible and not self.can_route()):
                watch = self.watch
                if self.read_reports(self.fd, GLib.IO_IN) == GLib.SOURCE_REMOVE:
                    GLib.source_remove(watch)
            self.job = None
            if entering:
                continuing = self.can_route()
                pin = None
                if (p.returncode == 0 and self.visible and not self.locked and not self.in_game
                        and self.fd is not None and self.panel_epoch == epoch and not self.chord.dismiss_b_held):
                    try:
                        # The worker verified the layout before exiting. Steam
                        # can select another profile before this callback runs.
                        current = self._read_pin()
                        if (self.verified_pin is None or current == self.verified_pin) and mapping.valid(current):
                            pin = current
                    except (OSError, ValueError, RuntimeError):
                        pass
                    if pin is None:
                        error = "Steam profile changed before keyboard input was ready"
                        self.stop_input()
                self.ready = pin is not None
                if self.ready:
                    self.verified_pin = pin
                    self.route_until = 0.0
                if self.panel_epoch == epoch:
                    self.profile_waiting = self.visible and not self.ready and not self.locked and not self.in_game
                    self._enter_result(error, action[0] == "enter-after-osk")
                if self.ready and not continuing:
                    now = time.monotonic()
                    baseline, self.preview_baseline = self.preview_baseline, None
                    self.last_down = self.last_frame = None
                    self.held_triggers = self.preloaded = 0
                    if baseline and 0 <= now - baseline[0] <= PREVIEW_RELEASE_SECONDS:
                        self.last_down, self.held_triggers, self.preloaded = baseline[1:]
                    self.feedback.begin()
                    opened = self.profile_open_after - PROFILE_SETTLE_SECONDS
                    log.info("Deck input active for Plasma Keyboard (%.0f ms after show)", (now - opened) * 1000)
            elif error:
                log.warning("Steam profile release failed: %s", error)
            # Attach, detach, or a quick hide/show can overtake a Steam
            # profile operation. Apply the latest request on completion.
            # An enter that failed can still have selected its helper before
            # losing the panel; don't wait for the next maintenance tick.
            if (p.returncode == 0 or entering) and (
                    self.panel_epoch != epoch or not self.visible or self.locked):
                self.sync_profile()
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(12, complete)

    def mouse_profile_stranded(self):
        now = time.monotonic()
        if self.visible or self.locked or self.in_game or self.fd is None or self.chord.stage or now < self.next_mouse_check:
            return False
        self.next_mouse_check = now + .8
        return mapping.orphaned_index() is not None

    def poll_desktop_actions(self):
        self.chord.poll_desktop_actions(not (self.locked or self.game_running))
        if self.update_input_owner():
            self.visibility()
        stamp = self.chord.last_desktop_osk
        if self.visible and not self.locked and not self.in_game:
            recent_osk = stamp and time.monotonic() - stamp < 1.5
            if recent_osk:
                self.validate_profile()
            if self.profile_waiting or recent_osk:
                self.sync_profile()
        return GLib.SOURCE_CONTINUE

    def validate_profile(self):
        if not (self.ready or self.verified_pin):
            return
        try:
            pin = self._read_pin()
            if mapping.valid(pin):
                if self.verified_pin is not None and self.verified_pin != pin:
                    self.stop_input()
                    return
                self.ready = True
                self.route_until = 0.0
                self.verified_pin = pin
                return
            # Reacquire Steam Input independently. A desktop OSK briefly takes
            # controller profile 769 even when KWin keeps the same editor and
            # Plasma panel active. Route *live* edges only during that handoff.
            stamp = self.chord.last_desktop_osk
            now = time.monotonic()
            if (self.visible and not self.locked and not self.in_game and self.verified_pin == pin
                    and self.steam_pid == pin["pid"] == mapping.steam_pid()
                    and not mapping.running_game() and mapping.active_app(pin["index"]) == mapping.STEAM_UI
                    and mapping.selected_path(pin["index"], mapping.KEYBOARD) == mapping.TEMPLATE.resolve()):
                self.ready = False
                if (stamp is not None and 0 <= now - stamp < OSK_INPUT_SECONDS
                        and self.recovery_editor() and (self.chord.stock_open
                             or mapping.osk_displaced(pin["index"], stamp, True))):
                    self.route_until = stamp + OSK_INPUT_SECONDS
                    return
                # The focus notification can precede the OSK log by one poll.
                # Keep the verified ownership evidence, but allow no input.
                if now < self.chord.echo_until:
                    self.route_until = 0.0
                    return
        except (OSError, ValueError, KeyError, RuntimeError):
            pass
        self.stop_input()

    def update_input_owner(self):
        # Fullscreen Steam in KDE uses its own controller configuration just
        # as a game does, even when RunningAppID in the registry is zero.
        native = self.game_running or self.chord.client_ui
        if native == self.in_game:
            return False
        self.in_game = native
        self.panel_epoch += 1
        self.PersonalChanged()
        if native:
            self.update_codex_panel_limit(0)
            self.field_return.cancel()
            self.chord.reset()
            self.stop_input()
            self.popup_guard.set_enabled(False)
        return True

    def maintenance(self):
        pid = mapping.steam_pid()
        try:
            self.game_running = bool(pid) and mapping.running_game()
        except OSError:
            self.game_running = True
        self.update_input_owner()
        # Suspend can leave a valid descriptor without any more reports or
        # hangup event. Reopen our own handle only. Do not reset the device.
        silent = (self.last_report_at is not None and
                  time.clock_gettime(time.CLOCK_BOOTTIME) - self.last_report_at > HID_SILENCE_SECONDS)
        if self.fd is not None and (pid != self.steam_pid or self.locked or silent):
            if silent and not self.locked and pid == self.steam_pid:
                log.info("Controller reports paused, reopening the Decktil input stream")
            if self.watch:
                GLib.source_remove(self.watch)
                self.watch = 0
            self.close_device()
        self.steam_pid = pid
        if pid and self.fd is None and not self.locked:
            try:
                path = deck_device()
                if path:
                    flags = os.O_NONBLOCK | os.O_CLOEXEC
                    try:
                        self.fd = os.open(path, os.O_RDWR | flags)
                    except PermissionError:
                        self.fd = os.open(path, os.O_RDONLY | flags)
                    self.last_report_at = time.clock_gettime(time.CLOCK_BOOTTIME)
                    self.watch = GLib.io_add_watch(self.fd, GLib.PRIORITY_DEFAULT,
                                                   GLib.IO_IN | GLib.IO_ERR | GLib.IO_HUP,
                                                   self.read_reports)
            except OSError:
                pass
        self.validate_profile()
        self.visibility()
        return GLib.SOURCE_CONTINUE


def main():
    if os.environ.get("XDG_SESSION_TYPE") != "wayland" or "KDE" not in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":"):
        return
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    DBusGMainLoop(set_as_default=True)
    loop = GLib.MainLoop()
    bridge = Bridge(dbus.SessionBus())
    def stop():
        loop.quit()
        return GLib.SOURCE_REMOVE
    GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, stop)
    try:
        loop.run()
    finally:
        bridge.close_device()
        bridge.field_return.close()
        if bridge.job:
            bridge.job.wait(timeout=8)


if __name__ == "__main__":
    main()
