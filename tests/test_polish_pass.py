"""Regression tests for the polish pass: QR log redaction, spatial D-pad
navigation and symlink-safe download scratch files."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    from qt import QApplication, QWidget, Qt
    import ui_constants as uc
except ImportError:
    QApplication = None


class LogRedactionTests(unittest.TestCase):
    def test_terminal_qr_block_lines_are_removed(self):
        import log
        out = log.redact("[12:00:00] DD: \u2588\u2580\u2584\u2588\u2580\u2584\u2588\u2580\u2584\u2588\n"
                         "[12:00:00] DD: Download complete")
        self.assertNotIn("\u2588", out)
        self.assertIn("[QR code redacted]", out)
        self.assertIn("Download complete", out)


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class SpatialNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        uc.install_controller_nav(cls.app)

    def test_arrow_keys_pick_the_widget_in_that_direction(self):
        win = uc._nav_scope(QWidget())
        win.resize(420, 320)
        buttons = {}
        for row in range(2):
            for col in range(2):
                b = uc._btn(f"{row},{col}", uc.C_DARK_BTN)
                b.setGeometry(20 + col * 200, 20 + row * 110, 170, 44)
                b.setParent(win)
                b.show()
                buttons[(row, col)] = b
        self.addCleanup(win.close)
        self.addCleanup(win.deleteLater)
        win.show()
        self.app.processEvents()
        self.assertIs(uc._spatial_target(buttons[(0, 0)], Qt.Key.Key_Right), buttons[(0, 1)])
        self.assertIs(uc._spatial_target(buttons[(0, 0)], Qt.Key.Key_Down), buttons[(1, 0)])
        self.assertIs(uc._spatial_target(buttons[(1, 1)], Qt.Key.Key_Left), buttons[(1, 0)])
        self.assertIs(uc._spatial_target(buttons[(1, 1)], Qt.Key.Key_Up), buttons[(0, 1)])
        self.assertIsNone(uc._spatial_target(buttons[(0, 0)], Qt.Key.Key_Left))


class AlterWareDigestTests(unittest.TestCase):
    def test_missing_digest_list_refuses_to_install(self):
        import sp_mod
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(sp_mod, "cdn_digests", return_value={}):
                with self.assertRaisesRegex(RuntimeError, "Could not verify"):
                    sp_mod.install_sp_mod("iw4sp", tmp, source="own")
            self.assertEqual(list(Path(tmp).iterdir()), [])


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class AccessibilityAnnouncementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_status_change_sets_accessible_announcement_metadata(self):
        import ui_constants as uc
        label = uc.QLabel("")
        self.assertTrue(uc._announce(label, "Installation complete"))
        self.assertEqual(label.text(), "Installation complete")
        self.assertEqual(label.accessibleName(), "Installation complete")
        self.assertEqual(label.accessibleDescription(), "Installation complete")

    def test_progress_announcement_sets_accessible_percentage(self):
        import ui_constants as uc
        widget = uc.QLabel("")
        self.assertTrue(uc._announce_progress(widget, 75))
        self.assertEqual(widget.accessibleDescription(), "75 percent complete")

    def test_status_label_announces_its_plain_marked_text(self):
        import ui_manage
        label = ui_manage._StatusLabel()
        label.setText("OK  Saved")
        self.assertEqual(label.accessibleName(), "OK  Saved")
        self.assertEqual(label.accessibleDescription(), "OK  Saved")


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class DialogDefaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_retry_download_dialog_defaults_to_skip_and_focuses_it(self):
        import threading
        import ui_install
        owner = QWidget()
        owner._retry_dl_choice = "skip"
        owner._retry_dl_event = threading.Event()
        self.addCleanup(owner.deleteLater)
        seen = {}

        def fake_exec(msg):
            seen["default"] = msg.defaultButton().text()
            seen["focus"] = msg.focusWidget().text() if msg.focusWidget() else ""
            return 0

        with patch.object(ui_install.QMessageBox, "exec", fake_exec):
            ui_install.InstallScreen._show_retry_dl_dialog(
                owner, "Game", "network error")
        self.assertEqual(seen["default"], "Skip")
        self.assertEqual(seen["focus"], "Skip")
        self.assertEqual(owner._retry_dl_choice, "skip")


class NetworkTokenTests(unittest.TestCase):
    def test_cancel_deadline_and_stall_raise_distinct_errors(self):
        import time
        import net
        token = net.NetworkOperation(stall_seconds=1)
        token.cancel()
        with self.assertRaises(net.DownloadCancelled):
            token.check()
        expired = net.NetworkOperation(total_seconds=0)
        with self.assertRaises(net.DownloadDeadline):
            expired.check()
        stalled = net.NetworkOperation(stall_seconds=0.01)
        time.sleep(0.03)
        with self.assertRaises(net.DownloadStalled):
            stalled.check()

    def test_network_operation_context_cancels_nested_download_before_dns(self):
        import tempfile
        import net
        token = net.NetworkOperation(stall_seconds=30)
        token.cancel()
        with tempfile.TemporaryDirectory() as tmp, net.network_operation(token):
            with self.assertRaises(net.DownloadCancelled):
                net.download("https://example.invalid/file", str(Path(tmp) / "file"))

    def test_stall_clock_applies_to_each_transfer_not_the_whole_update(self):
        from io import BytesIO

        import net

        now = [0.0]

        class Response(BytesIO):
            headers = {"Content-Length": "2"}
            status = 200

        class SlowResponse(Response):
            def read(self, n):
                now[0] += 91
                return super().read(n)

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(net.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(net.urllib.request, "urlopen") as open_url:
            token = net.NetworkOperation(total_seconds=300, stall_seconds=90)
            dest = Path(tmp) / "file"
            with net.network_operation(token):
                now[0] = 156  # Local work took longer than the network stall allowance.
                open_url.side_effect = [SlowResponse(b"ok"), Response(b"ok")]
                with self.assertRaises(net.DownloadStalled):
                    net.download("https://example.invalid/file", str(dest), tries=1)
                self.assertFalse(dest.exists())
                net.download("https://example.invalid/file", str(dest), tries=1)
                self.assertEqual(dest.read_bytes(), b"ok")
                now[0] = 300  # Starting a transfer does not renew the overall deadline.
                with self.assertRaises(net.DownloadDeadline):
                    net.download("https://example.invalid/file", str(dest), tries=1)
                self.assertEqual(open_url.call_count, 2)

    def test_active_token_cancels_a_blocked_download_read(self):
        import threading
        import time
        import net
        token = net.NetworkOperation(stall_seconds=30)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "file"

        class Response:
            status = 200
            headers = {}
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def geturl(self):
                return "https://example.invalid/file"
            def read(self, n):
                time.sleep(0.05)
                return b"chunk"

        with patch.object(net.urllib.request, "urlopen", return_value=Response()):
            threading.Timer(0.03, token.cancel).start()
            started = time.monotonic()
            with net.network_operation(token):
                with self.assertRaises(net.DownloadCancelled):
                    net.download("https://example.invalid/file", str(dest), tries=1)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_active_token_interrupts_a_subprocess_wait(self):
        import threading
        import time
        import net
        import proc
        token = net.NetworkOperation(stall_seconds=30)
        child = proc.popen([sys.executable, "-c", "import time; time.sleep(30)"])
        threading.Timer(0.1, token.cancel).start()
        started = time.monotonic()
        with net.network_operation(token):
            with self.assertRaises(net.DownloadCancelled):
                proc.wait(child, timeout=10)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertIsNotNone(child.poll())

    def test_dns_lookup_timeout_is_bounded(self):
        import time
        import net
        def slow(*args, **kwargs):
            time.sleep(0.2)
            return []
        with patch.object(net.socket, "getaddrinfo", side_effect=slow):
            started = time.monotonic()
            with self.assertRaises(net.DownloadDeadline):
                net._resolve_host("example.invalid", 443, 0.02)
            self.assertLess(time.monotonic() - started, 0.15)


class LocalizationCatalogTests(unittest.TestCase):
    def test_catalog_translates_and_falls_back_to_english(self):
        import i18n
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "en.json").write_text('{"hello": "Hello", "bye": "Bye"}', encoding="utf-8")
            Path(tmp, "fr.json").write_text('{"hello": "Bonjour"}', encoding="utf-8")
            old_env = os.environ.get("DECKOPS_LOCALE")
            try:
                with patch.object(i18n, "_LOCALES_DIR", tmp):
                    i18n.set_locale("fr")
                    self.assertEqual(i18n.tr("hello"), "Bonjour")
                    self.assertEqual(i18n.tr("bye"), "Bye")
                    i18n.set_locale("../evil")
                    self.assertEqual(i18n.tr("hello"), "Hello")
            finally:
                if old_env is None:
                    os.environ.pop("DECKOPS_LOCALE", None)
                else:
                    os.environ["DECKOPS_LOCALE"] = old_env
                i18n._locale = None
                i18n._catalog = None
                i18n._fallback = None


class HousekeepingTests(unittest.TestCase):
    def test_helper_processes_use_private_log_files(self):
        import log
        with patch.object(sys, "argv", ["prelaunch.py"]):
            self.assertTrue(log._process_log_path().endswith("helper-prelaunch.log"))
        with patch.object(sys, "argv", ["main.py"]):
            self.assertEqual(log._process_log_path(), log._LOG_PATH)

    def test_stale_prefix_cleanup_lists_and_removes_only_old_copies(self):
        import ge_proton
        with tempfile.TemporaryDirectory() as tmp:
            compat = Path(tmp) / "steamapps" / "compatdata"
            old = compat / "123.deckops_old"
            live = compat / "123"
            (old / "pfx").mkdir(parents=True)
            live.mkdir(parents=True)
            (old / "pfx" / "file").write_bytes(b"x" * 10)
            found = ge_proton.list_stale_prefix_copies(tmp)
            self.assertEqual([p for p, _ in found], [str(old)])
            self.assertEqual(found[0][1], 10)
            removed, skipped = ge_proton.remove_stale_prefix_copies([p for p, _ in found])
            self.assertEqual((removed, skipped), (1, 0))
            self.assertFalse(old.exists())
            self.assertTrue(live.exists())


class ManagedProcessTests(unittest.TestCase):
    def test_managed_run_captures_output_and_returns_code(self):
        import proc
        r = proc.run([sys.executable, "-c", "print('managed-ok')"],
                     capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertIn("managed-ok", r.stdout)


class SecurityHardeningTests(unittest.TestCase):
    def test_plutonium_manifest_urls_must_stay_on_plutonium_https(self):
        import plutonium_update as pu
        self.assertEqual(pu._require_plutonium_url(
            "https://cdn.plutonium.pw/updater/prod.json", "manifest"),
            "https://cdn.plutonium.pw/updater/prod.json")
        for bad in ("http://cdn.plutonium.pw/x", "https://evil.example/x",
                    "file:///etc/passwd"):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                pu._require_plutonium_url(bad, "manifest")

    def test_steam_metadata_paths_reject_traversal(self):
        import detect_games as dg
        self.assertFalse(dg._safe_install_name("../outside"))
        self.assertFalse(dg._safe_install_name("a/b"))
        self.assertTrue(dg._safe_install_name("Call of Duty Modern Warfare"))
        self.assertFalse(dg._safe_library_root("/tmp/../etc"))
        self.assertFalse(dg._safe_library_root("relative/path"))

    def test_plutonium_bootstrapper_uses_the_pinned_digest(self):
        import plutonium
        seen = []
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "plutonium.exe")
            def fake_download(url, path, **kw):
                seen.append((url, kw.get("digest")))
                Path(path).write_bytes(b"GOOD")
            with patch.object(plutonium, "download", side_effect=fake_download), \
                 patch.object(plutonium, "is_windows_exe", return_value=True):
                plutonium.fetch_bootstrapper(dest)
        self.assertEqual(seen, [(plutonium._PLUT_ARCHIVE_FALLBACK_URL,
                                 plutonium._PLUT_ARCHIVE_DIGEST)])


class UiScaleConfigTests(unittest.TestCase):
    def test_scale_cycles_through_supported_values(self):
        import config as cfg
        self.assertEqual(cfg.next_ui_scale(1.0), 1.15)
        self.assertEqual(cfg.next_ui_scale(1.15), 1.25)
        self.assertEqual(cfg.next_ui_scale(1.25), 1.0)
        with patch.object(cfg, "_set") as set_:
            cfg.set_ui_scale(9)
        set_.assert_called_once_with("ui_scale", 1.25)

    def test_accessibility_preferences_round_trip_through_set(self):
        import config as cfg
        with patch.object(cfg, "_set") as set_:
            cfg.set_high_contrast(True)
            cfg.set_reduce_motion(True)
        self.assertEqual(set_.call_args_list, [unittest.mock.call("high_contrast", True),
                                                unittest.mock.call("reduce_motion", True)])


class LocalconfigBatchTests(unittest.TestCase):
    def test_two_launch_option_clears_write_localconfig_once(self):
        import wrapper
        vdf = ('"UserLocalConfigStore"\n{\n "Software"\n {\n  "Valve"\n  {\n'
               '   "Steam"\n   {\n    "apps"\n    {\n'
               '     "10190"\n     {\n      "LaunchOptions" "a"\n     }\n'
               '     "202970"\n     {\n      "LaunchOptions" "b"\n     }\n'
               '    }\n   }\n  }\n }\n}\n')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "userdata" / "123" / "config" / "localconfig.vdf"
            path.parent.mkdir(parents=True)
            path.write_text(vdf, encoding="utf-8")
            with patch.object(wrapper, "_atomic_write", wraps=wrapper._atomic_write) as write, \
                 patch.object(wrapper, "_keep_original"), patch.object(wrapper, "_backup_file"), \
                 patch.object(wrapper, "_record_localconfig"):
                with wrapper.launch_option_batch(tmp):
                    wrapper.clear_launch_options(tmp, "10190")
                    wrapper.clear_launch_options(tmp, "202970")
                self.assertEqual(write.call_count, 1)
            text = path.read_text(encoding="utf-8")
            self.assertEqual(text.count('"LaunchOptions"'), 2)
            self.assertNotIn('"a"', text)
            self.assertNotIn('"b"', text)

    def test_verification_reads_see_pending_batched_writes(self):
        import wrapper
        vdf = ('"UserLocalConfigStore"\n{\n "Software"\n {\n  "Valve"\n  {\n'
               '   "Steam"\n   {\n    "apps"\n    {\n'
               '     "10190"\n     {\n      "LaunchOptions" "old"\n     }\n'
               '    }\n   }\n  }\n }\n}\n')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "userdata" / "123" / "config" / "localconfig.vdf"
            path.parent.mkdir(parents=True)
            path.write_text(vdf, encoding="utf-8")
            with patch.object(wrapper, "_atomic_write") as write, \
                 patch.object(wrapper, "_keep_original"), patch.object(wrapper, "_backup_file"), \
                 patch.object(wrapper, "_record_localconfig"):
                with wrapper.launch_option_batch(tmp):
                    self.assertTrue(wrapper.set_launch_options(tmp, "10190", "new %command%",
                                                               replace=True))
                    snap = wrapper.snapshot_launch_options(tmp, ["10190"])
                    self.assertIn("new %command%", snap["10190"]["123"])
                    write.assert_not_called()
                write.assert_called_once()


class ConfigsetBatchTests(unittest.TestCase):
    def test_multiple_configset_patches_write_the_file_once(self):
        import steam_common as sc
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "configset.vdf"
            path.write_text('"controller_config"\n{\n}\n', encoding="utf-8")
            with patch.object(sc, "atomic_write", wraps=sc.atomic_write) as write, \
                 patch.object(sc, "keep_original"), patch.object(sc, "backup_file"), \
                 patch.object(sc, "record_configset_edit"):
                with sc.batch_configsets():
                    sc.patch_configset(str(path), "10190", "layout.vdf")
                    sc.patch_configset(str(path), "202970", "layout.vdf")
                    sc.patch_configset(str(path), "10190", "layout.vdf")
                self.assertEqual(write.call_count, 1)
            text = path.read_text(encoding="utf-8")
            self.assertIn('"10190"', text)
            self.assertIn('"202970"', text)


class AppInfoBatchTests(unittest.TestCase):
    def test_reapply_batches_all_recorded_menus_into_one_edit(self):
        import steam_appinfo
        menus = {"10190": [{"executable": "a.exe", "description": "A"}],
                 "202970": [{"executable": "b.exe", "description": "B"}]}
        with patch("config.load", return_value={"launch_menus": menus}), \
             patch.object(steam_appinfo, "_edit_launch_many", return_value=True) as batch:
            steam_appinfo.reapply_all("/steam")
        self.assertEqual(batch.call_count, 1)
        self.assertEqual(len(batch.call_args[0][1]), 2)


class SignedReleaseTests(unittest.TestCase):
    def test_t6sp_refuses_a_release_without_digests(self):
        import t6sp_mod
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(t6sp_mod, "github_asset",
                              return_value=("https://example.invalid/x", None)):
                with self.assertRaisesRegex(RuntimeError, "Could not verify"):
                    t6sp_mod.install_t6sp_mod({"install_dir": tmp}, "", "", "", source="own")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_stale_temp_sweep_only_removes_old_deckops_dirs(self):
        import net
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "deckops_cod4x_old"
            fresh = Path(tmp) / "deckops_cod4x_fresh"
            keep = Path(tmp) / "unrelated"
            for p in (old, fresh, keep):
                p.mkdir()
            os.utime(old, (1, 1))
            os.utime(keep, (1, 1))
            with patch.object(net.tempfile, "gettempdir", return_value=tmp):
                self.assertEqual(net.sweep_stale_temp_dirs(), 1)
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())
            self.assertTrue(keep.exists())


class DownloadSymlinkTests(unittest.TestCase):
    def test_download_rejects_plain_http(self):
        import net
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "https://"):
                net.download("http://example.invalid/file", str(Path(tmp) / "file"))

    def test_cancelled_download_stops_before_network(self):
        import threading
        import net
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(net.DownloadCancelled):
                net.download("https://example.invalid/file", str(Path(tmp) / "file"),
                             cancel=cancel)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_download_refuses_a_symlinked_part_file(self):
        import net
        with tempfile.TemporaryDirectory() as tmp:
            victim = Path(tmp) / "victim"
            victim.write_bytes(b"keep")
            part = Path(tmp) / "file.part"
            try:
                os.symlink(victim, part)
            except OSError:
                self.skipTest("symlinks require extra privileges here")
            with self.assertRaisesRegex(IOError, "symlink"):
                net.download("https://example.invalid/file", str(Path(tmp) / "file"))
            self.assertEqual(victim.read_bytes(), b"keep")
