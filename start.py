#!/usr/bin/python3
"""Keep the keyboard manager available in the app menu after unpacking a release."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import setup
import updates

SOURCE = Path(__file__).resolve().parent
LAUNCHER = "Decktil.desktop"
MENU_ID = "io.github.YaziAranea.SteamDeckPlasmaKeyboard.desktop"
GAMING_FILES = (
    "install-pilot.py", "decktil-bigpicture.service", "decktil-gaming-pilot.service",
    "accessible_inline.py", "auto_keyboard.py", "bigpicture_focus.py", "controller.py",
    "evdev_output.py", "focus.py", "game_focus.py", "game_profile.py", "game_overlay.py", "inline_state.py", "kde_layout.py", "manual.py",
    "output.py", "overlay.py", "panel.py", "panel.qml", "search_space.py",
    "session.py", "typed_context.py", "x11_session.py", "x11_output.py", "x11_field.py",
)


def fingerprint(payload):
    result = hashlib.sha256()
    for name, content in sorted(payload.items()):
        result.update(name.encode() + b"\0" + hashlib.sha256(content).digest())
    return result.hexdigest()


def previous_runtime(previous):
    """Recognize unchanged manual files from the previous immutable manager."""
    if previous.parent != setup.DATA / "deck-plasma-keyboard-manager" or previous.is_symlink():
        return {}
    payload = {}
    for path in previous.rglob("*"):
        if path.is_symlink():
            return {}
        if path.is_file() and "__pycache__" not in path.parts:
            payload[path.relative_to(previous).as_posix()] = path.read_bytes()
    if fingerprint(payload) != previous.name:
        return {}
    return {name[4:]: setup.digest(content) for name, content in payload.items() if name.startswith("src/")}


def apply_update(previous, manager, menu, entry):
    """Commit the menu inside the keyboard transaction, keeping stock Steam stock."""
    before = menu.read_bytes()
    expected = "Exec=/usr/bin/python3 " + setup.quoted(previous / "manager.py")
    if expected not in before.decode().splitlines() or not updates.newer(
            updates.installed(manager.parent), updates.installed(previous)):
        raise RuntimeError("stale")
    setup.STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (setup.STATE_DIR / "setup.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("busy") from exc
        state = setup.load_manifest()
        status = setup.status(state)
        if status["recovery_pending"]:
            raise RuntimeError("recovery")
        if status["installation"] == "unmanaged" or not status["supported_session"]:
            raise RuntimeError("Unmanaged installation or unsupported desktop session")
        mode = status["mode"]
        if mode not in ("steam", "plasma"):
            raise RuntimeError("mixed")
        if status["desktop_backend"] == "wayland":
            expected_services = ("enabled",) if mode == "plasma" else ("missing", "disabled")
            if any(status[name] not in expected_services for name in ("gaming_mode", "big_picture")):
                raise RuntimeError("mixed")

        def commit_menu():
            if menu.is_symlink() or menu.read_bytes() != before:
                raise RuntimeError("stale")
            setup.save(menu, entry, 0o755)

        # Do not point the launcher at a manager that cannot load its modules.
        subprocess.run([sys.executable, "-B", "-c",
                        "import manager, appearance_page, updates, setup"], cwd=manager.parent, check=True)
        if mode == "steam":
            # The updated runtime is staged for the next explicit Enable.
            commit_menu()
            return
        profile = setup.module(setup.PACKAGE / "src/profile.py")
        if profile.steam_pid() and profile.running_game():
            raise RuntimeError("Close the running game before updating Decktil")
        known = {}
        if status["desktop_backend"] == "wayland" and status["installation"] == "manual":
            known = previous_runtime(previous)
        try:
            setup.switch_all(state, "plasma", on_ready=commit_menu, known_runtime=known)
        except Exception:
            # Handle a transaction finalization failure after the atomic rename.
            if not menu.is_symlink() and menu.is_file() and menu.read_bytes() == entry:
                setup.save(menu, before, 0o755)
            raise


def install_manager(source, data_dir, *, previous=None):
    menu = data_dir / "applications" / MENU_ID
    store = data_dir / "deck-plasma-keyboard-manager"
    store.mkdir(parents=True, exist_ok=True)
    with (store / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if menu.is_symlink() or (menu.exists() and
                "X-Deck-Plasma-Manager=true" not in menu.read_text().splitlines()):
            raise RuntimeError(f"An existing menu entry belongs to another application: {menu}")
        updates.installed(source)  # Reject a broken VERSION before touching a working launcher.
        files = ["manager.py", "VERSION", "updates.py", "release_fetch.py",
                 "appearance_page.py", "browser_config.py", "controller_recovery.py",
                 "setup.py", "x11_setup.py", "steam_shortcuts.py", "LICENSE", "INSTALL.md",
                 *("src/" + name for name in setup.RUNTIME_FILES),
                 *("experimental/gaming/" + name for name in GAMING_FILES)]
        payload = {name: (source / name).read_bytes() for name in files}
        version = store / fingerprint(payload)
        if version.is_symlink():
            raise RuntimeError(f"Installed manager directory was replaced: {version}")
        if version.is_dir():
            # Reopening the original download can repair an incomplete menu
            # installation without replacing any locally edited files.
            missing = []
            for name, content in payload.items():
                destination = version / name
                if destination.resolve() != version.resolve() / name:
                    raise RuntimeError(f"Installed manager file was replaced: {destination}")
                if not destination.exists():
                    missing.append((destination, content))
                elif not destination.is_file() or destination.read_bytes() != content:
                    raise RuntimeError(f"Installed manager contains a modified file: {destination}")
            for destination, content in missing:
                setup.save(destination, content, 0o644)
        else:
            # Only a complete, immutable copy can become the menu target. A manager
            # that is already running keeps using the backend it started with.
            with tempfile.TemporaryDirectory(dir=store) as temp:
                staging = Path(temp) / "version"
                for name, content in payload.items():
                    destination = staging / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(content)
                staging.rename(version)
        manager = version / "manager.py"
        lines = (source / LAUNCHER).read_text().splitlines()
        entry = "\n".join("Exec=/usr/bin/python3 " + setup.quoted(manager)
                          if line.startswith("Exec=") else line for line in lines) + "\n"
        if previous is None:
            setup.save(menu, entry.encode(), 0o755)
        else:
            apply_update(previous, manager, menu, entry.encode())
        return manager, menu


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--install-only", action="store_true")
    group.add_argument("--upgrade-from", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        manager, menu = install_manager(SOURCE, setup.DATA, previous=args.upgrade_from)
        if args.upgrade_from:
            print(manager)
            return 0
        if args.install_only:
            print(menu)
        else:
            os.execv("/usr/bin/python3", ["python3", str(manager)])
    except (OSError, ValueError, ImportError, RuntimeError, subprocess.CalledProcessError) as error:
        message = str(error)
        print(message, file=sys.stderr)
        if not args.install_only and not args.upgrade_from and shutil.which("kdialog"):
            subprocess.run(["kdialog", "--title", "Decktil", "--error", message])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
