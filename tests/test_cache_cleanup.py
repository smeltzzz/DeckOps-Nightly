"""Tests for cache_cleanup.py: LCD shader-cache removal and Heroic launch.

cleanup deletes whole directories with rmtree and main() routes Steam
launch-menu entries to the right Heroic/Steam path, so both behaviours are
pinned down here with temporary Steam roots and stubbed subprocess/exec.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cache_cleanup as cc
import detect_games
import steam_common


class ShadercacheDirsTests(unittest.TestCase):
    def test_main_plus_libraries_without_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "steam")
            lib = os.path.join(tmp, "sdcard")
            main = os.path.join(root, "steamapps", "shadercache")
            with patch.object(steam_common, "default_steam_root", return_value=root), \
                    patch.object(detect_games, "parse_library_folders",
                                 return_value=[root, lib]):
                self.assertEqual(cc._shadercache_dirs(),
                                 [main, os.path.join(lib, "steamapps", "shadercache")])

    def test_library_failure_falls_back_to_main_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "steam")
            with patch.object(cc, "_log", Mock()), \
                    patch.object(steam_common, "default_steam_root", return_value=root), \
                    patch.object(detect_games, "parse_library_folders",
                                 side_effect=RuntimeError("bad vdf")):
                dirs = cc._shadercache_dirs()
            self.assertEqual(dirs, [os.path.join(root, "steamapps", "shadercache")])


class NukeShaderCacheDirTests(unittest.TestCase):
    def _bases(self, tmp, count=2):
        bases = []
        for i in range(count):
            base = os.path.join(tmp, f"base{i}")
            os.makedirs(base)
            bases.append(base)
        return bases

    def test_removes_cache_in_every_base_and_keeps_siblings(self):
        with tempfile.TemporaryDirectory() as tmp:
            bases = self._bases(tmp)
            for base in bases:
                victim = Path(base, "42690", "sub")
                victim.mkdir(parents=True)
                (victim / "blob").write_text("x")
                keep = Path(base, "10090")
                keep.mkdir()
                (keep / "blob").write_text("x")
            with patch.object(cc, "_shadercache_dirs", return_value=bases):
                self.assertTrue(cc._nuke_shader_cache_dir("42690"))
            for base in bases:
                self.assertFalse(os.path.exists(os.path.join(base, "42690")))
                self.assertTrue(os.path.exists(os.path.join(base, "10090", "blob")))

    def test_missing_cache_is_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            bases = self._bases(tmp)
            with patch.object(cc, "_shadercache_dirs", return_value=bases):
                self.assertTrue(cc._nuke_shader_cache_dir("42690"))

    def test_rmtree_failure_reports_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            bases = self._bases(tmp, 1)
            os.makedirs(os.path.join(bases[0], "42690"))
            with patch.object(cc, "_shadercache_dirs", return_value=bases), \
                    patch.object(cc.shutil, "rmtree", side_effect=OSError("busy")):
                self.assertFalse(cc._nuke_shader_cache_dir("42690"))

    def test_unsafe_appid_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            bases = self._bases(tmp, 1)
            escape = Path(tmp, "escape")
            escape.mkdir()
            (escape / "keep").write_text("x")
            with patch.object(cc, "_shadercache_dirs", return_value=bases):
                for bad in ("../escape", "a/b", "", "/abs/path", ".."):
                    self.assertFalse(cc._nuke_shader_cache_dir(bad), bad)
            self.assertTrue((escape / "keep").exists())


class CleanupShaderCacheTests(unittest.TestCase):
    def test_steam_source_nukes_steam_appid_only(self):
        calls = []
        with patch.object(cc, "_nuke_shader_cache_dir",
                          lambda appid: calls.append(appid) or True):
            self.assertTrue(cc.cleanup_shader_cache("t5mp", "steam"))
        self.assertEqual(calls, [cc.STEAM_APPIDS["t5mp"]])

    def test_own_source_nukes_steam_and_shortcut_appids(self):
        calls = []
        with patch.object(cc, "_nuke_shader_cache_dir",
                          lambda appid: calls.append(appid) or True):
            self.assertTrue(cc.cleanup_shader_cache("t6zm", "own"))
        expected_shortcut = str(steam_common.calc_shortcut_appid(
            '"/usr/bin/flatpak"', cc._OWN_SHORTCUT_TITLES["t6zm"]))
        self.assertEqual(calls, [cc.STEAM_APPIDS["t6zm"], expected_shortcut])

    def test_unknown_key_is_a_noop_success(self):
        calls = []
        with patch.object(cc, "_nuke_shader_cache_dir",
                          lambda appid: calls.append(appid) or True):
            self.assertTrue(cc.cleanup_shader_cache("nope", "steam"))
            self.assertTrue(cc.cleanup_shader_cache("nope", "own"))
        self.assertEqual(calls, [])

    def test_any_failure_makes_result_false_but_both_are_tried(self):
        calls = []

        def fake(appid):
            calls.append(appid)
            return appid != cc.STEAM_APPIDS["t5mp"]

        with patch.object(cc, "_nuke_shader_cache_dir", fake):
            self.assertFalse(cc.cleanup_shader_cache("t5mp", "own"))
        self.assertEqual(len(calls), 2)


class StripSteamShaderEnvTests(unittest.TestCase):
    def test_strips_shader_vars_and_disables_fossilize(self):
        env = {name: "1" for name in cc._STEAM_SHADER_ENV_VARS}
        env["PATH"] = "/usr/bin"
        out = cc._strip_steam_shader_env(env)
        self.assertIs(out, env)
        for name in cc._STEAM_SHADER_ENV_VARS:
            self.assertNotIn(name, out)
        self.assertEqual(out["DISABLE_VK_LAYER_VALVE_steam_fossilize_1"], "1")
        self.assertEqual(out["PATH"], "/usr/bin")


class LaunchGameTests(unittest.TestCase):
    def _launch(self, source, run_side_effect=None, env_extra=None):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            if run_side_effect is not None:
                return run_side_effect(argv, **kwargs)
            return SimpleNamespace(returncode=7)

        with patch.object(cc, "_heroic_app_name", return_value="heroic-app"), \
                patch.dict(os.environ, env_extra or {}, clear=False), \
                patch("subprocess.run", fake_run), \
                patch("time.sleep", lambda _s: None):
            with self.assertRaises(SystemExit) as cm:
                cc.launch_game("t5mp", source)
        return cm.exception.code, calls

    def test_own_launch_kills_stale_heroic_then_launches_without_ld_preload(self):
        code, calls = self._launch(
            "own", env_extra={"MESA_SHADER_CACHE_DIR": "/steam", "KEEP": "1"})
        self.assertEqual(code, 7)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], ["/usr/bin/flatpak", "kill", cc.HEROIC_FLATPAK_ID])
        argv, kwargs = calls[1]
        self.assertEqual(argv[:3], ["/usr/bin/flatpak", "run", cc.HEROIC_FLATPAK_ID])
        self.assertIn("appName=heroic-app", argv[-1])
        env = kwargs["env"]
        self.assertNotIn("MESA_SHADER_CACHE_DIR", env)
        self.assertEqual(env["KEEP"], "1")
        self.assertNotIn("LD_PRELOAD", env)

    def test_steam_launch_sets_ld_preload(self):
        _code, calls = self._launch("steam")
        self.assertEqual(calls[1][1]["env"]["LD_PRELOAD"], "/usr/lib/libcurl.so.4")

    def test_failed_stale_kill_does_not_block_launch(self):
        def flaky(argv, **kwargs):
            if "kill" in argv:
                raise OSError("flatpak missing")
            return SimpleNamespace(returncode=3)

        code, calls = self._launch("own", run_side_effect=flaky)
        self.assertEqual(code, 3)
        self.assertEqual(len(calls), 2)


class _ExecCalled(Exception):
    def __init__(self, args):
        super().__init__(args)
        self.exec_args = args


class MainTests(unittest.TestCase):
    def test_usage_errors_exit_1(self):
        for argv in (["cache_cleanup.py"],
                     ["cache_cleanup.py", "nope", "steam"],
                     ["cache_cleanup.py", "t5mp", "bogus"]):
            with patch.object(sys, "argv", argv):
                with self.assertRaises(SystemExit) as cm:
                    cc.main()
            self.assertEqual(cm.exception.code, 1, argv)

    def test_no_command_cleans_and_launches(self):
        seen = {}

        def fake_launch(key, source):
            seen["launch"] = (key, source)
            raise SystemExit(0)

        with patch.object(sys, "argv", ["cache_cleanup.py", "t5mp", "own"]), \
                patch.object(cc, "cleanup_shader_cache",
                             lambda k, s: seen.update(cleanup=(k, s))), \
                patch.object(cc, "launch_game", fake_launch):
            with self.assertRaises(SystemExit):
                cc.main()
        self.assertEqual(seen["cleanup"], ("t5mp", "own"))
        self.assertEqual(seen["launch"], ("t5mp", "own"))

    def _menu_fixtures(self):
        from plutonium import GAME_META, STEAM_MENU_EXES
        from steam_appinfo import VANILLA_TAG
        for key, names in STEAM_MENU_EXES.items():
            if len(names) >= 2:
                return key, names[0], names[1], GAME_META[key][2], VANILLA_TAG
        self.fail("no game with an online+offline menu pair")

    def test_offline_menu_entry_opens_offline_launcher(self):
        _key, _online, offline, _stock, _tag = self._menu_fixtures()
        path = os.path.join("/games", offline)
        launched = []

        def fake_execvp(file, args):
            raise _ExecCalled((file, args))

        with patch.object(sys, "argv", ["cache_cleanup.py", "t4sp", "steam", path]), \
                patch("os.execvp", fake_execvp), \
                patch.object(cc, "cleanup_shader_cache",
                             lambda k, s: launched.append(("cleanup", k, s))), \
                patch.object(cc, "launch_game", lambda k, s: launched.append(("launch", k, s))):
            with self.assertRaises(_ExecCalled) as cm:
                cc.main()
        self.assertEqual(cm.exception.exec_args, ("bash", ["bash", path]))
        self.assertEqual(launched, [])

    def test_online_menu_entry_remaps_game_for_cleanup_and_launch(self):
        key, online, _offline, _stock, _tag = self._menu_fixtures()
        path = os.path.join("/games", online)
        seen = {}

        def fake_launch(k, s):
            seen["launch"] = (k, s)
            raise SystemExit(0)

        with patch.object(sys, "argv", ["cache_cleanup.py", "t4sp", "own", path]), \
                patch.object(cc, "cleanup_shader_cache",
                             lambda k, s: seen.update(cleanup=(k, s))), \
                patch.object(cc, "launch_game", fake_launch):
            with self.assertRaises(SystemExit):
                cc.main()
        self.assertEqual(seen["cleanup"], (key, "own"))
        self.assertEqual(seen["launch"], (key, "own"))

    def test_unknown_entry_falls_back_to_stock_command(self):
        _key, _online, _offline, _stock, tag = self._menu_fixtures()

        def fake_execvp(file, args):
            raise _ExecCalled((file, args))

        argv = ["cache_cleanup.py", "t4sp", "steam", tag, "/games/not-a-menu-exe.exe"]
        with patch.object(sys, "argv", argv), patch("os.execvp", fake_execvp):
            with self.assertRaises(_ExecCalled) as cm:
                cc.main()
        self.assertEqual(cm.exception.exec_args,
                         ("/games/not-a-menu-exe.exe", ["/games/not-a-menu-exe.exe"]))


if __name__ == "__main__":
    unittest.main()
