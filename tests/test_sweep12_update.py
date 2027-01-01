"""Update integrity, crash-durability and startup handoff regressions."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import update_manifest as updates  # noqa: E402

OLD, NEW = "a" * 40, "b" * 40
LINUX_BASH = sys.platform == "linux" and bool(shutil.which("bash"))


def _write(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _tree(files):
    return {"truncated": False, "tree": [
        {"type": "blob", "path": name, "sha": _blob(data), "size": len(data), "mode": "100644"}
        for name, data in files.items()
    ]}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bundle = self.root / "archive.zip"
        self.stage = self.root / "stage"
        self.files = {"src/main.py": b"print('new')\n", "deckops_identity.sh": b"BRANCH=nightly\n"}

    def _zip(self, extras=(), files=None):
        with zipfile.ZipFile(self.bundle, "w") as bundle:
            for name, content in (self.files if files is None else files).items():
                bundle.writestr("deckops-new/" + name, content)
            for name, content in extras:
                bundle.writestr(name, content)

    def test_archive_extracts_and_verifies_pinned_blobs(self):
        self._zip()
        updates.extract_verified_archive(self.bundle, self.stage, _tree(self.files))
        self.assertEqual(updates.verify_tree(self.stage, _tree(self.files)), [])

    def test_rejects_unlisted_mixed_root_and_escaping_paths_before_extraction(self):
        for path in ("deckops-new/untracked.py", "other/", "deckops-new/../../escaped"):
            with self.subTest(path=path):
                self._zip([(path, b"")])
                with self.assertRaises(ValueError):
                    updates.extract_verified_archive(self.bundle, self.stage, _tree(self.files))
                self.assertFalse(self.stage.exists())

    def test_rejects_symlink_in_place_of_matching_regular_blob(self):
        link = zipfile.ZipInfo("deckops-new/src/main.py")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self._zip([(link, self.files["src/main.py"])], {"deckops_identity.sh": self.files["deckops_identity.sh"]})
        with self.assertRaisesRegex(ValueError, "invalid archive member"):
            updates.extract_verified_archive(self.bundle, self.stage, _tree(self.files))
        self.assertFalse(self.stage.exists())

    def test_same_size_altered_member_fails_hash_check(self):
        self._zip(files={**self.files, "src/main.py": b"print('bad')\n"})
        with self.assertRaisesRegex(ValueError, "does not match GitHub"):
            updates.extract_verified_archive(self.bundle, self.stage, _tree(self.files))

    def test_incomplete_tree_and_replacement_of_lock_inode_are_refused(self):
        self._zip()
        for data in ({**_tree(self.files), "truncated": True}, _tree({updates.INSTANCE_LOCK: b""})):
            with self.assertRaises(ValueError):
                updates.extract_verified_archive(self.bundle, self.stage, data)


class DurabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.install = self.root / "install"
        self.stage = self.root / "stage"
        self.update = self.install / ".update"
        self.journal = self.update / "transaction.json"
        self.version = _write(self.install, "VERSION", OLD.encode() + b"\n")
        self.old = _write(self.install, "obsolete/deep/old.txt", b"old")
        self.new = self.install / "created/nested/new.txt"
        _write(self.stage, "created/nested/new.txt", b"new")
        self.rows = [("D", "obsolete/deep/old.txt", "-"), ("M", "created/nested/new.txt", _blob(b"new"))]

    def _apply(self):
        updates.apply_update(self.install, self.stage, NEW, self.rows)

    def test_live_files_directories_and_version_are_synced_before_retirement(self):
        commits = []

        def sync(directory):
            if self.journal.exists():
                commits.append(Path(directory))
            if Path(directory) == self.update and self.journal.with_suffix(".retired").exists():
                for parent in (self.old.parent, self.old.parent.parent, self.new.parent,
                               self.new.parent.parent, self.install):
                    self.assertIn(parent, commits)
                self.assertLess(commits.index(self.new.parent), commits.index(self.new.parent.parent))
                self.assertEqual(self.version.read_text().strip(), NEW)
                self.assertFalse(self.old.exists())
                self.assertTrue(self.new.exists())
                self.assertTrue((self.update / "rollback/VERSION").is_file())
                commits.append("retired")

        with patch.object(updates, "_sync_dir", side_effect=sync):
            self._apply()
        self.assertIn("retired", commits)
        self.assertFalse(self.journal.exists())

    def test_failed_sync_while_rolling_back_preserves_journal_for_retry(self):
        with patch.object(updates, "_retire_journal", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self._apply()
        self.assertTrue(self.journal.is_file())

        def sync(directory):
            # Repeat recovery must sync the deleted file's parent even when
            # the file was already removed by a previous recovery attempt.
            if Path(directory) == self.new.parent:
                raise OSError("directory sync failed")

        for _ in range(2):
            with patch.object(updates, "_sync_dir", side_effect=sync):
                with self.assertRaises(OSError):
                    updates.recover_update(self.install)
            self.assertTrue(self.journal.is_file())
            self.assertTrue((self.update / "rollback/VERSION").is_file())
            self.assertFalse(self.new.exists())
        self.assertTrue(updates.recover_update(self.install))
        self.assertEqual(self.old.read_bytes(), b"old")
        self.assertEqual(self.version.read_text().strip(), OLD)

    def test_failure_syncing_journal_retirement_leaves_recoverable_snapshot(self):
        def sync(directory):
            if Path(directory) == self.update and self.journal.with_suffix(".retired").exists():
                raise OSError("journal retirement sync failed")

        with patch.object(updates, "_sync_dir", side_effect=sync):
            with self.assertRaises(OSError):
                self._apply()
        self.assertTrue(self.journal.is_file())
        self.assertTrue(updates.recover_update(self.install))
        self.assertEqual(self.old.read_bytes(), b"old")
        self.assertFalse(self.new.exists())


@unittest.skipUnless(LINUX_BASH, "requires Linux bash")
class ShellIntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.install = self.root / "installed"
        self.version = _write(self.install, "VERSION", OLD.encode() + b"\n")
        self.entry = _write(self.install, "src/main.py", b"print('old')\n")
        self.marker = self.root / "executed"
        self.verifier = (ROOT / "src/update_manifest.py").read_bytes()
        self.files = {"src/update_manifest.py": self.verifier, "src/main.py": b"print('new')\n",
                      "deckops_identity.sh": b"BRANCH=nightly\n"}
        self.evil = f"open({str(self.marker)!r}, 'w').close()\n".encode()
        self.tree = _write(self.root, "tree.json", json.dumps(_tree(self.files)).encode())
        self.raw = _write(self.root, "raw.py", self.verifier)
        self.archive = self.root / "archive.zip"

    def _run(self, which, *, pin=True, tree=True, raw=True, bad_archive=False):
        with zipfile.ZipFile(self.archive, "w") as bundle:
            for path, data in self.files.items():
                bundle.writestr("deckops-new/" + path,
                                self.evil if bad_archive and path == "src/update_manifest.py" else data)
        body = (ROOT / which).read_text(encoding="utf-8")
        start = body.index("signature_enforced() {") if "signature_enforced() {" in body \
            else body.index("fetch_archive_verifier() {")
        if which == "install.sh":
            body = body[start:body.index('mkdir -p "$INSTALL_DIR"', start)]
            body += '\necho "RESULT=verified"\n'
        else:
            body = body[start:body.index("\ncheck_for_updates() {", start)]
            body += '\nstage_and_apply_update\necho "RESULT=$UPDATE_RESULT"\n'
        config = {"INSTALL_DIR": self.install, "VERSION_FILE": self.version, "UPDATE_DIR": self.install / ".update",
                  "PREVIOUS_SHA": OLD, "PREVIOUS_FILES": "none", "LOCAL_SHA": "0", "REMOTE_SHA": NEW,
                  "GITHUB_USER": "fixture", "GITHUB_REPO": "fixture", "PIN_OK": int(pin),
                  "TREE_OK": int(tree), "RAW_OK": int(raw), "TREE": self.tree, "RAW": self.raw, "ZIP": self.archive}
        variables = "\n".join(f"{name}={shlex.quote(str(value))}" for name, value in config.items())
        stubs = r'''
info() { :; }
success() { :; }
die() { echo "$1" >&2; exit 1; }
deckops_running() { return 1; }
recover_interrupted_update() { return 0; }
curl() {
    local url out
    while [ "$#" -gt 0 ]; do
        case "$1" in
            https://*) url="$1" ;;
            -o) shift; out="$1" ;;
        esac
        shift
    done
    case "$url" in
        */commits/main) [ "$PIN_OK" = 1 ] && printf '{"sha":"%s"}\n' "$REMOTE_SHA" ;;
        */git/trees/"$REMOTE_SHA"\?recursive=1) [ "$TREE_OK" = 1 ] && cp "$TREE" "$out" ;;
        */"$REMOTE_SHA"/src/update_manifest.py) [ "$RAW_OK" = 1 ] && cp "$RAW" "$out" ;;
        */archive/"$REMOTE_SHA".zip) cp "$ZIP" "$out" ;;
        *) return 22 ;;
    esac
}
'''
        return subprocess.run(["bash", "-c", variables + "\n" + stubs + body], check=False,
                              capture_output=True, timeout=30, text=True)

    def test_installer_rejects_unpinned_or_unverifiable_bootstrap(self):
        for options in ({"pin": False}, {"tree": False}, {"raw": False}, {"bad_archive": True}):
            with self.subTest(options=options):
                result = self._run("install.sh", **options)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse(self.marker.exists())
                self.assertEqual(self.version.read_text().strip(), OLD)
        self.assertIn("RESULT=verified", self._run("install.sh").stdout)

    def test_shell_paths_check_independent_verifier_bytes_before_execution(self):
        self.raw.write_bytes(self.evil)
        for which in ("install.sh", "launcher.sh"):
            with self.subTest(which=which):
                result = self._run(which)
                self.assertIn("could not authenticate", result.stderr)
                self.assertFalse(self.marker.exists())
                self.assertEqual(self.version.read_text().strip(), OLD)

    def test_legacy_full_refresh_checks_archive_without_local_verifier(self):
        for options in ({"tree": False}, {"raw": False}, {"bad_archive": True}):
            with self.subTest(options=options):
                result = self._run("launcher.sh", **options)
                self.assertIn("RESULT=download", result.stdout, result.stderr)
                self.assertFalse(self.marker.exists())
                self.assertEqual(self.version.read_text().strip(), OLD)
                self.assertEqual(self.entry.read_bytes(), b"print('old')\n")
        result = self._run("launcher.sh")
        self.assertIn("RESULT=ok", result.stdout, result.stderr)
        self.assertEqual(self.version.read_text().strip(), NEW)
        self.assertEqual(self.entry.read_bytes(), self.files["src/main.py"])


@unittest.skipUnless(os.name == "posix", "requires flock")
class StartupHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.install = Path(tmp.name)
        self.main = _write(self.install, "src/main.py", (ROOT / "src/main.py").read_bytes())
        self.helper = _write(self.install, "src/update_manifest.py", (ROOT / "src/update_manifest.py").read_bytes())
        self.version = _write(self.install, "VERSION", OLD.encode() + b"\n")
        _write(self.install, "src/log.py", b"def setup_logging(): pass\ndef get_logger(name): pass\n")
        _write(self.install, "src/crash.py", b"def install(): pass\n")
        # Make this a regular package so it takes precedence over an unrelated
        # PyQt6 installed in the test runner's site-packages. A namespace-only
        # stub loses to that regular package and can make the startup fixture
        # unexpectedly load native Qt libraries.
        _write(self.install, "src/PyQt6/__init__.py", b"")
        _write(self.install, "src/PyQt6/QtWidgets.py", b"")
        _write(self.install, "src/ui_qt.py", b"def run(): print('app opened')\n")

    def _run(self):
        return subprocess.run([sys.executable, str(self.main)], capture_output=True, text=True, timeout=15,
                              env={**os.environ, "HOME": str(self.install), "PATH": ""})

    def test_recovery_runs_while_both_locks_are_held(self):
        with self.helper.open("ab") as stream:
            stream.write(b'''
_original_recover = recover_update
def recover_update(install_dir):
    import fcntl
    for name in (".deckops_update.lock", INSTANCE_LOCK):
        with open(Path(install_dir) / name, "a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            raise AssertionError(f"startup did not hold {name}")
    return _original_recover(install_dir)
''')
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("app opened", result.stdout)

    def test_recovery_does_not_run_beneath_an_open_app(self):
        journal = _write(self.install, ".update/transaction.json", b'{"files": [], "version_existed": false}')
        with updates.instance_lock(self.install):
            result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already open", result.stderr)
        self.assertTrue(journal.exists())
        self.assertTrue(self.version.exists())


class SharedUpdateHelpersTests(unittest.TestCase):
    """parse_tree/reset_hint/valid_commit_sha: the one validation the
    launcher-side manifest code and ui_manage's update check share."""

    def test_valid_commit_sha(self):
        self.assertTrue(updates.valid_commit_sha("a" * 40))
        self.assertTrue(updates.valid_commit_sha("0123456789abcdef" * 2 + "01234567"))
        for bad in ("A" * 40, "g" * 40, "a" * 39, "a" * 41, "", None, 42):
            self.assertFalse(updates.valid_commit_sha(bad), bad)

    def test_parse_tree_keeps_protected_and_skips_non_blobs(self):
        data = {"tree": [
            {"path": "src/main.py", "type": "blob", "sha": "a" * 40, "mode": "100644", "size": 5},
            {"path": "VERSION", "type": "blob", "sha": "b" * 40, "mode": "100644"},
            {"path": "src", "type": "tree", "sha": "c" * 40, "mode": "040000"},
        ]}
        out = updates.parse_tree(data)
        self.assertEqual(out["src/main.py"], ("a" * 40, "100644", 5))
        self.assertEqual(out["VERSION"], ("b" * 40, "100644", 0))
        self.assertNotIn("src", out)

    def test_parse_tree_rejects_bad_data(self):
        def one(**entry):
            base = {"path": "src/main.py", "type": "blob", "sha": "a" * 40, "mode": "100644"}
            base.update(entry)
            return {"tree": [base]}

        with self.assertRaises(ValueError):
            updates.parse_tree({"truncated": True, "tree": []})
        with self.assertRaises(ValueError):
            updates.parse_tree(one(sha="not-hex"))
        with self.assertRaises(ValueError):
            updates.parse_tree(one(mode="120000"))
        with self.assertRaises(ValueError):
            updates.parse_tree(one(path="../escape.py"))
        with self.assertRaises(ValueError):
            updates.parse_tree(None)

    def test_reset_hint_policy(self):
        self.assertTrue(updates.reset_hint({"src/config.py"}))
        self.assertTrue(updates.reset_hint({"src/a.py": 1, "src/b.py": 2, "src/c.py": 3, "src/d.py": 4}))
        self.assertFalse(updates.reset_hint({"src/a.py", "src/b.py", "src/c.py"}))
        self.assertFalse(updates.reset_hint({"README.md", "install.sh"}))
        self.assertFalse(updates.reset_hint(set()))
