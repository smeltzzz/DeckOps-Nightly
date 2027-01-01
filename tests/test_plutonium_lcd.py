"""LCD Plutonium path (src/plutonium_lcd.py): Heroic library/config file
management, flatpak subprocess wrappers, shader-cache nuking and the
shared-prefix helpers. Flatpak is stubbed at subprocess.run; Heroic paths
are patched to temp dirs."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import plutonium_lcd as lcd  # noqa: E402
import plutonium as plut  # noqa: E402


def _run_result(rc=0, stderr=b""):
    return subprocess.CompletedProcess(args=[], returncode=rc, stderr=stderr)


class SteamPathsTests(unittest.TestCase):
    def test_paths_follow_default_steam_root(self):
        with patch("steam_common.default_steam_root", return_value="/steam"):
            shadercache, compat = lcd._steam_paths()
        self.assertEqual(shadercache, "/steam/steamapps/shadercache")
        self.assertEqual(compat, "/steam/compatibilitytools.d")
        with patch.object(lcd, "_steam_paths", return_value=("/sc", "/ct")):
            self.assertEqual(lcd._proton_dir("GE-Proton9-1"), "/ct/GE-Proton9-1")


class NukeShaderCacheTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache_root = Path(self._tmp.name) / "shadercache"
        self.cache_root.mkdir()
        patcher = patch.object(lcd, "_steam_paths",
                               return_value=(str(self.cache_root), "/compat"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_steam_game_cache_removed(self):
        appid = str(lcd.PLUT_GAME_EXES["t6mp"][0])
        target = self.cache_root / appid
        target.mkdir()
        (target / "junk").write_bytes(b"x")
        msgs = []
        lcd._nuke_shader_cache("t6mp", "steam", msgs.append)
        self.assertFalse(target.exists())
        self.assertTrue(any(appid in m for m in msgs))

    def test_own_game_removes_both_caches(self):
        appid = str(lcd.PLUT_GAME_EXES["t6mp"][0])
        (self.cache_root / appid).mkdir()
        shortcut_id = "42424242"
        (self.cache_root / shortcut_id).mkdir()
        with patch.object(lcd, "_calc_shortcut_appid", return_value=int(shortcut_id)):
            lcd._nuke_shader_cache("t6mp", "own")
        self.assertFalse((self.cache_root / appid).exists())
        self.assertFalse((self.cache_root / shortcut_id).exists())

    def test_unknown_key_and_missing_dirs_are_noops(self):
        lcd._nuke_shader_cache("nope", "own")   # no PLUT_GAME_EXES entry
        lcd._nuke_shader_cache("t6mp", "steam")  # dir absent


class HeroicInstallTests(unittest.TestCase):
    def test_is_heroic_installed(self):
        with patch.object(lcd.subprocess, "run", return_value=_run_result(0)):
            self.assertTrue(lcd.is_heroic_installed())
        with patch.object(lcd.subprocess, "run", return_value=_run_result(1)):
            self.assertFalse(lcd.is_heroic_installed())
        with patch.object(lcd.subprocess, "run", side_effect=FileNotFoundError):
            self.assertFalse(lcd.is_heroic_installed())
        with patch.object(lcd.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired("flatpak", 10)):
            self.assertFalse(lcd.is_heroic_installed())

    def test_ensure_flathub_remote(self):
        msgs = []
        with patch.object(lcd.subprocess, "run", return_value=_run_result(0)) as run:
            lcd._ensure_flathub_remote(msgs.append)
        self.assertIn("remote-add", run.call_args.args[0])
        self.assertTrue(any("verified" in m for m in msgs))

        msgs.clear()
        with patch.object(lcd.subprocess, "run",
                          return_value=_run_result(1, stderr=b"no remote")):
            lcd._ensure_flathub_remote(msgs.append)
        self.assertTrue(any("no remote" in m for m in msgs))

        msgs.clear()
        with patch.object(lcd.subprocess, "run", side_effect=FileNotFoundError):
            lcd._ensure_flathub_remote(msgs.append)
        self.assertTrue(any("not found" in m for m in msgs))

    def test_install_heroic_paths(self):
        with patch.object(lcd, "is_heroic_installed", return_value=True), \
                patch.object(lcd.subprocess, "run",
                             side_effect=AssertionError("must not run")):
            self.assertTrue(lcd.install_heroic())
        with patch.object(lcd, "is_heroic_installed", return_value=False), \
                patch.object(lcd, "_ensure_flathub_remote", return_value=None), \
                patch.object(lcd.subprocess, "run", return_value=_run_result(0)) as run:
            self.assertTrue(lcd.install_heroic())
        self.assertIn("install", run.call_args.args[0])
        with patch.object(lcd, "is_heroic_installed", return_value=False), \
                patch.object(lcd, "_ensure_flathub_remote", return_value=None), \
                patch.object(lcd.subprocess, "run",
                             return_value=_run_result(1, stderr=b"boom")):
            self.assertFalse(lcd.install_heroic())
        with patch.object(lcd, "is_heroic_installed", return_value=False), \
                patch.object(lcd, "_ensure_flathub_remote", return_value=None), \
                patch.object(lcd.subprocess, "run", side_effect=FileNotFoundError):
            self.assertFalse(lcd.install_heroic())

    def test_grant_filesystem_access(self):
        calls = []

        def fake_run(args, **kw):
            calls.append(args)
            if any(a == "--filesystem=/games/hl2" for a in args):
                return _run_result(1, stderr=b"denied")
            return _run_result(0)

        msgs = []
        with patch.object(lcd.subprocess, "run", side_effect=fake_run), \
                patch("steam_common.default_steam_root", return_value="/steam"):
            lcd._grant_heroic_filesystem_access(["", "/games/hl2"], msgs.append)
        flat = [a for c1 in calls for a in c1]
        self.assertIn("--filesystem=/games/hl2", flat)
        self.assertIn("--filesystem=/steam", flat)
        self.assertIn("--filesystem=/run/media", flat)
        self.assertNotIn("--filesystem=", flat)  # empty path skipped
        self.assertTrue(any("could not grant" in m and "denied" in m for m in msgs))


class HeroicLibraryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.lib_path = Path(self._tmp.name) / "sideload_apps" / "library.json"
        patcher = patch.object(lcd, "HEROIC_LIBRARY_JSON", str(self.lib_path))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_missing_and_empty_library(self):
        self.assertEqual(lcd._read_heroic_library(), {"games": []})
        self.lib_path.parent.mkdir(parents=True)
        self.lib_path.write_bytes(b"")
        self.assertEqual(lcd._read_heroic_library(), {"games": []})
        self.lib_path.write_text("{}")
        self.assertEqual(lcd._read_heroic_library(), {"games": []})  # setdefault

    def test_corrupt_library_preserved_and_raises(self):
        self.lib_path.parent.mkdir(parents=True)
        self.lib_path.write_bytes(b"{broken json")
        with self.assertRaises(RuntimeError):
            lcd._read_heroic_library()
        # Original untouched, backup copy kept for reference.
        self.assertEqual(self.lib_path.read_bytes(), b"{broken json")
        bad = Path(str(self.lib_path) + ".deckops_bad")
        self.assertEqual(bad.read_bytes(), b"{broken json")

    def test_wrong_shape_library_raises(self):
        self.lib_path.parent.mkdir(parents=True)
        for payload in (json.dumps([1, 2]), json.dumps({"games": "nope"})):
            self.lib_path.write_text(payload)
            with self.assertRaises(RuntimeError, msg=payload):
                lcd._read_heroic_library()

    def test_write_roundtrip_is_atomic(self):
        data = {"games": [{"app_name": "x"}]}
        lcd._write_heroic_library(data)
        self.assertEqual(json.loads(self.lib_path.read_text()), data)
        self.assertFalse(Path(str(self.lib_path) + ".deckops_tmp").exists())

    def test_add_sideload_entry_adds_then_replaces(self):
        self.lib_path.parent.mkdir(parents=True)
        self.lib_path.write_text(json.dumps(
            {"games": [{"app_name": "user_other_game", "title": "Keep Me"}]}))
        lcd._add_heroic_sideload_entry("t6mp", "/plut/plutonium.exe", "/games/bo2")
        data = json.loads(self.lib_path.read_text())
        self.assertEqual(len(data["games"]), 2)  # user's entry preserved
        entry = [g for g in data["games"] if g["app_name"] != "user_other_game"][0]
        self.assertEqual(entry["title"], lcd.HEROIC_PLUT_GAMES["t6mp"]["title"])
        self.assertEqual(entry["install"]["executable"], "/plut/plutonium.exe")
        self.assertEqual(entry["folder_name"], "/games/bo2")
        self.assertTrue(entry["is_installed"])

        lcd._add_heroic_sideload_entry("t6mp", "/plut/new.exe", "/games/bo2")
        data = json.loads(self.lib_path.read_text())
        mine = [g for g in data["games"] if g["app_name"] == entry["app_name"]]
        self.assertEqual(len(mine), 1)  # replaced, not duplicated
        self.assertEqual(mine[0]["install"]["executable"], "/plut/new.exe")

    def test_add_sideload_entry_unknown_key_noop(self):
        msgs = []
        lcd._add_heroic_sideload_entry("nope", "/x.exe", "/games", msgs.append)
        self.assertFalse(self.lib_path.exists())
        self.assertTrue(any("Unknown" in m for m in msgs))


class HeroicGameConfigTests(unittest.TestCase):
    def test_write_game_config(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(lcd, "HEROIC_GAMES_CONFIG_DIR", td), \
                    patch("steam_common.default_steam_root", return_value="/steam"):
                msgs = []
                lcd._write_heroic_game_config("iw5mp_ds", "GE-Proton9-5", msgs.append)
            app_name = lcd._heroic_app_name("iw5mp_ds")
            data = json.loads(Path(td, f"{app_name}.json").read_text())
            cfg = data[app_name]
            self.assertEqual(cfg["winePrefix"], lcd.HEROIC_DEFAULT_WINE_PREFIX)
            self.assertEqual(cfg["wineVersion"]["name"], "GE-Proton9-5")
            self.assertTrue(cfg["wineVersion"]["bin"].endswith(
                os.path.join("GE-Proton9-5", "proton")))
            # iw5mp_ds maps to the shared iw5mp Plutonium protocol key.
            self.assertEqual(cfg["launcherArgs"], '"plutonium://play/iw5mp"')
            self.assertTrue(data["explicit"])


class SharedPrefixHelperTests(unittest.TestCase):
    def test_get_shared_plut_dir(self):
        with patch.object(lcd, "HEROIC_DEFAULT_WINE_PREFIX", "/prefix"):
            self.assertEqual(
                lcd.get_shared_plut_dir(),
                "/prefix/pfx/drive_c/users/steamuser/AppData/Local/Plutonium")

    def test_is_plutonium_ready_lcd(self):
        with tempfile.TemporaryDirectory() as td:
            plut_dir = Path(td) / "Plutonium"
            with patch.object(lcd, "get_shared_plut_dir", return_value=str(plut_dir)):
                self.assertFalse(lcd.is_plutonium_ready_lcd())
                storage = plut_dir / "storage"
                storage.mkdir(parents=True)
                self.assertFalse(lcd.is_plutonium_ready_lcd())  # no game subdir
                (storage / "just-a-file").write_bytes(b"x")
                self.assertFalse(lcd.is_plutonium_ready_lcd())
                (storage / "t6").mkdir()
                self.assertTrue(lcd.is_plutonium_ready_lcd())

    def test_wine_path(self):
        self.assertEqual(lcd._wine_path_lcd("/home/deck/games"), "Z:\\home\\deck\\games")


class PlutoniumConfigTests(unittest.TestCase):
    def test_writes_paths_with_iw5_downgrade(self):
        with tempfile.TemporaryDirectory() as td:
            installed = {
                "t6mp": {"install_dir": "/games/bo2", "source": "steam"},
                "iw5mp": {"install_dir": "/games/mw3", "source": "steam"},
                "t4sp": {"install_dir": "", "source": "steam"},
            }
            lcd._write_plutonium_config_lcd(
                td, ["t6mp", "iw5mp", "t4sp", "unknown"], installed)
            data = json.loads(Path(td, "config.json").read_text())
            self.assertEqual(data["t6Path"], "Z:\\games\\bo2")
            self.assertEqual(data["iw5Path"], "Z:\\games\\mw3\\downgrade")
            self.assertNotIn("t4Path", data)  # empty install_dir skipped

    def test_corrupt_existing_config_replaced_other_keys_kept(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "config.json").write_bytes(b"{cut off")
            installed = {"t6mp": {"install_dir": "/g", "source": "own"}}
            lcd._write_plutonium_config_lcd(td, ["t6mp"], installed)
            data = json.loads(Path(td, "config.json").read_text())
            self.assertEqual(data["t6Path"], "Z:\\g")

        with tempfile.TemporaryDirectory() as td:
            Path(td, "config.json").write_text(json.dumps({"sentinel": 1}))
            installed = {"t6mp": {"install_dir": "/g", "source": "own"}}
            lcd._write_plutonium_config_lcd(td, ["t6mp"], installed)
            data = json.loads(Path(td, "config.json").read_text())
            self.assertEqual(data["sentinel"], 1)

    def test_write_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            lcd._write_metadata_lcd(td, {"key": "t6mp"})
            data = json.loads(Path(td, "deckops_plutonium.json").read_text())
            self.assertEqual(data, {"key": "t6mp"})
            lcd._write_metadata_lcd("", {"key": "t6mp"})  # no-op, no error


class MenuModAndBootstrapperTests(unittest.TestCase):
    def test_install_menu_mod_copies(self):
        with tempfile.TemporaryDirectory() as td:
            assets = Path(td) / "assets"
            src = assets / "t6" / "deckops_bo2_menu.iwd"
            src.parent.mkdir(parents=True)
            src.write_bytes(b"modbytes")
            plut_dir = Path(td) / "Plutonium"
            with patch.object(lcd, "MENU_MOD_ASSETS_DIR", str(assets)):
                msgs = []
                lcd._install_menu_mod_lcd(str(plut_dir), "t6mp", msgs.append)
                lcd._install_menu_mod_lcd(str(plut_dir), "t4sp", msgs.append)  # no mod
            dest = plut_dir / "storage" / "t6" / "raw" / "deckops_bo2_menu.iwd"
            self.assertEqual(dest.read_bytes(), b"modbytes")

    def test_install_menu_mod_missing_asset_warns(self):
        with tempfile.TemporaryDirectory() as td:
            msgs = []
            with patch.object(lcd, "MENU_MOD_ASSETS_DIR", td):
                lcd._install_menu_mod_lcd(td, "t6mp", msgs.append)
            self.assertTrue(any("missing" in m for m in msgs))

    def test_download_plutonium_exe_delegates(self):
        with tempfile.TemporaryDirectory() as td:
            seen = {}

            def fake_fetch(dest, prog, keep_existing=False):
                seen["keep_existing"] = keep_existing
                Path(dest).write_bytes(b"MZ-exe")

            with patch.object(plut, "fetch_bootstrapper", side_effect=fake_fetch):
                got = lcd._download_plutonium_exe(td)
            self.assertEqual(got, str(Path(td) / "plutonium.exe"))
            self.assertTrue(seen["keep_existing"])
            self.assertEqual(Path(got).read_bytes(), b"MZ-exe")

    def test_bootstrap_sideload_entry(self):
        with tempfile.TemporaryDirectory() as td:
            lib = Path(td) / "library.json"
            cfgdir = Path(td) / "GamesConfig"
            with patch.object(lcd, "HEROIC_LIBRARY_JSON", str(lib)), \
                    patch.object(lcd, "HEROIC_GAMES_CONFIG_DIR", str(cfgdir)), \
                    patch("steam_common.default_steam_root", return_value="/steam"):
                lcd._ensure_bootstrap_sideload_entry(
                    "/plut/plutonium.exe", "GE-Proton9-1")
                lcd._ensure_bootstrap_sideload_entry(
                    "/plut/plutonium.exe", "GE-Proton9-1")  # idempotent
            data = json.loads(lib.read_text())
            mine = [g for g in data["games"]
                    if g["app_name"] == lcd.BOOTSTRAP_APP_NAME]
            self.assertEqual(len(mine), 1)
            self.assertEqual(mine[0]["title"], lcd.BOOTSTRAP_TITLE)
            cfg = json.loads(Path(cfgdir, f"{lcd.BOOTSTRAP_APP_NAME}.json").read_text())
            self.assertEqual(cfg[lcd.BOOTSTRAP_APP_NAME]["launcherArgs"], "")

    def test_write_lcd_menu_files(self):
        written, offline = [], []
        with patch.object(plut, "write_script",
                          side_effect=lambda p, d: written.append(p)), \
                patch.object(plut, "write_offline_menu_file",
                             side_effect=lambda p: offline.append(p)):
            lcd._write_lcd_menu_files({"install_dir": "/g"}, "t6mp")
            self.assertEqual(written, ["/g/t6plutmp.exe"])
            self.assertEqual(offline, [])  # no LAN wrapper requested
            lcd._write_lcd_menu_files({"install_dir": "/g"}, "t6mp", lan_wrapper_path="/w")
            self.assertEqual(offline, ["/g/t6plutmp_lan.exe"])


class MinimizeOnLaunchTests(unittest.TestCase):
    def _config_path(self):
        return Path(os.path.expanduser(
            "~/.var/app/com.heroicgameslauncher.hgl/config/heroic/config.json"))

    def test_sets_flag_preserving_other_settings(self):
        cfg_path = self._config_path()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(
            {"defaultSettings": {"other": 1}, "keep": True}))
        msgs = []
        lcd._set_heroic_minimize_on_launch(msgs.append)
        data = json.loads(cfg_path.read_text())
        self.assertIs(data["defaultSettings"]["minimizeOnLaunch"], True)
        self.assertEqual(data["defaultSettings"]["other"], 1)
        self.assertTrue(data["keep"])
        # Second call: already true, file untouched in substance.
        lcd._set_heroic_minimize_on_launch(msgs.append)
        self.assertTrue(any("already true" in m for m in msgs))

    def test_missing_and_corrupt_config(self):
        cfg_path = self._config_path()
        if cfg_path.exists():
            cfg_path.unlink()
        msgs = []
        lcd._set_heroic_minimize_on_launch(msgs.append)
        self.assertTrue(any("not present" in m for m in msgs))
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_bytes(b"{broken")
        msgs.clear()
        lcd._set_heroic_minimize_on_launch(msgs.append)
        self.assertTrue(any("Could not read" in m for m in msgs))
        cfg_path.write_text(json.dumps([1, 2]))
        msgs.clear()
        lcd._set_heroic_minimize_on_launch(msgs.append)
        self.assertTrue(any("unexpected shape" in m for m in msgs))


if __name__ == "__main__":
    unittest.main()
