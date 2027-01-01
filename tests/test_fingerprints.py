"""Embedded download fingerprints (roadmap #2): IW3SP-MOD, AlterWare and
IW4x DLC files are checked against hashes baked into DeckOps, so the CDN's
own digest list cannot vouch for a replaced file. Also covers net.py's
blake3 digest support."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import iw3sp  # noqa: E402
import iw4x  # noqa: E402
import net  # noqa: E402
import sp_mod  # noqa: E402


class NetBlake3Tests(unittest.TestCase):
    def setUp(self):
        try:
            import blake3  # noqa: F401
        except ImportError:
            self.skipTest("blake3 package not installed")

    def test_validate_accepts_blake3(self):
        net._validate_digest("blake3:" + "ab" * 32)  # no raise

    def test_check_digest_match_and_mismatch(self):
        import blake3
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "f.bin"
            f.write_bytes(b"payload")
            good = "blake3:" + blake3.blake3(b"payload").hexdigest()
            net._check_digest(str(f), good)  # no raise, file kept
            self.assertTrue(f.exists())
            with self.assertRaises(IOError):
                net._check_digest(str(f), "blake3:" + "0" * 64)
            self.assertFalse(f.exists())  # mismatch discards the file

    def test_missing_module_is_clear_ioerror(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "f.bin"
            f.write_bytes(b"x")
            with patch.dict(sys.modules, {"blake3": None}):
                with self.assertRaises(IOError) as cm:
                    net._check_digest(str(f), "blake3:" + "ab" * 32)
            self.assertIn("not installed", str(cm.exception))


class Iw3spPinTests(unittest.TestCase):
    def _manifest(self, exe_hash=None, dll_hash=None):
        tree = [
            ["iw3sp_mod.exe", 10, exe_hash or iw3sp._PINNED_SHA1["iw3sp_mod.exe"].upper()],
            ["iw3sp_data/iw3sp_mod.iwd", 10, "0" * 40],  # data file: unpinned
        ]
        if dll_hash is not None:
            tree.append(["game.dll", 10, dll_hash])
        else:
            tree.append(["game.dll", 10, iw3sp._PINNED_SHA1["game.dll"].upper()])
        return tree

    def test_changed_binary_refused_before_download(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(iw3sp, "_get_manifest", return_value=self._manifest(exe_hash="f" * 40)), \
                    patch.object(iw3sp, "_download",
                                 side_effect=AssertionError("must not download")):
                with self.assertRaises(RuntimeError) as cm:
                    iw3sp.install_iw3sp({"install_dir": td}, td, "", "", source="own")
        self.assertIn("changed", str(cm.exception))

    def test_matching_pins_install(self):
        with tempfile.TemporaryDirectory() as td:
            def fake_download(url, dest, *a, **kw):
                Path(dest).parent.mkdir(parents=True, exist_ok=True)
                Path(dest).write_bytes(b"bytes")

            with patch.object(iw3sp, "_get_manifest", return_value=self._manifest()), \
                    patch.object(iw3sp, "_download", side_effect=fake_download):
                iw3sp.install_iw3sp({"install_dir": td}, td, "", "", source="own")
            self.assertTrue(Path(td, "iw3sp_mod.exe").exists())
            self.assertTrue(Path(td, "game.dll").exists())


class AlterWarePinTests(unittest.TestCase):
    def test_check_cdn_pins(self):
        files = [("iw4/iw4x-sp.exe", "iw4x-sp.exe")]
        good = {"iw4/iw4x-sp.exe": "sha1:" + sp_mod._CDN_PINNED_SHA1["iw4/iw4x-sp.exe"]}
        self.assertEqual(sp_mod._check_cdn_pins(files, good)[0][2], good["iw4/iw4x-sp.exe"])
        with self.assertRaises(RuntimeError):
            sp_mod._check_cdn_pins(files, {"iw4/iw4x-sp.exe": "sha1:" + "0" * 40})
        with self.assertRaises(RuntimeError):  # no pin for this path at all
            sp_mod._check_cdn_pins([("iw9/new.exe", "new.exe")], {"iw9/new.exe": "sha1:" + "0" * 40})

    def test_install_refuses_changed_client(self):
        wrong = {k: "sha1:" + "0" * 40 for k in sp_mod._CDN_PINNED_SHA1}
        with tempfile.TemporaryDirectory() as td:
            with patch.object(sp_mod, "cdn_digests", return_value=wrong), \
                    patch.object(sp_mod, "_fetch_iw_pad",
                                 side_effect=AssertionError("must not fetch")), \
                    patch.object(sp_mod, "_resolve_iw_pad", return_value=("u", "sha256:" + "0" * 64)):
                with self.assertRaises(RuntimeError) as cm:
                    sp_mod.install_sp_mod("iw4sp", td, source="own")
        self.assertIn("changed", str(cm.exception))


class Iw4xDlcPinTests(unittest.TestCase):
    PINNED = "iw3/zone/dlc/mp_killhouse.ff"

    def test_pin_table_shape(self):
        self.assertEqual(len(iw4x._DLC_BLAKE3), 80)
        for path, h in iw4x._DLC_BLAKE3.items():
            self.assertRegex(h, r"^[0-9a-f]{64}$", path)

    def test_dlc_pins_helper(self):
        pin = iw4x._DLC_BLAKE3[self.PINNED]
        self.assertEqual(iw4x._dlc_pins([{"path": self.PINNED, "blake3": pin}]),
                         {self.PINNED: pin})
        with self.assertRaises(RuntimeError):  # manifest hash moved
            iw4x._dlc_pins([{"path": self.PINNED, "blake3": "0" * 64}])
        with self.assertRaises(RuntimeError):  # unpinned new file
            iw4x._dlc_pins([{"path": "iw3/zone/dlc/mp_new.ff", "blake3": "0" * 64}])
        with self.assertRaises(RuntimeError):  # manifest without a hash
            iw4x._dlc_pins([{"path": self.PINNED}])

    def _install_with_manifest(self, td, manifest, content):
        def fake_download(url, dest, *a, **kw):
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            if url.endswith("update.json"):
                Path(dest).write_text(json.dumps(manifest))
            else:
                Path(dest).write_bytes(content)

        with patch.object(iw4x, "_download", side_effect=fake_download):
            iw4x.install_iw4x_dlc(td)

    def test_install_downloads_pinned_file(self):
        content = b"dlc-bytes"
        manifest = {"files": [{"path": self.PINNED,
                                "blake3": iw4x._DLC_BLAKE3[self.PINNED],
                                "size": len(content), "asset_name": "mp_killhouse.ff"}]}
        with tempfile.TemporaryDirectory() as td:
            self._install_with_manifest(td, manifest, content)
            landed = list(Path(td).rglob("mp_killhouse.ff"))
            self.assertEqual(len(landed), 1)
            self.assertEqual(landed[0].read_bytes(), content)

    def test_install_refuses_changed_manifest(self):
        manifest = {"files": [{"path": self.PINNED, "blake3": "0" * 64,
                                "size": 3, "asset_name": "mp_killhouse.ff"}]}
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(RuntimeError):
                self._install_with_manifest(td, manifest, b"abc")
            self.assertEqual(list(Path(td).rglob("*.ff")), [])


if __name__ == "__main__":
    unittest.main()
