"""Sweep 11: archive hardening, full-archive verification, update-check
hash cache and accessibility metadata."""

import hashlib
import io
import os
import sys
import tarfile
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import ge_proton  # noqa: E402
import update_manifest  # noqa: E402


def _blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _tar(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    buf.seek(0)
    return tarfile.open(fileobj=buf, mode="r")


@contextmanager
def _without_data_filter():
    """Exercise the legacy fallback on Python versions both with and without the filter."""
    had_filter = hasattr(tarfile, "data_filter")
    data_filter = getattr(tarfile, "data_filter", None)
    if had_filter:
        delattr(tarfile, "data_filter")
    try:
        yield
    finally:
        if had_filter:
            tarfile.data_filter = data_filter


class TarHardeningTests(unittest.TestCase):
    def test_hardlink_with_parent_segment_is_refused(self):
        f = tarfile.TarInfo("a/file"); f.size = 1
        link = tarfile.TarInfo("a/link"); link.type = tarfile.LNKTYPE
        link.linkname = "a/../../etc/passwd"
        with tempfile.TemporaryDirectory() as d, _tar([(f, b"x"), (link, None)]) as tar:
            with self.assertRaises(RuntimeError):
                ge_proton._safe_extractall(tar, d)

    def test_fifo_refused_without_data_filter(self):
        fifo = tarfile.TarInfo("a/pipe"); fifo.type = tarfile.FIFOTYPE
        with tempfile.TemporaryDirectory() as d, _tar([(fifo, None)]) as tar, _without_data_filter():
            with self.assertRaises(RuntimeError):
                ge_proton._safe_extractall(tar, d)

    def test_setuid_bits_stripped_without_data_filter(self):
        f = tarfile.TarInfo("a/tool"); f.size = 1; f.mode = 0o4777
        with tempfile.TemporaryDirectory() as d, _tar([(f, b"x")]) as tar, _without_data_filter():
            with patch.object(tar, "extractall"):
                ge_proton._safe_extractall(tar, d)
            self.assertEqual(tar.getmember("a/tool").mode, 0o755)


class VerifyTreeTests(unittest.TestCase):
    def _tree(self, files):
        return {"truncated": False, "tree": [
            {"path": p, "type": "blob", "mode": "100644", "sha": _blob(c)} for p, c in files.items()]}

    def test_matching_archive_passes_and_tampering_fails(self):
        files = {"src/main.py": b"print()\n", "README.md": b"hi\n"}
        with tempfile.TemporaryDirectory() as d:
            for p, c in files.items():
                Path(d, p).parent.mkdir(parents=True, exist_ok=True)
                Path(d, p).write_bytes(c)
            self.assertEqual(update_manifest.verify_tree(d, self._tree(files)), [])
            Path(d, "README.md").write_bytes(b"evil\n")
            Path(d, "extra.sh").write_bytes(b"x")
            problems = update_manifest.verify_tree(d, self._tree(files))
            self.assertIn("changed README.md", problems)
            self.assertIn("unexpected extra.sh", problems)

    def test_truncated_tree_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                update_manifest.verify_tree(d, {"truncated": True, "tree": []})


try:
    from qt import QApplication
    import ui_constants as uc
    import ui_manage
    import ui_install
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class UiSweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_blob_cache_skips_rehash_and_size_mismatch(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f")
            Path(p).write_bytes(b"abc")
            ui_manage._BLOB_CACHE.clear()
            with patch("steam_common.git_blob_sha", return_value="s1") as h:
                self.assertEqual(ui_manage._cached_blob_sha(p, 3), "s1")
                self.assertEqual(ui_manage._cached_blob_sha(p, 3), "s1")
                self.assertIsNone(ui_manage._cached_blob_sha(p, 99))
            self.assertEqual(h.call_count, 1)

    def test_a11y_id_sets_object_name(self):
        from qt import QPushButton
        b = uc._a11y_id(QPushButton("x"), "test.button")
        self.assertEqual(b.objectName(), "test.button")
        if hasattr(b, "accessibleIdentifier"):
            self.assertEqual(b.accessibleIdentifier(), "test.button")

    def test_update_check_runs_off_the_ui_thread(self):
        import threading
        seen = []
        with patch.object(ui_manage, "_check_update_status",
                          side_effect=lambda: seen.append(threading.current_thread()) or "OK|ok"):
            class _Fake:
                _update_sig = type("S", (), {"log": type("L", (), {"emit": staticmethod(lambda m: None)})()})()
            t = threading.Thread(target=ui_manage.ConfigureScreen._update_worker, args=(_Fake(),))
            t.start(); t.join()
        self.assertIsNot(seen[0], threading.main_thread())

    def test_install_source_names_qr_for_screen_readers(self):
        src = Path(ui_install.__file__).read_text(encoding="utf-8")
        self.assertIn('setAccessibleName(tr("Steam sign-in QR code"))', src)


if __name__ == "__main__":
    unittest.main()
