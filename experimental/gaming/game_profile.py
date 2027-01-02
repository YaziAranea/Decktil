"""Borrow Decktil's installed controller layout for one explicitly requested game panel."""
from contextlib import contextmanager
import fcntl
import hashlib
from itertools import islice
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import profile as mapping

LOG = logging.getLogger("decktil-gaming")
_GUIDE = 443510
_OTHER = {0, mapping.DESKTOP, mapping.STEAM_UI, _GUIDE}
_ERRORS = (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError)
_NEPTUNE = re.compile(r"(?:^|/)[^/]*_neptune\.vdf$")
_UNPIN_ATTEMPTS = 3
_UNPIN_WAIT = .32
# The Steam launcher can take 3 s to time out. Leave room for one call and
# its confirmation within the gaming services' 5 s shutdown grace period.
_UNPIN_RETRY_WINDOW = 1.5


def _shortcut():
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    path = data / "deck-plasma-keyboard/steam-shortcut.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing Decktil controller shortcut")
    app = json.loads(path.read_text())["appid"]
    if type(app) is not int or not 0x80000000 <= app <= 0xffffffff:
        raise ValueError("Invalid Decktil controller shortcut")
    return app


def _stamp():
    data = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return data / "deck-plasma-keyboard/verified-game-template.json"


def _template_id():
    stat = mapping.TEMPLATE.stat()
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


def _verify_template(helper, *, remember=False):
    path = mapping.TEMPLATE
    identity = _template_id()
    if path.is_symlink() or not path.is_file() or identity[-1] > 2 * 1024 * 1024:
        return False
    data = path.read_bytes()
    text = data.decode("utf-8")
    if ('"controller_neptune"' not in text or '"group_source_bindings"' not in text
            or mapping.ACTION.search(text) or 'trackpad inactive"' not in text):
        return False
    # The helper opens on its default preset. Physical B and X belong to
    # Decktil there. Do not change or activate alternate user presets.
    root = mapping.controller_mappings(text.replace('"button_x"', '"button_b"'))
    if not root:
        return False
    buttons = [(name, value) for name, value in root if mapping.text(name) != "preset"
               or mapping.text(mapping.first(value, "id")) == "0"]
    if len(mapping.children(buttons, "preset")) != 1 or any(mapping.face_b_bindings(buttons)):
        return False
    proof = {"appid": helper, "sha256": hashlib.sha256(data).hexdigest()}
    stamp = _stamp()
    if not remember and stamp.is_file() and not stamp.is_symlink():
        if json.loads(stamp.read_text()) == proof and identity == _template_id():
            return True
    # The desktop source is not loaded in a fresh Gamescope session. Only
    # attest exact matches on KDE, then verify the same bytes in either mode.
    _, source = mapping.desktop_source()
    if mapping.inherited_template(source).encode() != data or identity != _template_id():
        return False
    if remember:
        stamp.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        content = json.dumps(proof)
        if not stamp.is_file() or stamp.is_symlink() or stamp.read_text() != content:
            mapping.atomic_text(stamp, content)
    return True


def remember_template():
    """Attest the existing, muted layout without writing anything to Steam."""
    try:
        return _verify_template(_shortcut(), remember=True)
    except _ERRORS:
        return False


def _steam():
    pid = mapping.steam_pid()
    if not pid:
        raise ValueError("Steam is not running")
    # A Steam restart invalidates the lease even if Linux reused its PID.
    return [pid, int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])]


def _controller(appid, allow_overlay):
    # Follow the latest loaded config per controller. A desktop layout alone
    # is insufficient in Gaming Mode, which may never activate Desktop.
    seen, candidates = set(), []
    last_osk = None
    for line in islice(mapping.recent_log("controller_ui.txt"), 1024):
        if last_osk is None:
            last_osk = mapping.STEAM_OSK.search(line)
        config = mapping.CONFIG_LOAD.search(line)
        if not config:
            continue
        index = int(config[2])
        if index in seen:
            continue
        seen.add(index)
        if _NEPTUNE.search(line[config.end():].strip()):
            candidates.append(index)
    if len(candidates) != 1:
        return None
    index = candidates[0]
    active = mapping.active_app(index)
    stock = (int(last_osk[2]) & 0xffffffff) if last_osk and last_osk[1] == "1" else None
    if stock is not None and (not allow_overlay or stock != appid):
        return None
    if active == appid:
        return index
    if not allow_overlay or active not in (_GUIDE, mapping.STEAM_UI):
        return None
    # Steam+X can select Guide before our HID callback. A real Steam UI or
    # a keyboard for a different application must not qualify as the game.
    if active == mapping.STEAM_UI and stock != appid:
        return None
    if _underlying_app(index) == appid:
        return index
    return None


def _underlying_app(index):
    for line in islice(mapping.recent_log("controller.txt"), 1024):
        match = mapping.FOCUS.search(line)
        if match and int(match[1]) == index:
            app = int(match[2]) & 0xffffffff
            if app not in (_GUIDE, mapping.STEAM_UI):
                return app
    return None


def _released(saved, pin):
    if pin is not None:
        return pin != saved["helper"]
    # forced_profile() also returns None for missing logs. Require an actual
    # automatic focus decision and a controller selection outside Guide/OSK.
    for line in islice(mapping.recent_log("controller_ui.txt"), 1024):
        if "OnFocusWindowChanged" in line and "On Screen Keyboard Forcing" not in line:
            return ("URL Forcing" not in line
                    and _underlying_app(saved["index"]) not in (None, saved["helper"]))
    return False


@contextmanager
def _locked():
    # Serialize transitions with profile.py enter/leave, including Steam restarts.
    with (mapping.RUNTIME / "deck-plasma-steam-profile.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


class GameProfile:
    def __init__(self):
        self.path = mapping.RUNTIME / "decktil-game-profile.json"
        self._owner = None
        self._lease = None
        self._pending_release = None
        self._template = None

    def _claim(self):
        # A second service instance must never recover a still-live lease.
        stream = (mapping.RUNTIME / "decktil-game-profile.lock").open("a")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            return False
        self._owner = stream
        return True

    def _available(self, steam, helper):
        pin = mapping.forced_profile()
        if pin not in (None, 0) or self.path.is_symlink():
            return False
        if not self.path.exists():
            return True
        # Steam may defer automatic selection until Guide is released. This
        # check is read-only. Only acquire(), under both locks, may replace
        # our own retired lease after rechecking the foreground game.
        saved = self._pending_release
        return bool(saved and saved["helper"] == helper and saved["steam"] == steam
                    and json.loads(self.path.read_text()) == saved and _released(saved, pin))

    def _preflight(self, appid, allow_overlay):
        if (type(appid) is not int or not 0 < appid < 2**32 or appid in _OTHER
                or mapping.STATE.exists() or (allow_overlay and self._owner is not None)):
            return None
        steam = _steam()
        helper = _shortcut()
        if helper == appid or not self._available(steam, helper):
            return None
        index = _controller(appid, allow_overlay)
        if index is None or not _verify_template(helper):
            return None
        return {"steam": steam, "index": index, "helper": helper, "app": appid}

    def can_acquire(self, appid):
        """Check eligibility before dismissing the native keyboard."""
        try:
            return self._preflight(appid, True) is not None
        except _ERRORS:
            return False

    def acquire(self, appid, guard):
        """Run in a worker. The supplied guard verifies the foreground game."""
        try:
            with _locked():
                if self._owner is not None or not self._claim():
                    return False
                success = False
                try:
                    end = time.monotonic() + .65
                    while guard():
                        identity = _template_id()
                        lease = self._preflight(appid, False)
                        if lease:
                            break
                        if time.monotonic() >= end:
                            return False
                        time.sleep(.04)
                    else:
                        return False
                    self._template = identity
                    if (not guard() or _steam() != lease["steam"] or mapping.STATE.exists()
                            or identity != _template_id() or _shortcut() != lease["helper"]
                            or not self._available(lease["steam"], lease["helper"])
                            or mapping.active_app(lease["index"]) != appid):
                        return False
                    mapping.atomic_text(self.path, json.dumps(lease))
                    self._pending_release = None
                    self._lease = lease
                    mapping.force(lease["helper"])
                    end = time.monotonic() + 1.25
                    while guard() and _steam() == lease["steam"]:
                        if self.valid():
                            success = True
                            return True
                        if (time.monotonic() >= end or mapping.STATE.exists()
                                or mapping.forced_profile() not in (None, 0, lease["helper"])
                                or mapping.active_app(lease["index"]) not in (appid, lease["helper"])):
                            return False
                        time.sleep(.04)
                    return False
                finally:
                    if not success:
                        self._drop(recover=False)
        except _ERRORS:
            return False

    def valid(self):
        """Poll only the active lease. Never run a command on the input thread."""
        lease = self._lease
        try:
            return bool(lease and not mapping.STATE.exists() and _steam() == lease["steam"]
                        and self._template == _template_id() and self.path.is_file()
                        and mapping.active_app(lease["index"]) == lease["helper"]
                        and mapping.forced_profile() == lease["helper"]
                        and mapping.selected_path(lease["index"], lease["helper"]) == mapping.TEMPLATE.resolve())
        except _ERRORS:
            return False

    def _drop(self, *, recover):
        try:
            lease = self._lease
            self._lease = None
            if not lease and (not recover or not self.path.exists()):
                return
            if self.path.is_symlink() or not self.path.is_file():
                return
            saved = json.loads(self.path.read_text())
            if not isinstance(saved, dict) or (lease is not None and saved != lease):
                return
            if (type(saved.get("helper")) is not int or type(saved.get("index")) is not int
                    or type(saved.get("app")) is not int):
                self.path.unlink(missing_ok=True)
                return
            self._unpin(saved, cancelled=not recover)
        finally:
            self._owner.close()
            self._owner = None

    def _unpin(self, saved, *, cancelled):
        # Both locks stay held on the overlay worker. A cancelled acquisition
        # can still produce a late URL pin, even if its game has lost focus.
        started = time.monotonic()
        wait_until = started + _UNPIN_WAIT
        attempts = 0
        self._pending_release = saved
        while True:
            if (self.path.is_symlink() or not self.path.is_file()
                    or json.loads(self.path.read_text()) != saved):
                return
            if (not mapping.steam_pid() or _steam() != saved.get("steam")
                    or mapping.STATE.exists() or _shortcut() != saved["helper"]):
                break  # This game lease no longer owns Steam Input.

            pin = mapping.forced_profile()
            now = time.monotonic()
            if pin == saved["helper"]:
                # Guide and the stock OSK can mask our pin. Only clear the
                # verified URL override, never force a particular game.
                if not attempts or now >= wait_until:
                    if attempts >= _UNPIN_ATTEMPTS or (attempts and now - started >= _UNPIN_RETRY_WINDOW):
                        LOG.warning("Steam did not confirm release of the Decktil profile")
                        return
                    attempts += 1
                    try:
                        mapping.force(0)
                    except (OSError, subprocess.SubprocessError):
                        # Even a timed-out launcher might have delivered the URL.
                        pass
                    wait_until = time.monotonic() + _UNPIN_WAIT
                    continue
            elif pin or attempts or not cancelled or now >= wait_until:
                if _released(saved, pin):
                    break
                if now >= wait_until:
                    LOG.warning("Could not verify Steam Input selection after releasing the Decktil profile")
                    return
            time.sleep(.04)
        self.path.unlink(missing_ok=True)
        self._pending_release = None

    def release(self):
        """Run on exit and on startup to recover an interrupted game lease."""
        try:
            with _locked():
                if self._owner is not None or self._claim():
                    self._drop(recover=True)
        except _ERRORS:
            LOG.warning("Could not restore automatic Steam Input selection")
