import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import controller_recovery as recovery


def frame(contacts, sequence=0):
    data = bytearray(b"\x01\x00\x09\x40" + bytes(60))
    struct.pack_into("<I", data, 4, sequence)
    data[10] = contacts << 3
    return bytes(data)


class TouchProbeTests(unittest.TestCase):
    def test_non_touch_buttons_and_already_held_pad_are_not_new_touches(self):
        probe = recovery.TouchProbe()
        self.assertEqual(probe.result(), {"reports": False, "left": False, "right": False})
        probe.observe(bytes(64))
        probe.observe(frame(1, 0xffffffff))
        probe.observe(frame(1))
        probe.observe(frame(3)[:-1])
        click_without_right_touch = bytearray(frame(1, 1))
        click_without_right_touch[10] |= 4
        probe.observe(click_without_right_touch)
        self.assertEqual(probe.result(), {"reports": True, "left": False, "right": False})
        probe.observe(frame(3, 2))
        self.assertEqual(probe.result(), {"reports": True, "left": False, "right": True})
        probe.observe(frame(2, 3))
        probe.observe(frame(3, 4))
        self.assertEqual(probe.result(), {"reports": True, "left": True, "right": True})

    def check_stream(self, *, missing=1, held=False, stick=0, tilt=0, lift=None,
                     drop=None, frames=1501):
        probe = recovery.TouchProbe()
        with patch.object(recovery.time, "monotonic") as clock:
            for i in range(frames):
                if i == drop:
                    continue
                clock.return_value = i / 250
                contacts = (missing if held else 0) | (3 ^ missing if i > 10 else 0)
                packet = bytearray(frame(contacts, (0xffffff80 + i) & 0xffffffff))
                if i != lift:
                    packet[13] = stick << 6
                    if tilt:
                        struct.pack_into("<h", packet, 48 if tilt == 1 else 52, -20000)
                probe.observe(packet)
        return probe.result()

    def test_continuous_same_side_stick_signal_is_a_hint_only(self):
        for bit, name in ((1, "left"), (2, "right")):
            with self.subTest(side=name):
                hint = name + "_hint"
                self.assertEqual(self.check_stream(missing=bit, stick=bit)[hint], "stick_touch")
                self.assertEqual(self.check_stream(missing=bit, tilt=bit)[hint], "stick_deflected")
                self.assertEqual(self.check_stream(missing=bit, stick=bit, held=True)[hint], "held")
                self.assertEqual(self.check_stream(missing=bit, stick=bit, lift=630)[hint], "no_contact")
                self.assertEqual(self.check_stream(missing=bit, tilt=bit, lift=640)[hint], "no_contact")
                self.assertEqual(self.check_stream(missing=bit, stick=bit ^ 3)[hint], "no_contact")

    def test_incomplete_reports_never_imply_a_held_stick(self):
        self.assertEqual(self.check_stream(stick=1, frames=100),
                         {"reports": True, "left": False, "right": True})
        self.assertEqual(self.check_stream(stick=1, drop=250),
                         {"reports": True, "left": False, "right": True, "interrupted": True})

    def test_probe_reads_contacts_from_a_readonly_fd_without_subprocesses(self):
        reader, writer = os.pipe()
        try:
            os.write(writer, frame(0) + frame(1) + frame(0) + frame(2))
            with patch.object(recovery, "_controller", return_value="internal"), \
                    patch.object(recovery, "_input_node", return_value=Path("/dev/test-hidraw")), \
                    patch.object(os, "open", return_value=reader) as opened, \
                    patch.object(subprocess, "run") as run:
                self.assertEqual(recovery.probe_trackpads(lambda: True, .15),
                                 {"reports": True, "left": True, "right": True})
            opened.assert_called_once_with(Path("/dev/test-hidraw"), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            run.assert_not_called()
        finally:
            os.close(writer)
        with self.assertRaises(OSError):
            os.fstat(reader)

    def test_disallowed_context_does_not_access_the_device(self):
        with patch.object(recovery, "_controller") as device, patch.object(os, "open") as opened:
            with self.assertRaisesRegex(recovery.RecoveryError, "^probe_context$"):
                recovery.probe_trackpads(lambda: False)
        device.assert_not_called()
        opened.assert_not_called()

    def test_empty_probe_times_out_or_context_change_discards_results(self):
        for transition in (False, True):
            with self.subTest(transition=transition):
                reader, writer = os.pipe()
                try:
                    with patch.object(recovery, "_controller"), \
                            patch.object(recovery, "_input_node", return_value=Path("/dev/test-hidraw")), \
                            patch.object(os, "open", return_value=reader):
                        if transition:
                            states = iter((True, True, False))
                            with self.assertRaisesRegex(recovery.RecoveryError, "^probe_context$"):
                                recovery.probe_trackpads(lambda: next(states), .01)
                        else:
                            self.assertEqual(recovery.probe_trackpads(lambda: True, .01),
                                             {"reports": False, "left": False, "right": False})
                finally:
                    os.close(writer)
                with self.assertRaises(OSError):
                    os.fstat(reader)


class PressureProbeTests(unittest.TestCase):
    def setUp(self):
        # Model the private bus and Steam independently of the host session.
        from src import profile as steam
        self.stopped = threading.Event()
        self.bus = Mock()
        self.screen = self.bus.get_object.return_value
        self.screen.GetActive.return_value = False
        self.dbus = SimpleNamespace(SessionBus=Mock(return_value=self.bus),
                                    DBusException=type("DBusException", (Exception,), {}))
        self.enterContext(patch.dict(sys.modules, dbus=self.dbus))
        self.enterContext(patch.dict(os.environ, XDG_SESSION_TYPE="wayland",
                                     XDG_CURRENT_DESKTOP="KDE", GAMESCOPE_WAYLAND_DISPLAY=""))
        self.enterContext(patch.object(os, "geteuid", return_value=1000))
        self.enterContext(patch.object(steam, "steam_pid", return_value=123))
        self.game = self.enterContext(patch.object(steam, "running_game", return_value=False))
        self.device = self.enterContext(patch.object(recovery, "_controller", return_value="internal"))
        self.enterContext(patch.object(recovery, "_input_node", return_value=Path("/dev/test-pad")))
        self.run_command = self.enterContext(patch.object(subprocess, "run"))
        self.clock = self.enterContext(patch.object(recovery.time, "monotonic", return_value=0.0))
        real_select = recovery.select.select

        def wait(streams, writers, errors, timeout):
            ready = real_select(streams, writers, errors, 0)
            if not ready[0]:
                self.clock.return_value += timeout
            return ready
        self.enterContext(patch.object(recovery.select, "select", side_effect=wait))

    def pipe(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        opened = self.enterContext(patch.object(os, "open", return_value=reader))
        return reader, writer, opened

    @staticmethod
    def packet(contacts, left, right):
        report = bytearray(frame(contacts))
        struct.pack_into("<HH", report, 56, left, right)
        return report

    def test_meter_reports_independent_contact_peaks_and_zeroes(self):
        reader, writer, opened = self.pipe()
        os.write(writer, self.packet(1, 900, 4500) + self.packet(2, 3000, 1050)
                 + self.packet(3, 1300, 700) + self.packet(0, 12000, 16000) + b"x" * 64)
        samples = []

        def sample(left, right):
            samples.append((left, right))
            if len(samples) == 2:
                os.write(writer, self.packet(2, 256, 788))
            elif len(samples) == 3:
                self.stopped.set()
        recovery.pressure_samples(sample, self.stopped)
        self.assertEqual(samples, [(1300, 1050), (0, 0), (0, 788)])
        opened.assert_called_once_with(Path("/dev/test-pad"), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        self.dbus.SessionBus.assert_called_once_with(private=True)
        self.bus.close.assert_called_once()
        self.run_command.assert_not_called()
        with self.assertRaises(OSError):
            os.fstat(reader)

    def test_timeout_and_rate_limit_even_with_idle_device(self):
        reader, _, _ = self.pipe()
        stamps = []
        recovery.pressure_samples(lambda *args: stamps.append(self.clock.return_value), self.stopped)
        self.assertAlmostEqual(self.clock.return_value, 15)
        self.assertTrue(370 <= len(stamps) <= 375)
        self.assertTrue(all(b - a >= .04 - 1e-9 for a, b in zip(stamps, stamps[1:])))
        with self.assertRaises(OSError):
            os.fstat(reader)

    def test_cancellation_and_unsupported_desktop_never_open_device(self):
        self.stopped.set()
        recovery.pressure_samples(Mock(), self.stopped)
        self.stopped.clear()
        for context in ({"XDG_CURRENT_DESKTOP": "other"}, {"GAMESCOPE_WAYLAND_DISPLAY": "socket"}):
            with patch.dict(os.environ, context), self.assertRaisesRegex(recovery.RecoveryError, "probe_context"):
                recovery.pressure_samples(Mock(), self.stopped)
        self.dbus.SessionBus.assert_not_called()
        self.device.assert_not_called()

    def test_lock_and_game_launch_discard_pending_samples(self):
        for guard in (self.screen.GetActive, self.game):
            reader, writer, _ = self.pipe()
            os.write(writer, self.packet(3, 1000, 1000))
            callback = Mock()
            guard.side_effect = [False, True]
            with self.assertRaisesRegex(recovery.RecoveryError, "probe_context"):
                recovery.pressure_samples(callback, self.stopped)
            guard.side_effect = None
            callback.assert_not_called()
            with self.assertRaises(OSError):
                os.fstat(reader)

    def test_unavailable_bus_and_lost_device(self):
        with patch.dict(os.environ, XDG_SESSION_TYPE="x11", DISPLAY=":test"):
            self.screen.GetActive.side_effect = self.dbus.DBusException()
            with self.assertRaisesRegex(recovery.RecoveryError, "probe_context"):
                recovery.pressure_samples(Mock(), self.stopped)
            self.device.assert_not_called()
            self.screen.GetActive.side_effect = None
            for error, code in [(PermissionError(), "permission"), (OSError(), "probe_disconnected")]:
                with patch.object(os, "open", side_effect=error), self.assertRaisesRegex(recovery.RecoveryError, code):
                    recovery.pressure_samples(Mock(), self.stopped)
            self.run_command.assert_not_called()


class ControllerRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name in ("DMI", "USB", "TOOLS", "DEV"):
            folder = root / name
            folder.mkdir()
            replacement = patch.object(recovery, name, folder)
            replacement.start()
            self.addCleanup(replacement.stop)
        (recovery.DMI / "sys_vendor").write_text("Valve\n")
        (recovery.DMI / "product_name").write_text("Galileo\n")
        self.usb = self.device("3-3", "1205")
        for attr, value in {"bcdDevice": "0300", "devnum": "2", "removable": "fixed"}.items():
            (self.usb / attr).write_text(value)
        node = self.usb / "3-3:1.2/0003:28DE:1205.0005/hidraw/hidraw3"
        node.mkdir(parents=True)
        self.raw = recovery.DEV / "hidraw3"
        self.raw.write_bytes(b"\x01\x00\x09\x40" + bytes(60))
        for name in ("d20bootloader.py", "d21bootloader16.py"):
            tool = recovery.TOOLS / name
            tool.touch()
            tool.chmod(0o755)

    def device(self, name, product):
        usb = recovery.USB / name
        usb.mkdir()
        (usb / "idVendor").write_text("28de")
        (usb / "idProduct").write_text(product)
        return usb

    def reset_case(self, command, **options):
        if command[0] == "/usr/bin/systemctl":
            return subprocess.CompletedProcess(command, 0, b"inactive\n")
        (self.usb / "devnum").write_text("4")
        return subprocess.CompletedProcess(command, 0, b"SUCCESS\n")

    def test_model_specific_reset_and_fresh_input(self):
        for version, filename, arguments in [
                ("0100", "d21bootloader16.py", ["reset"]),
                ("0200", "d20bootloader.py", ["reset", "--primary"]),
                ("0300", "d20bootloader.py", ["reset", "--primary"])]:
            with self.subTest(version=version), patch.object(subprocess, "run", side_effect=self.reset_case) as run:
                (self.usb / "devnum").write_text("2")
                (self.usb / "bcdDevice").write_text(version)
                self.assertIsNone(recovery.reset_trackpads())
                self.assertEqual(run.call_count, 2)
                args, options = run.call_args
                self.assertEqual(args[0], [recovery.TOOLS / filename, *arguments])
                self.assertEqual(options["env"], {"PATH": "/usr/bin", "LANG": "C.UTF-8"})
                self.assertGreater(options["timeout"], 0)

    def test_refuses_ambiguous_hardware_and_active_bootloader(self):
        with patch.object(subprocess, "run") as run:
            other = self.device("1-4", "1205")
            with self.assertRaisesRegex(recovery.RecoveryError, "^ambiguous$"):
                recovery.reset_trackpads()
            (other / "idProduct").write_text("1004")
            with self.assertRaisesRegex(recovery.RecoveryError, "^busy$"):
                recovery.reset_trackpads()
            (other / "idProduct").write_text("1102")
            (self.usb / "removable").write_text("removable")
            with self.assertRaisesRegex(recovery.RecoveryError, "^unsupported$"):
                recovery.reset_trackpads()
            (self.usb / "removable").write_text("unknown")
            (self.usb / "port").mkdir()
            (self.usb / "port/connect_type").write_text("hardwired")
            self.assertEqual(recovery._controller(), self.usb)
            (recovery.DMI / "sys_vendor").write_text("Other")
            with self.assertRaisesRegex(recovery.RecoveryError, "^unsupported$"):
                recovery.reset_trackpads()
            run.assert_not_called()

    def test_checks_model_permissions_and_vendor_utility(self):
        with patch.object(subprocess, "run") as run:
            (self.usb / "bcdDevice").write_text("0400")
            with self.assertRaisesRegex(recovery.RecoveryError, "^unsupported$"):
                recovery.reset_trackpads()
            (self.usb / "bcdDevice").write_text("0300")
            with patch.object(os, "access", side_effect=lambda path, mode: path != self.raw):
                with self.assertRaisesRegex(recovery.RecoveryError, "^permission$"):
                    recovery.reset_trackpads()
            (recovery.TOOLS / "d20bootloader.py").unlink()
            with self.assertRaisesRegex(recovery.RecoveryError, "^tool_missing$"):
                recovery.reset_trackpads()
            run.assert_not_called()

    def test_updater_in_progress_never_runs_reset(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"activating\n")) as run:
            with self.assertRaisesRegex(recovery.RecoveryError, "^busy$"):
                recovery.reset_trackpads()
            self.assertEqual(run.call_count, 1)

    def test_vendor_errors_and_timeout_do_not_retry_reset(self):
        idle = subprocess.CompletedProcess([], 0, b"inactive\n")
        for result in (subprocess.CompletedProcess([], 0, b"ERROR\n"),
                       subprocess.CompletedProcess([], 1, b"SUCCESS\n"),
                       subprocess.TimeoutExpired("reset", 35)):
            with self.subTest(result=result), patch.object(subprocess, "run", side_effect=[idle, result]) as run:
                with self.assertRaisesRegex(recovery.RecoveryError, "^reset_failed$"):
                    recovery.reset_trackpads()
                self.assertEqual(run.call_count, 2)

    def test_requires_new_device_at_same_port_and_native_reports(self):
        for number, product, valid in (("2", "1205", True), ("4", "1004", True), ("4", "1205", False)):
            with self.subTest(number=number, product=product, valid=valid):
                (self.usb / "devnum").write_text(number)
                (self.usb / "idProduct").write_text(product)
                if not valid:
                    self.raw.write_bytes(bytes(64))
                with patch.object(recovery.time, "monotonic", side_effect=range(15)), patch.object(recovery.time, "sleep"):
                    with self.assertRaisesRegex(recovery.RecoveryError, "^not_returned$"):
                        recovery._wait_for_reports(self.usb, "2")
