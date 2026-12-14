"""Start Decktil before KWin on a private bus, then replace KWin's owner."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


BUS = """<busconfig>
<type>session</type><listen>unix:tmpdir=/tmp</listen><auth>EXTERNAL</auth>
<policy context="default"><allow own="*"/><allow send_destination="*"/>
<allow receive_sender="*"/></policy></busconfig>"""


def exercise():
    # This subprocess has no session services, real Steam configuration or display.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    import dbus.service
    import bridge
    from gi.repository import GLib

    class Owner(dbus.service.Object):
        @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="s", out_signature="a{sv}")
        def GetAll(self, iface):
            return {"mode": dbus.Int32(number)}

        @dbus.service.method("org.kde.kwin.Scripting", in_signature="s", out_signature="b")
        def isScriptLoaded(self, name):
            return number == 2

    bridge.DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    assert not bus.name_has_owner("org.kde.KWin")
    adapter = bridge.Bridge(bus)
    assert not adapter.visible
    context = GLib.MainContext.default()
    while context.pending():
        context.iteration(False)
    for number in (1, 2):
        peer = dbus.SessionBus(private=True)
        peer.set_exit_on_disconnect(False)
        objects = [Owner(peer, path) for path in ("/VirtualKeyboard", "/Scripting")]
        peer.request_name("org.kde.KWin")
        loop = GLib.MainLoop()
        replies = {}

        def callback(key):
            def receive(value):
                replies[key] = value
                if len(replies) == 3:
                    loop.quit()
            return receive

        adapter.chord.properties.GetAll(bridge.VK, reply_handler=callback("panel"), error_handler=callback("panel"))
        for key, target in (("popup", adapter.popup_guard), ("field", adapter.field_return)):
            target.scripting.isScriptLoaded("test", reply_handler=callback(key), error_handler=callback(key))
        loop.run()
        assert replies == {"panel": {"mode": number}, "popup": number == 2, "field": number == 2}, replies
        for obj in objects:
            obj.remove_from_connection()
        peer.close()


class KwinStartup(unittest.TestCase):
    @unittest.skipUnless(shutil.which("dbus-run-session"), "requires dbus-run-session")
    def test_start_before_kwin_and_follow_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "bus.conf"
            config.write_text(BUS)
            result = subprocess.run(
                ["dbus-run-session", "--config-file", str(config), "--", sys.executable, "-B",
                 str(Path(__file__).resolve()), "--private"],
                cwd=directory, env=dict(PATH=os.defpath, HOME=directory, XDG_RUNTIME_DIR=directory,
                                        XDG_SESSION_TYPE="wayland", XDG_CURRENT_DESKTOP="KDE"),
                capture_output=True, text=True, timeout=8)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("ServiceUnknown", result.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["--private"]:
        exercise()
    else:
        unittest.main()
