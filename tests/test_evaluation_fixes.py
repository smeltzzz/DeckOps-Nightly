"""Regression tests for the product-evaluation fixes."""

import io
import os
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    from qt import QApplication, QStackedWidget
    import ui_constants
    import ui_manage
except ImportError:
    QApplication = None


class StallClockTests(unittest.TestCase):
    def test_old_token_does_not_abort_a_managed_subprocess(self):
        import net
        import proc
        token = net.NetworkOperation(stall_seconds=0.05)
        time.sleep(0.08)  # the operation as a whole has outlived the transfer allowance
        with net.network_operation(token):
            result = proc.run([sys.executable, "-c", "print('ok')"],
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_old_token_still_honors_cancellation_for_a_subprocess(self):
        import net
        import proc
        token = net.NetworkOperation(stall_seconds=0.01)
        time.sleep(0.02)
        child = proc.popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            with net.network_operation(token):
                with self.assertRaises(net.DownloadCancelled):
                    token.cancel()
                    proc.wait(child, timeout=10)
            self.assertIsNotNone(child.poll())
        finally:
            proc.terminate_tree(child)

    def test_old_token_still_enforces_the_operation_deadline(self):
        import net
        import proc
        token = net.NetworkOperation(total_seconds=0.05, stall_seconds=0.01)
        time.sleep(0.08)
        with net.network_operation(token):
            with self.assertRaises(net.DownloadDeadline):
                proc.run([sys.executable, "-c", "print('late')"], timeout=10)


class ExtractionLimitTests(unittest.TestCase):
    def test_verified_archive_rejects_an_oversized_total(self):
        import hashlib
        import update_manifest as um
        payload = b"hello world"
        blob = hashlib.sha1(b"blob %d\0" % len(payload) + payload).hexdigest()
        data = {"truncated": False, "tree": [
            {"path": "top/a.txt", "sha": blob, "mode": "100644",
             "type": "blob", "size": len(payload)}]}
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                info = zipfile.ZipInfo("top/a.txt")
                info.external_attr = 0o100644 << 16
                zf.writestr(info, payload)
            root = Path(tmp) / "out"
            with patch.object(um, "_MAX_ARCHIVE_BYTES", 4):
                with self.assertRaisesRegex(ValueError, "too large"):
                    um.extract_verified_archive(str(archive), str(root), data)
            self.assertFalse(root.exists())

    def test_ge_proton_archive_rejects_an_oversized_total(self):
        import ge_proton
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "ge.tar"
            with tarfile.open(archive, "w") as tar:
                info = tarfile.TarInfo("GE-Proton10-1/proton")
                info.size = 100
                tar.addfile(info, io.BytesIO(b"x" * 100))
            with tarfile.open(archive, "r") as tar:
                with patch.object(ge_proton, "_MAX_TAR_BYTES", 10):
                    with self.assertRaisesRegex(RuntimeError, "too large"):
                        ge_proton._validate_tar_members(tar, tmp)


class RedirectPolicyTests(unittest.TestCase):
    def test_plain_http_redirect_is_refused_before_following(self):
        import urllib.request
        import net
        handler = net._HttpsOnlyRedirectHandler()
        req = urllib.request.Request("https://example.invalid/file")
        with self.assertRaises(net.DownloadRefused):
            handler.redirect_request(req, None, 302, "Found", {}, "http://example.invalid/file")


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class AccessibilityBackendTests(unittest.TestCase):
    def test_announce_uses_explicit_event_when_qaccessible_is_available(self):
        import ui_constants as uc
        events = []

        class FakeEvent:
            def __init__(self, widget, message):
                self.widget, self.message = widget, message
                self.polite = None

            def setPoliteness(self, value):
                self.polite = value

        class FakeQA:
            class AnnouncementPoliteness:
                Polite = "polite"

            @staticmethod
            def isActive():
                return True

            @staticmethod
            def updateAccessibility(event):
                events.append(event)

        widget = SimpleNamespace(
            accessibleName=lambda: "",
            text=lambda: "",
            setText=lambda value: None,
            setAccessibleName=lambda value: None,
            setAccessibleDescription=lambda value: None,
        )
        with patch.object(uc, "_accessible_backend", return_value=(FakeQA, FakeEvent, None)):
            self.assertTrue(uc._announce(widget, "Update stopped."))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].message, "Update stopped.")
        self.assertEqual(events[0].polite, "polite")


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class SettingsLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_player_name_save_button_stays_inside_its_panel_at_every_width(self):
        state = {"setup_games": {}, "deck_model": "lcd", "language": "en"}
        fake = SimpleNamespace(
            load=lambda: dict(state),
            get_deck_model=lambda: "lcd",
            get_setup_games=lambda: {},
            get_player_name=lambda: None,
            get_auto_deadzone=lambda: True,
            get_ui_scale=lambda: 1.0,
            get_high_contrast=lambda: False,
            get_reduce_motion=lambda: False,
            get_dxvk_frame_cap=lambda: True,
            is_lcd=lambda: True,
        )
        with patch.object(ui_manage, "cfg", fake), patch.object(ui_constants, "cfg", fake):
            for width, height in ((1280, 800), (1024, 640), (800, 500)):
                with self.subTest(size=(width, height)):
                    stack = QStackedWidget()
                    stack.resize(width, height)
                    screen = ui_manage.ConfigureScreen(stack)
                    stack.addWidget(screen)
                    stack.show()
                    self.app.processEvents()
                    panel = screen._tweaks_panel
                    button = screen._save_name_btn
                    right = button.mapTo(panel, button.rect().topRight()).x()
                    self.assertGreaterEqual(button.width(), 80)
                    self.assertLessEqual(right, panel.width() - 1)
                    self.assertLessEqual(screen._name_input.geometry().right(),
                                         button.geometry().left())
                    stack.close()
                    stack.deleteLater()
                    self.app.processEvents()

    def test_update_stop_is_reported_as_stopped_with_remaining_work(self):
        update = ui_manage.UpdateScreen(None)
        with patch.object(ui_manage.QTimer, "singleShot"), \
             patch.object(ui_manage.inhibit, "start"), \
             patch.object(ui_manage.inhibit, "stop"), \
             patch.object(ui_manage, "_log_to_file"):
            update._start_update()
            self.assertEqual(update.stop_btn.text(), "Stop Update")
            update._did_work = True
            update._failed_games = [("cod4mp", ui_manage.ALL_GAMES[0], {"source": "steam"})]
            update._request_stop()
            self.assertIn("Stopping update", update.cur.text())
            update._on_done(False)
        self.assertIn("Update stopped. Completed changes were kept", update.cur.text())
        self.assertFalse(update.retry_btn.isHidden())

    def test_update_button_is_disabled_with_no_configured_modes(self):
        fake = SimpleNamespace(
            get_setup_games=lambda: {},
            get_offline_mode=lambda: False,
            is_game_setup_for_source=lambda key, source: False,
            is_lcd=lambda: True,
        )
        with patch.object(ui_manage, "cfg", fake), patch.object(ui_constants, "cfg", fake), \
             patch.object(ui_manage.ManagementCard, "_fetch", lambda self, appid: None), \
             patch.object(ui_manage.ManagementScreen, "_refresh", lambda self: None), \
             patch("preflight.start_online_probe", lambda: None), \
             patch.object(ui_manage, "find_steam_root", return_value="/steam"):
            stack = QStackedWidget()
            stack.resize(800, 500)
            screen = ui_manage.ManagementScreen(stack)
            stack.addWidget(screen)
            screen._startup_checked = True
            stack.show()
            self.app.processEvents()
            screen.set_installed({})
            self.app.processEvents()
            self.assertFalse(screen._game_update_btn.isEnabled())
            self.assertTrue(screen._game_update_btn.toolTip())
            stack.close()
            stack.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
