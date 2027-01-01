"""Validate and apply DeckOps updates without leaving a half-updated install.

Only the standard library is used: the desktop launcher needs this before the
app's virtual environment is available. A journal and backups in .update let
a later launch undo an interrupted update before running any updated modules.
"""

from contextlib import contextmanager
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile


_SHA = re.compile(r"[0-9a-f]{40}\Z")
# Older installs may still contain the downloaded MP3; don't treat it as an app file.
_PROTECTED = {"deckops.json", "VERSION", "assets/music/background.mp3"}
_JOURNAL = "transaction.json"
# Resource bounds for an update archive. The Git tree still supplies every
# path, mode and hash; these caps limit what a corrupt or hostile archive can
# make the extractor write or inflate.
_MAX_ARCHIVE_FILES = 5000
_MAX_ARCHIVE_BYTES = 2 * 1024 ** 3


@contextmanager
def update_lock(install_dir):
    """Prevent another launcher or app instance from touching the update area.

    Linux's flock and the desktop launcher's flock use the same lock file.
    On Windows this is only used by local tests, never by a DeckOps install.
    """
    path = Path(install_dir) / ".deckops_update.lock"
    try:
        stream = open(path, "a+")
    except PermissionError:
        # A lock file left root-owned (a `sudo` run): flock works on a read-only
        # descriptor too, as in launcher.sh. Other errors are the caller's to handle.
        stream = open(path, "r")
    with stream:
        if os.name == "posix":
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "posix":
                fcntl.flock(stream, fcntl.LOCK_UN)


INSTANCE_LOCK = ".deckops_instance.lock"


def instance_lock(install_dir, wait=2.0):
    """Hold the "DeckOps is open" lock for the life of this process.

    Returns the open file that holds it: keep a reference, the lock lasts as
    long as the file stays open (it is closed on exec, so a relaunch through
    os.execv lets go and the new image takes it again). Returns None where
    locking is unavailable (Windows, a lock file that can't be opened, a
    filesystem without flock): DeckOps then opens as it did before the lock.
    Raises BlockingIOError if another DeckOps still holds it after `wait`
    seconds; the short wait covers an old image that is still letting go.
    launcher.sh tests the same file with `flock -n`.
    """
    if os.name != "posix":
        return None
    import fcntl
    import time
    path = Path(install_dir) / INSTANCE_LOCK
    try:
        stream = open(path, "a+")
    except PermissionError:
        try:
            stream = open(path, "r")
        except OSError:
            return None
    except OSError:
        return None
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return stream
        except BlockingIOError:
            if time.monotonic() >= deadline:
                stream.close()
                raise
            time.sleep(0.1)
        except OSError:
            stream.close()
            return None


def upgrade_desktop_entries(install_dir, home=None):
    """Point desktop icons made by older installers at `launcher.sh --desktop`.

    Those icons ran the venv's python directly, so a venv broken by a SteamOS
    Python update could not open or repair DeckOps. Only an Exec line that is
    exactly the old one is replaced; icons a player edited are left alone.
    Returns the paths rewritten.
    """
    install_dir = str(install_dir)
    if not os.path.isfile(os.path.join(install_dir, "launcher.sh")):
        return []
    home = home or os.path.expanduser("~")
    name = os.path.basename(install_dir.rstrip("/\\"))
    old = f"Exec={install_dir}/.venv/bin/python3 {install_dir}/src/main.py"
    new = f'Exec=bash "{install_dir}/launcher.sh" --desktop'
    changed = []
    for path in (os.path.join(home, ".local", "share", "applications", f"{name.lower()}.desktop"),
                 os.path.join(home, "Desktop", f"{name}.desktop")):
        try:
            with open(path, encoding="utf-8") as stream:
                lines = stream.read().split("\n")
        except (OSError, UnicodeDecodeError):
            continue
        if old not in lines:
            continue
        lines = [new if line == old else line for line in lines]
        tmp = None
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
            fd, tmp = tempfile.mkstemp(prefix=".deckops-desktop-", dir=os.path.dirname(path))
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write("\n".join(lines))
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        except OSError:
            # One unwritable icon (read-only home, a root-owned file) must not
            # stop the other entry from being upgraded
            continue
        finally:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        changed.append(path)
    return changed


def _protected(value):
    """Player data and the version marker: an update never writes or deletes these."""
    return value.startswith("logs/") or value in _PROTECTED


def _path(value, allow_protected=False):
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ValueError("invalid update path")
    if any(part in ("", ".", "..") for part in value.split("/")) or any(ord(c) < 32 for c in value):
        raise ValueError("unsafe update path")
    if ":" in value.split("/")[0]:
        raise ValueError("unsafe update path")
    # Replacing a lock's inode would allow two processes to hold it at once.
    if value.split("/", 1)[0] in {".update", ".deckops_update.lock", INSTANCE_LOCK}:
        raise ValueError("protected update path")
    if not allow_protected and _protected(value):
        raise ValueError("protected update path")
    return value


def compare(data):
    """Yield (M|D, path, blob SHA) from a complete GitHub comparison.

    Paths an update never touches (VERSION, deckops.json, logs, music) are
    left out: the repo tracks VERSION, and refusing the whole comparison over
    it sent every such update down the slow full-archive path. Unsafe paths
    still reject the comparison. An empty result is a valid comparison: there
    is nothing to download, only the new version to record.
    """
    files = data.get("files")
    if not isinstance(files, list) or data.get("status") not in ("ahead", "identical"):
        raise ValueError("incomplete GitHub comparison")
    # GitHub caps a comparison at 300 files; use the full archive in that case.
    if len(files) >= 300:
        raise ValueError("GitHub comparison may be truncated")
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("incomplete GitHub comparison")
        status = entry.get("status")
        path = _path(entry.get("filename"), allow_protected=True)
        if status == "removed":
            if not _protected(path):
                yield "D", path, "-"
            continue
        if status == "renamed":
            previous = _path(entry.get("previous_filename"), allow_protected=True)
            if not _protected(previous):
                yield "D", previous, "-"
        elif status not in ("added", "modified", "changed", "copied"):
            raise ValueError(f"unknown GitHub change status: {status}")
        sha = entry.get("sha", "")
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise ValueError("GitHub comparison omitted a file hash")
        if not _protected(path):
            yield "M", path, sha


def tree_paths(data):
    """Return file paths from a complete GitHub git-tree response.

    A truncated list could hide files, so it is rejected; the caller then
    leaves obsolete files alone instead of guessing.
    """
    tree = data.get("tree") if isinstance(data, dict) else None
    if not isinstance(tree, list) or data.get("truncated"):
        raise ValueError("incomplete GitHub file list")
    return [e["path"] for e in tree
            if isinstance(e, dict) and e.get("type") == "blob"
            and isinstance(e.get("path"), str) and "\n" not in e["path"]]


def valid_commit_sha(value):
    """True when value is a full lowercase Git commit SHA-1."""
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def parse_tree(data):
    """{path: (blob sha, mode, size)} from a GitHub git-tree response.

    The one validation of tree data the update check uses: a truncated
    list, a malformed hash or an unsupported file mode rejects the whole
    tree, and paths go through _path (protected paths are kept, with
    allow_protected=True, for callers to filter via _protected).
    """
    if not isinstance(data, dict) or data.get("truncated"):
        raise ValueError("GitHub's file list came back incomplete")
    out = {}
    for entry in data.get("tree") or []:
        if not isinstance(entry, dict) or entry.get("type") != "blob":
            continue
        path = _path(entry.get("path"), allow_protected=True)
        sha = entry.get("sha", "")
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise ValueError("GitHub returned an invalid file hash")
        if entry.get("mode") not in ("100644", "100755"):
            raise ValueError("GitHub returned an unsupported file mode")
        out[path] = (sha, entry["mode"], entry.get("size", 0))
    return out


# The maintainer's RSA public key for signed updates (see scripts/sign_update.py
# and SECURITY.md). None means signature checking is not turned on yet: updates
# are authenticated by GitHub over HTTPS only, as before. Once a key is embedded
# here, both the launcher and the in-app checker refuse any update whose tree
# does not carry a valid signature in update.sig at the target commit.
UPDATE_PUBLIC_KEY_PEM = None

_UPDATE_SIG_PATH = "update.sig"


def canonical_tree_bytes(tree):
    """The exact bytes a release signature covers: one "path blob-sha mode
    size" line per file, sorted by path. Protected paths (VERSION, deckops.json,
    logs/, the bundled music) and update.sig itself are excluded, so signing,
    committing the signature, and signing again converge on the same bytes."""
    lines = []
    for path in sorted(tree):
        if path == _UPDATE_SIG_PATH or _protected(path):
            continue
        sha, mode, size = tree[path]
        lines.append(f"{path} {sha} {mode} {size}\n")
    return "".join(lines).encode("utf-8")


def _der_tlv(buf, pos):
    """One DER element at pos: (tag, value start, value end)."""
    tag = buf[pos]
    length = buf[pos + 1]
    pos += 2
    if length & 0x80:
        n = length & 0x7F
        if not 1 <= n <= 4:
            raise ValueError("bad DER length")
        length = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    if pos + length > len(buf):
        raise ValueError("truncated DER")
    return tag, pos, pos + length


def _rsa_public_key(pem):
    """(n, e) from a PEM SubjectPublicKeyInfo RSA key."""
    der = base64.b64decode(
        "".join(line for line in pem.splitlines() if line and not line.startswith("-----")))
    tag, start, _ = _der_tlv(der, 0)
    if tag != 0x30:
        raise ValueError("not a public key")
    tag, _, alg_end = _der_tlv(der, start)
    tag, bs, be = _der_tlv(der, alg_end)
    if tag != 0x03 or der[bs] != 0:
        raise ValueError("bad key bit string")
    rsa = der[bs + 1:be]
    tag, s, _ = _der_tlv(rsa, 0)                 # RSAPublicKey SEQUENCE
    tag, ns, ne = _der_tlv(rsa, s)               # INTEGER n
    tag, es, ee = _der_tlv(rsa, ne)              # INTEGER e
    return int.from_bytes(rsa[ns:ne], "big"), int.from_bytes(rsa[es:ee], "big")


_SHA256_DIGESTINFO = (bytes.fromhex("3031300d060960864801650304020105000420"),
                      bytes.fromhex("302f300b0609608648016503040201" "0420"))


def _rsa_sha256_verify(pem, data, sig):
    """RSASSA-PKCS1-v1_5 / SHA-256 check in plain Python (the cod4r approach):
    the desktop launcher runs before any venv exists, so the check must not
    depend on optional packages or external tools."""
    n, e = _rsa_public_key(pem)
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    digest = hashlib.sha256(data).digest()
    for prefix in _SHA256_DIGESTINFO:
        t = prefix + digest
        expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
        if hmac.compare_digest(em, expected):
            return True
    return False


def verify_update_signature(tree, signature_b64):
    """True when this tree may be installed. With no public key embedded,
    signature checking is off and every tree passes (the pre-signing trust
    model). Once a key is embedded, a missing or invalid signature fails."""
    if UPDATE_PUBLIC_KEY_PEM is None:
        return True
    if not signature_b64:
        return False
    try:
        sig = base64.b64decode("".join(str(signature_b64).split()), validate=True)
        return _rsa_sha256_verify(UPDATE_PUBLIC_KEY_PEM, canonical_tree_bytes(tree), sig)
    except (ValueError, IndexError):
        return False


_SUBJECT_PREFIX = re.compile(
    r"^(feat|fix|refactor|perf|docs|chore|style|test|build|ci|revert|hotfix)"
    r"(\([^)]*\))?!?:\s+", re.IGNORECASE)


def whats_new_subjects(data, limit=6):
    """Plain, player-facing one-liners from a GitHub comparison, newest first:
    commit subjects with conventional-commit prefixes stripped and merge
    commits dropped, de-duplicated and capped for a small dialog."""
    commits = data.get("commits") if isinstance(data, dict) else None
    if not isinstance(commits, list):
        return []
    out, seen = [], set()
    for entry in reversed(commits):
        message = ""
        if isinstance(entry, dict):
            message = (entry.get("commit") or {}).get("message") or ""
        subject = next((ln.strip() for ln in str(message).splitlines() if ln.strip()), "")
        if not subject or subject.lower().startswith("merge "):
            continue
        subject = _SUBJECT_PREFIX.sub("", subject, count=1).strip()
        if len(subject) > 80:
            subject = subject[:79].rstrip() + "\u2026"
        key = subject.lower()
        if not subject or key in seen:
            continue
        seen.add(key)
        out.append(subject)
        if len(out) >= limit:
            break
    return out


def reset_hint(names):
    """True when an update touches src/config.py or more than three src/
    files, so the prompts suggest Reset Config afterwards. launcher.sh
    mirrors this policy in shell; keep the two in step."""
    names = list(names)
    return "src/config.py" in names or sum(n.startswith("src/") for n in names) > 3


def obsolete_files(install_dir, current_files, previous_files):
    """Files an older DeckOps shipped that the current version no longer has.

    Only paths named by the previous version's own file list qualify, so a
    file DeckOps never shipped (settings, logs, music, .venv, user data) is
    never a candidate. Protected, unsafe and symlinked paths are skipped.
    """
    keep = set(current_files)
    found = []
    for relative in dict.fromkeys(previous_files):
        if relative in keep:
            continue
        try:
            _path(relative)
            target = _file(install_dir, relative)
        except ValueError:
            continue
        if target.is_file():
            found.append(relative)
    return sorted(found)


def prune_obsolete(install_dir, stage_dir, previous_files):
    """Remove obsolete files after a plain copy-over install (install.sh).

    Refuses to run unless the staged archive looks like a real DeckOps tree,
    so a broken extraction can never delete the installation.
    """
    stage = Path(stage_dir)
    if not (stage / "src" / "main.py").is_file() or not (stage / "deckops_identity.sh").is_file():
        raise ValueError("archive is missing DeckOps files; nothing removed")
    current = [Path(base, name).relative_to(stage).as_posix()
               for base, _, names in os.walk(stage) for name in names]
    removed = []
    for relative in obsolete_files(install_dir, current, previous_files):
        try:
            _file(install_dir, relative).unlink()
            removed.append(relative)
        except OSError:
            pass
    return removed


def verify(path, sha):
    if not _SHA.fullmatch(sha):
        raise ValueError("invalid blob hash")
    h = hashlib.sha1(b"blob %d\0" % os.path.getsize(path))
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest() == sha


def _archive_tree(data):
    """The full updater supports regular Git blobs, not symlinks or submodules."""
    tree = data.get("tree") if isinstance(data, dict) else None
    if not isinstance(tree, list) or data.get("truncated") is not False:
        raise ValueError("incomplete GitHub file list")
    blobs, seen, directories = {}, set(), set()
    for entry in tree:
        rel = _path(entry["path"], allow_protected=True)
        sha, mode, kind = entry["sha"], entry["mode"], entry["type"]
        if rel in seen or not _SHA.fullmatch(sha):
            raise ValueError(f"invalid GitHub tree entry: {rel}")
        seen.add(rel)
        if kind == "tree" and mode == "040000":
            directories.add(rel)
        elif kind == "blob" and mode in ("100644", "100755"):
            size = entry.get("size")
            if size is not None and (type(size) is not int or size < 0):
                raise ValueError(f"invalid GitHub file size: {rel}")
            blobs[rel] = (sha, int(mode[-3:], 8), size)
        else:
            raise ValueError(f"unsupported GitHub tree entry: {rel}")
        directories.update(parent.as_posix() for parent in Path(rel).parents if parent != Path("."))
    if not blobs or blobs.keys() & directories:
        raise ValueError("invalid GitHub file list")
    return blobs, directories


def verify_tree(root, data):
    """Return problems in an extracted full-repo archive (empty when valid)."""
    expected, directories = _archive_tree(data)
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid archive root")
    problems = []
    for rel, (sha, _, size) in expected.items():
        target = _file(root, rel)
        if not target.is_file():
            problems.append(f"missing {rel}")
        elif (size is not None and target.stat().st_size != size) or not verify(target, sha):
            problems.append(f"changed {rel}")
    for base, dirs, names in os.walk(root):
        for name in dirs + names:
            path = Path(base, name)
            rel = path.relative_to(root).as_posix()
            if path.is_symlink() or rel not in (directories if name in dirs else expected):
                problems.append(f"unexpected {rel}")
    return problems


def extract_verified_archive(archive, root, data):
    """Extract only GitHub-listed regular files into a fresh private directory."""
    expected, directories = _archive_tree(data)
    root = Path(root)
    with zipfile.ZipFile(archive) as bundle:
        files, seen = {}, set()
        prefix = None
        members = bundle.infolist()
        if len(members) > _MAX_ARCHIVE_FILES:
            raise ValueError("update archive has too many members")
        total_bytes = 0
        # Validate every member before creating anything, including members that
        # unzip would otherwise sanitize or resolve through a symlink.
        for member in members:
            total_bytes += max(0, int(member.file_size))
            if total_bytes > _MAX_ARCHIVE_BYTES:
                raise ValueError("update archive is too large to extract safely")
            name = member.orig_filename
            directory = name.endswith("/")
            name = _path(name[:-1] if directory else name, allow_protected=True)
            top, _, rel = name.partition("/")
            if prefix is None:
                prefix = top
            kind = stat.S_IFMT(member.external_attr >> 16)
            if (top != prefix or name in seen
                    or kind not in (0, stat.S_IFDIR if directory else stat.S_IFREG)):
                raise ValueError(f"invalid archive member: {name}")
            seen.add(name)
            if directory and (not rel or rel in directories):
                continue
            if directory or rel not in expected:
                raise ValueError(f"unexpected archive member: {name}")
            _, _, size = expected[rel]
            if size is not None and size != member.file_size:
                raise ValueError(f"archive size does not match GitHub: {rel}")
            files[rel] = member
        if files.keys() != expected.keys():
            raise ValueError("archive is missing GitHub files")
        root.mkdir()
        for rel, member in files.items():
            sha, mode, _ = expected[rel]
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source, target.open("xb") as destination:
                shutil.copyfileobj(source, destination)
            if not verify(target, sha):
                raise ValueError(f"archive does not match GitHub: {rel}")
            target.chmod(mode)


def _file(root, relative):
    """Reject symlinked parents and destinations, even for removed files."""
    path = Path(root)
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError(f"update path is a symlink: {relative}")
    return path


def _sync_dir(path):
    """Persist directory entries before relying on them after a power cut."""
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sync_live_dirs(install, paths):
    # A new nested file may have created several directories. Sync children
    # before parents, all the way up to the install root (which holds VERSION).
    directories = {install}
    for path in paths:
        parent = path.parent
        while parent != install:
            if parent.is_dir():
                directories.add(parent)
            parent = parent.parent
    for directory in sorted(directories, key=lambda path: (-len(path.parts), path)):
        _sync_dir(directory)


def _retire_journal(journal, backups):
    # Do not delete rollback files until the active journal name is durably
    # gone. Keep the journal available for a retry if the directory sync fails.
    retired = journal.with_suffix(".retired")
    journal.replace(retired)
    try:
        _sync_dir(journal.parent)
    except OSError:
        retired.replace(journal)
        raise
    retired.unlink()
    shutil.rmtree(backups, ignore_errors=True)


def _durable_json(path, value):
    tmp = path.with_name(path.name + ".new")
    try:
        with open(tmp, "w", encoding="utf-8") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _replace_file(source, target):
    """Copy to the destination filesystem, then replace without a partial file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".deckops-", dir=target.parent)
    os.close(fd)
    try:
        shutil.copy2(source, name)
        mode = stat.S_IMODE(os.stat(source).st_mode)
        if target.is_file() and not mode & 0o111:
            mode = stat.S_IMODE(target.stat().st_mode)
        elif not target.exists() and target.suffix == ".sh":
            mode |= 0o111
        os.chmod(name, mode)
        if os.name == "posix":
            with open(name, "rb") as stream:
                os.fsync(stream.fileno())
        os.replace(name, target)
    finally:
        if os.path.exists(name):
            os.remove(name)


def _changes(stage, rows, full, install=None, previous=()):
    if full:
        if not (stage / "src" / "main.py").is_file() or not (stage / "deckops_identity.sh").is_file():
            raise ValueError("full update archive is missing DeckOps files")
        rows = []
        for base, dirs, files in os.walk(stage):
            if any((Path(base) / d).is_symlink() for d in dirs):
                raise ValueError("symlinked directory in update archive")
            for name in files:
                path = Path(base) / name
                relative = path.relative_to(stage).as_posix()
                if relative in _PROTECTED or relative.startswith("logs/"):
                    continue
                rows.append(("M", relative, "-"))
        # A complete archive replaces the installation: also drop files the
        # old version shipped that this one no longer has, as a partial
        # update does. These deletions are journaled like any other change.
        if install is not None and previous:
            rows.extend(("D", relative, "-") for relative in
                        obsolete_files(install, [row[1] for row in rows], previous))
    selected = {}
    for action, relative, sha in rows:
        _path(relative)
        if action not in ("M", "D") or (action == "M" and not (sha == "-" and full or _SHA.fullmatch(sha))):
            raise ValueError("invalid update instruction")
        # A rename may delete an old path and create a new one. Never let a
        # duplicate deletion override an addition to the same path.
        if action == "M" or relative not in selected:
            selected[relative] = (action, sha)
    if not selected and full:
        raise ValueError("update contains no files")
    for relative, (action, sha) in selected.items():
        if action == "M":
            source = _file(stage, relative)
            if not source.is_file() or (sha != "-" and not verify(source, sha)):
                raise ValueError(f"update file missing or corrupt: {relative}")
            if relative.endswith(".py"):
                with open(source, "rb") as stream:
                    compile(stream.read(), relative, "exec")
            elif relative.endswith(".sh") and os.name == "posix":
                subprocess.run(["bash", "-n", str(source)], check=True, capture_output=True)
    return selected


def recover_update(install_dir):
    """Restore all old files if an update was interrupted, including VERSION."""
    install = Path(install_dir)
    journal = _file(install, f".update/{_JOURNAL}")
    if not journal.exists():
        return False
    with open(journal, encoding="utf-8") as stream:
        data = json.load(stream)
    backups = _file(install, ".update/rollback")
    targets = []
    for relative, existed in data["files"]:
        _path(relative)
        target = _file(install, relative)
        targets.append(target)
        if existed:
            source = _file(backups, relative)
            if not source.is_file():
                raise RuntimeError(f"Cannot restore {relative}; rollback copy is missing")
            _replace_file(source, target)
        elif target.is_file():
            target.unlink()
    version = _file(install, "VERSION")
    if data["version_existed"]:
        old = _file(backups, "VERSION")
        if not old.is_file():
            raise RuntimeError("Cannot restore VERSION; rollback copy is missing")
        _replace_file(old, version)
    elif version.is_file():
        version.unlink()
    _sync_live_dirs(install, [*targets, version])
    _retire_journal(journal, backups)
    return True


def apply_update(install_dir, stage_dir, remote_sha, rows=(), full=False, previous_files=()):
    """Apply staged files and version as one recoverable operation.

    On an exception restore immediately; on a hard crash, recover_update() on
    the next launch reads the journal before any new code is run.
    `previous_files` (full updates only) lists what the installed version
    shipped, so files the new version dropped can be removed.
    """
    # An installer whose API version lookup failed still needs a recoverable
    # full-archive copy. "0" marks that unpinned build for the next update check.
    if not _SHA.fullmatch(remote_sha) and not (full and remote_sha == "0"):
        raise ValueError("invalid target version")
    install, stage = Path(install_dir), Path(stage_dir)
    journal = _file(install, f".update/{_JOURNAL}")
    update = journal.parent
    if journal.exists():
        raise RuntimeError("unfinished update must be recovered before applying another")
    selected = _changes(stage, rows, full, install, previous_files)
    backups = _file(install, ".update/rollback")
    if backups.exists():
        shutil.rmtree(backups)
    backups.mkdir(parents=True)
    snapshot = []
    version = _file(install, "VERSION")
    for relative in selected:
        target = _file(install, relative)
        if target.exists() and not target.is_file():
            raise ValueError(f"update target is not a file: {relative}")
        existed = target.is_file()
        if existed:
            backup = _file(backups, relative)
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup)
            if os.name == "posix":
                with open(backup, "rb") as stream:
                    os.fsync(stream.fileno())
        snapshot.append((relative, existed))
    version_existed = version.is_file()
    if version_existed:
        shutil.copy2(version, backups / "VERSION")
        if os.name == "posix":
            with open(backups / "VERSION", "rb") as stream:
                os.fsync(stream.fileno())
    # Sync backup names before publishing the journal. From here on, any
    # interruption is recoverable, including one after VERSION is changed.
    for base, _, _ in os.walk(backups, topdown=False):
        _sync_dir(base)
    _sync_dir(update)
    _sync_dir(install)  # persist the .update directory itself
    _sync_dir(install.parent)  # a first install may have just created its root
    _durable_json(journal, {"files": snapshot, "version_existed": version_existed})
    targets = []
    try:
        for relative, (action, _) in selected.items():
            target = _file(install, relative)
            targets.append(target)
            if action == "M":
                _replace_file(_file(stage, relative), target)
            elif target.is_file():
                target.unlink()
        fd, name = tempfile.mkstemp(prefix=".deckops-version-", dir=install)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(remote_sha + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, version)
        finally:
            if os.path.exists(name):
                os.remove(name)
        _sync_live_dirs(install, [*targets, version])
    except Exception:
        recover_update(install_dir)
        raise
    _retire_journal(journal, backups)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["compare"]:
            for row in compare(json.load(sys.stdin)):
                print("\t".join(row))
        elif sys.argv[1:] == ["whatsnew"]:
            for subject in whats_new_subjects(json.load(sys.stdin)):
                print(subject)
        elif len(sys.argv) == 4 and sys.argv[1] == "verify-signature":
            with open(sys.argv[2], encoding="utf-8") as stream:
                tree = parse_tree(json.load(stream))
            with open(sys.argv[3], encoding="utf-8") as stream:
                signature = stream.read()
            if not verify_update_signature(tree, signature):
                raise ValueError("update signature does not match")
        elif len(sys.argv) == 4 and sys.argv[1] == "verify":
            if not verify(sys.argv[2], sys.argv[3]):
                raise ValueError("download does not match GitHub")
        elif len(sys.argv) == 3 and sys.argv[1] == "recover":
            recover_update(sys.argv[2])
        elif len(sys.argv) == 5 and sys.argv[1] == "prune":
            with open(sys.argv[4], encoding="utf-8") as stream:
                listed = [line.rstrip("\n") for line in stream if line.strip()]
            for path in prune_obsolete(sys.argv[2], sys.argv[3], listed):
                print(path)
        elif len(sys.argv) == 4 and sys.argv[1] == "extract-verified":
            extract_verified_archive(sys.argv[2], sys.argv[3], json.load(sys.stdin))
        elif len(sys.argv) == 3 and sys.argv[1] == "verify-tree":
            problems = verify_tree(sys.argv[2], json.load(sys.stdin))
            if problems:
                raise ValueError("archive does not match GitHub: " + ", ".join(problems[:5]))
        elif sys.argv[1:2] == ["tree"] and len(sys.argv) == 2:
            for path in tree_paths(json.load(sys.stdin)):
                print(path)
        elif len(sys.argv) in (6, 7) and sys.argv[1] == "apply":
            install_dir, staged, sha, changes = sys.argv[2:6]
            if changes == "full":
                previous = []
                if len(sys.argv) == 7 and sys.argv[6] != "none":
                    with open(sys.argv[6], encoding="utf-8") as stream:
                        previous = [line.rstrip("\n") for line in stream if line.strip()]
                apply_update(install_dir, staged, sha, full=True, previous_files=previous)
            else:
                # An empty list (nothing but VERSION or player files changed) is valid:
                # the update then only records the new version.
                with open(changes, encoding="utf-8") as stream:
                    rows = [line.rstrip("\n").split("\t") for line in stream if line.strip()]
                apply_update(install_dir, staged, sha, rows)
        else:
            raise ValueError("invalid update command")
    except (OSError, ValueError, IndexError, KeyError, TypeError, RuntimeError,
            SyntaxError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        print(f"DeckOps update check failed: {exc}", file=sys.stderr)
        sys.exit(1)
