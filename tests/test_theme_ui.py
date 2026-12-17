"""Shared type hierarchy and the compact main-window status strip."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    from qt import QApplication, QFontInfo, QLabel, QPushButton, QSlider
    import ui_qt
    import ui_manage
    from ui_constants import _load_font, _app_style, font, get_screen
except ImportError:
    QApplication = None


_APP = None


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class ThemeUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global _APP
        _APP = QApplication.instance() or QApplication([])
        _load_font()

    def test_warm_palette_and_white_primary_text(self):
        from ui_theme import C_BG, C_CARD, C_SURFACE, C_TEXT, C_IW, C_TREY
        self.assertEqual((C_BG, C_CARD, C_SURFACE, C_TEXT, C_IW, C_TREY),
                         ("#1B1A19", "#252523", "#2C2B28", "#FFFFFF",
                          "#01AD10", "#F96800"))
        self.assertIn('stroke="#1B1A19"',
                      (Path(__file__).resolve().parents[1] /
                       "assets/images/check.svg").read_text(encoding="utf-8"))

    def test_body_font_is_not_the_display_face(self):
        self.assertEqual(QFontInfo(font(11)).family(), "Atkinson Hyperlegible")
        self.assertEqual(QFontInfo(font(22, display=True)).family(), "Russo One")
        self.assertIn("check.svg", _app_style())

    def test_status_strip_stays_outside_the_screen_and_has_no_music_controls(self):
        previous_style, previous_font = _APP.styleSheet(), _APP.font()
        self.addCleanup(_APP.setStyleSheet, previous_style)
        self.addCleanup(_APP.setFont, previous_font)
        _APP.setFont(font(11))
        _APP.setStyleSheet(_app_style())
        # The splash screen's 300 ms timer sends the window to the first-run flow; on a
        # slow machine it fired mid-test and replaced the screen being checked.
        with patch.object(ui_qt.cfg, "load", return_value={"offline_mode": False}), \
             patch.object(ui_manage.ManagementCard, "_fetch", lambda *args: None), \
             patch.object(ui_manage.ManagementScreen, "_refresh", lambda *args: None), \
             patch.object(ui_qt.BootstrapScreen, "_proceed", lambda *args: None):
            win = ui_qt.DeckOpsWindow()
            self.addCleanup(win.close)
            win.resize(800, 500)
            win.show()
            win.stack.setCurrentWidget(get_screen(win.stack, "SetupScreen"))
            _APP.processEvents()
            self.assertEqual(win._screen_label.text(), "SELECT GAMES")
            self.assertIs(win._screen_label.parent(), win.statusBar())
            self.assertGreaterEqual(win.statusBar().geometry().top(),
                                    win.stack.geometry().bottom())
            self.assertFalse(win.statusBar().findChildren(QPushButton))

            settings = get_screen(win.stack, "ConfigureScreen")
            win.stack.setCurrentWidget(settings)
            _APP.processEvents()
            self.assertIs(_APP.focusWidget(), settings.focus_target())
            self.assertFalse(settings.findChildren(QSlider))
            self.assertFalse(any("music" in widget.text().lower()
                                 for kind in (QLabel, QPushButton)
                                 for widget in settings.findChildren(kind)))
