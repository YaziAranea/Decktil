"""Exercise the real GTK manager privately, with a simulated local installer."""
import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import patch
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest


BASE = Path(__file__).resolve().parents[1]
BACKEND = """import json, sys
from pathlib import Path
state_file = Path(__file__).with_name('state.json')
state = json.loads(state_file.read_text())
args = sys.argv[1:]
if args == ['status']:
    print(json.dumps(state))
elif args == ['check-trackpads']:
    with state_file.with_name('probe-attempts').open('a') as attempts:
        print('probe', file=attempts)
    print(json.dumps(dict(reports=True, left=False, right=True)))
elif args == ['reset-trackpads']:
    with state_file.with_name('reset-attempts').open('a') as attempts:
        print('reset', file=attempts)
    if state_file.with_name('reset-error').exists():
        sys.exit('not_returned')
elif args == ['prepare']:
    state.update(installation='managed', prepared=True, can_switch=True)
elif args == ['bind']:
    if not state_file.with_name('steam-closed').exists():
        sys.exit('Choose Steam > Exit and allow Steam to finish before offline binding')
elif len(args) == 2 and args[0] == 'mode':
    service = "enabled" if args[1] == "plasma" else "disabled"
    state.update(mode=args[1], setup_complete=True, big_picture=service, gaming_mode=service,
                 switches=state.get("switches", 0) + 1)
elif len(args) == 2 and args[0] == 'chrome':
    state.update(chrome_accessibility=args[1], chrome_managed=args[1] == 'on')
elif len(args) == 2 and args[0] == 'personal':
    if args[1] == 'clear':
        state['cleared'] = True
    else:
        state['personal_enabled'] = args[1] == 'on'
else:
    sys.exit('Unexpected command')
state_file.write_text(json.dumps(state))
"""
UPDATE_BACKEND = """import json, sys
from pathlib import Path
root = Path(__file__).parent
if sys.argv[1:] == ['check']:
    with (root / "checks").open("a") as log:
        print("check", file=log)
    print((root / "release").read_text())
else:
    with (root / "downloads").open("a") as log:
        print(" ".join(sys.argv[1:]), file=log)
    if not (root / "install-ok").exists():
        print(json.dumps(dict(error="checksum")))
        sys.exit(1)
    print(json.dumps(dict(manager=str(root / "updated" / "manager.py"))))
"""

BUS = """<busconfig>
<type>session</type><listen>unix:tmpdir=/tmp</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*"/><allow receive_sender="*"/>
<allow own="*"/></policy></busconfig>"""


def private_session(root):
    sys.path.insert(0, str(BASE))
    import manager
    from gi.repository import Gio, GLib, Gtk

    assert manager.friendly_error("Finish the interrupted Wayland update in Plasma Wayland first") == "finish_wayland"
    for backend in ("X11", "Wayland"):
        assert manager.friendly_error(
            f"A {backend} keyboard service is still active. Close the other desktop session first."
        ) == "other_desktop"
    manager.SETUP = root / "setup.py"
    manager.UPDATER = root / "updater.py"
    manager.UPDATER.write_text(UPDATE_BACKEND)
    (root / "release").write_text(json.dumps(dict(tag=manager.updates.installed())))
    app = Gtk.Application(application_id="local.deck.PrivateKeyboardTest",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    window = manager.KeyboardWindow(app)
    context = GLib.MainContext.default()

    def finish():
        deadline = time.monotonic() + 5
        while window.pending or window.updates.checker:
            assert time.monotonic() < deadline, "The installer callback did not finish"
            while context.pending():
                context.iteration(False)
            time.sleep(.005)

    def children(widget):
        yield widget
        if isinstance(widget, Gtk.Container):
            for child in widget.get_children():
                yield from children(child)

    def click(key):
        title = window.t(key)
        for button in children(window):
            if isinstance(button, Gtk.Button):
                name = button.get_accessible().get_name() or ""
                if name.split(" ·")[0] == title or button.get_label() == title:
                    assert button.is_sensitive(), title
                    button.clicked()
                    return
        raise AssertionError(title)

    def has_text(text):
        return any(isinstance(child, Gtk.Label) and child.get_text() == text for child in children(window))

    def wait_for(predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            assert time.monotonic() < deadline, "Pressure meter callback did not finish"
            context.iteration(False)
            time.sleep(.002)

    def check_summary(mode, provider):
        assert has_text(window.t("current_" + mode))
        keyboards = manager.session_keyboards(window.state)
        assert set(keyboards.values()) == {provider}
        for key in keyboards:
            assert has_text(window.t(key)) and has_text(window.t("provider_" + provider))

    finish()
    check_summary("steam", "steam")
    assert window.lang == 0 and window.state["installation"] == "missing"
    assert (root / "checks").read_text().splitlines() == ["check"]
    bar = window.updates
    assert bar.caption.get_text() == window.t("no_release")
    assert not (root / "downloads").exists()
    # The network worker must not block setup or recreate the appearance editor.
    (root / "release").write_text(json.dumps(dict(error="network")))
    click("check_release")
    assert bar.checker and not window.pending
    click("appearance")
    draft = window.body.get_children()[0]
    finish()
    assert window.body.get_children()[0] == draft
    click("back")
    assert bar.caption.get_text() == window.t("release_network")
    (root / "release").write_text(json.dumps(dict(tag="v123.4.5")))
    bar.daily()
    finish()
    assert bar.available == "v123.4.5" and not (root / "downloads").exists()
    window.language.set_active(1)
    assert bar.action.get_label() == "Update to v123.4.5"
    bar.action.clicked()
    bar.clicked()
    assert window.pending and bar.installing
    finish()
    assert (root / "downloads").read_text().splitlines() == ["install v123.4.5"]
    assert not bar.available and bar.notice == "release_checksum"
    assert window.state["mode"] == "steam"
    window.language.set_active(0)
    (root / "release").write_text(json.dumps(dict(tag=bar.current)))
    click("check_release")
    finish()
    attempts = root / "reset-attempts"
    assert has_text(window.t("trackpad_hint")) and not attempts.exists()
    probe_attempts = root / "probe-attempts"
    click("trackpad_help")
    assert has_text(window.t("trackpad_instructions")) and not probe_attempts.exists()
    from src import trackpad_settings
    def force_scale():
        return next(child for child in children(window)
                    if isinstance(child, Gtk.Scale) and child.get_name() == "trackpad-pressure")
    assert force_scale().get_value() == 5 and not trackpad_settings._path().exists()
    force_scale().set_value(1)
    assert trackpad_settings.load() == 1 and has_text(window.t("pressure_saved"))
    window.language.set_active(1)
    assert force_scale().get_value() == 1 and has_text("Press force")
    force_scale().set_value(9)
    click("back")
    click("trackpad_help")
    assert force_scale().get_value() == 9 and trackpad_settings.load() == 9
    with patch.object(trackpad_settings, "save", side_effect=OSError("read-only")):
        force_scale().set_value(3)
        assert has_text(window.t("pressure_failed"))
        assert force_scale().get_value() == trackpad_settings.load() == 9
    click("pressure_default")
    assert force_scale().get_value() == trackpad_settings.load() == 5
    window.language.set_active(0)
    assert not attempts.exists() and not probe_attempts.exists()

    # Keep all controller tests on the private display with synthetic peaks.
    probes = []
    def sample_pressure(submit, stopped):
        assert threading.current_thread() is not threading.main_thread()
        probes.append((submit, stopped))
        threshold = trackpad_settings.PRESSURE_LEVELS[4].press
        submit(threshold, threshold // 2)
        stopped.wait(5)

    with patch.object(manager.controller_recovery, "pressure_samples", sample_pressure):
        click("back")
        click("trackpad_help")
        assert not probes
        meters = [child for child in children(window) if isinstance(child, Gtk.ProgressBar)]
        assert [b.get_name() for b in meters] == ["pressure-left", "pressure-right"]
        assert [b.get_accessible().get_name() for b in meters] == ["Левый", "Правый"]
        click("pressure_test")
        wait_for(lambda: has_text(window.t("pressure_reached")))
        assert [b.get_fraction() for b in meters] == [1., .5]
        assert not window.pending and force_scale().is_sensitive()
        assert window.pressure_meter.get_children()[-1] is window.pressure_meter.action
        force_scale().set_value(9)
        assert not has_text(window.t("pressure_reached"))
        assert 0 < meters[1].get_fraction() < meters[0].get_fraction() < 1
        force_scale().set_value(1)
        assert [b.get_fraction() for b in meters] == [1., 1.]
        click("pressure_stop")
        assert probes[-1][1].is_set()
        assert not any(b.get_fraction() for b in meters)
        click("pressure_default")
        for action in (lambda: click("back"), lambda: window.language.set_active(1), window.stop_pressure_test):
            count = len(probes)
            click("pressure_test")
            wait_for(lambda: len(probes) > count)
            action()
            assert probes[-1][1].is_set()
            if window.page == "choose":
                click("trackpad_help")
        window.language.set_active(0)
        assert trackpad_settings.load() == 5
    with patch.object(manager.controller_recovery, "pressure_samples", return_value=None):
        click("pressure_test")
        wait_for(lambda: window.pressure_meter.stopped is None)
    denied = manager.controller_recovery.RecoveryError("permission")
    with patch.object(manager.controller_recovery, "pressure_samples", side_effect=denied):
        click("pressure_test")
        wait_for(lambda: has_text(window.t("trackpad_error_permission")))
    assert not attempts.exists() and not probe_attempts.exists()
    click("trackpad_check")
    assert window.pending and has_text(window.t("trackpad_checking"))
    finish()
    assert probe_attempts.read_text().splitlines() == ["probe"] and not attempts.exists()
    assert has_text(window.t("trackpad_left") + ": " + window.t("trackpad_touch_missing"))
    assert has_text(window.t("trackpad_right") + ": " + window.t("trackpad_touch_seen"))
    for language in (1, 0):
        window.language.set_active(language)
        for hint in ("held", "stick_touch", "stick_deflected", "no_contact"):
            window.trackpad_result["left_hint"] = hint
            window.render()
            assert has_text(window.t("trackpad_left") + ": " + window.t("trackpad_" + hint))
            assert has_text(window.t("trackpad_right") + ": " + window.t("trackpad_touch_seen"))
        del window.trackpad_result["left_hint"]
        window.trackpad_result["interrupted"] = True
        window.render()
        assert has_text(window.t("trackpad_interrupted"))
    click("back")
    click("trackpad_reset")
    assert window.pending and has_text(window.t("trackpad_resetting"))
    window.reset_trackpads()  # A second activation while the command is pending.
    finish()
    assert attempts.read_text().splitlines() == ["reset"]
    assert has_text(window.t("trackpad_ready"))
    window.language.set_active(1)
    assert has_text(window.t("trackpad_ready"))
    (root / "reset-error").touch()
    click("trackpad_reset")
    finish()
    assert has_text(window.t("trackpad_error_not_returned"))
    assert attempts.read_text().splitlines() == ["reset", "reset"]
    window.language.set_active(0)
    click("plasma")
    assert window.page == "prepare"
    click("prepare")
    assert window.pending
    window.language.set_active(1)
    finish()
    assert window.lang == 1 and window.page == "template" and window.state["prepared"]
    click("offline_link")
    click("bind")
    finish()
    assert window.page == "offline" and window.error[0] == "need_exit"
    (root / "steam-closed").touch()
    click("bind")
    finish()
    assert window.page == "launch"
    click("verify")
    finish()
    assert window.state["mode"] == "plasma" and window.page == "choose"
    check_summary("plasma", "plasma")
    click("reapply")
    finish()
    assert window.state["switches"] == 2
    check_summary("plasma", "plasma")
    click("steam")
    finish()
    check_summary("steam", "steam")
    click("plasma")
    finish()
    assert window.state["mode"] == "plasma"
    assert manager.preferred_language() == 1
    assert has_text(window.t("ready_plasma"))
    click("chrome")
    assert has_text(window.t("chrome_off")) and has_text(window.t("chrome_restart"))
    click("chrome_enable")
    finish()
    assert window.page == "chrome" and has_text(window.t("chrome_on"))
    click("chrome_restore")
    finish()
    assert has_text(window.t("chrome_off"))
    click("back")
    click("personal")
    click("learn")
    finish()
    assert window.page == "personal" and window.state["personal_enabled"]
    click("clear_personal")
    click("cancel")
    assert not window.state.get("cleared")
    click("clear_personal")
    click("clear")
    finish()
    assert window.state["cleared"] and window.state["personal_enabled"]
    click("learn")
    finish()
    assert not window.state["personal_enabled"]
    click("back")
    from appearance_page import AppearancePage, rgba
    from src import appearance

    def page():
        return next(widget for widget in children(window) if isinstance(widget, AppearancePage))

    click("appearance")
    page().theme_buttons["lagoon"].clicked()
    assert appearance.load()["preset"] == "default"
    page().apply.clicked()
    assert appearance.load()["preset"] == "lagoon"
    picker = page().pickers["keyStart"]
    picker.set_rgba(rgba("#7D31B7"))
    picker.emit("color-set")
    page().direction.set_active_id("horizontal")
    assert page().theme_buttons["custom"].get_active()
    page().number_row.set_active(False)
    window.language.set_active(0)
    assert not page().number_row.get_active(), "Language change discarded the number-row choice"
    assert page().draft["keyStart"].lower() == "#7d31b7"
    page().apply.clicked()
    page().theme_buttons["default"].clicked()
    page().apply.clicked()
    click("back")
    click("appearance")
    assert page().theme_buttons["default"].get_active()
    page().theme_buttons["custom"].clicked()
    assert page().draft["keyStart"].lower() == "#7d31b7" and page().draft["direction"] == "horizontal"
    assert page().stack.get_visible_child_name() == "colors"
    page().contrast.clicked()
    assert page().draft["text"] == appearance.readable_ink(page().draft)
    page().tabs["themes"].clicked()
    page().theme_buttons["porcelain"].clicked()
    assert page().stack.get_visible_child_name() == "themes"
    assert page().draft["text"] == appearance.PRESETS["porcelain"]["text"]
    click("back")
    assert appearance.load()["preset"] == "default"
    click("appearance")
    appearance.save({"preset": "midnight"})
    page().number_row.set_active(True)
    page().apply.clicked()
    assert appearance.load()["preset"] == "midnight", "Changing only the row reverted an external theme change"
    click("back")
    # All styling is staged. A saved design can be recalled without
    # applying it, including after a language change and a full reopen.
    click("appearance")
    page().theme_buttons["aurora"].clicked()
    assert page().direction.get_active_id() == "flow"
    page().tabs["keys"].clicked()
    page().sliders["radius"].set_value(15)
    page().sliders["labelSize"].set_value(115)
    page().sliders["depth"].set_value(80)
    page().hints.set_active(False)
    page().values["leftPad"].set_text("#aadd55")
    page().values["rightPad"].set_text("023456")
    assert page().style["rightPad"] == "#023456"
    assert page().style["leftPad"] == "#AADD55"
    assert not page().sliders["hintSize"].get_sensitive()
    page().compare.emit("pressed")
    assert page().comparing
    page().compare.emit("released")
    assert not page().comparing
    assert appearance.load()["preset"] == "midnight"
    assert appearance.load_style() == appearance.STYLE_DEFAULTS
    page().tabs["library"].clicked()
    page().entry.set_text("Моя тема")
    window.language.set_active(1)
    assert page().stack.get_visible_child_name() == "library"
    assert page().entry.get_text() == "Моя тема"
    assert page().style["radius"] == 15 and not page().style["showHints"]
    page().archive()
    assert list(appearance.list_themes()) == ["Моя тема"]
    page().entry.set_text("Моя тема")
    page().archive()
    assert page().message.get_visible()
    page().revert.clicked()
    assert page().style == appearance.STYLE_DEFAULTS
    page().recall(None, appearance.list_themes()["Моя тема"])
    assert page().style["radius"] == 15 and page().draft["direction"] == "flow"
    page().apply.clicked()
    assert appearance.load_style() == page().style
    assert appearance.load()["preset"] == "custom"
    assert not page().apply.is_sensitive()
    page().tabs["colors"].clicked()
    page().values["accent"].set_text("00FF00")
    assert page().draft["accent"] == "#00FF00"
    for _ in range(12):
        page().shuffle()
        assert page().draft["direction"] == "flow"
    page().revert.clicked()
    assert page().draft == appearance.load()
    window.language.set_active(0)
    click("back")
    fixture = root / "state.json"
    state = json.loads(fixture.read_text())
    # Previously configured Chrome remains under the user’s control.
    state["chrome_accessibility"] = "on"
    fixture.write_text(json.dumps(state))
    click("refresh")
    finish()
    click("chrome")
    assert has_text(window.t("chrome_own")) and not has_text(window.t("chrome_restore"))
    click("back")
    state.update(installation="manual", big_picture="missing", gaming_mode="disabled",
                 chrome_accessibility="unavailable")
    fixture.write_text(json.dumps(state))
    click("refresh")
    finish()
    assert not has_text(window.t("chrome"))
    assert window.state["installation"] == "manual" and has_text(window.t("current_mixed"))
    click("plasma")
    finish()
    check_summary("plasma", "plasma")
    # A standalone gaming pilot still needs a working Restore button when KDE is already stock.
    state.update(installation="missing", prepared=False, setup_complete=False, can_switch=False,
                 mode="steam", big_picture="missing", gaming_mode="enabled")
    fixture.write_text(json.dumps(state))
    click("refresh")
    finish()
    assert has_text(window.t("current_mixed"))
    click("steam")
    finish()
    assert window.state["mode"] == "steam" and window.page == "choose"
    state.update(installation="manual", desktop_backend="x11", mode="steam", prepared=True,
                 setup_complete=True, can_switch=True, chrome_accessibility="unavailable", chrome_managed=False)
    # A shared Chrome setting must never expose the Wayland-only switch on X11.
    state.update(chrome_accessibility="on", chrome_managed=True)
    del state["big_picture"], state["gaming_mode"]
    fixture.write_text(json.dumps(state))
    click("refresh")
    finish()
    check_summary("steam", "steam")
    assert has_text(window.t("desktop_x11")) and not has_text(window.t("big_picture"))
    assert not has_text(window.t("personal")) and not has_text(window.t("chrome"))
    click("plasma")
    finish()
    check_summary("plasma", "plasma")
    assert has_text(window.t("x11_ready_plasma"))
    window.language.set_active(1)
    assert has_text("KDE Desktop · X11")
    assert has_text(window.t("x11_ready_plasma"))
    window.language.set_active(0)
    click("steam")
    finish()
    check_summary("steam", "steam")
    # A successful click replaces this window with the installed manager.
    launched = []
    bar.relaunch = launched.append
    (root / "install-ok").touch()
    (root / "release").write_text(json.dumps(dict(tag="v123.4.5")))
    click("check_release")
    finish()
    bar.action.clicked()
    finish()
    assert launched == [root / "updated" / "manager.py"]
    assert (root / "downloads").read_text().splitlines() == ["install v123.4.5"] * 2
    with patch.object(manager.controller_recovery, "pressure_samples", sample_pressure):
        window.navigate("trackpads")
        count = len(probes)
        click("pressure_test")
        wait_for(lambda: len(probes) > count)
        window.destroy()
        assert probes[-1][1].is_set()


class NativeManager(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("gi") and shutil.which("dbus-run-session")
                         and shutil.which("broadwayd"), "requires GTK 3 Broadway and D-Bus")
    def test_first_run_and_restoring_steam(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("home", "runtime"):
                (root / name).mkdir(mode=0o700)
            (root / "setup.py").write_text(BACKEND)
            (root / "state.json").write_text(json.dumps(dict(
                installation="missing", mode="steam", prepared=False,
                can_switch=False, setup_complete=False, big_picture="missing", gaming_mode="missing",
                chrome_accessibility="off", chrome_managed=False,
            )))
            (root / "bus.conf").write_text(BUS)
            env = dict(os.environ, HOME=str(root / "home"), XDG_RUNTIME_DIR=str(root / "runtime"),
                       XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data"),
                       XDG_CACHE_HOME=str(root / "cache"), XDG_STATE_HOME=str(root / "state"),
                       GDK_BACKEND="broadway", BROADWAY_DISPLAY=":11", GTK_USE_PORTAL="0",
                       NO_AT_BRIDGE="1", GSETTINGS_BACKEND="memory", GTK_THEME="Adwaita", LANGUAGE="ru")
            for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS"):
                env.pop(key, None)
            # Both GTK's display and Broadway's HTTP endpoint use private Unix sockets.
            daemon = subprocess.Popen(["broadwayd", "--unixsocket", str(root / "web.sock"), ":11"],
                                      env=env, stdout=subprocess.DEVNULL)
            try:
                for _ in range(120):
                    if (root / "web.sock").is_socket():
                        break
                    time.sleep(.01)
                subprocess.run(["dbus-run-session", "--config-file", str(root / "bus.conf"), "--",
                                sys.executable, __file__, "--private", str(root)],
                               env=env, check=True, timeout=30)
            finally:
                daemon.terminate()
                daemon.wait(timeout=3)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--private":
        private_session(Path(sys.argv[2]))
    else:
        unittest.main()
