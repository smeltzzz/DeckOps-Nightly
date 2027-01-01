"""Tests for crash.py, the last-resort excepthook/faulthandler wiring.

crash.install() runs before anything else at startup, and its whole job is
that no crash is ever invisible. With no tests, a broken hook here would
silently bring back the vanishing-window problem it exists to prevent.
"""

import faulthandler
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import crash


class _FakeLog:
    """Records log calls instead of emitting them (and never touches disk)."""

    def __init__(self):
        self.calls = []

    def _record(self, level, args, kwargs):
        self.calls.append((level, args, kwargs))

    def critical(self, *args, **kwargs):
        self._record("critical", args, kwargs)

    def error(self, *args, **kwargs):
        self._record("error", args, kwargs)

    def warning(self, *args, **kwargs):
        self._record("warning", args, kwargs)

    def debug(self, *args, **kwargs):
        self._record("debug", args, kwargs)

    def exception(self, *args, **kwargs):
        self._record("exception", args, kwargs)

    def texts(self, level):
        return [args for lvl, args, _kwargs in self.calls if lvl == level]


def _exc_info(exc):
    try:
        raise exc
    except type(exc):
        return sys.exc_info()


class CrashTestBase(unittest.TestCase):
    def setUp(self):
        self._saved_hooks = (sys.excepthook, threading.excepthook)
        self._saved_notify = crash._notify
        self._saved_crash_file = crash._crash_file
        self._faulthandler_was_enabled = faulthandler.is_enabled()
        self.log = _FakeLog()
        patcher = patch.object(crash, "_log", self.log)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.crash_log = os.path.join(self.tmp.name, "crash.log")

    def tearDown(self):
        sys.excepthook, threading.excepthook = self._saved_hooks
        crash._notify = self._saved_notify
        if crash._crash_file is not self._saved_crash_file:
            new_file = crash._crash_file
            crash._crash_file = self._saved_crash_file
            faulthandler.disable()
            if new_file is not None:
                new_file.close()
            if self._faulthandler_was_enabled and self._saved_crash_file is not None:
                faulthandler.enable(file=self._saved_crash_file, all_threads=True)


class ReportTests(CrashTestBase):
    def test_report_logs_traceback_and_notifies(self):
        notes = []
        crash._notify = notes.append
        etype, value, tb = _exc_info(ValueError("boom"))
        crash._report("the main thread", etype, value, tb)
        critical = self.log.texts("critical")
        self.assertEqual(len(critical), 1)
        self.assertIn("Unexpected error in %s", critical[0][0])
        self.assertEqual(critical[0][1], "the main thread")
        self.assertIn("ValueError: boom", critical[0][2])
        self.assertEqual(notes, ["ValueError: boom"])

    def test_report_empty_message_notifies_type_only(self):
        notes = []
        crash._notify = notes.append
        etype, value, tb = _exc_info(ValueError())
        crash._report("the main thread", etype, value, tb)
        self.assertEqual(notes, ["ValueError"])

    def test_report_without_notify_still_logs(self):
        crash._notify = None
        etype, value, tb = _exc_info(RuntimeError("x"))
        crash._report("the main thread", etype, value, tb)
        self.assertEqual(len(self.log.texts("critical")), 1)

    def test_report_survives_logging_failure_and_still_notifies(self):
        class BoomLog(_FakeLog):
            def critical(self, *args):
                raise OSError("log disk full")

        with patch.object(crash, "_log", BoomLog()):
            notes = []
            crash._notify = notes.append
            etype, value, tb = _exc_info(ValueError("boom"))
            crash._report("the main thread", etype, value, tb)  # must not raise
        self.assertEqual(notes, ["ValueError: boom"])

    def test_report_survives_notify_failure(self):
        def bad_notify(_msg):
            raise RuntimeError("no dialog")

        crash._notify = bad_notify
        etype, value, tb = _exc_info(ValueError("boom"))
        crash._report("the main thread", etype, value, tb)  # must not raise
        self.assertEqual(len(self.log.texts("critical")), 1)


class HookTests(CrashTestBase):
    def test_main_hook_reports_regular_exceptions(self):
        crash._notify = lambda _m: None
        etype, value, tb = _exc_info(ValueError("boom"))
        crash._excepthook(etype, value, tb)
        critical = self.log.texts("critical")
        self.assertEqual(len(critical), 1)
        self.assertEqual(critical[0][1], "the main thread")

    def test_main_hook_passes_keyboard_interrupt_to_default(self):
        seen = []
        original = sys.__excepthook__
        sys.__excepthook__ = lambda *a: seen.append(a)
        try:
            etype, value, tb = _exc_info(KeyboardInterrupt())
            crash._excepthook(etype, value, tb)
        finally:
            sys.__excepthook__ = original
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0][0], KeyboardInterrupt)
        self.assertEqual(self.log.calls, [])

    def test_thread_hook_ignores_system_exit(self):
        crash._notify = lambda _m: None
        args = types.SimpleNamespace(
            exc_type=SystemExit, exc_value=SystemExit(0), exc_traceback=None,
            thread=threading.Thread(name="worker"))
        crash._thread_excepthook(args)
        self.assertEqual(self.log.calls, [])

    def test_thread_hook_names_the_thread(self):
        crash._notify = lambda _m: None
        etype, value, tb = _exc_info(ValueError("boom"))
        args = types.SimpleNamespace(
            exc_type=etype, exc_value=value, exc_traceback=tb,
            thread=threading.Thread(name="worker-1"))
        crash._thread_excepthook(args)
        critical = self.log.texts("critical")
        self.assertEqual(len(critical), 1)
        self.assertEqual(critical[0][1], "thread worker-1")

    def test_thread_hook_without_thread_object(self):
        crash._notify = lambda _m: None
        etype, value, tb = _exc_info(ValueError("boom"))
        args = types.SimpleNamespace(
            exc_type=etype, exc_value=value, exc_traceback=tb, thread=None)
        crash._thread_excepthook(args)
        critical = self.log.texts("critical")
        self.assertEqual(len(critical), 1)
        self.assertEqual(critical[0][1], "thread a background thread")


class FoldPreviousCrashTests(CrashTestBase):
    def _fold(self, content=None):
        with patch.object(crash, "CRASH_LOG", self.crash_log):
            if content is not None:
                with open(self.crash_log, "w", encoding="utf-8") as f:
                    f.write(content)
            crash._fold_previous_crash()

    def test_missing_crash_log_is_quiet(self):
        self._fold()
        self.assertEqual(self.log.calls, [])

    def test_previous_crash_is_logged_and_file_truncated(self):
        self._fold("  Fatal Python error: segfault\n")
        errors = self.log.texts("error")
        self.assertEqual(len(errors), 1)
        self.assertIn("crashed hard last time", errors[0][0])
        self.assertIn("Fatal Python error: segfault", errors[0][1])
        with open(self.crash_log, encoding="utf-8") as f:
            self.assertEqual(f.read(), "")

    def test_blank_crash_log_is_not_logged(self):
        self._fold("   \n")
        self.assertEqual(self.log.texts("error"), [])

    def test_truncate_failure_is_swallowed(self):
        with open(self.crash_log, "w", encoding="utf-8") as f:
            f.write("boom")
        real_open = open

        def fake_open(file, mode="r", *args, **kwargs):
            if str(file) == self.crash_log and "w" in mode:
                raise OSError("cannot truncate")
            return real_open(file, mode, *args, **kwargs)

        with patch.object(crash, "CRASH_LOG", self.crash_log), \
                patch("builtins.open", fake_open):
            crash._fold_previous_crash()  # must not raise
        self.assertEqual(len(self.log.texts("error")), 1)


class InstallTests(CrashTestBase):
    def test_install_sets_hooks_folds_and_enables_faulthandler(self):
        with open(self.crash_log, "w", encoding="utf-8") as f:
            f.write("previous hard crash")
        with patch.object(crash, "CRASH_LOG", self.crash_log), \
                patch.object(crash, "LOG_DIR", self.tmp.name):
            crash.install()
            self.assertIs(sys.excepthook, crash._excepthook)
            self.assertIs(threading.excepthook, crash._thread_excepthook)
            self.assertIsNotNone(crash._crash_file)
            self.assertTrue(faulthandler.is_enabled())
            self.assertEqual(len(self.log.texts("error")), 1)
            # Calling again must not reopen or fold twice.
            crash.install()
            self.assertEqual(len(self.log.texts("error")), 1)

    def test_install_survives_unwritable_log_dir(self):
        blocker = os.path.join(self.tmp.name, "a-file-not-a-dir")
        Path(blocker).write_text("x", encoding="utf-8")
        with patch.object(crash, "CRASH_LOG", self.crash_log), \
                patch.object(crash, "LOG_DIR", blocker):
            crash.install()  # must not raise
            self.assertIs(sys.excepthook, crash._excepthook)
            self.assertIsNone(crash._crash_file)
            self.assertEqual(len(self.log.texts("debug")), 1)
        self.assertFalse(faulthandler.is_enabled())


try:
    import qt
    from qt import QApplication, QMessageBox, QWidget
except ImportError:
    qt = None
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class InstallQtTests(CrashTestBase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _install_with_fake_dialog(self, during_exec=None):
        """install_qt with QMessageBox.exec stubbed out; returns captures."""
        shown = {}

        def fake_exec(box):
            shown["text"] = box.informativeText()
            shown["parent"] = box.parent()
            if during_exec is not None:
                during_exec(box)
            return 0

        patcher = patch.object(QMessageBox, "exec", fake_exec)
        patcher.start()
        self.addCleanup(patcher.stop)
        crash.install_qt()
        return shown

    def test_install_qt_sets_notify_and_shows_dialog(self):
        shown = self._install_with_fake_dialog()
        self.assertIsNotNone(crash._notify)
        crash._notify("ValueError: boom")
        self.app.processEvents()
        self.assertIn("ValueError: boom", shown.get("text", ""))
        self.assertIn("still running", shown.get("text", ""))

    def test_errors_during_dialog_are_counted_not_stacked(self):
        again = []

        def during_exec(_box):
            crash._notify("ValueError: again")
            again.append(True)

        self._install_with_fake_dialog(during_exec=during_exec)
        crash._notify("ValueError: first")
        self.app.processEvents()
        self.assertEqual(again, [True])
        warnings = self.log.texts("warning")
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0][1], 1)
        self.assertIn("%d more error(s)", warnings[0][0])

    def test_copy_log_button_copies_log(self):
        clicked = {}

        def during_exec(box):
            for button in box.buttons():
                if button.text() == "Copy Log":
                    clicked["button"] = button

        self._install_with_fake_dialog(during_exec=during_exec)
        copies = []
        import ui_constants
        patcher = patch.object(ui_constants, "_copy_log_to_clipboard",
                               lambda: copies.append(True))
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch.object(QMessageBox, "clickedButton",
                         lambda box: clicked.get("button")):
            crash._notify("ValueError: boom")
            self.app.processEvents()
        self.assertEqual(copies, [True])

    def test_parent_getter_is_used(self):
        parent = QWidget()
        shown = {}

        def fake_exec(box):
            shown["parent"] = box.parent()
            return 0

        with patch.object(QMessageBox, "exec", fake_exec):
            crash.install_qt(parent_getter=lambda: parent)
            crash._notify("ValueError: boom")
            self.app.processEvents()
        self.assertIs(shown.get("parent"), parent)

    def test_dialog_failure_is_logged_not_raised(self):
        class BoomBox:
            def __init__(self, *_a, **_k):
                raise RuntimeError("cannot build dialog")

        crash.install_qt()
        # crash.install_qt imported QMessageBox by name from qt at call time;
        # re-install with the broken class in place.
        with patch.object(qt, "QMessageBox", BoomBox):
            crash.install_qt()
            crash._notify("ValueError: boom")  # must not raise
            self.app.processEvents()
        self.assertGreaterEqual(len(self.log.texts("exception")), 1)


if __name__ == "__main__":
    unittest.main()
