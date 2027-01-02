"""Read-only trackpad checks and explicit SteamOS controller recovery."""
from contextlib import closing
import os
from pathlib import Path
import select
import struct
import subprocess
import time


USB = Path("/sys/bus/usb/devices")
DMI = Path("/sys/class/dmi/id")
TOOLS = Path("/usr/share/jupiter_controller_fw_updater")
DEV = Path("/dev")
RESET_COMMANDS = {
    1: ("d21bootloader16.py", "reset"),
    2: ("d20bootloader.py", "reset", "--primary"),
    3: ("d20bootloader.py", "reset", "--primary"),
}


class RecoveryError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _attribute(path):
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return ""


def _controller():
    if (_attribute(DMI / "sys_vendor") != "Valve"
            or _attribute(DMI / "product_name") not in {"Jupiter", "Galileo"}):
        raise RecoveryError("unsupported")
    devices = []
    for usb in USB.iterdir():
        if _attribute(usb / "idVendor") != "28de":
            continue
        product = _attribute(usb / "idProduct")
        if product == "1004":  # The vendor tools share this bootloader ID.
            raise RecoveryError("busy")
        if product == "1205":
            devices.append(usb)
    if not devices:
        raise RecoveryError("not_found")
    if len(devices) != 1:  # The vendor reset tool chooses its own device by VID/PID.
        raise RecoveryError("ambiguous")
    usb = devices[0]
    removable = _attribute(usb / "removable")
    if removable != "fixed":
        if removable not in ("", "unknown") or _attribute(usb / "port/connect_type") != "hardwired":
            raise RecoveryError("unsupported")
    return usb


def _input_node(usb):
    # Interface 02 is the vendor input stream. Other interfaces emulate a mouse or keyboard.
    nodes = list(usb.glob("*:*.2/0003:28DE:1205.*/hidraw/hidraw*"))
    return DEV / nodes[0].name if len(nodes) == 1 else None


def _wait_for_reports(usb, old_number):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        number = _attribute(usb / "devnum")
        if number and number != old_number and _attribute(usb / "idProduct") == "1205":
            node = _input_node(usb)
            if node:
                try:
                    with os.fdopen(os.open(node, os.O_RDONLY | os.O_NONBLOCK), "rb", buffering=0) as stream:
                        while time.monotonic() < deadline:
                            if not select.select([stream], [], [], .2)[0]:
                                break
                            report = stream.read(64)
                            if not report:
                                break
                            if len(report) == 64 and report[:4] == b"\x01\x00\x09\x40":
                                return
                except OSError:
                    # USB enumeration can precede the hidraw node and its seat ACL.
                    pass
        time.sleep(.1)
    raise RecoveryError("not_returned")


class TouchProbe:
    """Summarize a short read-only check without retaining positions or buttons."""
    def __init__(self):
        self.previous = None
        self.seen = 0
        self.always_down = self.stick_touch = self.stick_deflected = 3
        self.first_at = self.last_at = self.sequence = None
        self.gap = False

    def observe(self, report):
        if len(report) != 64 or report[:4] != b"\x01\x00\x09\x40":
            return
        now = time.monotonic()
        sequence = struct.unpack_from("<I", report, 4)[0]
        if self.sequence is None:
            self.first_at = now
        elif sequence != (self.sequence + 1) & 0xffffffff or now - self.last_at > .25:
            self.gap = True
        self.sequence, self.last_at = sequence, now
        contacts = (report[10] >> 3) & 3
        if self.previous is not None:
            self.seen |= contacts & ~self.previous
        self.previous = contacts
        self.always_down &= contacts
        # The Deck reports capacitive joystick contact separately from axes.
        # A half-scale deflection is descriptive, not a guessed Steam dead zone.
        self.stick_touch &= report[13] >> 6
        for side in (0, 1):
            x, y = struct.unpack_from("<hh", report, 48 + 4 * side)
            if x*x + y*y < 16384**2:
                self.stick_deflected &= ~(1 << side)

    def result(self):
        result = {"reports": self.previous is not None, "left": bool(self.seen & 1),
                  "right": bool(self.seen & 2)}
        if self.previous is None or self.seen == 3:
            return result
        if self.gap:
            result["interrupted"] = True
        elif self.last_at - self.first_at >= 2:
            for bit, side in ((1, "left"), (2, "right")):
                if self.seen & bit:
                    continue
                if self.always_down & bit:
                    result[side + "_hint"] = "held"
                elif self.stick_touch & bit:
                    result[side + "_hint"] = "stick_touch"
                elif self.stick_deflected & bit:
                    result[side + "_hint"] = "stick_deflected"
                else:
                    result[side + "_hint"] = "no_contact"
        return result


def _open_probe():
    node = _input_node(_controller())
    if not node:
        raise RecoveryError("not_found")
    # hidraw queues reports independently for each open descriptor.
    return os.fdopen(os.open(node, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC),
                     "rb", buffering=0)


def probe_trackpads(allowed, duration=6.0):
    """Read a separate hidraw descriptor; no Steam input, resets, or device writes."""
    if not allowed():
        raise RecoveryError("probe_context")
    try:
        probe = TouchProbe()
        with _open_probe() as stream:
            deadline = time.monotonic() + duration
            next_check = 0.0
            while probe.seen != 3:
                now = time.monotonic()
                if now >= deadline:
                    break
                if now >= next_check:
                    if not allowed():
                        raise RecoveryError("probe_context")
                    now = time.monotonic()
                    next_check = now + .25
                    if now >= deadline:
                        break
                if not select.select([stream], [], [], min(deadline - now, next_check - now))[0]:
                    continue
                try:
                    report = stream.read(64)
                except BlockingIOError:
                    continue
                if report is None:  # Another report is not yet available.
                    continue
                if not report:
                    raise RecoveryError("probe_disconnected")
                probe.observe(report)
        if not allowed():
            raise RecoveryError("probe_context")
        return probe.result()
    except PermissionError:
        raise RecoveryError("permission") from None
    except OSError:
        raise RecoveryError("probe_disconnected") from None


def pressure_samples(on_sample, stopped):
    """Publish only touch-gated peaks for 15 seconds on the manager's worker."""
    if stopped.is_set():
        return
    try:
        import dbus
        from setup import desktop_session
        from src import profile as steam
    except (ImportError, OSError, ValueError, KeyError, TypeError, RuntimeError):
        raise RecoveryError("probe_context") from None
    if os.geteuid() == 0 or not desktop_session():
        raise RecoveryError("probe_context")
    try:
        with closing(dbus.SessionBus(private=True)) as bus:
            screen = bus.get_object("org.freedesktop.ScreenSaver", "/ScreenSaver", introspect=False)

            def check_context():
                try:
                    if (screen.GetActive(dbus_interface="org.freedesktop.ScreenSaver", timeout=.25)
                            or (steam.steam_pid() and steam.running_game())):
                        raise RecoveryError("probe_context")
                except (OSError, ValueError, dbus.DBusException):
                    raise RecoveryError("probe_context") from None

            check_context()
            if not stopped.is_set():
                _stream_pressure(on_sample, stopped, check_context)
    except (dbus.DBusException, OSError):
        raise RecoveryError("probe_context") from None


def _stream_pressure(on_sample, stopped, check_context):
    interval = 1 / 25
    try:
        with _open_probe() as stream:
            now = time.monotonic()
            deadline, next_sample = now + 15, now + interval
            left = right = 0
            while not stopped.is_set():
                now = time.monotonic()
                if now >= deadline:
                    break
                if now >= next_sample:
                    # Fail closed before showing any measurements after a lock
                    # or game launch. Never burst to catch up after a delay.
                    check_context()
                    if stopped.is_set() or time.monotonic() >= deadline:
                        break
                    on_sample(left, right)
                    left = right = 0
                    next_sample = time.monotonic() + interval
                    continue
                if not select.select([stream], [], [], min(next_sample, deadline) - now)[0]:
                    continue
                try:
                    report = stream.read(64)
                except BlockingIOError:
                    continue
                if report is None:
                    continue
                if not report:
                    raise RecoveryError("probe_disconnected")
                if len(report) == 64 and report[:4] == b"\x01\x00\x09\x40":
                    if report[10] & 0x08:
                        left = max(left, struct.unpack_from("<H", report, 56)[0])
                    if report[10] & 0x10:
                        right = max(right, struct.unpack_from("<H", report, 58)[0])
    except PermissionError:
        raise RecoveryError("permission") from None
    except OSError:
        raise RecoveryError("probe_disconnected") from None


def reset_trackpads():
    """Return once the restarted controller sends input; raise RecoveryError otherwise."""
    try:
        usb = _controller()
        old_number = _attribute(usb / "devnum")
        if not old_number:
            raise RecoveryError("not_found")
        try:
            kind = int(_attribute(usb / "bcdDevice"), 16) >> 8
            name, *args = RESET_COMMANDS[kind]
        except (ValueError, KeyError):
            raise RecoveryError("unsupported") from None
        tool = TOOLS / name
        if not tool.is_file() or not os.access(tool, os.X_OK):
            raise RecoveryError("tool_missing")
        node = _input_node(usb)
        if not node:
            raise RecoveryError("not_found")
        if not os.access(node, os.R_OK | os.W_OK):
            raise RecoveryError("permission")
        # SteamOS runs its firmware updater as a system oneshot. A missing unit
        # also reports inactive, which is fine on installations without the unit.
        state = subprocess.run(
            ["/usr/bin/systemctl", "--system", "show", "--property=ActiveState", "--value",
             "jupiter-controller-update.service"],
            capture_output=True, timeout=4, check=True)
        if state.stdout.strip() not in (b"inactive", b"failed"):
            raise RecoveryError("busy")
        # Use the packaged tool and its default USB IDs, independent of the
        # caller's PATH, Python environment and development hardware overrides.
        result = subprocess.run([tool, *args], capture_output=True, timeout=35,
                                env={"PATH": "/usr/bin", "LANG": "C.UTF-8"})
        # Some revisions of the older Valve script print ERROR with status 0.
        if result.returncode or b"SUCCESS" not in result.stdout.splitlines():
            raise RecoveryError("reset_failed")
        _wait_for_reports(usb, old_number)
    except PermissionError:
        raise RecoveryError("permission") from None
    except (OSError, subprocess.SubprocessError):
        raise RecoveryError("reset_failed") from None
