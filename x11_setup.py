"""Install the KDE X11 panel independently of KWin's Wayland input method."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


NAME = "decktil-x11.service"


class Desktop:
    """Share the Steam shortcut and template, but own a separate service and snapshot."""

    def __init__(self, setup):
        self.s = setup
        self.pack = setup.fullscreen_installer()
        self.base = setup.DATA / "decktil-x11"
        self.unit = setup.UNIT.with_name(NAME)
        self.pending = setup.STATE_DIR / "x11-update.json"

    def service(self):
        session = self.base / "current/experimental/gaming/x11_session.py"
        return f"""[Unit]
Description=Decktil keyboard for the KDE X11 desktop
PartOf=plasma-workspace.target
After=plasma-kwin_x11.service
ConditionEnvironment=XDG_SESSION_TYPE=x11
ConditionEnvironment=!GAMESCOPE_WAYLAND_DISPLAY

[Service]
Type=notify
TimeoutStartSec=30
TimeoutStopSec=10
ExecStart=/usr/bin/python3 -Bs {self.s.quoted(session)}
ExecStopPost=/usr/bin/python3 -B {self.s.quoted(self.s.APP/'profile.py')} leave
Restart=on-failure
RestartSec=3
UMask=0077

[Install]
WantedBy=plasma-workspace.target
""".encode()

    def owned(self):
        if self.unit.is_symlink() or self.base.is_symlink() or (self.base / "releases").is_symlink():
            raise RuntimeError("Unmanaged X11 keyboard service or directory")
        if self.unit.exists():
            if not self.unit.is_file() or self.unit.read_bytes() != self.service():
                raise RuntimeError(f"An unmanaged or modified file exists: {self.unit}")
            return True
        if any((Path(d) / NAME).exists() for d in ("/etc/systemd/user", "/usr/lib/systemd/user")):
            raise RuntimeError("Unmanaged system X11 keyboard service")
        return False

    def status(self, state, kind, prepared, appid):
        ready = kind == "manual" or state.get("enabled", False) or state.get("x11_ready", False)
        mode = "steam"
        try:
            if self.owned():
                flags = self.pack.unit_flags(NAME)
                target = self.pack.current_release(self.base)
                valid = target and (self.base / target / "experimental/gaming/x11_session.py").is_file()
                if flags["active"] and flags["enabled"] and valid and prepared and appid:
                    mode = "plasma"
                elif flags["active"] or flags["enabled"]:
                    mode = "mixed"
        except RuntimeError:
            kind, mode = "unmanaged", "mixed"
        except (OSError, subprocess.CalledProcessError):
            # Keep the recovery controls usable when systemd cannot report state.
            mode = "mixed"
        return {"installation": kind, "mode": mode, "prepared": prepared,
                "setup_complete": ready, "shortcut_appid": appid,
                "can_switch": prepared and kind in ("manual", "managed"),
                "supported_session": True, "desktop_backend": "x11",
                "recovery_pending": self.pending.exists(), "personal_enabled": False,
                "chrome_accessibility": "unavailable", "chrome_managed": False}

    def capture_shortcut(self, state, before):
        """Keep the first Steam verification inside the activation transaction."""
        s = self.s
        appid = s.lookup(s.ROOT, s.HELPER)
        if not appid:
            raise RuntimeError("Steam has not saved the helper shortcut yet")
        path = s.APP / "steam-shortcut.json"
        owned = state["files"].get(str(path))
        if path.is_symlink() or (path.exists() and (not path.is_file()
                or s.digest(path.read_bytes()) != owned)):
            raise RuntimeError(f"An unmanaged or modified file exists: {path}")
        data = json.dumps({"appid": appid}).encode()
        before["shortcut"] = {"previous": path.read_bytes().hex() if path.exists() else None,
                              "owned": owned, "written": s.digest(data)}
        return appid

    def restore_shortcut(self, previous):
        s = self.s
        state = s.load_manifest()
        path = s.APP / "steam-shortcut.json"
        # A later Wayland activation may now depend on that same AppID.
        if state.get("enabled") or not s.MANIFEST.is_file():
            return
        if (path.is_file() and not path.is_symlink()
                and s.digest(path.read_bytes()) == previous["written"]):
            if previous["previous"] is None:
                path.unlink()
            else:
                s.save(path, bytes.fromhex(previous["previous"]))
        if previous["owned"] is None:
            state["files"].pop(str(path), None)
        else:
            state["files"][str(path)] = previous["owned"]
        state.pop("x11_ready", None)
        s.record(state)

    def verify_shortcut(self, state, appid):
        s = self.s
        s.managed_file(state, s.APP / "steam-shortcut.json", json.dumps({"appid": appid}).encode(), 0o600)
        # Do not call enable(), which also configures the KWin input method.
        try:
            s.cmd("/usr/bin/python3", str(s.APP / "profile.py"), "enter")
        finally:
            s.cmd("/usr/bin/python3", str(s.APP / "profile.py"), "leave")
        if s.configured_shortcut() != appid:
            raise RuntimeError("Steam helper shortcut changed during verification")

    def restore(self, before):
        ctl = self.pack.systemctl
        if self.owned():
            ctl("stop", NAME)
            ctl("enable" if before["enabled"] else "disable", NAME)
            if not before["installed"]:
                self.unit.unlink()
        if "shortcut" in before:
            self.restore_shortcut(before["shortcut"])
        self.pack.select_release(before["release"], base=self.base)
        ctl("daemon-reload")
        if before["active"]:
            ctl("start", NAME)
        self.pending.unlink(missing_ok=True)

    def switch(self, state, choice, *, uninstall=False, on_ready=None):
        if choice not in ("plasma", "steam"):
            raise ValueError("Expected plasma or steam")
        s = self.s
        if s.desktop_backend() != "x11" or os.geteuid() == 0:
            raise RuntimeError("Run this as your Desktop user in a KDE Plasma X11 session")
        # Even a rollback or removal can run profile.py leave via ExecStopPost.
        # Never release a profile owned by another active desktop.
        if s.unit_state()[0]:
            raise RuntimeError("A Wayland keyboard service is still active. Close the other desktop session first.")
        if self.pending.exists():
            self.restore(json.loads(self.pending.read_text()))
            state = s.load_manifest()
        if uninstall:
            self.uninstall()
            return
        installed = self.owned()
        if choice == "steam" and not installed:
            return
        before = {"installed": installed, "release": self.pack.current_release(self.base),
                  "enabled": False, "active": False}
        if installed:
            before.update(self.pack.unit_flags(NAME))
        if choice == "plasma":
            kind, prepared, appid = s.installation(state)
            if kind not in ("manual", "managed") or not prepared:
                raise RuntimeError("Run python3 setup.py prepare first")
            if s.transaction_file().exists() or "pending" in s.load_mode():
                raise RuntimeError("Finish the interrupted Wayland update in Plasma Wayland first")
            s.preflight()
            if kind == "managed" and not state.get("enabled") and not state.get("x11_ready"):
                appid = self.capture_shortcut(state, before)
            elif not appid or appid != s.configured_shortcut():
                raise RuntimeError("Steam has not saved the helper shortcut yet")
            release = self.pack.prepare_release(x11_base=self.base)
        ctl = self.pack.systemctl
        s.save(self.pending, json.dumps(before).encode())
        try:
            if choice == "steam":
                ctl("disable", "--now", NAME)
                after = self.pack.unit_flags(NAME)
                if after["active"] or after["enabled"]:
                    raise RuntimeError("The X11 keyboard service is still running or enabled")
            else:
                if "shortcut" in before:
                    self.verify_shortcut(state, appid)
                if installed:
                    ctl("stop", NAME)
                else:
                    s.save(self.unit, self.service(), 0o644)
                self.pack.select_release(release, base=self.base)
                ctl("daemon-reload")
                ctl("enable", NAME)
                ctl("start", NAME)  # Type=notify, waits for the Qt panel's ready message.
                ctl("is-active", "--quiet", NAME)
                ctl("is-enabled", "--quiet", NAME)
                if "shortcut" in before:
                    state["x11_ready"] = True
                    s.record(state)
                if on_ready is not None:
                    on_ready()
            self.pending.unlink()
        except Exception:
            self.restore(before)
            if "shortcut" in before:
                state.clear()
                state.update(s.load_manifest())
            raise

    def uninstall(self):
        if self.owned():
            self.pack.systemctl("disable", "--now", NAME)
            self.unit.unlink()
            self.pack.systemctl("daemon-reload")
        if not self.base.exists():
            return
        self.pack.select_release(None, base=self.base)
        for item in (self.base / "releases").glob("*"):
            if (re.fullmatch("[a-f0-9]{64}", item.name) and not item.is_symlink()
                    and item.is_dir() and self.pack.snapshot_digest(item) == item.name):
                shutil.rmtree(item)
        self.pending.unlink(missing_ok=True)

    def remove(self, state):
        self.switch(state, "steam", uninstall=True)
        state = self.s.load_manifest()
        # Keep the shared template and launcher when Wayland has been set up.
        if (self.s.MANIFEST.is_file() and not state.get("enabled")
                and "previous_method" not in state and not self.s.load_mode()
                and not self.s.transaction_file().exists()):
            self.s.remove(state, x11_only=True)
