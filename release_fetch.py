"""Read Decktil's stable release and unpack its checked archive into a private directory."""
import gzip
import hashlib
import http.client
import io
from pathlib import Path
import re
import tarfile
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, Request
import zlib


_RELEASES = "https://github.com/YaziAranea/Decktil/releases"
# GitHub's release CDN signs a short-lived URL. Only accept assets of this repository.
_ASSET = re.compile(r"https://release-assets\.githubusercontent\.com/"
                    r"github-production-release-asset/1471016443/[a-fA-F0-9-]+\?[^\s#]+")
_PART = r"(0|[1-9][0-9]{0,8})"
_TAG = re.compile(rf"v{_PART}\.{_PART}\.{_PART}")
_MAX_DOWNLOAD = 16 * 1024 * 1024
_MAX_UNPACKED = 32 * 1024 * 1024
_MAX_ENTRIES = 1024
_MAX_FILE = 8 * 1024 * 1024


class ReleaseError(Exception):
    """Stable error categories usable by the localized manager."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def version(tag: str) -> tuple[int, int, int]:
    match = _TAG.fullmatch(tag) if isinstance(tag, str) else None
    if not match:
        raise ReleaseError("invalid")
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        # Validate Location ourselves before making any subsequent request.
        return None


def _request(url, *, limit=0):
    """Return a Location or a bounded body. Never fetch the release's HTML page."""
    request = Request(url, method="GET" if limit else "HEAD",
                      headers={"Cache-Control": "no-cache", "User-Agent": "Decktil-Updater"})
    deadline = time.monotonic() + 60
    try:
        with build_opener(_NoRedirect()).open(request, timeout=12) as response:
            if response.status != 200 or not limit:
                raise ReleaseError("invalid")
            size = response.headers.get("Content-Length")
            if size is not None and (not size.isdecimal() or len(size) > 10 or int(size) > limit):
                raise ReleaseError("invalid")
            payload = bytearray()
            while block := response.read1(64 * 1024):
                if time.monotonic() > deadline:
                    raise ReleaseError("network")
                if len(payload) + len(block) > limit:
                    raise ReleaseError("invalid")
                payload.extend(block)
            if size is not None and len(payload) != int(size):
                raise ReleaseError("network")
            return None, payload
    except HTTPError as error:
        with error:
            if error.code in (301, 302, 303, 307, 308):
                return error.headers.get("Location", ""), None
        raise ReleaseError("network") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise ReleaseError("network") from None


def latest() -> str:
    location, _ = _request(f"{_RELEASES}/latest")
    prefix = f"{_RELEASES}/tag/"
    if not location or not location.startswith(prefix):
        raise ReleaseError("invalid")
    tag = location[len(prefix):]
    version(tag)
    return tag


def _asset(tag, name, limit):
    location, body = _request(f"{_RELEASES}/download/{tag}/{name}", limit=limit)
    if location is not None:
        if not _ASSET.fullmatch(location):
            raise ReleaseError("invalid")
        location, body = _request(location, limit=limit)
        if location is not None:
            raise ReleaseError("invalid")
    return body


def _unpack(payload, tag, folder):
    # Bound expanded data before tarfile parses any extended headers.
    with gzip.GzipFile(fileobj=io.BytesIO(payload)) as compressed:
        raw = compressed.read(_MAX_UNPACKED + 1)
    if len(raw) > _MAX_UNPACKED:
        raise ReleaseError("archive")
    destination = folder / "Decktil"
    if destination.exists() or destination.is_symlink():
        raise ReleaseError("archive")
    with tempfile.TemporaryDirectory(dir=folder) as stage:
        seen = set()
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for member in archive:
                parts = member.name.split("/")
                if (len(seen) >= _MAX_ENTRIES or member.name in seen or parts[0] != "Decktil"
                        or len(parts) > 16 or any(part in ("", ".", "..") for part in parts)
                        or "\\" in member.name or member.sparse is not None
                        or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                        or not 0 <= member.size <= _MAX_FILE):
                    raise ReleaseError("archive")
                seen.add(member.name)
                path = Path(stage).joinpath(*parts)
                if member.isdir():
                    path.mkdir(parents=True, exist_ok=True)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, path.open("xb") as output:
                    output.write(source.read())
                if member.mode & 0o111:
                    path.chmod(0o755)
        root = Path(stage) / "Decktil"
        required = ("VERSION", "start.py", "setup.py", "manager.py", "Decktil.desktop")
        if not all((root / name).is_file() for name in required):
            raise ReleaseError("archive")
        if (root / "VERSION").read_bytes().strip() != tag.encode("ascii"):
            raise ReleaseError("invalid")
        root.rename(destination)
    return destination


def fetch(tag: str, folder: Path) -> Path:
    """Download one pinned tag. The caller checks that this is still the latest release."""
    version(tag)
    sums = _asset(tag, "SHA256SUMS", 4096)
    match = re.fullmatch(rb"([a-fA-F0-9]{64}) [ *]Decktil\.tar\.gz(?:\r?\n)?", sums)
    if not match:
        raise ReleaseError("checksum")
    payload = _asset(tag, "Decktil.tar.gz", _MAX_DOWNLOAD)
    if hashlib.sha256(payload).hexdigest() != match[1].decode("ascii").lower():
        raise ReleaseError("checksum")
    try:
        return _unpack(payload, tag, Path(folder))
    except (OSError, tarfile.TarError, EOFError, zlib.error, ValueError, OverflowError):
        raise ReleaseError("archive") from None
