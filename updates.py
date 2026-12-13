"""Update the immutable Decktil manager from a published stable release."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import release_fetch


ROOT = Path(__file__).resolve().parent


def installed(root=ROOT):
    # A local build tracks its last stable base without claiming a future release.
    tag = (root / "VERSION").read_text(encoding="ascii").strip().removesuffix("+local")
    try:
        release_fetch.version(tag)
    except release_fetch.ReleaseError as error:
        raise ValueError("Invalid Decktil VERSION file") from error
    return tag


def newer(tag, current):
    return release_fetch.version(tag) > release_fetch.version(current)


def upgrade(tag, root=ROOT):
    """Only install the version the user saw, even if Latest has since changed."""
    if not newer(tag, installed(root)) or release_fetch.latest() != tag:
        raise release_fetch.ReleaseError("changed")
    with tempfile.TemporaryDirectory(prefix="decktil-update-") as folder:
        source = release_fetch.fetch(tag, Path(folder))
        # Run the new package's own installer. Its runtime list and rollback
        # logic can evolve independently of the currently running manager.
        proc = subprocess.run(
            [sys.executable, "-B", str(source / "start.py"), "--upgrade-from", str(root)],
            cwd=source, capture_output=True, text=True, errors="replace",
        )
        if proc.returncode:
            detail = proc.stderr.strip().splitlines()
            code = detail[-1] if detail else ""
            if code in ("stale", "mixed", "busy", "recovery"):
                raise release_fetch.ReleaseError(code)
            raise RuntimeError(proc.stderr.strip()[-2000:] or "Decktil installer failed")
        lines = proc.stdout.strip().splitlines()
        manager = Path(lines[-1]) if lines else None
        if not manager or not manager.is_absolute() or manager.name != "manager.py" or not manager.is_file():
            raise RuntimeError("The installer did not return the installed Decktil manager")
        return manager


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "install"))
    parser.add_argument("tag", nargs="?")
    args = parser.parse_args()
    try:
        if args.action == "check":
            result = {"tag": release_fetch.latest()}
        else:
            result = {"manager": str(upgrade(args.tag))}
    except release_fetch.ReleaseError as exc:
        result = {"error": exc.code}
    except (OSError, ValueError, RuntimeError) as exc:
        result = {"error": "install", "detail": str(exc)}
    print(json.dumps(result))
    return int("error" in result)


if __name__ == "__main__":
    sys.exit(main())
