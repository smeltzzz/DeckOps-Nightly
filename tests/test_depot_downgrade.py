"""MW3 depot downloader (src/depot_downgrade.py): PE detection, downgrade
receipts, disk-space estimates, staging lookup, zip safety and the merge
swap/rollback. All filesystem work happens in temp dirs; subprocess and
network paths are not exercised."""

import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import depot_downgrade as dd  # noqa: E402

GB = 1024 ** 3


def _pe_bytes(machine=0x8664):
    buf = bytearray(0x100)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", buf, 0x84, machine)
    return bytes(buf)


def _write(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        p.write_bytes(data)
    else:
        p.write_text(data)
    return p


def _sparse(path, size):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        f.truncate(size)
    return p


class PeHeaderTests(unittest.TestCase):
    def test_bitness(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(dd.is_pe_64bit(str(_write(Path(td, "a.exe"), _pe_bytes(0x8664)))))
            self.assertFalse(dd.is_pe_64bit(str(_write(Path(td, "b.exe"), _pe_bytes(0x014C)))))
            self.assertIsNone(dd.is_pe_64bit(str(_write(Path(td, "c.exe"), _pe_bytes(0x01C0)))))

    def test_not_a_pe(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(dd.is_pe_64bit(str(_write(Path(td, "x.exe"), b"hello world"))))
            bad = bytearray(_pe_bytes())
            bad[0x80:0x84] = b"PX\0\0"
            self.assertIsNone(dd.is_pe_64bit(str(_write(Path(td, "y.exe"), bytes(bad)))))

    def test_truncated_and_missing(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(dd.is_pe_64bit(str(_write(Path(td, "t.exe"), b"MZ"))))
            self.assertIsNone(dd.is_pe_64bit(str(Path(td, "absent.exe"))))


class PlutGameDirTests(unittest.TestCase):
    def test_iw5_steam_points_at_downgrade(self):
        self.assertEqual(dd.plut_game_dir("iw5mp", "/g", "steam"), "/g/downgrade")
        self.assertEqual(dd.plut_game_dir("iw5mp_ds", "/g", "steam"), "/g/downgrade")

    def test_own_and_other_games_unchanged(self):
        self.assertEqual(dd.plut_game_dir("iw5mp", "/g", "own"), "/g")
        self.assertEqual(dd.plut_game_dir("t6mp", "/g", "steam"), "/g")
        self.assertEqual(dd.plut_game_dir("iw5mp", "", "steam"), "")


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.install = Path(self._tmp.name) / "game"
        self.install.mkdir()
        self.dg = self.install / "downgrade"

    def _receipt(self, files, **kw):
        data = {"game_id": "iw5", "files": files}
        data.update(kw)
        _write(self.dg / dd.RECEIPT_NAME, json.dumps(data))

    def test_write_then_status_ok(self):
        dd._write_receipt("iw5", str(self.install), {"main/iw_00.iwd": 5})
        _write(self.dg / "main" / "iw_00.iwd", b"12345")
        self.assertTrue(dd._receipt_status("iw5", str(self.install)))
        data = json.loads(Path(self.dg / dd.RECEIPT_NAME).read_text())
        self.assertEqual(data["game_id"], "iw5")
        self.assertEqual(data["files"], {"main/iw_00.iwd": 5})
        self.assertFalse(data["incomplete"])
        self.assertEqual(data["manifests"]["42681"], "5651167211650965131")

    def test_status_missing_corrupt_wrong_shape(self):
        self.assertIsNone(dd._receipt_status("iw5", str(self.install)))
        _write(self.dg / dd.RECEIPT_NAME, "{not json")
        self.assertIsNone(dd._receipt_status("iw5", str(self.install)))
        _write(self.dg / dd.RECEIPT_NAME, json.dumps(["a", "list"]))
        self.assertIsNone(dd._receipt_status("iw5", str(self.install)))
        self._receipt({"a.iwd": 1}, game_id="other")
        self.assertIsNone(dd._receipt_status("iw5", str(self.install)))
        self._receipt({})
        self.assertIsNone(dd._receipt_status("iw5", str(self.install)))

    def test_status_mismatch_and_incomplete(self):
        self._receipt({"a.iwd": 3, "gone.iwd": 1})
        _write(self.dg / "a.iwd", b"abc")
        self.assertFalse(dd._receipt_status("iw5", str(self.install)))  # gone.iwd missing
        self._receipt({"a.iwd": 9})
        self.assertFalse(dd._receipt_status("iw5", str(self.install)))  # size changed
        self._receipt({"a.iwd": 3}, incomplete=True)
        self.assertFalse(dd._receipt_status("iw5", str(self.install)))

    def test_unchecked_exts_ignored_but_all_unchecked_falls_back(self):
        self._receipt({"a.iwd": 3, "iw5mp.exe": 999, "notes.txt": 999})
        _write(self.dg / "a.iwd", b"abc")
        _write(self.dg / "iw5mp.exe", b"x")
        _write(self.dg / "notes.txt", b"y")
        self.assertTrue(dd._receipt_status("iw5", str(self.install)))
        # Only unchecked files recorded: the fallback compares them all.
        self._receipt({"iw5mp.exe": 999})
        self.assertFalse(dd._receipt_status("iw5", str(self.install)))

    def test_write_resets_invalid_and_merges_valid(self):
        _write(self.dg / dd.RECEIPT_NAME, json.dumps({"game_id": "iw5", "files": "nope"}))
        dd._write_receipt("iw5", str(self.install), {"a.iwd": 1})
        data = json.loads(Path(self.dg / dd.RECEIPT_NAME).read_text())
        self.assertEqual(data["files"], {"a.iwd": 1})
        dd._write_receipt("iw5", str(self.install), {"b.iwd": 2}, incomplete=True)
        data = json.loads(Path(self.dg / dd.RECEIPT_NAME).read_text())
        self.assertEqual(data["files"], {"a.iwd": 1, "b.iwd": 2})
        self.assertTrue(data["incomplete"])

    def test_clear_receipt(self):
        dd._write_receipt("iw5", str(self.install), {"a.iwd": 1})
        dd.clear_receipt("iw5", str(self.install))
        self.assertFalse(Path(self.dg / dd.RECEIPT_NAME).exists())
        dd.clear_receipt("iw5", str(self.install))  # missing: no error

    def test_is_downgrade_needed(self):
        self.assertFalse(dd.is_downgrade_needed("nope", str(self.install)))
        # No receipt: legacy MW3 check (no downgrade/ folder) -> needed.
        self.assertTrue(dd.is_downgrade_needed("iw5", str(self.install)))
        self._receipt({"a.iwd": 3})
        _write(self.dg / "a.iwd", b"abc")
        self.assertFalse(dd.is_downgrade_needed("iw5", str(self.install)))
        _write(self.dg / "a.iwd", b"abcd")
        self.assertTrue(dd.is_downgrade_needed("iw5", str(self.install)))


class LegacyMarkerTests(unittest.TestCase):
    def test_marker_size_decides(self):
        with tempfile.TemporaryDirectory() as td:
            dg = Path(td) / "downgrade" / "main"
            _sparse(dg / "iw_00.iwd", 100 * 1024 * 1024)  # 32-bit era marker
            self.assertFalse(dd._legacy_downgrade_needed("iw5", td))
            _sparse(dg / "iw_00.iwd", 500 * 1024 * 1024)  # 64-bit size
            self.assertTrue(dd._legacy_downgrade_needed("iw5", td))

    def test_unknown_game(self):
        self.assertFalse(dd._legacy_downgrade_needed("nope", "/nowhere"))


class SpaceTests(unittest.TestCase):
    def test_check_free_space(self):
        class Vfs:
            f_bavail = 10
            f_frsize = GB
        with patch.object(dd.os, "statvfs", return_value=Vfs()):
            self.assertEqual(dd.check_free_space_gb("/x"), 10.0)
        with patch.object(dd.os, "statvfs", side_effect=OSError("nope")):
            self.assertEqual(dd.check_free_space_gb("/x"), 0.0)

    def test_has_enough_space(self):
        with patch.object(dd, "check_free_space_gb", return_value=20.0):
            self.assertTrue(dd.has_enough_space("/x"))
            self.assertFalse(dd.has_enough_space("/x", need_gb=25.0))
        with patch.object(dd, "check_free_space_gb", return_value=10.0):
            self.assertFalse(dd.has_enough_space("/x"))

    def _acf(self, steamapps, app, depots):
        blocks = "\n".join(
            f'"{d}"\n{{\n"manifest" "1"\n"size" "{s}"\n}}' for d, s in depots)
        _write(Path(steamapps) / f"appmanifest_{app}.acf",
               f'"AppState"\n{{\n"appid" "{app}"\n"InstalledDepots"\n{{\n{blocks}\n}}\n}}\n')

    def test_installed_depot_sizes_max_across_libraries(self):
        with tempfile.TemporaryDirectory() as td:
            lib1, lib2 = Path(td) / "l1", Path(td) / "l2"
            self._acf(lib1, 42680, [(42681, 1000), (42682, 2000)])
            self._acf(lib2, 42680, [(42682, 3000)])
            with patch("detect_games._all_library_dirs", return_value=[str(lib1), str(lib2)]):
                sizes = dd.installed_depot_sizes(td, [42680, 42680])
            self.assertEqual(sizes, {42681: 1000, 42682: 3000})

    def test_required_space_floor_margin_rounding(self):
        depots = [{"depot": 42681, "app": 42680}]
        with patch.object(dd, "installed_depot_sizes", return_value={42681: 1 * GB}):
            self.assertEqual(dd.required_space_gb("/s", depots), 15.0)  # floor wins
        with patch.object(dd, "installed_depot_sizes", return_value={42681: 20 * GB}):
            self.assertEqual(dd.required_space_gb("/s", depots), 22.0)  # + margin
        with patch.object(dd, "installed_depot_sizes", return_value={42681: int(13.26 * GB)}):
            self.assertEqual(dd.required_space_gb("/s", depots), 15.3)  # rounded
        self.assertEqual(dd.required_space_gb("", depots), 15.0)
        with patch.object(dd, "installed_depot_sizes", side_effect=RuntimeError("boom")):
            self.assertEqual(dd.required_space_gb("/s", depots), 15.0)

    def test_estimate_space_skips_sp_and_ds_depots(self):
        captured = {}

        def fake_required(steam_root, depots, default_app=None):
            captured["ids"] = [d["depot"] for d in depots]
            return 42.0

        with patch.object(dd, "required_space_gb", side_effect=fake_required), \
                patch.object(dd, "detect_installed_dlc", return_value=[]):
            self.assertEqual(dd.estimate_space_gb("iw5", "/s"), 42.0)
        self.assertNotIn(42681, captured["ids"])   # SP depot skipped
        self.assertNotIn(42751, captured["ids"])   # DS-only depot skipped
        self.assertEqual(dd.estimate_space_gb("nope", "/s"), 15.0)


class StagingLookupTests(unittest.TestCase):
    def _cand(self, root, sub, app):
        p = Path(root) / sub / "steamapps" / "content" / f"app_{app}"
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    def test_find_depot_staging_prefers_ubuntu12(self):
        with tempfile.TemporaryDirectory() as td:
            second = self._cand(td, "", 42680)
            self.assertEqual(dd.find_depot_staging(td, 42680), second)
            first = self._cand(td, "ubuntu12_32", 42680)
            self.assertEqual(dd.find_depot_staging(td, 42680), first)
            self.assertIsNone(dd.find_depot_staging(td, 1))

    def test_find_depot_stagings_order_and_dedup(self):
        with tempfile.TemporaryDirectory() as td:
            a = self._cand(td, "ubuntu12_32", 42680)
            b = self._cand(td, "", 42690)
            got = dd.find_depot_stagings(td, [42680, 42690, 42680])
            self.assertEqual(got, [a, b])


class ZipSafetyTests(unittest.TestCase):
    def _zip(self, members):
        fd, path = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        with zipfile.ZipFile(path, "w") as zf:
            for name, data in members:
                zf.writestr(name, data)
        return path

    def test_good_zip_extracts(self):
        with tempfile.TemporaryDirectory() as td:
            with zipfile.ZipFile(self._zip([("DepotDownloader", b"bin")])) as zf:
                dd._safe_extractall_zip(zf, td)
            self.assertEqual(Path(td, "DepotDownloader").read_bytes(), b"bin")

    def test_traversal_and_absolute_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with zipfile.ZipFile(self._zip([("../evil.txt", b"x")])) as zf:
                with self.assertRaises(RuntimeError):
                    dd._safe_extractall_zip(zf, td)
            with zipfile.ZipFile(self._zip([("/abs.txt", b"x")])) as zf:
                with self.assertRaises(RuntimeError):
                    dd._safe_extractall_zip(zf, td)
            self.assertFalse(Path(td, "evil.txt").exists())

    def test_escaping_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._zip([])
            with zipfile.ZipFile(path, "w") as zf:
                info = zipfile.ZipInfo("link")
                info.external_attr = (0o120777 << 16)
                zf.writestr(info, "/etc/passwd")
            with zipfile.ZipFile(path) as zf:
                with self.assertRaises(RuntimeError):
                    dd._safe_extractall_zip(zf, td)


class QrLineTests(unittest.TestCase):
    def test_is_qr_line(self):
        self.assertTrue(dd._is_qr_line("████████"))
        self.assertTrue(dd._is_qr_line("  ██  ▄▄  "))
        self.assertFalse(dd._is_qr_line("Downloading depot 42681 of 5..."))
        self.assertFalse(dd._is_qr_line(""))
        self.assertFalse(dd._is_qr_line("   "))

    def test_pixmap_none_for_garbage(self):
        self.assertIsNone(dd.qr_text_to_pixmap(""))
        self.assertIsNone(dd.qr_text_to_pixmap("no blocks here"))

    def test_pixmap_from_block_text(self):
        try:
            from qt import QApplication
        except Exception:
            self.skipTest("Qt not available")
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        pix = dd.qr_text_to_pixmap("████\n█  █\n████")
        self.assertIsNotNone(pix)
        self.assertGreater(pix.width(), 0)


class TreeAndMergeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.src = Path(self._tmp.name) / "src"
        self.dst = Path(self._tmp.name) / "dst"
        self.src.mkdir()
        self.dst.mkdir()

    def test_is_dd_artifact(self):
        self.assertTrue(dd._is_dd_artifact(".DepotDownloader/account.config"))
        self.assertTrue(dd._is_dd_artifact(".DepotDownloader\\account.config"))
        self.assertTrue(dd._is_dd_artifact("depot_42681.manifest"))
        self.assertFalse(dd._is_dd_artifact("main/iw_00.iwd"))

    def test_tree_files_excludes_artifacts(self):
        _write(self.src / "a.iwd", b"1")
        _write(self.src / ".DepotDownloader" / "x.bin", b"2")
        _write(self.src / "b.manifest", b"3")
        _write(self.src / "sub" / "c.iwd", b"4")
        files = sorted(dd._tree_files(str(self.src)))
        self.assertEqual(files, ["a.iwd", os.path.join("sub", "c.iwd")])
        self.assertEqual(dd._tree_sizes(str(self.src)),
                         {"a.iwd": 1, "sub/c.iwd": 1})

    def test_merge_tree_replaces_and_reports(self):
        _write(self.src / "a.iwd", b"new-a")
        _write(self.src / "sub" / "b.iwd", b"new-b!")
        _write(self.dst / "a.iwd", b"old-a")
        merged = dd._merge_tree(str(self.src), str(self.dst), lambda m: None)
        self.assertEqual(merged, {"a.iwd": 5, "sub/b.iwd": 6})
        self.assertEqual(Path(self.dst, "a.iwd").read_bytes(), b"new-a")
        self.assertFalse(Path(self.src, "a.iwd").exists())  # moved, not copied

    def test_merge_tree_empty(self):
        self.assertEqual(dd._merge_tree(str(self.src), str(self.dst), lambda m: None), {})

    def test_merge_tree_staging_failure_returns_files(self):
        _write(self.src / "a.iwd", b"new-a")
        _write(self.src / "b.iwd", b"new-b")
        _write(self.dst / "a.iwd", b"old-a")
        _write(self.dst / "b.iwd", b"old-b")
        real_move = dd.shutil.move
        calls = {"n": 0}

        def flaky_move(src, dst, *a, **k):
            if str(src).startswith(str(self.src)):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("disk full during staging")
            return real_move(src, dst, *a, **k)

        with patch.object(dd.shutil, "move", side_effect=flaky_move):
            with self.assertRaises(OSError):
                dd._merge_tree(str(self.src), str(self.dst), lambda m: None)
        # Destination untouched; both files back in staging for a retry.
        self.assertEqual(Path(self.dst, "a.iwd").read_bytes(), b"old-a")
        self.assertEqual(Path(self.dst, "b.iwd").read_bytes(), b"old-b")
        self.assertEqual(Path(self.src, "a.iwd").read_bytes(), b"new-a")
        self.assertEqual(Path(self.src, "b.iwd").read_bytes(), b"new-b")

    def test_merge_tree_commit_failure_restores(self):
        _write(self.src / "a.iwd", b"new-a")
        _write(self.dst / "a.iwd", b"old-a")
        # Fail the one commit replace; the pending file must go back to
        # staging and the destination keep its old bytes.
        with patch.object(dd.os, "replace", side_effect=OSError("commit failed")):
            with self.assertRaises(OSError):
                dd._merge_tree(str(self.src), str(self.dst), lambda m: None)
        self.assertEqual(Path(self.dst, "a.iwd").read_bytes(), b"old-a")
        self.assertEqual(Path(self.src, "a.iwd").read_bytes(), b"new-a")

    def test_depot_subdirs_order(self):
        staging = Path(self._tmp.name) / "staging"
        for name in ("depot_42683", "depot_99999", "depot_42681"):
            (staging / name).mkdir(parents=True)
        (staging / "depot_abc").mkdir()
        _write(staging / "depot_12345", b"file not dir")
        got = dd._depot_subdirs(str(staging), (42681, 42682, 42683))
        self.assertEqual([d for d, _ in got], [42681, 42683, 99999])
        self.assertEqual(dd._depot_subdirs(str(Path(self._tmp.name) / "gone"), ()), [])


class MergeDepotsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.install = Path(self._tmp.name) / "game"
        self.install.mkdir()

    def test_unknown_game_raises(self):
        with self.assertRaises(ValueError):
            dd.merge_depots("nope", str(self.install), str(self.install))

    def test_iw5_merges_into_downgrade_subfolder(self):
        staging = Path(self._tmp.name) / "content" / "app_42680"
        _write(staging / "depot_42681" / "main" / "iw_00.iwd", b"32bit")
        _write(staging / "depot_42681" / "iw5mp.exe", b"exe32")
        ok = dd.merge_depots("iw5", str(staging), str(self.install))
        self.assertTrue(ok)
        dg = self.install / "downgrade"
        self.assertEqual(Path(dg, "main/iw_00.iwd").read_bytes(), b"32bit")
        self.assertFalse(staging.exists())  # staging cleaned up
        self.assertTrue(dd._receipt_status("iw5", str(self.install)))

    def test_empty_staging_reports_failure(self):
        staging = Path(self._tmp.name) / "staging"
        _write(staging / "junk.manifest", b"nothing real")
        msgs = []
        ok = dd.merge_depots("iw5", str(staging), str(self.install), msgs.append)
        self.assertFalse(ok)
        self.assertTrue(any("no depot files" in m for m in msgs))


class TrimAndMigrateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.install = Path(self._tmp.name) / "game"
        self.install.mkdir()
        self.dg = self.install / "downgrade"

    def test_trim_removes_root_duplicates_keeps_exes(self):
        _write(self.dg / "main" / "iw_00.iwd", b"dg")
        _write(self.dg / "iw5mp.exe", b"dg-exe")
        _write(self.dg / dd.RECEIPT_NAME, b"{}")
        _write(self.install / "main" / "iw_00.iwd", b"root-copy")
        _write(self.install / "iw5mp.exe", b"root-exe")
        _write(self.install / dd.RECEIPT_NAME, b"root-receipt")
        _write(self.install / "root-only.txt", b"keep")
        removed = dd.trim_iw5_duplicates(str(self.install))
        self.assertEqual(removed, 1)
        self.assertFalse(Path(self.install, "main/iw_00.iwd").exists())
        self.assertTrue(Path(self.install, "iw5mp.exe").exists())
        self.assertTrue(Path(self.install, dd.RECEIPT_NAME).exists())
        self.assertTrue(Path(self.install, "root-only.txt").exists())
        self.assertTrue(Path(self.dg, "main/iw_00.iwd").exists())

    def test_trim_without_downgrade_dir(self):
        self.assertEqual(dd.trim_iw5_duplicates(str(self.install)), 0)

    def test_migrate_legacy_iw5(self):
        _write(self.install / dd.RECEIPT_NAME, json.dumps({"game_id": "iw5", "files": {}}))
        _write(self.install / "iw5-mod.exe", b"mod")
        _write(self.install / "raw" / "scripts" / "sp" / "_cp.gsc", b"gsc")
        _write(self.install / "iw5sp.exe", _pe_bytes(0x014C))
        self.assertTrue(dd.migrate_legacy_iw5(str(self.install)))  # 32-bit root exe
        self.assertFalse(Path(self.install, dd.RECEIPT_NAME).exists())
        self.assertFalse(Path(self.install, "iw5-mod.exe").exists())
        self.assertFalse(Path(self.install, "raw/scripts/sp/_cp.gsc").exists())

    def test_iw5sp_needs_verify(self):
        self.assertFalse(dd.iw5sp_needs_verify(str(self.install)))  # missing
        _write(self.install / "iw5sp.exe", _pe_bytes(0x8664))
        self.assertFalse(dd.iw5sp_needs_verify(str(self.install)))
        _write(self.install / "iw5sp.exe", _pe_bytes(0x014C))
        self.assertTrue(dd.iw5sp_needs_verify(str(self.install)))


class DlcDetectionTests(unittest.TestCase):
    def test_detect_dlc_status(self):
        with tempfile.TemporaryDirectory() as td:
            dg = Path(td) / "downgrade" / "zone" / "dlc"
            _sparse(dg / "mp_overwatch.ff", 77324309)   # Collection 1 exact
            _sparse(dg / "mp_cement.ff", 123)           # Collection 2 wrong size
            status = dd.detect_dlc_status("iw5", td)
            self.assertEqual(status["1"], "ok")
            self.assertEqual(status["2"], "wrong")
            self.assertEqual(status["3"], "missing")
            self.assertEqual(dd.detect_dlc_status("nope", td), {})

    def test_detect_installed_dlc(self):
        with tempfile.TemporaryDirectory() as td:
            lib = Path(td) / "steamapps"
            lib.mkdir()
            _write(lib / "appmanifest_42680.acf", '"dlcappid" "42695"\n')
            _write(lib / "appmanifest_42690.acf", '"dlcappid" "42697"\n"dlcappid" "1"\n')
            with patch("detect_games._all_library_dirs", return_value=[str(lib)]):
                self.assertEqual(dd.detect_installed_dlc("iw5", td), ["1", "3"])
            self.assertEqual(dd.detect_installed_dlc("nope", td), [])


if __name__ == "__main__":
    unittest.main()
