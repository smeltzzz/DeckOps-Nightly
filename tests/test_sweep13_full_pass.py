"""Full-pass sweep (2026-12-15) regressions.

- tests/conftest.py redirects HOME to a temp dir for the session, so a stray
  config write from a path a test forgot to patch can never land in the real
  ~/DeckOps-Nightly/deckops.json (the checkout doubles as the install tree).
- steam_appinfo refuses KV nested past a sane depth instead of dying on
  Python's recursion limit, and _edit_launch treats that as "unreadable".
- fovwatch only attaches to a game process it launched: a descendant, or a
  same-named process started after fovwatch itself (Proton can reparent the
  game). A copy the player started earlier is never written to.
- The Settings player-name field carries the accessible name its setup-screen
  twin already had.
- Every redirect-following curl in the shell installers pins https-only
  protocols, so run_remote_script can never execute a script fetched over a
  downgraded plain-http redirect.
"""

import io
import os
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

REPO = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.name != "posix", "HOME redirection only applies on POSIX")
class TestHomeGuard(unittest.TestCase):
    def test_home_is_redirected_to_a_temp_dir(self):
        home = os.environ.get("DECKOPS_TEST_HOME")
        self.assertTrue(home, "conftest must redirect HOME for the test session")
        self.assertEqual(os.path.expanduser("~"), home)
        self.assertTrue(os.path.isdir(home))

    def test_install_paths_live_under_the_temp_home(self):
        home = os.environ["DECKOPS_TEST_HOME"]
        import identity
        self.assertTrue(identity.CONFIG_PATH.startswith(home + os.sep))
        self.assertTrue(identity.INSTALL_DIR.startswith(home + os.sep))


class TestAppInfoDepth(unittest.TestCase):
    def _ai(self):
        import steam_appinfo
        data = struct.pack("<I", steam_appinfo.APPINFO_V28) + b"\x00" * 4
        return steam_appinfo, steam_appinfo._AppInfo(data)

    @staticmethod
    def _deep_kv(levels):
        return b"\x00k\x00" * levels + b"\x08" * (levels + 1)

    def test_moderate_nesting_parses_and_round_trips(self):
        steam_appinfo, ai = self._ai()
        kv = self._deep_kv(10)
        node, used = ai.parse_kv(kv)
        self.assertEqual(used, len(kv))
        self.assertEqual(ai.encode_kv(node), kv)

    def test_extreme_nesting_is_refused_not_recursion_error(self):
        _steam_appinfo, ai = self._ai()
        with self.assertRaises(ValueError):
            ai.parse_kv(self._deep_kv(500))

    def test_edit_launch_skips_a_deeply_nested_file(self):
        import steam_appinfo
        with tempfile.TemporaryDirectory() as root:
            path = Path(steam_appinfo.appinfo_path(root))
            path.parent.mkdir(parents=True)
            kv = self._deep_kv(300)
            hdr = steam_appinfo._HDR.pack(0, 0, 0, b"\x00" * 20, 0, b"\x00" * 20)
            block = struct.pack("<II", 1234, len(hdr) + len(kv)) + hdr + kv
            raw = (struct.pack("<I", steam_appinfo.APPINFO_V28) + b"\x00" * 4
                   + block + struct.pack("<II", 0, 0))
            path.write_bytes(raw)
            self.assertFalse(
                steam_appinfo._edit_launch(root, 1234, lambda launch: True))
            self.assertEqual(path.read_bytes(), raw)


class TestFindGamePid(unittest.TestCase):
    """find_game_pid must never hand back a game the player started before
    this DeckOps launch, but must still find the real game when Proton
    reparents it away from fovwatch's subtree."""

    ROOT = 50
    COMM = "iw4x.exe"

    def _find(self, procs, descendant_pids, starts):
        """procs: {pid: comm}; descendant_pids: set; starts: {pid: tick}."""
        import fovwatch
        real_open = open

        def fake_open(path, *args, **kwargs):
            parts = str(path).split("/")
            if len(parts) >= 3 and parts[2].isdigit() and parts[3] == "comm":
                return io.StringIO(procs[int(parts[2])] + "\n")
            return real_open(path, *args, **kwargs)

        with patch.object(fovwatch, "_is_descendant",
                          side_effect=lambda pid, root: pid in descendant_pids), \
             patch.object(fovwatch, "_proc_start",
                          side_effect=lambda pid: starts.get(pid)), \
             patch("os.listdir", return_value=[str(p) for p in procs]), \
             patch("builtins.open", side_effect=fake_open):
            return fovwatch.find_game_pid(self.COMM, self.ROOT)

    def test_descendant_wins_even_if_it_started_first(self):
        pid = self._find({200: self.COMM, 300: self.COMM}, {200},
                         {self.ROOT: 1000, 200: 900, 300: 2000})
        self.assertEqual(pid, 200)

    def test_preexisting_same_named_game_is_ignored(self):
        pid = self._find({300: self.COMM}, set(),
                         {self.ROOT: 1000, 300: 900})
        self.assertIsNone(pid)

    def test_reparented_game_started_after_root_is_found(self):
        pid = self._find({300: self.COMM}, set(),
                         {self.ROOT: 1000, 300: 1500})
        self.assertEqual(pid, 300)

    def test_unknown_root_start_falls_back_to_nothing(self):
        pid = self._find({300: self.COMM}, set(), {300: 1500})
        self.assertIsNone(pid)

    def test_unreadable_candidate_start_is_ignored(self):
        pid = self._find({300: self.COMM}, set(), {self.ROOT: 1000})
        self.assertIsNone(pid)

    def test_other_processes_are_ignored(self):
        pid = self._find({300: "steam"}, set(),
                         {self.ROOT: 1000, 300: 1500})
        self.assertIsNone(pid)


class TestCurlHttpsOnly(unittest.TestCase):
    def _curl_lines(self, name):
        text = (REPO / name).read_text(encoding="utf-8").replace("\\\n", " ")
        return [ln for ln in text.splitlines() if "curl " in ln]

    def test_redirect_following_curls_pin_https(self):
        # DeckOps-Nightly.desktop is the first file a new player runs: its
        # bootstrap curl fetches launcher.sh over the network and must pin too.
        for name in ("launcher.sh", "install.sh", "DeckOps-Nightly.desktop"):
            for line in self._curl_lines(name):
                if re.search(r"-[A-Za-z]*L[A-Za-z]*(\s|$)", line) or "--location" in line:
                    self.assertIn("--proto", line, f"{name}: {line.strip()}")
                    self.assertIn("=https", line, f"{name}: {line.strip()}")
                    self.assertIn("--proto-redir", line, f"{name}: {line.strip()}")

    def test_remote_script_download_is_pinned(self):
        launcher = (REPO / "launcher.sh").read_text(encoding="utf-8").replace("\\\n", " ")
        m = re.search(r"run_remote_script\(\) \{.*?\n\}", launcher, re.S)
        self.assertIsNotNone(m)
        curl = [ln for ln in m.group(0).splitlines() if "curl " in ln]
        self.assertTrue(curl)
        self.assertTrue(all("--proto '=https'" in ln for ln in curl))


class TestCopyLogClipboard(unittest.TestCase):
    """The status line must only claim 'copied' when something took the text."""

    def setUp(self):
        import depot_downgrade
        import ui_constants
        self.ui_constants = ui_constants
        self.depot_downgrade = depot_downgrade
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        log = Path(self.tmp.name, "install.log")
        log.write_text("first line\nsecond line\n")
        self.status = SimpleNamespace(text=None, setText=lambda t: setattr(self.status, "text", t))
        patchers = [
            patch.object(ui_constants, "LOG_PATH", str(log)),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def _run(self, app, helper_ok):
        no_app = SimpleNamespace(instance=lambda: None)
        patches = [
            patch.object(self.ui_constants, "QApplication", no_app if app is None else app),
            patch.object(self.depot_downgrade, "copy_to_clipboard", return_value=helper_ok),
        ]
        for p in patches:
            p.start()
        try:
            self.ui_constants._copy_log_to_clipboard(self.status)
        finally:
            for p in patches:
                p.stop()

    def test_no_app_and_no_helper_reports_failure(self):
        self._run(None, helper_ok=False)
        self.assertTrue(self.status.text.startswith("Failed to copy log"),
                        self.status.text)

    def test_no_app_but_helper_copied_reports_success(self):
        self._run(None, helper_ok=True)
        self.assertEqual(self.status.text, "Log copied to clipboard (last 200 lines)")

    def test_qt_clipboard_copied_even_when_helper_fails(self):
        clipboard = SimpleNamespace(text=None, setText=lambda t: setattr(clipboard, "text", t))
        app = SimpleNamespace(instance=lambda: SimpleNamespace(clipboard=lambda: clipboard))
        self._run(app, helper_ok=False)
        self.assertIn("second line", clipboard.text)
        self.assertEqual(self.status.text, "Log copied to clipboard (last 200 lines)")


try:
    from qt import QApplication, QStackedWidget
    import ui_manage
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt is not installed")
class TestConfigureAccessibleName(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_player_name_field_has_accessible_name(self):
        stack = QStackedWidget()
        patches = [
            patch.object(ui_manage.cfg, "load", return_value={}),
            patch.object(ui_manage.cfg, "get_dxvk_frame_cap", return_value=True),
            patch.object(ui_manage.cfg, "get_offline_mode", return_value=False),
            patch.object(ui_manage.cfg, "is_game_setup_for_source", return_value=False),
            patch.object(ui_manage.threading, "Thread",
                         side_effect=lambda target, daemon=True: SimpleNamespace(start=target)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(stack.close)
        screen = ui_manage.ConfigureScreen(stack)
        self.assertEqual(screen._name_input.accessibleName(), "Player name")


if __name__ == "__main__":
    unittest.main()
