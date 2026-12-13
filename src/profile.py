#!/usr/bin/python
"""Temporarily use the Deck keyboard controls on the Plasma desktop."""
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time

STEAM = Path.home() / ".steam"
ROOT = STEAM / "steam"
TEMPLATE = ROOT / "controller_base/templates/deck_plasma_keyboard.vdf"
TEMPLATE_DIGEST = (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
                   / "deck-plasma-keyboard/template.sha256")
DESKTOP = 413080
# Steam chooses a local AppID when importing the helper shortcut.
SHORTCUT = Path(__file__).with_name("steam-shortcut.json")
def shortcut_app_id():
    try:
        app_id = json.loads(SHORTCUT.read_text())["appid"]
    except FileNotFoundError:
        return None
    if type(app_id) is not int or not 0x80000000 <= app_id <= 0xffffffff:
        raise RuntimeError("Invalid Steam helper shortcut AppID")
    return app_id

KEYBOARD = shortcut_app_id()
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
STATE = RUNTIME / "deck-plasma-steam-profile.json"
ACTION = re.compile(r'("(?:(?:left|right)_(?:trackpad|trigger)) )active(")')
FOCUS = re.compile(r"Queueing activation for controller: (\d+) app: (-?\d+)")
LOADED = re.compile(r"Loaded Config for Local Selection Path for App ID (\d+), Controller (\d+): (.+)")

def steam_start():
    pid = steam_pid()
    if not pid:
        raise RuntimeError("Steam is not running")
    info = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    start_ticks = int(info[19])
    boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(
        boot + start_ticks / os.sysconf("SC_CLK_TCK") - 1))


def recent_log(name):
    # Steam rotates its controller logs independently. Read further only when
    # the caller has not found its event, and ignore previous Steam sessions.
    cutoff = steam_start()
    current = ROOT / "logs" / name
    for path in (current, current.with_suffix(".previous.txt")):
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            stream.seek(0, 2)
            pos = stream.tell()
            carry = b""
            while pos:
                size = min(pos, 128 * 1024)
                pos -= size
                stream.seek(pos)
                lines = (stream.read(size) + carry).split(b"\n")
                carry = lines.pop(0) if pos else b""
                for raw in reversed(lines):
                    if not raw.startswith(b"["):
                        continue
                    line = raw.decode(errors="replace").rstrip("\r")
                    if line[1:20] < cutoff:
                        return
                    yield line


def atomic_text(path, content):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def steam_pid():
    try:
        pid = int((STEAM / "steam.pid").read_text().strip())
        if Path(f"/proc/{pid}/exe").resolve().name == "steam":
            return pid
    except (OSError, ValueError):
        pass
    return None

def running_game():
    registry = (STEAM / "registry.vdf").read_text(errors="replace")
    match = re.search(r'"RunningAppID"\s+"(\d+)"', registry, re.I)
    return match is None or int(match[1]) != 0

def force(app_id):
    subprocess.run(["/usr/bin/steam", "-ifrunning", f"steam://forceinputappid/{app_id}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, check=True)

def active_app(index):
    for line in recent_log("controller.txt"):
        match = FOCUS.search(line)
        if match and int(match[1]) == index:
            return int(match[2]) & 0xffffffff
    return None

def selected_path(index, app_id):
    for line in recent_log("controller_ui.txt"):
        match = CONFIG_LOAD.search(line)
        if match and int(match[1]) == app_id and int(match[2]) == index:
            # Only the most recent selection is evidence of actual ownership.
            local = LOADED.search(line)
            return (ROOT / local[3]).resolve() if local else None
    return None

DESKTOP_LOADED = re.compile(r"Loaded Config for [^:]*?Path for App ID (\d+), Controller (\d+): (.+)")
def desktop_source(wanted_index=None):
    seen = set()
    for line in recent_log("controller_ui.txt"):
        match = DESKTOP_LOADED.search(line)
        if not match or int(match[1]) != DESKTOP:
            continue
        index = int(match[2])
        if (wanted_index is not None and index != wanted_index) or index in seen:
            continue
        # The latest load wins per controller: skip an unrelated controller,
        # but never resurrect an older Neptune layout for the same controller.
        seen.add(index)
        path = (ROOT / match[3]).resolve()
        # A fresh Deck may use Valve's stock desktop layout. For custom
        # layouts derive only from the Neptune layout actually selected.
        if path == (ROOT / "controller_base/desktop_neptune.vdf").resolve() or (
            path.parent.name == str(DESKTOP) and path.name == "controller_neptune.vdf"
        ):
            return index, path
    raise RuntimeError("No current Steam Desktop Neptune layout found. Save a personal Desktop Layout in Steam first.")


def controller_mappings(layout):
    """Keep token offsets so changes to the helper preserve unrelated bindings verbatim."""
    tokens = (match for match in re.finditer(r'"(?:\\.|[^"\\])*"|[{}]|//[^\n]*', layout)
              if not match[0].startswith("//"))

    def read_pairs():
        pairs = []
        for name in tokens:
            if name[0] == "}":
                break
            value = next(tokens, None)
            if value is None or not name[0].startswith('"'):
                raise ValueError("Invalid Steam Input layout")
            pairs.append((name, read_pairs() if value[0] == "{" else value))
        return pairs

    return first(read_pairs(), "controller_mappings")


def children(pairs, key):
    return [v for n, v in pairs if n[0][1:-1] == key] if isinstance(pairs, list) else []


def first(pairs, key):
    return next(iter(children(pairs, key)), None)


def text(value):
    return value[0][1:-1] if isinstance(value, re.Match) else None


def stock_keyboard_binding(root):
    """Find a sole unambiguous X keyboard action in the default desktop action set."""
    default = next((p for p in children(root, "preset") if text(first(p, "id")) == "0"), None)
    sources = first(default, "group_source_bindings") or []
    diamond = next((text(group) for group, source in sources if text(source) == "button_diamond active"), None)
    if diamond is None:
        return None
    group = next((g for g in children(root, "group") if text(first(g, "id")) == diamond), None)
    button = first(first(group, "inputs"), "button_x")
    activators = first(button, "activators") or []
    if not isinstance(activators, list) or [text(name) for name, _ in activators] != ["Full_Press"]:
        return None
    bindings = first(activators[0][1], "bindings")
    if not isinstance(bindings, list) or len(bindings) != 1:
        return None
    name, value = bindings[0]
    binding = text(value)
    if text(name) == "binding" and binding and binding.split(",", 1)[0].strip() == "controller_action SHOW_KEYBOARD":
        return name.start(), value.end()
    return None


def keyboard_x_binding(layout):
    return stock_keyboard_binding(controller_mappings(layout))


def face_b_bindings(root):
    # In the helper the physical B is handled from HID. Remove Steam outputs for
    # all action sets and activators, including release, double-press and turbo.
    face_groups = {text(group) for preset in children(root, "preset")
                   for group, source in (first(preset, "group_source_bindings") or [])
                   if (text(source) or "").partition(" ")[0] == "button_diamond"}

    def commands(pairs):
        for key, value in pairs:
            if isinstance(value, list):
                yield from commands(value)
            elif text(key) == "binding":
                yield key.start(), value.end()

    for group in children(root, "group"):
        if text(first(group, "id")) in face_groups:
            for button in children(first(group, "inputs"), "button_b"):
                if isinstance(button, list):
                    yield from commands(button)


def inherited_template(source):
    original = source.read_text()
    if '"controller_neptune"' not in original or '"group_source_bindings"' not in original:
        raise RuntimeError("Unexpected Steam Deck desktop configuration")
    root = controller_mappings(original)
    spans = list(face_b_bindings(root))
    binding = stock_keyboard_binding(root)
    if binding:
        spans.append(binding)
    for start, end in sorted(spans, reverse=True):
        original = original[:start] + original[end:]
    result = ACTION.sub(r'\1inactive\2', original).replace(str(source), str(TEMPLATE.resolve()))
    return re.sub(r'(?m)^(\s*"title"\s*)"[^"\n]*"', r'\1"Deck Plasma Keyboard"', result, count=1)


def watch_refresh():
    # Steam normally opens the template on each activation. When the desktop
    # bindings changed, require a real read of the newly replaced inode.
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    if libc.inotify_add_watch(fd, os.fsencode(TEMPLATE), 1) < 0:  # IN_ACCESS
        os.close(fd)
        raise OSError(ctypes.get_errno(), "inotify_add_watch")
    return fd


def template_was_read(fd):
    try:
        return any(mask & 1 for _, mask, _, _ in struct.iter_unpack(
            "iIII", os.read(fd, 4096)))
    except BlockingIOError:
        return False


def wait_for(index, app_id, timeout=1.6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if active_app(index) == app_id:
            return True
        time.sleep(0.04)
    return False

def valid(state):
    return (steam_pid() == state["pid"] and not running_game()
            and active_app(state["index"]) == KEYBOARD
            and selected_path(state["index"], KEYBOARD) == TEMPLATE.resolve())

STEAM_UI = 769
OSK_RECOVERY_SECONDS = 5
STEAM_OSK = re.compile(r"Set OSK active ([01]) and appid (-?\d+)$")
CONFIG_LOAD = re.compile(r"Loaded Config for .*?Path for App ID (\d+), Controller (\d+):")


def osk_displaced(index, event_at, pinned):
    """Prove Steam's OSK just left a spurious URL-forced 769 profile."""
    if event_at is None:
        return False
    age = time.monotonic() - event_at
    if not 0 <= age <= OSK_RECOVERY_SECONDS:
        return False
    # Steam timestamps have one-second resolution. Anchor the log to the
    # observed desktop opening, never a previous keyboard in this session.
    earliest = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - age - 1))
    fallback = "OnFocusWindowChanged URL Forcing to window type: k_EWindowTypeGame, 769"
    stock_focus = "OnFocusWindowChanged On Screen Keyboard Forcing to window type: KB ActionSet, AppID 769"
    forced = closed = keyboard_focus = loaded = False
    for line in recent_log("controller_ui.txt"):
        if line[1:20] < earliest:
            return False
        focus = "OnFocusWindowChanged" in line
        if focus and line.endswith(fallback) and not closed:
            forced = True
        elif focus and line.endswith(stock_focus) and closed:
            keyboard_focus = True
        elif focus:
            # A game, Steam library or another real focus transition wins.
            return False
        config = CONFIG_LOAD.search(line)
        if config and int(config[2]) == index:
            if int(config[1]) != STEAM_UI:
                return False
            loaded = True
        match = STEAM_OSK.search(line)
        if not match:
            continue
        active, app = int(match[1]), int(match[2]) & 0xffffffff
        if not closed:
            if not forced or active != 0 or app != STEAM_UI:
                return False
            closed = True
        else:
            if not (active and keyboard_focus and loaded):
                return False
            if app != DESKTOP and not (pinned and app == KEYBOARD
                                       and selected_path(index, KEYBOARD) == TEMPLATE.resolve()):
                return False
            # The underlying foreground window can change without another
            # controller activation, for example when the user opens Steam.
            try:
                foreground = subprocess.run(
                    ["/usr/bin/xdotool", "getactivewindow", "getwindowclassname"],
                    capture_output=True, text=True, timeout=.4)
            except (OSError, subprocess.SubprocessError):
                return False
            return foreground.stdout.strip().lower() not in {"steam", "steamwebhelper"}
    return False


def forced_profile():
    """Return Steam's persistent URL-selected app, independent of the Guide action set."""
    for line in recent_log("controller_ui.txt"):
        if "OnFocusWindowChanged" not in line:
            continue
        if "On Screen Keyboard Forcing" in line:
            # The native OSK can briefly cover a still-pinned helper.
            continue
        match = re.search(r"OnFocusWindowChanged URL Forcing .*?, (?:AppID )?(-?\d+)$", line)
        # An automatic focus decision supersedes an older explicit pin.
        return (int(match[1]) & 0xffffffff) if match else None
    return None


def orphaned_index(wanted_index=None):
    """Find our held-over helper mapping while the calling bridge has a hidden panel."""
    try:
        if KEYBOARD is None or not steam_pid() or running_game():
            return None
        index, _ = desktop_source(wanted_index)
        if (active_app(index) == KEYBOARD
                and selected_path(index, KEYBOARD) == TEMPLATE.resolve()
                and forced_profile() in (None, 0, KEYBOARD)):
            return index
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def restore_desktop(index):
    # Only callers that just proved the active mapping belongs to the hidden
    # keyboard (or a verified displaced OSK) may briefly select Desktop.
    try:
        force(DESKTOP)
        if not wait_for(index, DESKTOP):
            raise RuntimeError("Steam did not restore its desktop mapping")
    finally:
        force(0)
    if not wait_for(index, DESKTOP, 0.24) and orphaned_index(index) == index:
        raise RuntimeError("Steam returned to the hidden keyboard mapping")


def release():
    if not STATE.is_file():
        index = orphaned_index()
        if index is not None:
            restore_desktop(index)
        return
    state = json.loads(STATE.read_text())
    if steam_pid() == state["pid"]:
        index = state["index"]
        current = active_app(index)
        # A close may beat the bridge's re-entry callback. Its existing lease
        # lets us check for a recent OSK round trip without taking over another UI.
        window_start = time.monotonic() - (OSK_RECOVERY_SECONDS - 0.5)
        displaced = (current == STEAM_UI and not running_game() and
                     osk_displaced(index, window_start, True))
        if forced_profile() == KEYBOARD or displaced:
            # Guide or a game can mask our URL pin. Clearing our own pin here
            # lets Steam choose what receives the input when Guide is released.
            force(0)
            if not running_game() and not wait_for(index, DESKTOP, 0.18):
                displaced = (active_app(index) == STEAM_UI and
                             osk_displaced(index, window_start, True))
                if displaced or orphaned_index(index) == index:
                    restore_desktop(index)
        elif orphaned_index(index) == index:
            restore_desktop(index)
    STATE.unlink(missing_ok=True)


def enter(event_at=None):
    if KEYBOARD is None:
        raise RuntimeError("Run setup.py enable after selecting the template in Steam")
    pid = steam_pid()
    if pid is None or running_game():
        raise RuntimeError("Steam desktop configuration unavailable")
    state = json.loads(STATE.read_text()) if STATE.is_file() else None
    if state and valid(state):
        return
    index, source = desktop_source()
    pinned = bool(state and state["pid"] == pid and state["index"] == index)
    current = active_app(index)
    if current != DESKTOP and not (current == STEAM_UI and osk_displaced(index, event_at, pinned)):
        raise RuntimeError("Steam Deck is not using its desktop configuration")
    expected = inherited_template(source)
    previous = TEMPLATE.read_bytes().decode("utf-8") if TEMPLATE.is_file() else None
    refresh = previous != expected
    replaced = False
    leased = False
    fd = None
    try:
        if refresh:
            atomic_text(TEMPLATE, expected)
            replaced = True
            fd = watch_refresh()
        # Parsing and replacing the template can race a Steam restart, a
        # controller change or a focus switch. Do not claim a new owner's
        # controls or clear a pre-existing lease if we never sent our URL.
        if desktop_source() != (index, source) or steam_pid() != pid or running_game():
            raise RuntimeError("Steam desktop configuration changed during activation")
        owner = active_app(index)
        if owner == DESKTOP:
            # The URL focus log can advance before the controller log.
            if forced_profile() not in (None, 0, DESKTOP, KEYBOARD):
                raise RuntimeError("Steam Deck is not using its desktop configuration")
        elif owner != STEAM_UI or not osk_displaced(index, event_at, pinned):
            raise RuntimeError("Steam Deck is not using its desktop configuration")
        state = {"index": index, "pid": pid}
        atomic_text(STATE, json.dumps(state))
        leased = True
        if not activate_keyboard(state, source, event_at, pinned, fd):
            raise RuntimeError("Steam did not activate the Deck keyboard configuration")
        if refresh:
            atomic_text(TEMPLATE_DIGEST, hashlib.sha256(expected.encode()).hexdigest())
    except BaseException:
        try:
            if leased:
                release()
        finally:
            # The next attempt must verify a fresh reload. Restore only the
            # version this attempt wrote, including the previous line endings.
            if replaced and TEMPLATE.is_file() and TEMPLATE.read_bytes() == expected.encode():
                if previous is None:
                    TEMPLATE.unlink()
                else:
                    atomic_text(TEMPLATE, previous)
        raise
    finally:
        if fd is not None:
            os.close(fd)


def verify_activation(state, fd):
    # Steam queues controller activation and records the chosen layout in
    # separate logs. Accept a short lag without tearing down a healthy pin.
    for attempt in range(4):
        if valid(state) and forced_profile() in (None, 0, KEYBOARD):
            if fd is None or template_was_read(fd):
                return True
            if attempt == 3:
                raise RuntimeError("Steam did not reload the updated Deck keyboard configuration")
        elif (attempt == 3 or steam_pid() != state["pid"] or running_game()
              or active_app(state["index"]) != KEYBOARD):
            return False
        time.sleep(.02)


def helper_opened_osk(index, before):
    """Prove a brief helper activation that ended before our first poll."""
    if before is None:
        return False
    # Steam timestamps have one-second precision. An earlier open/close in
    # that same second must not establish ownership for this request.
    try:
        with (ROOT / "logs/controller_ui.txt").open("rb") as stream:
            now = os.fstat(stream.fileno())
            size = now.st_size - before.st_size
            if not os.path.samestat(before, now) or not 0 < size <= 512 * 1024:
                return False
            stream.seek(before.st_size)
            lines = stream.read(size).decode(errors="replace").splitlines()
    except OSError:
        return False
    forced = loaded = opened = False
    for line in lines:
        if "OnFocusWindowChanged" in line:
            match = re.search(r"OnFocusWindowChanged URL Forcing .*?, (?:AppID )?(-?\d+)$", line)
            forced = bool(match and (int(match[1]) & 0xffffffff) == KEYBOARD)
            loaded = False
        config = CONFIG_LOAD.search(line)
        if config and int(config[2]) == index:
            local = LOADED.search(line)
            loaded = bool(forced and int(config[1]) == KEYBOARD and local
                          and (ROOT / local[3]).resolve() == TEMPLATE.resolve())
        event = STEAM_OSK.search(line)
        if event:
            if event[1] == "1":
                opened = loaded and (int(event[2]) & 0xffffffff) == KEYBOARD
            forced = loaded = False
    return opened


def activate_keyboard(state, source, event_at, pinned, fd=None):
    """Retry a request swallowed by Steam's native keyboard once, after it closes."""
    index = state["index"]
    # A desktop request can start before the bridge receives the OSK log.
    # This fallback only applies after enter() has verified desktop ownership.
    started = time.monotonic()
    observed = started if event_at is None else event_at
    try:
        before = (ROOT / "logs/controller_ui.txt").stat() if not pinned else None
    except OSError:
        before = None
    force(KEYBOARD)
    # Keep the usual 1.6 s for slow activations, including a late OSK that
    # takes ownership after the first request started from Desktop.
    deadline = started + 1.6
    retried = False
    for _ in range(20):
        remaining = deadline - time.monotonic()
        queued = remaining > 0 and wait_for(index, KEYBOARD, min(.24 if retried else .08, remaining))
        current = KEYBOARD if queued else active_app(index)
        if current == KEYBOARD:
            if verify_activation(state, fd):
                return True
            # The native keyboard may preempt us between the two log reads.
            current = active_app(index)
        if (time.monotonic() >= deadline or current not in (None, DESKTOP, STEAM_UI)
                or steam_pid() != state["pid"] or running_game()):
            return False
        if current != STEAM_UI:
            continue
        if not osk_displaced(index, observed, pinned) and not (
                not pinned and helper_opened_osk(index, before) and osk_displaced(index, started, True)):
            continue
        if retried:
            return False
        # The close displaced our request. Revalidate before issuing another
        # URL, without a detour through the mouse profile or another process.
        if desktop_source() != (index, source) or steam_pid() != state["pid"] or running_game():
            return False
        if active_app(index) != STEAM_UI:
            continue
        if time.monotonic() >= deadline:
            return False
        force(KEYBOARD)
        retried = True
    return False


def main():
    args = sys.argv[1:]
    cmd = args[0] if len(args) == 1 else ""
    with (RUNTIME / "deck-plasma-steam-profile.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if len(args) == 2 and args[0] == "enter-after-osk":
            enter(float(args[1]))
        elif cmd == "enter":
            enter()
        elif cmd == "leave":
            release()
        elif cmd == "status":
            return 0 if STATE.is_file() and valid(json.loads(STATE.read_text())) else 1
        else:
            raise RuntimeError("Expected enter, enter-after-osk TIMESTAMP, leave or status")
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
