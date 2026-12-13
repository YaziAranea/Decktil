"""Offline tests for Decktil's stable-release transport and archive checks."""
import gzip
import hashlib
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_fetch as release


TAG = "v0.11.0"
RELEASES = "https://github.com/YaziAranea/Decktil/releases"
CDN = ("https://release-assets.githubusercontent.com/github-production-release-asset/"
       "1471016443/a51d61b3-78de-4576-b3cf-456f7d62fa5f?mock=ok")


def body(data, declared=None):
    response = io.BytesIO(data)
    response.status = 200
    response.headers = {} if declared is None else {"Content-Length": str(declared)}
    return response


def redirect(location):
    return HTTPError(RELEASES, 302, "Found", {"Location": location}, io.BytesIO())


def bundle(version=TAG, extra=None, skip=None):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        directory = tarfile.TarInfo("Decktil/")
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        for name in ("VERSION", "Decktil.desktop", "start.py", "manager.py", "setup.py", "src/bridge.py"):
            if name == skip:
                continue
            member = tarfile.TarInfo("Decktil/" + name)
            data = (version + "\n").encode() if name == "VERSION" else b"sample"
            member.size = len(data)
            member.mode = 0o755 if name.endswith(".desktop") else 0o644
            archive.addfile(member, io.BytesIO(data))
        if extra:
            archive.addfile(extra)
    return stream.getvalue()


def checksum(data):
    return hashlib.sha256(data).hexdigest().encode() + b"  Decktil.tar.gz\n"


class ReleaseFetchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.open = self.enterContext(patch.object(release, "build_opener")).return_value.open

    def error(self, code, fn, *args):
        with self.assertRaises(release.ReleaseError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, code)

    def reject_archive(self, payload, code="archive"):
        self.open.side_effect = [body(checksum(payload)), body(payload)]
        self.error(code, release.fetch, TAG, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_version_is_numeric_and_rejects_prereleases_and_paths(self):
        self.assertGreater(release.version("v0.10.1"), release.version("v0.9.15"))
        self.assertEqual(release.version("v2.0.0"), (2, 0, 0))
        for bad in ("v0.11.0-rc1", "v0.11.0+dev", "v01.2.3", "0.11.0", "v1.2.3\n",
                    "v1.2.3/..", "v1.2.3?x", "v１.2.3", "", None):
            with self.subTest(tag=bad):
                self.error("invalid", release.fetch, bad, self.root)
        self.open.assert_not_called()

    def test_latest_reads_only_redirect(self):
        self.open.side_effect = redirect(RELEASES + "/tag/" + TAG)
        self.assertEqual(release.latest(), TAG)
        self.open.assert_called_once()
        request = self.open.call_args.args[0]
        self.assertEqual(request.get_method(), "HEAD")
        self.assertEqual(request.full_url, RELEASES + "/latest")
        self.assertEqual(request.get_header("Cache-control"), "no-cache")
        self.assertGreater(self.open.call_args.kwargs["timeout"], 0)

    def test_latest_only_accepts_the_stable_tag_for_this_repository(self):
        for value in (RELEASES + "/tag/v1.2.3-beta", RELEASES + "/tag/v1.2.3?x",
                      "https://github.com/Another/Decktil/releases/tag/v1.2.3", ""):
            self.open.side_effect = redirect(value)
            self.error("invalid", release.latest)
        self.open.side_effect = [body(b"<html>")]
        self.error("invalid", release.latest)

    def test_download_with_pinned_paths_and_executable_mode(self):
        payload = bundle()
        self.open.side_effect = [redirect(CDN), body(checksum(payload)), redirect(CDN),
                                 body(payload, len(payload))]
        path = release.fetch(TAG, self.root)
        self.assertEqual(path, self.root / "Decktil")
        self.assertEqual((path / "src/bridge.py").read_bytes(), b"sample")
        self.assertTrue((path / "Decktil.desktop").stat().st_mode & 0o100)
        self.assertFalse((path / "manager.py").stat().st_mode & 0o111)
        base = RELEASES + "/download/" + TAG
        self.assertEqual([call.args[0].full_url for call in self.open.call_args_list],
                         [base + "/SHA256SUMS", CDN, base + "/Decktil.tar.gz", CDN])

    def test_only_one_redirect_to_the_repository_asset_host(self):
        for bad in (CDN.replace("https:", "http:"), CDN.replace(".com/", ".com.invalid/"),
                    CDN.replace("/1471016443/", "/99/"), "file:///tmp/file", "https://github.com/login"):
            self.open.reset_mock()
            self.open.side_effect = redirect(bad)
            self.error("invalid", release.fetch, TAG, self.root)
            self.open.assert_called_once()
        self.open.side_effect = [redirect(CDN), redirect(CDN)]
        self.error("invalid", release.fetch, TAG, self.root)

    def test_non_200_timeout_and_truncated_response(self):
        for err in (TimeoutError(), URLError("offline"),
                    HTTPError(RELEASES, 404, "Not found", {}, io.BytesIO())):
            self.open.side_effect = err
            self.error("network", release.latest)
        self.open.side_effect = [body(b"short", 81)]
        self.error("network", release.fetch, TAG, self.root)

    def test_response_bounds_with_and_without_size_headers(self):
        for declared in (None, 4097, "invalid"):
            self.open.side_effect = [body(b"x" * 4097, declared)]
            self.error("invalid", release.fetch, TAG, self.root)
        with patch.object(release, "_MAX_DOWNLOAD", 8):
            self.open.side_effect = [body(checksum(b"x" * 9)), body(b"x" * 9)]
            self.error("invalid", release.fetch, TAG, self.root)

    def test_checksum_must_match_exactly_one_named_archive(self):
        payload = bundle()
        digest = checksum(payload)
        for data in (digest.replace(b"Decktil.tar.gz", b"other"), digest * 2, b"not a checksum", digest):
            self.open.side_effect = [body(data), body(b"changed")]
            self.error("checksum", release.fetch, TAG, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_incomplete_wrong_tag_or_invalid_archive_never_published(self):
        self.reject_archive(bundle("v0.10.0"), "invalid")
        self.reject_archive(bundle(skip="VERSION"))
        self.reject_archive(bundle(skip="setup.py"))
        self.reject_archive(b"not gzip")
        self.reject_archive(gzip.compress(b"not tar"))
        self.reject_archive(bundle()[:-4])

    def test_paths_duplicates_and_special_files_are_rejected(self):
        for name in ("other/file", "Decktil/../escape", "Decktil/../../escape", "/Decktil/absolute",
                     "Decktil/src/bridge.py", "Decktil/./file", "Decktil/sub\\file", "Decktil/a//file"):
            with self.subTest(name=name):
                self.reject_archive(bundle(extra=tarfile.TarInfo(name)))
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE):
            member = tarfile.TarInfo("Decktil/extra")
            member.type = kind
            member.linkname = "src/bridge.py"
            self.reject_archive(bundle(extra=member))

    def test_destination_is_never_overwritten(self):
        existing = self.root / "Decktil"
        existing.mkdir()
        keep = existing / "manager.py"
        keep.write_bytes(b"existing")
        payload = bundle()
        self.open.side_effect = [body(checksum(payload)), body(payload)]
        self.error("archive", release.fetch, TAG, self.root)
        self.assertEqual(keep.read_bytes(), b"existing")

    def test_bounded_decompression_member_count_and_size(self):
        for name in ("_MAX_UNPACKED", "_MAX_FILE", "_MAX_ENTRIES"):
            with self.subTest(name=name), patch.object(release, name, 4):
                self.reject_archive(bundle())


if __name__ == "__main__":
    unittest.main()
