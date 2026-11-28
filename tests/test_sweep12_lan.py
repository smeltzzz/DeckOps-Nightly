"""Offline Launcher repair and LAN startup readiness regressions."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import plutonium
import prelaunch
import shortcut


def blob_id(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


class LauncherBundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "assets" / "LAN"
        self.folder.mkdir(parents=True)
        self.sha = "a" * 40
        (self.root / "VERSION").write_text(self.sha)
        self.names = shortcut._LAUNCHER_BUNDLE
        self.old = {name: f"old: {name}".encode() for name in self.names}
        self.new = {name: f"new: {name}".encode() for name in self.names}
        self.entries = [{"type": "file", "name": name, "sha": blob_id(data)} for name, data in self.new.items()]
        for name, data in self.old.items():
            path = self.folder / name
            path.write_bytes(data)
            path.chmod(0o755 if name.endswith(".sh") else 0o644)
        for mock in (patch.object(shortcut, "INSTALL_DIR", str(self.root)),
                     patch("urllib.request.urlopen", side_effect=self._listing),
                     patch.object(shortcut, "download", side_effect=self._download)):
            mock.start()
            self.addCleanup(mock.stop)

    def _listing(self, request, **_kwargs):
        self.assertTrue(request.full_url.endswith(f"?ref={self.sha}"))
        return io.BytesIO(json.dumps(self.entries).encode())

    def _download(self, url, dest, *, headers, digest):
        name = url.split("/")[-1]
        self.assertIn(f"/{self.sha}/assets/LAN/", url)
        self.assertEqual(digest, f"gitblob:{blob_id(self.new[name])}")
        Path(dest).write_bytes(self.new[name])

    def _assert_bundle(self, expected):
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, expected)

    def test_incomplete_or_duplicate_listing_never_publishes_anything(self):
        for entries in (self.entries[:-1], self.entries + [self.entries[0]]):
            with self.subTest(entries=entries):
                self.entries = entries
                self.assertFalse(shortcut.repair_launcher_files())
                shortcut.download.assert_not_called()
                self._assert_bundle(self.old)

    def test_missing_version_does_not_download_from_branch(self):
        (self.root / "VERSION").unlink()
        self.assertFalse(shortcut.repair_launcher_files())
        shortcut.download.assert_not_called()
        self._assert_bundle(self.old)

    def test_network_failure_with_missing_runner_cannot_report_repaired(self):
        (self.folder / "lan_server.sh").unlink()
        with patch("urllib.request.urlopen", side_effect=OSError("offline")):
            with self.assertRaisesRegex(OSError, "incomplete launcher bundle: lan_server.sh"):
                shortcut.repair_launcher_files()

    def test_invalid_later_download_leaves_old_bundle_unchanged(self):
        def bad_download(url, dest, **kwargs):
            self._download(url, dest, **kwargs)
            if url.endswith("launcher_offline.sh"):
                Path(dest).write_bytes(b"truncated")

        shortcut.download.side_effect = bad_download
        with self.assertRaisesRegex(OSError, "launcher_offline.sh does not match"):
            shortcut.repair_launcher_files()
        self._assert_bundle(self.old)

    def test_publish_failure_restores_updated_and_previously_missing_files(self):
        (self.folder / "lan_server.sh").unlink()
        replace = os.replace

        def fail_last(src, dst):
            if Path(src).name == "launcher_offline.sh":
                raise OSError("simulated publish failure")
            return replace(src, dst)

        with patch.object(shortcut.os, "replace", side_effect=fail_last):
            with self.assertRaisesRegex(OSError, "simulated publish failure"):
                shortcut.repair_launcher_files()
        self._assert_bundle({name: data for name, data in self.old.items() if name != "lan_server.sh"})

    def test_ok_only_when_bundle_is_verified_and_no_redundant_downloads(self):
        (self.folder / "lan_server.sh").unlink()
        self.assertTrue(shortcut.repair_launcher_files())
        self._assert_bundle(self.new)
        shortcut.download.reset_mock()
        self.assertTrue(shortcut.repair_launcher_files())
        shortcut.download.assert_not_called()
        if os.name == "posix":
            script = self.folder / "lan_server.sh"
            script.chmod(0o644)
            self.assertTrue(shortcut.repair_launcher_files())
            self.assertTrue(os.access(script, os.X_OK))
            shortcut.download.assert_not_called()


class OfflinePrelaunchTests(unittest.TestCase):
    def test_refresh_failure_does_not_lose_runtime_or_mounts(self):
        out = io.StringIO()
        with patch.object(prelaunch, "_deckops_update_busy", return_value=None), \
             patch.object(plutonium, "refresh_lan", side_effect=OSError("missing online source")), \
             patch.object(plutonium, "lan_runtime", return_value=("", "/media/SD card/steamapps")), \
             redirect_stdout(out):
            prelaunch._lan("lan", ["t6mp"])
        self.assertEqual(out.getvalue(), "\x1f/media/SD card/steamapps\n")

    def test_update_or_bad_mode_skips_refresh_but_still_reports_runtime(self):
        for args, reason in ((["t6mp"], "interrupted update"), (["../bad"], None), ([], None)):
            with self.subTest(args=args), \
                 patch.object(prelaunch, "_deckops_update_busy", return_value=reason), \
                 patch.object(plutonium, "refresh_lan") as refresh, \
                 patch.object(plutonium, "lan_runtime", return_value=("/runtime", "")), \
                 redirect_stdout(io.StringIO()) as out:
                prelaunch._lan("lan", args)
                refresh.assert_not_called()
                self.assertEqual(out.getvalue(), "/runtime\x1f\n")


@unittest.skipUnless(sys.platform == "linux" and shutil.which("flock") and shutil.which("bash"),
                     "requires Linux flock and bash")
class LanReadinessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.install = base / "install"
        self.script = self.install / "assets/LAN/lan_server.sh"
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "assets/LAN/lan_server.sh", self.script)
        self.bins = base / "bin"
        self.bins.mkdir()
        steam = base / "Steam with spaces"
        proton = steam / "compatibilitytools.d/GE/proton"
        proton.parent.mkdir(parents=True)
        self._tool(proton, 'printf "%s\\n" "$@" > "$CLIENT_LOG"; exit "${CLIENT_STATUS:-0}"')
        (self.install / "deckops.json").write_text(json.dumps({"steam_root": str(steam), "ge_proton_version": "GE"}))
        prelaunch = self.install / ".venv/bin/python3"
        prelaunch.parent.mkdir(parents=True)
        self._tool(prelaunch, "printf '\\037\\n'")
        home = base / "home"
        self.state = home / ".local/share/deckops/lan"
        self.client_log = base / "client"
        self.stop_log = base / "stop"
        self.env = dict(os.environ, HOME=str(home), PATH=f"{self.bins}:{os.environ['PATH']}",
                        ACTIVE=str(base / "active"), LISTENING=str(base / "listening"),
                        CLIENT_LOG=str(self.client_log), STOP_LOG=str(self.stop_log))
        self._tool(self.bins / "ss", '''
[ "$SCENARIO" != inspect_failure ] || exit 2
if [ -f "$LISTENING" ]; then echo "UNCONN 0 0 127.0.0.1:$PORT 0.0.0.0:*"; fi
''')
        self._tool(self.bins / "systemd-run", '''
[ "$SCENARIO" != start_failure ] || exit 1
[ "$SCENARIO" = unit_failure ] || touch "$ACTIVE"
[ "$SCENARIO" = no_listener ] || touch "$LISTENING"
''')
        self._tool(self.bins / "systemctl", '''
case $2 in
  is-active) [ -f "$ACTIVE" ] ;;
  stop) printf '%s\\n' "$3" >> "$STOP_LOG"; rm -f "$ACTIVE" "$LISTENING" ;;
esac
''')
        self._tool(self.bins / "sleep", 'exit 0')
        timeout = shutil.which("timeout")
        self._tool(self.bins / "timeout", f'''
if [ "$1" = 1 ] && [ "$SCENARIO" = lost_unit ]; then rm -f "$ACTIVE"; exit 1; fi
exec "{timeout}" "$@"
''')

    def _tool(self, path, body):
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def _run(self, scenario, *, mode="t6mp", port=28960, hosted=True, client_status=0, assert_clean=True):
        mode_dir = self.state / mode
        (mode_dir / "client").mkdir(parents=True)
        if hosted:
            (mode_dir / "server").mkdir()
        command = ["bash", str(self.script), mode, "game", "+name", "Player"]
        if hosted:
            command += [str(port), "server"]
        proc = subprocess.run(command, env=dict(self.env, SCENARIO=scenario, PORT=str(port),
                                                 CLIENT_STATUS=str(client_status)), timeout=15)
        if assert_clean:
            self.assertFalse((mode_dir / "server.unit").exists())
            self.assertFalse(list((mode_dir / ".sessions").glob("*")))
        return proc.returncode, (self.install / "logs" / f"lan_{mode}.log").read_text()

    def _serve(self, replies):
        """Return a loopback UDP port and record every query to it."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(.1)
        finished = threading.Event()
        queries = []

        def reply():
            while not finished.is_set():
                try:
                    request, peer = sock.recvfrom(256)
                except TimeoutError:
                    continue
                queries.append(request)
                sock.sendto(replies[min(len(queries), len(replies)) - 1], peer)

        worker = threading.Thread(target=reply, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 1)
        self.addCleanup(finished.set)
        return sock.getsockname()[1], queries

    def test_status_requires_protocol_reply_and_nonempty_map(self):
        port, queries = self._serve([b"random junk", b"\xff\xff\xff\xffstatusResponse\n\\mapname\\",
                                     b"\xff\xff\xff\xffstatusResponse\n\\mapname\\mp_raid\n"])
        status, log = self._run("ready", port=port)
        self.assertEqual(status, 0, log)
        self.assertIn("map up after 3 tries", log)
        self.assertEqual(queries, [b"\xff\xff\xff\xffgetstatus"] * 3)
        self.assertIn(f"+connect\n127.0.0.1:{port}", self.client_log.read_text())
        self.assertEqual(len(self.stop_log.read_text().splitlines()), 1)

    def test_mw3_uses_info(self):
        port, queries = self._serve([b"\xff\xff\xff\xffinfoResponse\n\\mapname\\mp_dome"])
        status, log = self._run("ready", mode="iw5mp", port=port)
        self.assertEqual(status, 0, log)
        self.assertEqual(queries, [b"\xff\xff\xff\xffgetinfo"])

    def test_listener_without_valid_map_never_launches_client(self):
        port, queries = self._serve([b"\xff\xff\xff\xff"])
        status, log = self._run("map_failure", port=port)
        self.assertEqual(status, 1, log)
        self.assertIn("did not report a ready map", log)
        self.assertNotIn("map up", log)
        self.assertFalse(self.client_log.exists())
        self.assertEqual(len(queries), 60)
        self.assertTrue(self.stop_log.exists())

    def test_active_unit_without_listener_has_different_diagnostic(self):
        status, log = self._run("no_listener")
        self.assertEqual(status, 1, log)
        self.assertIn("did not listen on UDP port", log)
        self.assertFalse(self.client_log.exists())
        self.assertTrue(self.stop_log.exists())

    def test_missing_ss_is_a_listener_inspection_error(self):
        status, log = self._run("inspect_failure")
        self.assertEqual(status, 1, log)
        self.assertIn("Could not inspect the LAN server UDP listener", log)
        self.assertFalse(self.client_log.exists())
        self.assertFalse(self.stop_log.exists())

    def test_unit_exit_before_listener_is_reported_immediately(self):
        status, log = self._run("unit_failure")
        self.assertEqual(status, 1, log)
        self.assertIn("is not active (waiting for UDP listener)", log)
        self.assertNotIn("map up", log)
        self.assertFalse(self.client_log.exists())

    def test_unit_exit_after_listener_is_not_a_map_timeout(self):
        status, log = self._run("lost_unit")
        self.assertEqual(status, 1, log)
        self.assertIn("is not active (waiting for map readiness)", log)
        self.assertNotIn("map up", log)
        self.assertFalse(self.client_log.exists())
        self.assertTrue(self.stop_log.exists())

    def test_client_only_does_not_need_listener_or_unit(self):
        status, log = self._run("inspect_failure", mode="t6zm", hosted=False, client_status=4)
        self.assertEqual(status, 4, log)
        self.assertIn("-lan\n+name\nPlayer", self.client_log.read_text())
        self.assertNotIn("+connect", self.client_log.read_text())
        self.assertFalse(self.stop_log.exists())

    def test_symlinked_sessions_directory_is_refused_without_deleting_target_files(self):
        mode_dir = self.state / "t6mp"
        mode_dir.mkdir(parents=True)
        external = self.install.parent / "unrelated"
        external.mkdir()
        sentinel = external / "999999-stale"
        sentinel.write_text("keep")
        (mode_dir / ".sessions").symlink_to(external, target_is_directory=True)

        status, log = self._run("symlink_sessions", assert_clean=False)
        self.assertEqual(status, 1, log)
        self.assertIn("Refusing redirected LAN server state", log)
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertTrue((mode_dir / ".sessions").is_symlink())
