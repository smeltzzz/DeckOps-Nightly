"""Regressions for the third sweep of the startup, install and launch files:
install.sh downloads, the desktop-entry bootstrap and
config.reset() racing a setter."""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def _text(name):
    return (ROOT / name).read_bytes().decode("utf-8").replace("\r\n", "\n")


class InstallDownloadTests(unittest.TestCase):
    def test_archive_download_gives_up_on_a_dead_connection(self):
        text = _text("install.sh")
        lines = text.splitlines()
        line = next(i for i, l in enumerate(lines) if "/archive/$INITIAL_SHA.zip" in l)
        call = " ".join(lines[line - 2:line + 1])
        # Without these a dead Wi-Fi link froze the installer for good
        self.assertIn("--connect-timeout", call)
        self.assertIn("--speed-limit", call)
        self.assertIn("--speed-time", call)

    def test_installer_does_not_fetch_background_music(self):
        self.assertNotIn("background.mp3", _text("install.sh"))
        self.assertNotIn("MUSIC_URL", _text("install.sh"))


class DesktopEntryTests(unittest.TestCase):
    def test_bootstrap_download_in_the_desktop_entry_has_time_limits(self):
        exec_line = next(l for l in _text("DeckOps-Nightly.desktop").splitlines() if l.startswith("Exec="))
        self.assertIn("curl -fsSL --connect-timeout", exec_line)
        self.assertIn("--max-time", exec_line)
        self.assertIn("smeltzzz/DeckOps-Nightly", exec_line)      # the fork, not upstream


class ConfigResetTests(unittest.TestCase):
    def setUp(self):
        import config
        self.config = config
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "deckops.json"
        for p in (patch.object(config, "CONFIG_PATH", str(self.path)),
                  patch.object(config, "_cache", None),
                  patch.object(config, "_cache_key", None)):
            p.start()
            self.addCleanup(p.stop)

    def test_reset_waits_for_a_setter_instead_of_being_undone_by_it(self):
        self.config.set_player_name("Old")
        done = threading.Event()

        def reset():
            self.config.reset()
            done.set()

        with self.config.transaction():
            data = self.config.load()           # a setter that has read the old setup
            worker = threading.Thread(target=reset)
            worker.start()
            self.assertFalse(done.wait(0.3), "reset ran in the middle of a read-modify-write")
            data["player_name"] = "Newer"
            self.config.save(data)
        worker.join(5)
        self.assertTrue(done.is_set())
        # reset came last: the old setup is not resurrected by the setter's save
        self.assertFalse(self.path.exists())
        self.assertIsNone(self.config.get_player_name())

    def test_reset_of_a_config_that_is_already_gone_does_not_raise(self):
        self.assertFalse(self.path.exists())
        self.config.reset()
        self.path.write_text(json.dumps({"player_name": "x"}))
        with patch.object(self.config.os, "remove", side_effect=FileNotFoundError):
            self.config.reset()                 # another process removed it between check and delete


if __name__ == "__main__":
    unittest.main()
