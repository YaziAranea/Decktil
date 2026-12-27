#!/usr/bin/env python3
"""Set up the Plasma Keyboard adapter for one SteamOS Desktop user."""
import argparse
import ast
import configparser
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
import sqlite3
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import browser_config
from steam_shortcuts import helper_records, lookup
from src import personal

PACKAGE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home()/".local/share")
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home()/".config")
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home()/".local/state")/"deck-plasma-keyboard"
MANIFEST = STATE_DIR/"install.json"
APP = DATA/"deck-plasma-keyboard"
HELPER = APP/"Deck Plasma Keyboard Controls"
ENTRY = DATA/"applications/local.deck.PlasmaKeyboard.desktop"
UNIT_NAME = "deck-plasma-keyboard.service"
UNIT = CONFIG/"systemd/user"/UNIT_NAME
ROOT = Path.home()/".steam/steam"
TEMPLATE = ROOT/"controller_base/templates/deck_plasma_keyboard.vdf"
ABSENT = "__deck_plasma_unset__"
RUNTIME_FILES = ("native_symbols.py", "x11_symbols.py", "trackpad_settings.py", "bridge.py", "clipboard_text.py", "chord.py", "profile.py", "keyboard.py", "haptics.py", "personal.py",
                 "popup.py", "suppress-steam-osk.js", "field_return.py", "browser-field-return.js", "DeckSelector.qml", "DeckWordRow.qml", "DeckGameWordRow.qml",
                 "appearance.py", "DeckAppearance.qml", "DeckPalette.qml", "DeckAlternates.js", "DeckHold.qml", "DeckKeyHint.qml",
                 "DeckPrediction.js", "DeckGrammar.js", "DeckSuggestions.qml", "DeckWorker.js", "DeckLearning.js", "DeckPersonal.qml", "DeckNumberRow.qml", "DeckPasteKey.qml",
                 "words/ru.txt.gz", "words/en.txt.gz", "words/ru-morph.json.gz",
                 "words/ru-next.json.gz", "words/en-next.json.gz", "words/NOTICE.md")


def cmd(*args, **kwargs):
    return subprocess.run(args,check=True,**kwargs)


def kwin_setting(key):
    value = cmd("kreadconfig6", "--file", "kwinrc", "--group", "Wayland", "--key", key,
                "--default", ABSENT, capture_output=True, text=True).stdout.rstrip("\n")
    return None if value == ABSENT else value


def set_kwin_setting(key, value):
    cmd("kwriteconfig6", "--notify", "--file", "kwinrc", "--group", "Wayland", "--key", key,
        "--delete" if value is None else str(value))


def method():
    return kwin_setting("InputMethod")


def set_method(value):
    set_kwin_setting("InputMethod", value)


def reload_input_method():
    # Wait for KWin to unregister the previous input method before reselecting
    # the same desktop entry. Otherwise it can coalesce both settings changes.
    set_method(None)
    try:
        deadline = time.monotonic() + 3
        while panel_state()["available"] and time.monotonic() < deadline:
            time.sleep(.05)
    finally:
        set_method(str(ENTRY))


def save(path, data, mode=0o600):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as file:
        temp=Path(file.name)
    try:
        temp.write_bytes(data)
        temp.chmod(mode)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def load_manifest():
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text())
    return {"format":1,"files":{},"enabled":False,"shortcut_requested":False}


def record(state):
    save(MANIFEST,json.dumps(state,indent=2).encode())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def managed_file(state, path, data, mode):
    key=str(path)
    old=state["files"].get(key)
    # Record planned files first, so an interrupted prepare can be repeated.
    if path.is_symlink() or (path.exists() and (old is None or
            digest(path.read_bytes()) not in {old, digest(data)})):
        raise RuntimeError(f"An unmanaged or modified file exists: {path}")
    # Reserve new paths before creating them. For a managed update keep the
    # previous checksum until the replacement succeeds, allowing a retry
    # after a crash on either side of the atomic rename.
    if old is None:
        state["files"][key] = digest(data)
        record(state)
    save(path,data,mode)
    if old is not None and old != digest(data):
        state["files"][key] = digest(data)
        record(state)


def module(path):
    spec=importlib.util.spec_from_file_location("deck_profile",path)
    result=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def preflight():
    if os.geteuid() == 0 or not desktop_session():
        raise RuntimeError("Run this as your Desktop user in a KDE Plasma Wayland or X11 session")
    platform_tools = ("xprop",) if desktop_backend() == "x11" else ("qdbus6", "kreadconfig6", "kwriteconfig6")
    for binary in ("python3", "steam", "steamos-add-to-steam", "plasma-keyboard", "systemctl",
                   "xdotool", *platform_tools):
        if not shutil.which(binary):
            raise RuntimeError(f"Missing prerequisite: {binary}")
    cmd("/usr/bin/python3","-c","import dbus; from gi.repository import GLib, GLibUnix")
    if not (Path("/usr/share/plasma/keyboard/layouts/ru_RU/main.qml").is_file() and
            Path("/usr/share/plasma/keyboard/layouts/fallback/main.qml").is_file()):
        raise RuntimeError("Plasma Keyboard with filesystem RU/EN layouts is required")


def quoted(path):
    # Systemd and desktop entry argument syntax both support these quoted
    # paths. Avoid variable/specifier expansion on nonstandard home names.
    text=str(path)
    if any(char in text for char in ('\n','\r','%','$','`','"','\\')):
        raise RuntimeError(f"Unsupported path character in {path}")
    return '"'+text+'"'


def prepare(state):
    preflight()
    if state["enabled"]:
        raise RuntimeError("Already enabled. To install a new version, remove first and keep the Steam shortcut.")
    profile=module(PACKAGE/"src/profile.py")
    index,source=profile.desktop_source()
    if profile.running_game() or profile.active_app(index)!=profile.DESKTOP:
        raise RuntimeError("Focus the Plasma desktop and close running games before preparing")
    for name in RUNTIME_FILES:
        data = (PACKAGE / "src" / name).read_bytes()
        managed_file(state, APP / name, data, 0o755 if name == "keyboard.py" else 0o644)
    helper=b'#!/bin/sh\nexec qdbus6 org.kde.KWin /VirtualKeyboard org.kde.kwin.VirtualKeyboard.forceActivate\n'
    managed_file(state,HELPER,helper,0o755)
    desktop=f"""[Desktop Entry]
Type=Application
Name=Decktil (Plasma Keyboard)
Name[ru]=Decktil (Клавиатура Plasma)
Exec={quoted(APP/'keyboard.py')}
X-KDE-Wayland-VirtualKeyboard=true
Icon=input-keyboard-virtual
NoDisplay=true
""".encode()
    managed_file(state,ENTRY,desktop,0o644)
    unit=f"""[Unit]
Description=Steam Deck trackpads and triggers for Plasma Keyboard
PartOf=plasma-workspace.target
After=plasma-kwin_wayland.service
ConditionEnvironment=XDG_SESSION_TYPE=wayland
[Service]
Type=simple
ExecStart=/usr/bin/python3 {quoted(APP/'bridge.py')}
ExecStopPost=/usr/bin/python3 {quoted(APP/'profile.py')} leave
Restart=on-failure
RestartSec=2
[Install]
WantedBy=plasma-workspace.target
""".encode()
    managed_file(state,UNIT,unit,0o644)
    managed_file(state,TEMPLATE,profile.inherited_template(source).encode(),0o600)
    if not lookup(ROOT,HELPER) and not state["shortcut_requested"]:
        cmd("steamos-add-to-steam",str(HELPER))
        state["shortcut_requested"]=True
        record(state)
    print("In the Steam Library, open Deck Plasma Keyboard Controls → Controller Layout.")
    print("Select the local template ‘Deck Plasma Keyboard’ under Templates and apply it.")
    print("Then focus the desktop and run: python3 setup.py enable")
    print(f"If Steam has not added the shortcut, add this executable as a non-Steam game: {HELPER}")



def binding_block(name, newline):
    if not name or any(ch in name for ch in ('"', "\\", "\n", "\r")):
        raise RuntimeError("Unsupported shortcut name; use Steam's template picker")
    return newline.join((f'\t"{name.lower()}"'.encode(),
                         b'\t{', b'\t\t"template"\t\t"LOCAL_controller_base/templates/deck_plasma_keyboard.vdf"',
                         b'\t}', b''))


def steam_is_closed():
    return subprocess.run(["pgrep","-u",str(os.getuid()),"-x","steam"],
                          stdout=subprocess.DEVNULL).returncode == 1


def bind(state):
    if not MANIFEST.exists() or not TEMPLATE.is_file():
        raise RuntimeError("Run prepare with Steam open first")
    if not steam_is_closed():
        raise RuntimeError("Choose Steam > Exit and allow Steam to finish before offline binding")
    helpers=list(helper_records(ROOT,HELPER))
    if len(helpers)!=1:
        raise RuntimeError("A single registered helper is required for offline binding. Use Steam's template picker for multiple accounts.")
    account,name,_=helpers[0]
    path=ROOT/"steamapps/common/Steam Controller Configs"/account/"config/configset_controller_neptune.vdf"
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("Cannot locate Steam's Neptune selection file. Use the Steam template picker.")
    source=path.read_bytes()
    newline=b"\r\n" if b"\r\n" in source else b"\n"
    block=binding_block(name,newline)
    if block in source:
        print("Helper template already selected.")
        return
    if re.search(rb'^\s*"'+re.escape(name.lower().encode())+rb'"\s*$',source,re.M|re.I):
        raise RuntimeError("The helper has an existing binding. Select Deck Plasma Keyboard in Steam's template picker.")
    end=re.search(rb'(?m)^}\s*\Z',source)
    if not source.lstrip().startswith(b'"controller_config"') or not end:
        raise RuntimeError("Unexpected Steam controller selection file format")
    state["offline_binding"]={"path":str(path),"name":name}
    record(state)
    if not steam_is_closed() or path.read_bytes()!=source:
        raise RuntimeError("Steam started or the config changed; rerun bind after Steam exits")
    save(path,source[:end.start()]+block+source[end.start():],path.stat().st_mode & 0o777)
    print("Helper binding installed. Start Steam normally, focus the desktop, then run python3 setup.py enable.")


def remove_offline_binding(state):
    binding=state.get("offline_binding")
    if not binding:
        return
    if not steam_is_closed():
        print("Steam is running: remove its helper library entry using Manage → Remove non-Steam game.")
        return
    path=Path(binding["path"])
    if not path.is_file() or path.is_symlink(): return
    source=path.read_bytes()
    block=binding_block(binding["name"], b"\r\n" if b"\r\n" in source else b"\n")
    if source.count(block)==1 and steam_is_closed() and path.read_bytes()==source:
        save(path,source.replace(block,b"",1),path.stat().st_mode & 0o777)

def enable(state):
    preflight()
    if not MANIFEST.is_file() or not UNIT.is_file():
        raise RuntimeError("Run python3 setup.py prepare first")
    appid=lookup(ROOT,HELPER)
    if not appid:
        raise RuntimeError(f"Steam has not saved the helper shortcut yet. Add {HELPER} to Steam and confirm its library entry.")
    managed_file(state,APP/"steam-shortcut.json",json.dumps({"appid":appid}).encode(),0o600)
    if state["enabled"] and method()==str(ENTRY) and subprocess.run(
        ["systemctl","--user","is-active","--quiet",UNIT_NAME]).returncode==0:
        print("Already enabled.")
        return
    # Prove Steam selects the expected helper VDF and returns to automatic
    # selection before changing the user's input method or enabling the bridge.
    try:
        cmd(sys.executable,str(APP/"profile.py"),"enter")
    finally:
        cmd(sys.executable,str(APP/"profile.py"),"leave")
    before=method()
    if "previous_method" not in state:
        state["previous_method"]=before
    record(state)
    try:
        cmd("systemctl","--user","daemon-reload")
        cmd("systemctl","--user","enable","--now",UNIT_NAME)
        set_method(str(ENTRY))
        cmd("systemctl","--user","is-active","--quiet",UNIT_NAME)
        state["enabled"]=True
        record(state)
    except BaseException:
        if method()==str(ENTRY):
            set_method(before)
        subprocess.run(["systemctl","--user","disable","--now",UNIT_NAME])
        raise
    print("Enabled. In Plasma Keyboard settings select English (US) and Russian to use both layouts.")


MODE_POLICY = "VirtualKeyboardMode"
VK = "org.kde.kwin.VirtualKeyboard"
POPUP_SCRIPT = "deck-plasma-keyboard-popup"


def mode_file():
    # Keep mode preferences independent of installer ownership. A recognized
    # manual installation must never acquire an install manifest implicitly.
    return STATE_DIR / "mode.json"


def load_mode():
    path = mode_file()
    return json.loads(path.read_text()) if path.exists() else {}


def store_mode(settings):
    if settings:
        save(mode_file(), json.dumps(settings, indent=2).encode())
    else:
        mode_file().unlink(missing_ok=True)


def desktop_backend():
    # A native Wayland session also exports DISPLAY for Xwayland clients.
    if ("KDE" not in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
            or os.environ.get("GAMESCOPE_WAYLAND_DISPLAY")):
        return None
    kind = os.environ.get("XDG_SESSION_TYPE")
    if kind == "wayland" or (kind == "x11" and os.environ.get("DISPLAY")):
        return kind
    return None


def desktop_session():
    return desktop_backend() is not None


def x11_adapter():
    import x11_setup
    return x11_setup.Desktop(sys.modules[__name__])


def configured_shortcut():
    saved = APP / "steam-shortcut.json"
    try:
        if saved.is_file():
            value = json.loads(saved.read_text())["appid"]
        else:
            # Early manual installations used a numeric constant in profile.py.
            # Inspect the declaration without executing the installed program.
            declarations = ast.parse((APP / "profile.py").read_text()).body
            value = next((n.value.value for n in declarations if isinstance(n, ast.Assign)
                          and isinstance(n.value, ast.Constant) and any(isinstance(t, ast.Name)
                          and t.id == "KEYBOARD" for t in n.targets)), None)
        if type(value) is int and 0x80000000 <= value <= 0xffffffff:
            return value
    except (OSError, SyntaxError, ValueError, KeyError, TypeError):
        pass
    return None


def service_files_match():
    """Recognize the shipped service and the earlier %h desktop installation."""
    if any(not p.is_file() or p.is_symlink() for p in (ENTRY, UNIT)):
        return False
    values = []
    for path, section, keys in ((UNIT, "Service", ("ExecStart", "ExecStopPost")),
                                (ENTRY, "Desktop Entry", ("Exec",))):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(path.read_text())
            for key in keys:
                command = parser.get(section, key).replace("%h/", str(Path.home()) + "/")
                values.append(shlex.split(command))
            if path == ENTRY and not parser.getboolean(section, "X-KDE-Wayland-VirtualKeyboard"):
                return False
        except (OSError, configparser.Error, ValueError):
            return False
    return values == [["/usr/bin/python3", str(APP / "bridge.py")],
                      ["/usr/bin/python3", str(APP / "profile.py"), "leave"],
                      [str(APP / "keyboard.py")]]


def installation(state):
    claimed = state.get("files", {})
    core = ("bridge.py", "profile.py", "keyboard.py", "chord.py", "DeckSelector.qml")
    prepared = (not APP.is_symlink() and service_files_match() and os.access(APP / "keyboard.py", os.X_OK)
                and all((APP / name).is_file() and not (APP / name).is_symlink() for name in core))
    appid = configured_shortcut() if prepared else None
    if MANIFEST.is_file():
        # The manifest is written before each file. A partial prepare remains
        # resumable, and an older installed release keeps its own runtime list.
        owned = (state.get("format") == 1 and isinstance(claimed, dict)
                 and all(isinstance(k, str) for k in claimed))
        required = (ENTRY, UNIT, TEMPLATE, *(APP / name for name in core))
        complete = (prepared and all(str(path) in claimed and path.is_file() for path in required)
                    and all(Path(name).is_file() for name in claimed if Path(name).is_relative_to(APP)))
        return ("managed", bool(complete), appid) if owned else ("unmanaged", False, None)
    if prepared and appid is not None:
        return "manual", True, appid
    # Removal can legitimately leave empty directories or bytecode. Only
    # paths that would collide with a new installation need manual attention.
    reserved = (ENTRY, UNIT, HELPER, TEMPLATE, *(APP / name for name in RUNTIME_FILES))
    if APP.is_symlink() or any(path.exists() or path.is_symlink() for path in reserved):
        return "unmanaged", False, None
    return "missing", False, None


def managed_runtime_repairable(state):
    """A previously enabled installation can restore its missing package files."""
    if not state.get("enabled") or APP.is_symlink() or not service_files_match():
        return False
    owned = state["files"]
    required = (ENTRY, UNIT, TEMPLATE, *(APP / name for name in
                ("profile.py", "keyboard.py", "bridge.py", "chord.py", "DeckSelector.qml")))
    if any(str(path) not in owned for path in required) or not TEMPLATE.is_file() or TEMPLATE.is_symlink():
        return False
    runtime = {APP / name for name in RUNTIME_FILES}
    return all(not path.is_symlink() and (path.is_file() or (path in runtime and not path.exists()))
               for path in map(Path, owned) if path.is_relative_to(APP))


def unit_state():
    result = cmd("systemctl", "--user", "show", UNIT_NAME, "--property=ActiveState,UnitFileState",
                 capture_output=True, text=True)
    values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    return values.get("ActiveState") == "active", values.get("UnitFileState") == "enabled"


def panel_properties():
    import dbus
    bus = dbus.SessionBus()
    return dbus.Interface(bus.get_object("org.kde.KWin", "/VirtualKeyboard", introspect=False),
                          "org.freedesktop.DBus.Properties")


def panel_state():
    values = panel_properties().GetAll(VK, timeout=2)
    return {"mode": int(values["mode"]), "visible": bool(values["visible"]),
            "available": bool(values["available"])}


def set_policy(policy):
    import dbus
    if panel_state()["mode"] != policy["mode"]:
        panel_properties().Set(VK, "mode", dbus.Int32(policy["mode"], variant_level=1), timeout=2)
    # KWin persists the D-Bus value. Put back the original representation,
    # including an absent key for the implicit automatic visibility policy.
    if kwin_setting(MODE_POLICY) != policy["raw"]:
        set_kwin_setting(MODE_POLICY, policy["raw"])


def policy_now():
    return {"raw": kwin_setting(MODE_POLICY), "mode": panel_state()["mode"]}


def unload_popup_guard():
    import dbus
    bus = dbus.SessionBus()
    scripting = dbus.Interface(bus.get_object("org.kde.KWin", "/Scripting", introspect=False),
                               "org.kde.kwin.Scripting")
    if scripting.isScriptLoaded(POPUP_SCRIPT, timeout=2):
        scripting.unloadScript(POPUP_SCRIPT, timeout=2)
        if scripting.isScriptLoaded(POPUP_SCRIPT, timeout=2):
            raise RuntimeError("KWin still has the Steam keyboard filter loaded")


def snapshot():
    active, enabled = unit_state()
    return {"active": active, "enabled": enabled, "method": method(), "policy": policy_now()}


def effective_mode(actual):
    if actual["method"] == str(ENTRY) and actual["active"] and actual["enabled"] and actual["policy"]["mode"]:
        return "plasma"
    if not actual["active"] and not actual["enabled"] and not actual["policy"]["mode"]:
        return "steam"
    return "mixed"


def fullscreen_installer():
    path = PACKAGE / "experimental/gaming/install-pilot.py"
    spec = importlib.util.spec_from_file_location("decktil_fullscreen_setup", path)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    return installer


def transaction_file():
    return STATE_DIR / "all-modes.json"


def status(state):
    kind, prepared, appid = installation(state)
    backend = desktop_backend()
    if backend == "x11":
        return x11_adapter().status(state, kind, prepared, appid)
    session = desktop_session()
    repairable = kind == "managed" and not prepared and managed_runtime_repairable(state)
    mode = "steam" if kind == "missing" else "mixed"
    recovery = "pending" in load_mode() or transaction_file().is_file()
    first_setup = kind == "managed" and not state.get("enabled", False)
    if first_setup and not recovery:
        mode = "steam"
    elif (prepared or repairable) and session and not recovery:
        mode = effective_mode(snapshot())
    if kind == "managed" and prepared and appid is None:
        try:
            appid = lookup(ROOT, HELPER)
        except (OSError, ValueError, RuntimeError):
            pass
    # X11 has already verified this same Steam shortcut and template. Skip
    # the template wizard, but keep the first Wayland enable() transaction.
    shared_ready = bool(state.get("x11_ready") and prepared and appid)
    return {"installation": kind, "mode": mode, "prepared": prepared,
            "setup_complete": kind == "manual" or (kind == "managed" and (not first_setup or shared_ready)),
            "shortcut_appid": appid, "can_switch": (prepared or repairable) and session,
            "supported_session": session, "desktop_backend": backend, "recovery_pending": recovery,
            "personal_enabled": personal.enabled(), **fullscreen_installer().status(UNIT.parent),
            **browser_config.status(STATE_DIR / "chrome-accessibility.json")}


def configure_personal(selection):
    if selection == "clear":
        personal.clear()
    else:
        personal.set_enabled(selection == "on")
    # A running keyboard drops in-flight suggestions. A stopped one reads the
    # preference on its next launch, including when the user is in Steam mode.
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        import dbus
        try:
            bus = dbus.SessionBus()
            name = "local.deck.PlasmaKeyboard"
            bus.call_blocking(bus.get_name_owner(name), "/Pads", name,
                              "PersonalSettingsChanged", "", (), timeout=1)
        except dbus.DBusException:
            pass


def restore_snapshot(previous):
    # Always stop first if the previous session was inactive. ExecStopPost
    # releases the temporary controller profile and the bridge's popup guard.
    if not previous["active"]:
        cmd("systemctl", "--user", "stop", UNIT_NAME)
    cmd("systemctl", "--user", "enable" if previous["enabled"] else "disable", UNIT_NAME)
    set_method(previous["method"])
    set_policy(previous["policy"])
    if previous["active"]:
        cmd("systemctl", "--user", "start", UNIT_NAME)
    else:
        unload_popup_guard()
    verify_settings(previous)


def verify_settings(expected, available=False):
    # Cold start also builds the completion and morphology indexes on the Deck.
    wait_time = 12 if available else 3
    until = time.monotonic() + wait_time
    retry = available and expected["method"] == str(ENTRY)
    while True:
        actual = snapshot()
        panel = panel_state()
        if actual == expected and (not available or panel["available"]) and (actual["policy"]["mode"] or not panel["visible"]):
            return
        now = time.monotonic()
        if now >= until:
            if not (retry and actual == expected and not panel["available"]):
                raise RuntimeError("KWin or the user service did not apply the selected keyboard settings")
            # KWin can miss the input-method change even when kwinrc and the unit agree.
            retry = False
            reload_input_method()
            until = time.monotonic() + wait_time
        time.sleep(.08)


def resume_interrupted(settings):
    if "pending" in settings:
        restore_snapshot(settings["pending"])
        settings = {k: v for k, v in settings.items() if k != "pending"}
        store_mode(settings)
    return settings


def switch_mode(state, choice):
    if desktop_backend() != "wayland":
        raise RuntimeError("Use the keyboard switcher in KDE Plasma Desktop Mode on Wayland")
    kind, prepared, _ = installation(state)
    if kind not in ("managed", "manual") or not prepared:
        raise RuntimeError("The keyboard adapter is missing or its service belongs to another installation")
    settings = resume_interrupted(load_mode())
    first_setup = kind == "managed" and not state.get("enabled", False)
    if choice == "steam" and first_setup:
        # prepare only installed files. Keep the preexisting input method and
        # visibility policy until the first explicitly requested activation.
        return
    before = snapshot()
    if effective_mode(before) == choice and not first_setup:
        if choice == "steam":
            cmd("/usr/bin/python3", str(APP / "profile.py"), "leave")
            unload_popup_guard()
        elif not panel_state()["available"]:
            reload_input_method()
            verify_settings(before, available=True)
        return
    store_mode({**settings, "pending": before})
    original_policy = before["policy"]
    try:
        if choice == "steam":
            # Stop the bridge before disabling its input method. An in-flight
            # chord restores its temporary KWin policy as the service exits.
            cmd("systemctl", "--user", "disable", "--now", UNIT_NAME)
            cmd("/usr/bin/python3", str(APP / "profile.py"), "leave")
            unload_popup_guard()
            expected_policy = {"raw": "0", "mode": 0}
            plasma_policy = settings.get("plasma_policy", before["policy"])
            if effective_mode(before) == "plasma":
                plasma_policy = policy_now()
                original_policy = plasma_policy
            if not plasma_policy["mode"]:
                plasma_policy = {"raw": None, "mode": 1}
            target_method = before["method"]
            if target_method == str(ENTRY):
                target_method = settings.get("steam_method", state.get("previous_method"))
                if target_method == str(ENTRY):
                    target_method = None
            set_policy(expected_policy)
            set_method(target_method)
            expected = {"active": False, "enabled": False, "method": target_method, "policy": expected_policy}
            verify_settings(expected)
            settings["plasma_policy"] = plasma_policy
            settings["steam_method"] = target_method
        else:
            if before["method"] != str(ENTRY):
                settings["steam_method"] = before["method"]
            if first_setup:
                enable(state)
            else:
                cmd("systemctl", "--user", "enable", "--now", UNIT_NAME)
                set_method(str(ENTRY))
            restored = settings.get("plasma_policy", before["policy"])
            if not restored["mode"]:
                restored = {"raw": None, "mode": 1}
            set_policy(restored)
            expected = {"active": True, "enabled": True, "method": str(ENTRY), "policy": restored}
            verify_settings(expected, available=True)
        settings.setdefault("original_policy", original_policy)
        settings["applied_policy"] = expected["policy"]
        settings["mode"] = choice
        store_mode(settings)
    except Exception:
        # Leave the on-disk snapshot in place until complete rollback. A later
        # operation can recover after interruption of either half of a switch.
        if snapshot() != before:
            restore_snapshot(before)
        store_mode({k: v for k, v in load_mode().items() if k != "pending"})
        raise


def runtime_changes(state):
    changes = []
    for name in RUNTIME_FILES:
        target = APP / name
        new_data = (PACKAGE / "src" / name).read_bytes()
        old = state["files"].get(str(target))
        if target.is_symlink() or (target.exists() and (not old or not target.is_file())):
            raise RuntimeError(f"An unmanaged or modified file exists: {target}")
        if target.is_file():
            old_data = target.read_bytes()
            if old_data == new_data:
                if old != digest(new_data) or (name == "keyboard.py" and not os.access(target, os.X_OK)):
                    changes.append(name)
                continue
            if digest(old_data) != old:
                raise RuntimeError(f"An unmanaged or modified file exists: {target}")
        changes.append(name)
    return changes


# Known desktop files from released versions and the original manual Deck install.
# Early manual installs carried their own shortcut ID and layout discovery in
# profile.py. Replace only its verified controller-template functions.
# The second bridge hash and the two field-return hashes identify the tested
# pre-release build that preceded the final KWin script lifecycle fix.
MANUAL_BASELINES = {
    "native_symbols.py": {None},
    "x11_symbols.py": {None},
    "trackpad_settings.py": {None,
                             "ea99019353d2a7b6d765ce1a8ad4c5c2301e127fd6db96591b254bba544b36b4"},
    "DeckSuggestions.qml": {None},
    "DeckWorker.js": {None},
    "popup.py": {"fceb75d775384e952332ddc9edcd62a0a29720fc0a3cd8f35e69c448ff1b2147"},
    "haptics.py": {"05a4e9b9d3e898c358f864a77048c6baf0a3b107fe26e842ec2381140c73be50"},
    "DeckHold.qml": {"951da631d97dc1a48fc4b875649a5a0cd11d9cdf088b58fadb575e24f74467ae"},
    "clipboard_text.py": {None},
    "DeckAppearance.qml": {"f06156cd5e5a38f547bd2ef62701a4d3d2719fbdd0e3d34f93618d9c3048a37e",
                           "61b27644554d03064f89b24dc831d7eba5f1fe4986208048501f892b73bd3981",
                           "038f11d8b9a7545a3e5e81f83c7aa1385fcfe9255136df9ad5d597685f14f3ec"},
    "DeckPasteKey.qml": {None},
    "DeckNumberRow.qml": {None, "e70cac3a1fdc49edfcc6740d0e81006100ebccede89540d45c21f8dc1ac72724"},
    "DeckAlternates.js": {None, "1fa3d4067c4c93d11255b25113fdc5c266c528233267e01653f00e3882a83ed2",
                          "241846936a61e9acbc4878c09606003851de772bbdbba3134c845fafb789ffc1",
                          "f5e48bae5358daf1d5e6a6597069dc3ab69af2c804f0eb997896f21232c50914",
                          "ff6663f7b59a22d2f40525343f9e903096a5a4936b430a39c02a2b2025f7e4cb"},
    "DeckKeyHint.qml": {None, "b4e707c3b95cb95bd654ca2a516accac1557efdf67edcd248c85523760dd56a5",
                        "1d2c644337cb5ae347b1e67c7a79e1817f294ed6e85a526e0d7ae0c93e172b86",
                        "386dea4d5f2d2c1302dc76269593360d374236b708f5231d8700eaaf93343827"},
    "bridge.py": {"b9247ec44a1a1223d0ceb738bcb98b5bf3da2ac8bff51e3635cbdcf7b9258891",
                  "8d6e4bb10beeef572cea745be2eaf3b144b53b0be991a2a080f6d3c4a02574ee",
                  "b65973bf169ae7aad7151846b004beecb81df4e82de463fdd4d12610c134c324",
                  "0d8e428f0a274678b19f3380c41b5d6512823b09771e61adbd6fa8bef8be023f",
                  "ae15a10f82cb2bc43100fee0ceea2dc840225293b5a3a09fcfe25cb77baeaa76",
                  "929c810fc4d5d9783f1a84b601a78b79b51ff5ec39038608cee5021d0f696966",
                  "0011fb687fd360bdd33ad6ad0790889befceeba21af8ab7df7c837bb9ed059c6",
                  "4f8c552c2876086b851b9a85d31b73b83a7a6ac34db80f8b1c705d1f58d746e3",
                  "6c5f21c6d9891896a491e8124d9b20d34428d3abcc6822cb368fcd3e625a4138",
                  "520f6ebe46207976b75f2051591ba401d33c88ec29537bf676fb52d1eb1a8004",
                  "3361f29e8a5c10394c64959717f6738ca3c41eb83248f9261dc0f0c0e76ba340",
                  "d474e77712693c000117329cdc13a825a53b85d8d33adc22bfe69001a810d50b",
                  "1c616ba2583bb84ac2b7b43a5197d84c6ad0e63ff784854140d4ad8995820a3e",
                  "e7bbda3f4c795cb62f569b165026d042d2c008ffff93049c55aa0f37120c0326",
                  "a04d282acafb61af800671b7beb6de86fb502eed6b1480bc8436c96698961595",
                  "6f807f4ea64e096f3e6a24c33b2bd7dfe11f50333b40162da2078c8f23cc9a69"},
    "chord.py": {"15faef7fe5a065b4258474d7ffd13dc65985f622533bff9e50a1f8268c4f9e71",
                 "9b669812600daf5f6dc857a9d79a7ca1d00359fd8774a01ffce8a6dcfb5f7082",
                 "3d062d4b6654834221588353e175fa67b3293b721e8f51b782899ae562702192",
                 "df456826910000a548e7e9fe2de2ae44c7341f56df9232376612fd78c7de6eb8"},
    "field_return.py": {"b67f64ed57287e1ef39edc9c1b1c684917e89a31869b95ca0b308d14c49ca085",
                        "e78858ba9c481c4f5df3bf458bd925e6b6406c265f758dd55fec5bf06f7610ec",
                        None, "0728de06b9c7d127ae395c4d8e51220965394ee8c466c97cf7a15822a39b4481",
                        "46d2500e5df212bbf17ed802b8b60a28db13e9af0774bfdb7ebcb9281fa5a759",
                        "ff12d5c27b7b88012af6827d2426e5a46ebb5965d2efa2e057ea235bcd1ed6fd"},
    "DeckSelector.qml": {"7ea9577d44e6e1f1d7e325563b1668286ad8d8d0d5de237051411b92b423c3f5",
                         "2c17cc46eff4b3dca06c7eae1ef9b9a173014ec2fc88a0ca60ae2a0f8e1dca80",
                         "b346b30d5b11a91aac0284b6d52c3eea1ce90ab3caba1ac51d382f19e7f8e241",
                         "a486bb233c4a0b090829c5d9088299a27077fd85787f00635c9cf513896b3e37",
                         "52834dd6b3eb198c67d7498168e8ca4cd627dd5935949ec9be0a9a8823792b27",
                         "b91588a57bd944eba1e73d5dc29663419a65d885430017a6ec2c4b06b62c9221",
                         "4d2ebcc7748007733c54bc4589fa3293fa1d8a9442c15d5540857bb92c01a9c4",
                         "39b6bf085b2f1d64f428979fd1d163365f84cb4b63882347fd3171f4d7993753"},
    "suppress-steam-osk.js": {"a014b5088486c6df9719f3c57d910ec55f28e7bad6afd3ce686852668fb89c03",
                              "3c89b9d680714acdba78c18262b20fbfcf78a83de2fb5a9eba72aacf4ad819b2"},
    "browser-field-return.js": {None, "356ada906b29bdf16ab48322eec199815785c85841fb923bd01b965b6f004140"},
    "keyboard.py": {"d1dcc86bf4dd06c460a5ed33dbe7f7de90597f7cff038f9dc2506020f18f0355",
                    "493ee2a751ae7fccc340b5e79cb6442532085262f483d32a42090671545b6896",
                    "2fe8c9d13610c8b030ce243d953d5d3de70db52a21059f0f003f8f9ed2bdac7c",
                    "f71261e67e522ad08eb7f341cce7f832e6403f82afddcf3cca8aa768c0991087",
                    "341e0627c2b890fb601377aa102c5c1b3334ef12f3cf1f7d8b98a0029157a5d6",
                    "a64b79391cb01087bb28b4d61021a93626df0095e0f409552fadad59d1751eb6",
                    "2ce8338d3cb04a6e2ed5f63d7b62dcfd09ab00d45e28d798e16cb3e59ad43436",
                    "0d35dfb80ff388fdedb76caa71e22de9236a92006e06b5dad10a1a242f4db6b5",
                    "d7213a1658ad60d55064d772ef90a0dc09a7c443649fe19def05301c8c1667a9",
                    "e15c89077dedb8fd93bc9845bff511f3934bc1aed3fcc7f531bc3c0d0e8ff9b6"},
    "DeckWordRow.qml": {"d0926b54fa704c131e0af4b3fd153fe0f140b5d159d430a56a55592242b93b2e",
                        "0616ee5748b43a52ce69168ce97add0549d2741795c8dcb76ea7769cdb8b8b19",
                        "9e563f18f543511c7fa27a2b58adc853b0d95c6b4a6982bea074d7265feb6500",
                        "61a573d422dff032fe33faa954f3af2d00fa40be7b56c4cb4deb897d008fd076",
                        "526f582463564181a9f4eb979d4d80d6fd07504b0497db8bdcdbe9c2e06788c8",
                        "355accf4b9bb1b6a22e13f3c7e8bf8a9325808e18924d859efa4ea61c98fc259"},
    "DeckPrediction.js": {"2feae45804194b627a509f5e70c4632751b02ebda6992b11a5d8ed5e477d014e",
                          "dc79570e198aab73dbc56549e7d8cb8bf1287cef4dfaa419d2eae7751e8516e7",
                          "53c5d3dba00cb4413a77d21042594454aadb2222662b2e636c1f2f3e9902532b"},
    "DeckGrammar.js": {"2fef46924fecb49554a65be796d4641674bf3b97237132935f4ea3d7f4d4d6a3"},
    "words/ru.txt.gz": {"50c4576756edba78983e0bd33a16ce6c92dd0a36ec321b729e6e230ec9aa3d15",
                        "1f6cfe3e8229c1b29b194213a98ce497ca080196d5506c73e57bbd2d6a224f01"},
    "words/en.txt.gz": {"6c1cc8222238187d48645a655989ccb811192ff74b242fdd971ba94a6750e1f3",
                        "4c0c37286facd70c3f0a3bb365873e8aee1ecb970a799d267a2a5ad5e7410d06"},
    "words/ru-next.json.gz": {"daba29f78d83c5be963e3ff09a5c11cda76fae532ab21ae7f33e6c1fb88b0310",
                              "ae2b47d5ba9ad3e77e11249ab660ca75f9f0f2fc16bb46edb7e94b8de20c6eaa"},
    "words/en-next.json.gz": {"5c873656b8cc4d48b933b5040fecd67ffd22556d22dcd6c2df2f55d7c2447be8",
                              "14c5749889c6e0226ca009612b924671579e817efc039da990fde24abf2abda5"},
    "words/ru-morph.json.gz": {"513676bea8b4a987ba64e5dc8c1f146bb572c7f2f088cc18373d2aee1fe13b22",
                               "9085e5b72744e16a4dd1d381dc9547aa154dd6406099835b4d4d4c2b089cd96c"},
    "words/NOTICE.md": {"2df04eb33e175552c785e9310269cf42390433b19a40162e32568cd85548be22",
                        "d8f89bc39fa0a051ab13fe7b1d463c7ad69da97bec1097dc38171baaf740adb6"},
    "personal.py": {"c1b792a3fc6563e5ec42f7c5dee7ef9494afa692b25c8f99d2b1a6b118c414cf",
                    "1886fa6bef526fe127d3fcbe93a0bfb0f4b9f2ee7a8b2e18a8b2677fb674bd71",
                    "f8165b1a13ae2db6a7c39acf1e43b9fe999607b3e0bcc39107e97e7de8f56a7c",
                    "1cbb08b164ce3ffa0efd5eb5db5e1dd040aa6dbd6a0d2b44237509cce7ac9a84"},
    "DeckGameWordRow.qml": {"bee494a729f495237a239fa53161698f294734622d9f8860048ea6f5d18c1046",
                            None, "c1f13df31c87907538b2b8ffdfa5bdc610aa72e9e30c956edad7cdedabcb311c",
                            "a45dc709383e80861745fe7c6c954f1eb0032b6e9221d9825afe5319f2eb4015"},
    "appearance.py": {"e487dd18081f238fd644bcd2aec0d68d708ffdf7d58643af8069731300b79646",
                      "7f97135379eeca20d06732f7f49d574a23e54aff5f9d4598949525ed1173b7cf",
                      "39421c4c14e411cd7504e3e65748676d0e5d8a20371d73c28cdc253e1361deb3"},
    "DeckPalette.qml": {"5e981ee5bd31a0a1715d7480662dfffb23e25b149f4326f56171f2e98b404689",
                        "10fb1f1fcbbf65e986888bf226ad474681b12a29c454767e024f1c3e95e1f44b",
                        "79bae882d742bb90efac4316d984a986da6401bae29a4263308defd565eed652",
                        "3f28fab98f2e5fd7a81e00a9625150eb05ad083b3444b0264bcbfd6fd9d58736",
                        "596672cf7a1c54ed302c70cc0f6a7f60bb7b8abef07878d3343d3e6c24a514a8",
                        "7bd38ef6ba0f5db73274f915f159702cdc7a108d3f41caffd14b24855963ac93"},
    "DeckLearning.js": {"f9e0b4fe393be63260ef822c5c2d7f8102e6cae6fc2b46b46e9f0ade9916e5e9",
                        "c69785f8f3991ead65cf531965773988d9b7cd03ab8d9d82efb61dc333290fa6",
                        "c1000b3852672ec8ff04a79feb51b0ea8c640311e6b3e54e38a0941839ffc737"},
    "DeckPersonal.qml": {"f596ab5aa967de4df1c806c093c42f8455c3c913832f06bfa3023733cab718e5",
                         "3c092d849872a5706a5f1b22c2fe6f9bb0fb8e7858b8e86b21c82d12a471d942"},
}
OLD_PROFILE_BLOCK = "27441fbd2a7e9d4397b9d1107ba6dc43f059fb967d7daf11b446209cac6ed00b"


# SHA-256 of the activation block in the original manager and manual installs.
OLD_PROFILE_ACTIVATION = {
    True: "82223dfaf7593490d4eb6dc3afdee07a77609251225512091694f01ba441f32a",
    False: "2ade22e964c101474c63d9fc72b0cb0f8c9b59a5266a9215e2b7e6ef86b77f81",
}


PROFILE_ACTIVATION_V0110 = {
    True: "a81798fe590e365142f6203179b3d130634dbab052c7a1e61004f652a8e226db",
    False: "2171469bac19c3767443e92e5d4147167bac2c8ede1de3efaa9c4729dd124f9c",
}


PROFILE_ACTIVATION_V0111 = {
    True: "959b8c5dfb171a7ea6c8bd0bcd1203b345b19d661385adf0dc7f367843c8ccbf",
    False: "07be09f2699f86170f54e69762b6af63f435578c4a2cd1595f8ad718565e4fe0",
}


PROFILE_ACTIVATION_V0111_LOCAL = {
    True: "18f6e049e792bc05105c36767f4aee74929586fd14a6c4caef982b64ce21906c",
    False: "782ed75f7c5fe6784a9f8815ca2850cd5e37d7de98ce090ad54c47f2d76b90d5",
}


def upgrade_manual_profile(current, wanted):
    if current is None:
        return None
    start, stop = b"def controller_mappings(", b"def watch_refresh("
    bindings = wanted[wanted.index(start):wanted.index(stop)]
    if bindings not in current:
        old_start = b"def default_button_binding("
        if current.count(old_start) != 1 or current.count(stop) != 1:
            return None
        begin, end = current.index(old_start), current.index(stop)
        if digest(current[begin:end]) != OLD_PROFILE_BLOCK:
            return None
        current = current[:begin] + bindings + current[end:]

    # Manual profiles have their own AppID and predate the managed install's
    # digest file. Patch only the verified activation code and retain both.
    start, stop = b"    expected = inherited_template(source)", b"\n\ndef main("
    if current.count(start) != 1 or current.count(stop) != 1:
        return None
    begin, end = current.index(start), current.index(stop)
    previous = current[begin:end]
    activation = wanted[wanted.index(start):wanted.index(stop)]
    managed = b"atomic_text(TEMPLATE_DIGEST," in previous
    if not managed:
        write_digest = b"        if refresh:\n            atomic_text(TEMPLATE_DIGEST, hashlib.sha256(expected.encode()).hexdigest())\n"
        if activation.count(write_digest) != 1:
            raise RuntimeError("Unrecognized managed Steam profile activation code")
        activation = activation.replace(write_digest, b"")
    if previous == activation:
        return current
    known = (OLD_PROFILE_ACTIVATION, PROFILE_ACTIVATION_V0110, PROFILE_ACTIVATION_V0111,
             PROFILE_ACTIVATION_V0111_LOCAL)
    if digest(previous) not in {version[managed] for version in known}:
        return None
    return current[:begin] + activation + current[end:]


def manual_runtime_updates(known_runtime=None):
    updates = {}
    for name in (*MANUAL_BASELINES, "profile.py"):
        path = APP / name
        if path.parent.is_symlink() or path.is_symlink() or (path.exists() and not path.is_file()):
            raise RuntimeError(f"Manual installation contains a modified file: {path}")
        current = path.read_bytes() if path.is_file() else None
        wanted = (PACKAGE / "src" / name).read_bytes()
        if current == wanted:
            continue
        if current is not None and known_runtime and known_runtime.get(name) == digest(current):
            updates[name] = (current, wanted)
            continue
        if name == "profile.py":
            merged = upgrade_manual_profile(current, wanted)
            if merged is not None:
                if merged != current:
                    updates[name] = (current, merged)
                continue
        elif (digest(current) if current is not None else None) in MANUAL_BASELINES[name]:
            updates[name] = (current, wanted)
            continue
        raise RuntimeError(f"Manual installation contains a modified file: {path}. "
                           "Merge the Decktil update with your local changes before applying it.")
    return updates


def restore_all(fullscreen, pending):
    # Stop new fullscreen workers before restoring the desktop service they depend on.
    if pending["fullscreen"] and pending.get("fullscreen_touched"):
        fullscreen.disable(UNIT.parent)
    if "backup" in pending:
        backup = STATE_DIR / pending["backup"]
        written = pending.get("runtime_written", pending.get("manual_written", {}))
        for name in pending.get("backed_up", pending["changes"]):
            target = APP / name
            expected = written.get(name)
            if name == "steam-shortcut.json" and pending["manifest"] is not None:
                expected = load_manifest()["files"].get(str(target))
            if expected is not None and (target.is_symlink() or not target.is_file()
                                         or digest(target.read_bytes()) != expected):
                continue
            previous = backup / name
            if previous.is_file():
                save(APP / name, previous.read_bytes(), previous.stat().st_mode & 0o777)
            else:
                (APP / name).unlink(missing_ok=True)
    if pending.get("desktop") is not None:
        restore_snapshot(pending["desktop"])
        if pending.get("changes") and pending["desktop"]["active"]:
            if pending.get("reload_method") and pending["desktop"]["method"] == str(ENTRY):
                reload_input_method()
            cmd("systemctl", "--user", "restart", UNIT_NAME)
    if pending["fullscreen"] and pending.get("fullscreen_touched"):
        fullscreen.restore(UNIT.parent, pending["fullscreen"])
    if pending["manifest"] is not None:
        record(pending["manifest"])
    store_mode(pending["mode"])
    finish_transaction(pending)


def finish_transaction(pending):
    transaction_file().unlink(missing_ok=True)
    if "backup" in pending:
        shutil.rmtree(STATE_DIR / pending["backup"], ignore_errors=True)


def switch_all(state, choice, *, uninstall=False, on_ready=None, known_runtime=None):
    """Commit a new manager launcher only after activation, while rollback is possible."""
    if desktop_backend() == "x11":
        return x11_adapter().switch(state, choice, uninstall=uninstall, on_ready=on_ready)
    if not desktop_session():
        raise RuntimeError("Use the keyboard switcher in KDE Plasma Desktop Mode on Wayland")
    fullscreen = fullscreen_installer()
    # The two user services share Steam's temporary controller profile.
    # An update or rollback must not release it under another active desktop.
    x11_unit = UNIT.with_name("decktil-x11.service")
    if x11_unit.is_file() and fullscreen.unit_flags(x11_unit.name)["active"]:
        raise RuntimeError("An X11 keyboard service is still active. Close the other desktop session first.")
    base = fullscreen.base_directory()
    base.mkdir(parents=True, exist_ok=True)
    with (base / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if transaction_file().exists():
            restore_all(fullscreen, json.loads(transaction_file().read_text()))
            state = load_manifest()
        resume_interrupted(load_mode())
        kind, prepared, _ = installation(state)
        repairable = kind == "managed" and not prepared and managed_runtime_repairable(state)
        has_desktop = (kind in ("managed", "manual") and prepared) or repairable
        if not has_desktop and choice == "plasma":
            raise RuntimeError("The keyboard adapter is missing or its service belongs to another installation")
        before = fullscreen.capture(UNIT.parent)
        if not has_desktop and all(flags is None for flags in before["units"].values()):
            if uninstall:
                fullscreen.uninstall(UNIT.parent)
            return
        manual = manual_runtime_updates(known_runtime) if choice == "plasma" and kind == "manual" else {}
        changes = runtime_changes(state) if kind == "managed" and (choice == "plasma" or repairable) else list(manual)
        if repairable and choice == "steam":
            # Restore just the missing files needed by the desktop switch and
            # the profile's leave action, without upgrading the other modules.
            changes = [name for name in changes if not (APP / name).is_file()
                       or (name == "keyboard.py" and not os.access(APP / name, os.X_OK))]
        # Verify all host dependencies and the immutable snapshot before switching anything.
        release = fullscreen.prepare_release() if choice == "plasma" else None
        pending = {"desktop": snapshot() if has_desktop else None, "fullscreen": before,
                   "mode": load_mode(), "manifest": load_manifest() if MANIFEST.exists() else None,
                   "changes": changes, "fullscreen_touched": False,
                   "runtime_written": {name: digest(manual[name][1] if name in manual else
                                       (PACKAGE / "src" / name).read_bytes()) for name in changes}}
        pending["reload_method"] = bool(changes) and (not manual or any(
            name == "keyboard.py" or name.startswith(("Deck", "words/")) for name in manual))
        backed_up = list(changes)
        if choice == "plasma" and kind == "managed" and not state.get("enabled"):
            # enable() creates or refreshes the helper AppID before checking Steam.
            # Roll it back together with its old manifest to keep first setup retryable.
            shortcut = APP / "steam-shortcut.json"
            if shortcut.is_symlink() or (shortcut.exists() and (not shortcut.is_file()
                    or digest(shortcut.read_bytes()) != state["files"].get(str(shortcut)))):
                raise RuntimeError(f"An unmanaged or modified file exists: {shortcut}")
            backed_up.append("steam-shortcut.json")
        if backed_up:
            backup = Path(tempfile.mkdtemp(dir=STATE_DIR, prefix="runtime-backup-"))
            pending.update(backup=backup.name, backed_up=backed_up)
            for name in backed_up:
                if (APP / name).is_file():
                    (backup / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(APP / name, backup / name)
        save(transaction_file(), json.dumps(pending).encode())
        try:
            for name in changes:
                if name in manual:
                    path = APP / name
                    current = path.read_bytes() if path.is_file() else None
                    if path.is_symlink() or current != manual[name][0]:
                        raise RuntimeError(f"Manual installation changed during the update: {path}")
                    save(path, manual[name][1], path.stat().st_mode & 0o777 if current is not None else 0o644)
                else:
                    managed_file(state, APP / name, (PACKAGE / "src" / name).read_bytes(),
                                 0o755 if name == "keyboard.py" else 0o644)
            pending["fullscreen_touched"] = True
            save(transaction_file(), json.dumps(pending).encode())
            if choice == "plasma":
                fullscreen.install_files(UNIT.parent, release)
            else:
                fullscreen.disable(UNIT.parent)
            if has_desktop:
                switch_mode(state, choice)
            if choice == "plasma":
                if changes and pending["desktop"]["active"]:
                    # Reload the updated desktop bridge and let KWin relaunch its input method.
                    if pending["reload_method"]:
                        reload_input_method()
                    cmd("systemctl", "--user", "restart", UNIT_NAME)
                    check = snapshot()
                    if effective_mode(check) != "plasma":
                        raise RuntimeError("KWin did not reload the updated keyboard")
                    verify_settings(check, available=True)
                fullscreen.activate()
                if on_ready is not None:
                    on_ready()
            finish_transaction(pending)
        except Exception:
            restore_all(fullscreen, pending)
            raise
        if uninstall:
            fullscreen.uninstall(UNIT.parent)


def remove(state, *, x11_only=False):
    if not MANIFEST.exists():
        print("No managed installation.")
        return
    if not x11_only:
        settings = resume_interrupted(load_mode())
        if str(UNIT) in state["files"] and UNIT.exists():
            cmd("systemctl","--user","disable","--now",UNIT_NAME)
        if "original_policy" in settings and policy_now() == settings.get("applied_policy"):
            set_policy(settings["original_policy"])
        if "previous_method" in state and method()==str(ENTRY):
            set_method(settings.get("steam_method", state["previous_method"]))
    remove_offline_binding(state)
    # The runtime regenerates this template when desktop bindings change.
    # Its most recent generated hash distinguishes that from a user's edit.
    digest_file = STATE_DIR / "template.sha256"
    generated = digest_file.read_text().strip() if digest_file.is_file() else None
    for key,checksum in list(state["files"].items()):
        path=Path(key)
        if not path.exists() and not path.is_symlink():
            continue
        accepted = {checksum, generated} if path == TEMPLATE else {checksum}
        if not path.is_symlink() and path.is_file() and digest(path.read_bytes()) in accepted:
            path.unlink()
        else:
            print(f"Keeping locally modified file: {path}")
    cmd("systemctl","--user","daemon-reload")
    digest_file.unlink(missing_ok=True)
    MANIFEST.unlink()
    if not x11_only:
        store_mode({})
    print("Removed the adapter. In Steam, remove the non-Steam shortcut ‘Deck Plasma Keyboard Controls’.")
    print("Use Manage → Remove non-Steam game. Your desktop controller layout was not edited.")


def check_trackpads():
    from controller_recovery import RecoveryError, probe_trackpads

    if os.geteuid() == 0 or not desktop_session() or os.environ.get("GAMESCOPE_WAYLAND_DISPLAY"):
        raise RecoveryError("probe_context")
    try:
        import dbus
    except ImportError:
        raise RecoveryError("probe_context") from None
    try:
        # Use the same read-only screen-lock signal source as the desktop bridge.
        bus = dbus.SessionBus(private=True)
    except dbus.DBusException:
        raise RecoveryError("probe_context") from None

    try:
        screen = bus.get_object("org.freedesktop.ScreenSaver", "/ScreenSaver", introspect=False)
        profile = module(PACKAGE / "src/profile.py")
        # Reading the Steam registry is only a guard; never issue a Steam command.
        def allowed():
            try:
                return (not screen.GetActive(dbus_interface="org.freedesktop.ScreenSaver", timeout=.25)
                        and not (profile.steam_pid() and profile.running_game()))
            except (dbus.DBusException, OSError, ValueError):
                return False
        return probe_trackpads(allowed)
    except (dbus.DBusException, OSError, KeyError, ValueError):
        raise RecoveryError("probe_context") from None
    finally:
        bus.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "bind", "enable", "remove", "status", "mode", "disable", "personal", "chrome", "reset-trackpads", "check-trackpads"))
    parser.add_argument("selection", nargs="?")
    args=parser.parse_args()
    choices = {"mode": ("plasma", "steam"), "personal": ("on", "off", "clear"), "chrome": ("on", "off")}
    if args.action in choices:
        if args.selection not in choices[args.action]:
            parser.error(f"{args.action} requires one of {', '.join(choices[args.action])}")
    elif args.selection is not None:
        parser.error(f"{args.action} takes no selection")
    if args.action == "personal":
        configure_personal(args.selection)
        return
    if args.action == "status":
        print(json.dumps(status(load_manifest()), ensure_ascii=False))
        return
    if args.action == "check-trackpads":
        from controller_recovery import RecoveryError
        try:
            print(json.dumps(check_trackpads()))
        except RecoveryError as error:
            sys.exit(error.code)
        return
    STATE_DIR.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (STATE_DIR/"setup.lock").open("a") as lock:
        if args.action == "reset-trackpads":
            from controller_recovery import RecoveryError, reset_trackpads
            # A click while another manager is busy must never queue a later reset.
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                sys.exit("busy")
            try:
                reset_trackpads()
            except RecoveryError as error:
                sys.exit(error.code)
            return
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "chrome":
            browser_config.configure(args.selection, STATE_DIR / "chrome-accessibility.json")
            return
        state=load_manifest()
        if args.action in ("mode", "disable"):
            switch_all(state, args.selection or "steam")
        elif args.action == "enable":
            switch_all(state, "plasma")
        elif args.action == "remove":
            if desktop_backend() == "x11":
                x11_adapter().remove(state)
            else:
                switch_all(state, "steam", uninstall=True)
                if MANIFEST.exists():
                    x11_adapter().uninstall()
                remove(load_manifest())
                browser_config.configure("off", STATE_DIR / "chrome-accessibility.json")
        else:
            {"prepare":prepare,"bind":bind,"enable":enable,"remove":remove}[args.action](state)


if __name__=="__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.CalledProcessError) as err:
        sys.exit(str(err))
