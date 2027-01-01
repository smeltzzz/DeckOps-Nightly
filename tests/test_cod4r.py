"""CoD4R installer (src/cod4r.py): signature verification and sync_files.

Manifest downloads are stubbed at cod4r._download / cod4r._fetch_manifest;
file trees live in temp dirs. Real API shapes (verified against the
module): _rsa_public_key takes a PEM string, _check_signature(tmp, log)
reads manifest.json[.sig] from a directory, _manifest_files returns
(local path, entry) pairs for assets+client+dedi, sync_files takes
(install_dir, compatdata_path, ..., budget=None).
"""

import base64
import hashlib
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cod4r  # noqa: E402


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pem(der: bytes) -> str:
    b64 = base64.b64encode(der).decode()
    lines = "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))
    return f"-----BEGIN PUBLIC KEY-----\n{lines}\n-----END PUBLIC KEY-----\n"


def _der_of(pem: str) -> bytes:
    body = "".join(l for l in pem.splitlines() if l and not l.startswith("-----"))
    return base64.b64decode(body)


CLIENT_BYTES = b"client-dll-bytes"
DEDI_BYTES = b"dedi-exe-bytes"


def _entry(path, data, dest="root"):
    return {"path": path, "name": os.path.basename(path), "dest": dest,
            "sha256": _sha(data), "size": len(data)}


def _manifest(root_files):
    """Manifest dict for {relative root path: bytes}, plus client/dedi."""
    return {
        "base_url": "http://cdn.test",
        "assets": [_entry(p, d) for p, d in root_files.items()],
        "client": {"path": "cod4r_v1/cod4r_v1.dll", "sha256": _sha(CLIENT_BYTES),
                   "size": len(CLIENT_BYTES), "version": "v1"},
        "dedi": {"path": "Cod4R-DedRun.exe", "sha256": _sha(DEDI_BYTES),
                 "size": len(DEDI_BYTES)},
    }


def _blobs(root_files):
    out = {os.path.basename(p): d for p, d in root_files.items()}
    out["cod4r_v1.dll"] = CLIENT_BYTES
    out["Cod4R-DedRun.exe"] = DEDI_BYTES
    return out


def _fake_download(blobs):
    def fake(url, dest, **kw):
        name = Path(dest).name
        if name.endswith(".new"):
            name = name[:-4]
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(blobs[name])
    return fake


def _client_local(compat):
    return (Path(compat) / "pfx" / "drive_c" / "users" / "steamuser" / "AppData"
            / "Local" / "CallofDuty4MW" / "bin" / "cod4r_v1" / "cod4r_v1.dll")


def _place_current(compat, install, root_files):
    for rel, data in root_files.items():
        dest = Path(install) / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    c = _client_local(compat)
    c.parent.mkdir(parents=True, exist_ok=True)
    c.write_bytes(CLIENT_BYTES)
    Path(install, "Cod4R-DedRun.exe").write_bytes(DEDI_BYTES)


class DerTlvTests(unittest.TestCase):
    def test_short_form(self):
        tag, start, end = cod4r._der_tlv(b"\x02\x03abcZ", 0)
        self.assertEqual(tag, 0x02)
        self.assertEqual(b"\x02\x03abcZ"[start:end], b"abc")
        self.assertEqual(end, 5)

    def test_long_form_length(self):
        body = b"x" * 300
        enc = b"\x04\x82\x01\x2c" + body + b"tail"
        tag, start, end = cod4r._der_tlv(enc, 0)
        self.assertEqual(tag, 0x04)
        self.assertEqual(enc[start:end], body)
        self.assertEqual(end, 4 + 300)

    def test_truncation_raises(self):
        for bad in (b"\x02\x05ab", b"\x04\x82\x01", b"\x04\x82\x01\x2cxy"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                cod4r._der_tlv(bad, 0)
        with self.assertRaises(IndexError):  # no length byte at all
            cod4r._der_tlv(b"\x02", 0)


class RsaKeyTests(unittest.TestCase):
    def test_fixture_key(self):
        n, e = cod4r._rsa_public_key(cod4r._MANIFEST_KEY)
        self.assertEqual(e, 65537)
        self.assertGreater(n.bit_length(), 3000)

    def test_wrong_outer_tag_rejected(self):
        der = bytearray(_der_of(cod4r._MANIFEST_KEY))
        der[0] ^= 0xFF
        with self.assertRaises(ValueError):
            cod4r._rsa_public_key(_pem(bytes(der)))

    def test_bitstring_must_have_no_unused_bits(self):
        der = bytearray(_der_of(cod4r._MANIFEST_KEY))
        _tag, s, _e = cod4r._der_tlv(bytes(der), 0)
        _tag2, _s2, alg_end = cod4r._der_tlv(bytes(der), s)
        _tag3, bs, _be = cod4r._der_tlv(bytes(der), alg_end)
        der[bs] = 1
        with self.assertRaises(ValueError):
            cod4r._rsa_public_key(_pem(bytes(der)))


class RsaSha256VerifyTests(unittest.TestCase):
    def test_generated_key_roundtrip(self):
        try:
            from cryptography.hazmat.primitives.asymmetric import rsa, padding
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.backends import default_backend
        except ImportError:
            self.skipTest("cryptography not available")
        key = rsa.generate_private_key(65537, 2048, default_backend())
        sig = key.sign(b"hello world", padding.PKCS1v15(), hashes.SHA256())
        pem = key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        self.assertTrue(cod4r._rsa_sha256_verify(pem, b"hello world", sig))
        self.assertFalse(cod4r._rsa_sha256_verify(pem, b"hello worle", sig))
        bad = bytearray(sig)
        bad[0] ^= 1
        self.assertFalse(cod4r._rsa_sha256_verify(pem, b"hello world", bytes(bad)))

    def test_rejects_bad_inputs(self):
        # Wrong length, and a signature integer >= n, are plain False.
        self.assertFalse(cod4r._rsa_sha256_verify(cod4r._MANIFEST_KEY, b"x", b"short"))
        self.assertFalse(cod4r._rsa_sha256_verify(cod4r._MANIFEST_KEY, b"x", b"\xff" * 384))
        self.assertFalse(cod4r._rsa_sha256_verify(cod4r._MANIFEST_KEY, b"x", b"\x00" * 384))


class CheckSignatureTests(unittest.TestCase):
    def _write(self, td, data=b"manifest-bytes", sig_b64=b"AQID"):
        Path(td, "manifest.json").write_bytes(data)
        Path(td, "manifest.json.sig").write_bytes(sig_b64)

    def test_ok_and_mismatch_with_stubbed_rsa(self):
        with tempfile.TemporaryDirectory() as td:
            self._write(td)
            msgs = []
            with patch.object(cod4r, "_rsa_sha256_verify", return_value=True):
                cod4r._check_signature(td, msgs.append)
            self.assertTrue(any("verified" in m for m in msgs))
            with patch.object(cod4r, "_rsa_sha256_verify", return_value=False):
                with self.assertRaises(RuntimeError):
                    cod4r._check_signature(td, msgs.append)

    def test_undecodable_signature_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self._write(td, sig_b64=b"!!!not-base64!!!")
            with self.assertRaises(RuntimeError):
                cod4r._check_signature(td, lambda m: None)


class ManifestFilesTests(unittest.TestCase):
    def test_destinations_and_client_subdir(self):
        m = _manifest({"iw3mp.exe": b"exe"})
        m["assets"] = [
            {"path": "iw3mp.exe", "name": "iw3mp.exe", "dest": "root",
             "sha256": _sha(b"exe"), "size": 3},
            {"path": "jcod4r_00.iwd", "name": "jcod4r_00.iwd", "dest": "main",
             "sha256": _sha(b"x"), "size": 1},
            {"path": "cod4r_patchv2.ff", "name": "cod4r_patchv2.ff", "dest": "zone",
             "sha256": _sha(b"y"), "size": 1},
            {"path": "launcher.dll", "name": "launcher.dll", "dest": "bin",
             "sha256": _sha(b"z"), "size": 1},
        ]
        out = dict(cod4r._manifest_files(m, "/game", "/compat"))
        self.assertEqual(out["/game/iw3mp.exe"]["dest"], "root")
        self.assertIn("/game/" + os.path.join("main", "jcod4r_00.iwd"), out)
        self.assertIn("/game/" + os.path.join("zone", "english", "cod4r_patchv2.ff"), out)
        self.assertIn("launcher.dll", str(out.keys()))
        client_path = [p for p in out if p.endswith("cod4r_v1.dll")][0]
        self.assertIn(os.path.join("bin", "cod4r_v1"), client_path)
        self.assertTrue(any(p.endswith("Cod4R-DedRun.exe") and
                            os.path.dirname(p) == "/game" for p in out))

    def test_unknown_destination_rejected(self):
        m = _manifest({})
        m["assets"] = [{"path": "a.txt", "name": "a.txt", "dest": "nowhere",
                        "sha256": _sha(b""), "size": 0}]
        with self.assertRaises(RuntimeError):
            cod4r._manifest_files(m, "/game", "/compat")

    def test_asset_name_is_basename_only(self):
        m = _manifest({})
        m["assets"] = [{"path": "deep/nested/x.txt", "name": "../x.txt",
                        "dest": "root", "sha256": _sha(b""), "size": 0}]
        out = cod4r._manifest_files(m, "/game", "/compat")
        root_paths = [p for p, e in out if e.get("dest") == "root"]
        self.assertEqual(root_paths, ["/game/x.txt"])


class AppDataDirTests(unittest.TestCase):
    def test_path_shape(self):
        got = cod4r._get_game_appdata_dir("/compat")
        self.assertTrue(got.endswith(os.path.join(
            "pfx", "drive_c", "users", "steamuser", "AppData", "Local",
            "CallofDuty4MW")))


class VerifyFilesTests(unittest.TestCase):
    CRITICAL = [os.path.join("main", "jcod4r_00.iwd"),
                os.path.join("zone", "english", "cod4r_patchv2.ff"),
                os.path.join("zone", "english", "cod4r_controls.ff"),
                "miles32.dll"]

    def _fill(self, root, rels):
        for rel in rels:
            p = Path(root) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")

    def test_all_present(self):
        with tempfile.TemporaryDirectory() as td:
            self._fill(td, self.CRITICAL)
            self.assertTrue(cod4r._verify_cod4r_files(td))

    def test_missing_reported(self):
        with tempfile.TemporaryDirectory() as td:
            self._fill(td, self.CRITICAL[:2])
            msgs = []
            self.assertFalse(cod4r._verify_cod4r_files(td, msgs.append))
            self.assertTrue(any("miles32.dll" in m for m in msgs))


class SyncFilesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.install = Path(self.root) / "game"
        self.install.mkdir()
        self.compat = Path(self.root) / "compat"
        self.compat.mkdir()

    def _sync(self, manifest, blobs, **kw):
        kw.setdefault("budget", 60)
        with patch.object(cod4r, "_fetch_manifest", return_value=manifest), \
                patch.object(cod4r, "_download", side_effect=_fake_download(blobs)):
            return cod4r.sync_files(str(self.install), str(self.compat), **kw)

    def test_fresh_install_writes_files(self):
        files = {"a.txt": b"alpha", "b.txt": b"beta"}
        n = self._sync(_manifest(files), _blobs(files))
        self.assertEqual(n, 4)  # 2 assets + client + dedi
        self.assertEqual(Path(self.install, "a.txt").read_bytes(), b"alpha")
        self.assertEqual(Path(self.install, "b.txt").read_bytes(), b"beta")
        self.assertEqual(_client_local(self.compat).read_bytes(), CLIENT_BYTES)
        self.assertEqual(Path(self.install, "Cod4R-DedRun.exe").read_bytes(), DEDI_BYTES)

    def test_up_to_date_files_are_not_redownloaded(self):
        files = {"a.txt": b"alpha"}
        _place_current(self.compat, self.install, files)
        with patch.object(cod4r, "_fetch_manifest", return_value=_manifest(files)), \
                patch.object(cod4r, "_download",
                             side_effect=AssertionError("must not download")):
            n = cod4r.sync_files(str(self.install), str(self.compat), budget=60)
        self.assertEqual(n, 0)

    def test_stale_staging_reused_when_matching(self):
        files = {"a.txt": b"alpha"}
        _place_current(self.compat, self.install, {})
        Path(self.install, "a.txt.new").write_bytes(b"alpha")
        with patch.object(cod4r, "_fetch_manifest", return_value=_manifest(files)), \
                patch.object(cod4r, "_download",
                             side_effect=AssertionError("must not download")):
            n = cod4r.sync_files(str(self.install), str(self.compat), budget=60)
        self.assertEqual(n, 1)
        self.assertEqual(Path(self.install, "a.txt").read_bytes(), b"alpha")

    def test_budget_expires_before_swap(self):
        files = {"a.txt": b"alpha"}

        def slow_fetch(log, timeout, tries):
            time.sleep(0.05)
            return _manifest(files)

        with patch.object(cod4r, "_fetch_manifest", side_effect=slow_fetch), \
                patch.object(cod4r, "_download",
                             side_effect=AssertionError("must not download")):
            with self.assertRaises(cod4r.OutOfTime):
                cod4r.sync_files(str(self.install), str(self.compat), budget=0.001)
        self.assertFalse(Path(self.install, "a.txt").exists())

    def test_before_swap_failure_leaves_install_untouched_then_retry_works(self):
        files = {"a.txt": b"alpha-new"}
        _place_current(self.compat, self.install, {})
        Path(self.install, "a.txt").write_bytes(b"alpha-old")
        Path(self.install, "keep.txt").write_bytes(b"original")
        fired = {"before_swap": False}

        def before_swap():
            if not fired["before_swap"]:
                fired["before_swap"] = True
                raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            self._sync(_manifest(files), _blobs(files), before_swap=before_swap)
        self.assertEqual(Path(self.install, "a.txt").read_bytes(), b"alpha-old")
        self.assertEqual(Path(self.install, "keep.txt").read_bytes(), b"original")
        self.assertTrue(Path(self.install, "a.txt.new").exists())  # staged, not swapped

        n = self._sync(_manifest(files), _blobs(files), before_swap=before_swap)
        self.assertEqual(n, 1)
        self.assertEqual(Path(self.install, "a.txt").read_bytes(), b"alpha-new")

    def test_before_swap_extra_staging(self):
        # Undoing CoD4x inside before_swap can knock a file out of date;
        # sync_files must stage it too (the extra pass after before_swap).
        files = {"a.txt": b"alpha"}
        _place_current(self.compat, self.install, files)
        # Simulate: a.txt currently correct, before_swap corrupts it.
        def before_swap():
            Path(self.install, "a.txt").write_bytes(b"corrupted")
            # Force it out of date even though _pending ran before swap...
            # a.txt was up to date pre-swap, so corrupt the client instead
            _client_local(self.compat).write_bytes(b"broken")

        n = self._sync(_manifest(files), _blobs(files), before_swap=before_swap)
        self.assertEqual(_client_local(self.compat).read_bytes(), CLIENT_BYTES)
        self.assertGreaterEqual(n, 1)

    def test_mid_swap_failure_restores_old_tree(self):
        files = {"a.txt": b"new-a", "b.txt": b"new-b"}
        _place_current(self.compat, self.install, {})
        Path(self.install, "a.txt").write_bytes(b"old-a")
        Path(self.install, "b.txt").write_bytes(b"old-b")
        real_replace = os.replace
        state = {"done": False}

        def flaky_replace(src, dst, *a, **k):
            if not state["done"] and str(src).endswith("b.txt.new"):
                state["done"] = True
                raise OSError("simulated swap failure")
            return real_replace(src, dst, *a, **k)

        with patch.object(cod4r, "_fetch_manifest", return_value=_manifest(files)), \
                patch.object(cod4r, "_download", side_effect=_fake_download(_blobs(files))), \
                patch.object(cod4r.os, "replace", side_effect=flaky_replace):
            with self.assertRaises(OSError):
                cod4r.sync_files(str(self.install), str(self.compat), budget=60)
        self.assertEqual(Path(self.install, "a.txt").read_bytes(), b"old-a")
        self.assertEqual(Path(self.install, "b.txt").read_bytes(), b"old-b")
        self.assertFalse(Path(self.install, "a.txt.deckops_old").exists())
        self.assertFalse(Path(self.install, "b.txt.deckops_old").exists())

    def test_missing_installed_dir_created(self):
        shutil.rmtree(self.install)
        files = {"a.txt": b"alpha"}
        self._sync(_manifest(files), _blobs(files))
        self.assertEqual(Path(self.install, "a.txt").read_bytes(), b"alpha")


class FetchManifestTests(unittest.TestCase):
    def test_falls_back_to_second_host(self):
        seen = []

        def fake_download(url, dest, **kw):
            seen.append(kw.get("tries"))
            if "iw3x.com" in url:
                raise RuntimeError("primary down")
            if url.endswith("manifest.json"):
                Path(dest).write_bytes(b'{"ok": true}')
            else:
                Path(dest).write_bytes(b"AQID")

        with patch.object(cod4r, "_download", side_effect=fake_download), \
                patch.object(cod4r, "_check_signature", return_value=None):
            got = cod4r._fetch_manifest(lambda m: None, 30, 3)
        self.assertEqual(got, {"ok": True})
        # First host gets one try; the last host gets the caller's tries.
        self.assertEqual(seen[0], 1)
        self.assertEqual(seen[-1], 3)

    def test_all_hosts_down_raises_last_error(self):
        def fake_download(url, dest, **kw):
            raise RuntimeError(f"down: {url}")

        with patch.object(cod4r, "_download", side_effect=fake_download), \
                patch.object(cod4r, "_check_signature", return_value=None):
            with self.assertRaises(RuntimeError):
                cod4r._fetch_manifest(lambda m: None, 30, 3)

    def test_bad_signature_falls_through_and_raises(self):
        def fake_download(url, dest, **kw):
            Path(dest).write_bytes(b"{}" if url.endswith("manifest.json") else b"AQID")

        with patch.object(cod4r, "_download", side_effect=fake_download), \
                patch.object(cod4r, "_check_signature",
                             side_effect=RuntimeError("bad sig")):
            with self.assertRaises(RuntimeError):
                cod4r._fetch_manifest(lambda m: None, 30, 3)


if __name__ == "__main__":
    unittest.main()
