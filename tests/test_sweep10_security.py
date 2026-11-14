"""Sweep 10 regressions: GE-Proton refuses unverified archives, system-tar
output is audited before it is installed, and Check My Setup flags a launch
option that enables Wine-Wayland (which breaks Steam Input under GE-Proton).

Everything runs against temporary folders, never real installs or Steam roots.
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import ge_proton  # noqa: E402
import setup_check  # noqa: E402


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)


class UnverifiedGeProtonTests(_TmpCase):
    def _install(self, checksum_url, fetched):
        downloads = []
        with patch.object(ge_proton, "_compat_dir", return_value=str(self.root / "compat")), \
             patch.object(ge_proton, "_get_local_version", return_value=None), \
             patch.object(ge_proton, "_get_latest_release",
                          return_value=("v", "https://x/t.tar.gz", checksum_url, "GE-Proton11-9-x86_64")), \
             patch.object(ge_proton, "_is_installed", return_value=False), \
             patch.object(ge_proton, "_fetch_checksum", return_value=fetched), \
             patch.object(ge_proton, "download", side_effect=lambda *a, **kw: downloads.append(kw)), \
             patch.object(ge_proton, "_extract_atomically"):
            result = ge_proton.install_ge_proton()
        return result, downloads

    def test_missing_checksum_file_is_refused(self):
        with patch.dict(os.environ, {ge_proton.ALLOW_UNVERIFIED_ENV: ""}):
            with self.assertRaisesRegex(RuntimeError, "unverified"):
                self._install(None, None)

    def test_unreadable_checksum_is_refused(self):
        with patch.dict(os.environ, {ge_proton.ALLOW_UNVERIFIED_ENV: ""}):
            with self.assertRaisesRegex(RuntimeError, "unverified"):
                self._install("https://x/sum", None)

    def test_override_allows_unverified_download(self):
        with patch.dict(os.environ, {ge_proton.ALLOW_UNVERIFIED_ENV: "1"}):
            _, downloads = self._install(None, None)
        self.assertIsNone(downloads[0]["digest"])

    def test_verified_download_passes_digest(self):
        digest = "sha512:" + "a" * 128
        _, downloads = self._install("https://x/sum", digest)
        self.assertEqual(downloads[0]["digest"], digest)


@unittest.skipIf(os.name == "nt", "symlinks need POSIX")
class AuditExtractedTests(_TmpCase):
    def test_internal_symlink_is_allowed(self):
        (self.root / "a").mkdir()
        (self.root / "a" / "f").write_text("x")
        os.symlink("a/f", self.root / "link")
        ge_proton._audit_extracted(str(self.root))

    def test_escaping_symlink_is_refused(self):
        os.symlink("../../etc", self.root / "out")
        with self.assertRaisesRegex(RuntimeError, "unsafe link"):
            ge_proton._audit_extracted(str(self.root))

    def test_absolute_symlink_is_refused(self):
        os.symlink("/", self.root / "z")
        with self.assertRaisesRegex(RuntimeError, "unsafe link"):
            ge_proton._audit_extracted(str(self.root))

    def test_fifo_is_refused(self):
        os.mkfifo(self.root / "pipe")
        with self.assertRaisesRegex(RuntimeError, "special file"):
            ge_proton._audit_extracted(str(self.root))


class WaylandLaunchOptionTests(unittest.TestCase):
    def test_pattern(self):
        hit = setup_check.WAYLAND_RE.search
        self.assertTrue(hit("PROTON_ENABLE_WAYLAND=1 %command%"))
        self.assertTrue(hit("FOO=1 PROTON_ENABLE_WAYLAND=1 bash x -- %command%"))
        self.assertFalse(hit("PROTON_ENABLE_WAYLAND=0 %command%"))
        self.assertFalse(hit("XPROTON_ENABLE_WAYLAND=1 %command%"))
        self.assertFalse(hit("bash prelaunch.sh -- %command%"))

    def test_check_game_reports_wayland(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp, "game")
            game.mkdir()
            (game / "iw-pad.exe").write_text("")
            option = "PROTON_ENABLE_WAYLAND=1 bash prelaunch.sh iw-pad.exe -- %command%"
            with patch.object(setup_check, "_appid", return_value="10180"), \
                 patch.object(setup_check, "_compat_tool", return_value="Proton 11.0"), \
                 patch.object(setup_check, "uses_steam_prefix", return_value=False), \
                 patch.object(setup_check, "_launch_options", return_value=[option]):
                result = setup_check.check_game("iw4sp", {"client": "iw-pad", "source": "steam"},
                                                {"install_dir": str(game), "source": "steam"}, tmp, {})
        self.assertIn(setup_check.WAYLAND_WARNING, result["problems"])


if __name__ == "__main__":
    unittest.main()
