"""Guard against new hardcoded UI strings in the main screen modules."""

import ast
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FILES = [ROOT / "src" / n for n in ("ui_install.py", "ui_manage.py", "ui_setup.py", "guide_text.py")]
FUNCS = {"_lbl", "_btn", "_desc", "_action", "add_action", "_note"}
METHODS = {
    "setText", "setWindowTitle", "setToolTip", "setAccessibleName",
    "setAccessibleDescription", "addButton", "setPlaceholderText", "setFormat",
}


def _is_tr(node):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "tr")


def _needs_translation(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value:
        return True
    return isinstance(node, ast.JoinedStr)


def _unwrapped():
    bad = []
    for path in FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else (
                node.func.attr if isinstance(node.func, ast.Attribute) else "")
            args = []
            if name == "append" and isinstance(node.func, ast.Attribute):
                args = list(node.args)
            elif name in FUNCS or name in METHODS:
                args = node.args[:1]
            elif (name in ("warning", "information", "question", "critical")
                  and isinstance(node.func, ast.Attribute)
                  and isinstance(node.func.value, ast.Name)
                  and node.func.value.id == "QMessageBox"):
                args = node.args[1:3]
            for arg in args:
                if _needs_translation(arg) and not _is_tr(arg):
                    bad.append(f"{path.name}:{node.lineno} {name}({ast.unparse(arg)[:50]})")
    return bad


class LocalizationCoverageTests(unittest.TestCase):
    def test_no_direct_hardcoded_ui_call_literals_remain(self):
        self.assertEqual(_unwrapped(), [])

    def test_pseudo_locale_transforms_every_catalog_value(self):
        import json
        import tempfile
        from unittest.mock import patch
        import i18n
        english = json.loads((ROOT / "assets" / "locales" / "en.json").read_text(encoding="utf-8"))
        pseudo = {k: f"⟦{v}⟧" for k, v in english.items()}
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "en.json").write_text(json.dumps(english), encoding="utf-8")
            Path(tmp, "qps.json").write_text(json.dumps(pseudo), encoding="utf-8")
            with patch.object(i18n, "_LOCALES_DIR", tmp):
                i18n.set_locale("qps")
                try:
                    self.assertEqual(i18n.tr("label.continue"), "⟦Continue⟧")
                    self.assertEqual(i18n.tr("missing.key"), "missing.key")
                finally:
                    i18n.set_locale("en")

    def test_plural_and_placeholder_catalog_helpers(self):
        import json
        import tempfile
        from unittest.mock import patch
        import i18n
        english = json.loads((ROOT / "assets" / "locales" / "en.json").read_text(encoding="utf-8"))
        pseudo = {k: f"⟦{v}⟧" for k, v in english.items()}
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "en.json").write_text(json.dumps(english), encoding="utf-8")
            Path(tmp, "qps.json").write_text(json.dumps(pseudo), encoding="utf-8")
            with patch.object(i18n, "_LOCALES_DIR", tmp):
                i18n.set_locale("qps")
                try:
                    self.assertEqual(i18n.ntr("scan.games.one", "scan.games.other", 1),
                                     "⟦1 game⟧")
                    self.assertEqual(i18n.ntr("scan.games.one", "scan.games.other", 3),
                                     "⟦3 games⟧")
                    self.assertEqual(i18n.tr("scan.found_summary", p0="x", p1="y"),
                                     "⟦Found x (y).⟧")
                finally:
                    i18n.set_locale("en")

    def test_pseudo_locale_ui_smoke_marks_all_main_screens(self):
        try:
            from qt import QApplication, QLabel, QPushButton, QStackedWidget
            import ui_setup
            import ui_install
            import ui_manage
        except ImportError:
            self.skipTest("PyQt is not installed")
        import json
        import tempfile
        from unittest.mock import patch
        import i18n
        app = QApplication.instance() or QApplication([])
        english = json.loads((ROOT / "assets" / "locales" / "en.json").read_text(encoding="utf-8"))
        pseudo = {k: f"⟦{v}⟧" for k, v in english.items()}
        factories = {
            "setup": lambda stack: ui_setup.SetupFlowScreen(stack),
            "setup_select": lambda stack: ui_install.SetupScreen(stack),
            "install": lambda stack: ui_install.InstallScreen(stack),
            "library": lambda stack: ui_manage.ManagementScreen(stack),
            "settings": lambda stack: ui_manage.ConfigureScreen(stack),
            "updates": lambda stack: ui_manage.UpdateScreen(None),
        }
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "en.json").write_text(json.dumps(english), encoding="utf-8")
            Path(tmp, "qps.json").write_text(json.dumps(pseudo), encoding="utf-8")
            with patch.object(i18n, "_LOCALES_DIR", tmp):
                i18n.set_locale("qps")
                try:
                    for name, factory in factories.items():
                        stack = QStackedWidget()
                        screen = factory(stack)
                        if screen is not None:
                            if screen.parent() is None:
                                screen.setParent(stack)
                            texts = [w.text() for w in screen.findChildren(QLabel)]
                            texts += [w.text() for w in screen.findChildren(QPushButton)]
                            screen.deleteLater()
                        else:
                            texts = []
                        stack.deleteLater()
                        app.processEvents()
                        marked = [t for t in texts if "⟦" in t]
                        self.assertTrue(marked, f"{name}: no runtime text was pseudo-localized")
                    self.assertIn("⟦GAME UPDATES⟧", " ".join(texts))
                finally:
                    i18n.set_locale("en")

    def test_guide_lines_are_routed_through_tr(self):
        source = (ROOT / "src" / "guide_text.py").read_text(encoding="utf-8")
        self.assertIn("from i18n import tr", source)
        self.assertGreaterEqual(source.count("tr("), 8)


if __name__ == "__main__":
    unittest.main()
