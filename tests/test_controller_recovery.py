import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import controller_recovery as recovery


def frame(contacts):
    data = bytearray(b"\x01\x00\x09\x40" + bytes(60))
    data[10] = contacts << 3
    return bytes(data)


class TouchProbeTests(unittest.TestCase):
    def test_non_touch_buttons_and_already_held_pad_are_not_new_touches(self):
        probe = recovery.TouchProbe()
        self.assertEqual(probe.result(), {"reports": False, "left": False, "right": False})
        probe.observe(bytes(64))
        probe.observe(frame(1))
        probe.observe(frame(1))
        probe.observe(frame(3)[:-1])
        click_without_right_touch = bytearray(frame(1))
        click_without_right_touch[10] |= 4
        probe.observe(click_without_right_touch)
        self.assertEqual(probe.result(), {"reports": True, "left": False, "right": False})
        probe.observe(frame(3))
        self.assertEqual(probe.result(), {"reports": True, "left": False, "right": True})
        probe.observe(frame(2))
        probe.observe(frame(3))
        self.assertEqual(probe.result(), {"reports": True, "left": True, "right": True})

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
