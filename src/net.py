"""
net.py — DeckOps shared network utilities

Provides a reusable download-with-retry helper used by mod client
installers (cod4x, iw3sp, iw4x). Centralises the browser
UA string and retry/backoff logic so changes propagate everywhere.
"""

import hashlib
import json
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar

from log import get_logger

_log = get_logger(__name__)
_ORIGINAL_URLOPEN = urllib.request.urlopen


class DownloadRefused(IOError):
    """A download target or redirect was refused and must not be retried."""


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect before urllib sends a request to a plaintext URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl or "")
        if parts.scheme != "https" or not parts.hostname:
            raise DownloadRefused(f"refusing download redirect away from HTTPS: {newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_HTTPS_OPENER = urllib.request.build_opener(_HttpsOnlyRedirectHandler())



BROWSER_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0.0.0 Safari/537.36",
    "Accept": "*/*",
}


class DownloadError(RuntimeError):
    """
    Raised when a download fails after all retries.

    Carries the URL, destination path, and a human-readable label so the
    UI can offer a manual-download fallback dialog with a clickable link
    and a target folder for the user to place the file in.

    Attributes:
        url       -- the URL that failed to download
        dest      -- the local file path the download was targeting
        label     -- human-readable name (e.g. "Plutonium bootstrapper")
    """
    def __init__(self, url: str, dest: str, label: str, cause: Exception):
        self.url   = url
        self.dest  = dest
        self.label = label
        self.cause = cause
        super().__init__(
            f"{label} download failed after retries: {cause}"
        )


CHUNK      = 1024 * 1024
UPDATE_HZ  = 4          # cap on progress callbacks per second


def _fmt_size(n: int) -> str:
    if n >= 1 << 30: return f"{n / (1 << 30):.1f} GB"
    if n >= 100 << 20: return f"{n / (1 << 20):.0f} MB"
    if n >= 1 << 20: return f"{n / (1 << 20):.1f} MB"
    if n >= 1 << 10: return f"{n / (1 << 10):.0f} KB"
    return f"{n} B"


def _fmt_rate(bps: float) -> str:
    if bps >= 1 << 20: return f"{bps / (1 << 20):.1f} MB/s"
    if bps >= 1 << 10: return f"{bps / (1 << 10):.0f} KB/s"
    return f"{bps:.0f} B/s"


def _detail(label: str, done: int, total: int, rate: float) -> str:
    size = f"{_fmt_size(done)} / {_fmt_size(total)}" if total else _fmt_size(done)
    out = f"{label or 'Downloading'}  {size}"
    return f"{out}  ·  {_fmt_rate(rate)}" if rate else out


class DownloadCancelled(Exception):
    """The caller asked to stop a download before it completed."""


class DownloadDeadline(IOError):
    """A network operation exceeded its absolute deadline."""


class DownloadStalled(DownloadDeadline):
    """No bytes arrived for longer than the stall allowance."""


class NetworkOperation:
    """Operation-wide cancellation/deadline with a separate stall clock per transfer."""

    def __init__(self, cancel_event=None, total_seconds=None, stall_seconds=90):
        self.event = cancel_event or threading.Event()
        self.deadline = (time.monotonic() + total_seconds) if total_seconds is not None else None
        self.stall_seconds = stall_seconds
        self.last_progress = time.monotonic()
        self._lock = threading.Lock()

    def for_transfer(self):
        # A user prompt, subprocess, or another transfer may take longer than
        # the stall allowance. Only time spent on this transfer counts here.
        transfer = NetworkOperation(cancel_event=self.event, stall_seconds=self.stall_seconds)
        transfer.deadline = self.deadline
        return transfer

    def cancel(self):
        self.event.set()

    def is_cancelled(self) -> bool:
        return self.event.is_set()

    def touch(self):
        with self._lock:
            self.last_progress = time.monotonic()

    def remaining(self):
        if self.deadline is None:
            return None
        return self.deadline - time.monotonic()

    def stall_remaining(self):
        if not self.stall_seconds:
            return None
        with self._lock:
            return self.last_progress + self.stall_seconds - time.monotonic()

    def check(self, include_stall: bool = True):
        if self.is_cancelled():
            raise DownloadCancelled("Download cancelled")
        rem = self.remaining()
        if rem is not None and rem <= 0:
            raise DownloadDeadline("Download deadline exceeded")
        # Non-network work (user prompts, subprocesses) must honor cancellation
        # and the overall deadline, but its time is not "no data received" on a
        # transfer. Those callers pass include_stall=False.
        if include_stall and self.stall_seconds:
            with self._lock:
                silent = time.monotonic() - self.last_progress
            if silent > self.stall_seconds:
                raise DownloadStalled(
                    f"Download stalled: no data for {int(silent)} seconds")


_operation_token = ContextVar("network_operation", default=None)


def current_operation_token():
    """The active install/update token, or None outside a managed operation."""
    return _operation_token.get()


@contextmanager
def network_operation(token: NetworkOperation):
    """Make every nested net.download obey this token unless it has its own."""
    token_obj = _operation_token.set(token)
    try:
        yield token
    finally:
        _operation_token.reset(token_obj)


def _resolve_host(host: str, port: int, timeout: float, token=None):
    """Bound getaddrinfo: socket timeouts do not cover DNS resolution."""
    if token is not None:
        token.check()
    if timeout <= 0:
        raise DownloadDeadline("DNS lookup deadline exceeded")
    result = {}

    def lookup():
        try:
            result["ok"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as ex:
            result["error"] = ex

    t = threading.Thread(target=lookup, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise DownloadDeadline(f"DNS lookup timed out for {host}")
    if "error" in result:
        raise result["error"]
    return result.get("ok")


def _download_cancel_requested(cancel, token) -> bool:
    if token is not None:
        token.check()
    if cancel is None:
        return False
    try:
        if hasattr(cancel, "is_set"):
            return bool(cancel.is_set())
        if hasattr(cancel, "is_cancelled"):
            return bool(cancel.is_cancelled())
        if callable(cancel):
            return bool(cancel())
    except Exception:
        return False
    return False


def download(url: str, dest: str, on_progress=None, label: str = "",
             timeout: int = 60, headers: dict = None, digest: str = None,
             tries: int = 3, cancel=None, token: NetworkOperation = None):
    """
    Download a URL to a local file with resume, progress and retry.

    Writes to <dest>.part and renames on success, so a failed attempt
    leaves a partial file that the next attempt resumes from with a
    Range request. The part file is kept on failure deliberately, which
    is what makes a retry cheap on the multi-gigabyte downloads.
    <dest>.part.meta keeps the server's ETag / Last-Modified so a resume
    is only appended to when the file on the server is still the same.

    Progress is reported as on_progress(percent, message) where message
    is the label with transferred size and rate appended, e.g.
    "AlterWare launcher  412 MB / 1.2 GB  ·  8.4 MB/s". Callbacks are
    capped at UPDATE_HZ per second.

    url         — remote URL to fetch
    dest        — local file path to write
    on_progress — optional callback(percent: int, status: str)
    label       — human-readable name shown in progress messages
    timeout     — socket timeout in seconds (default 60)
    headers     — request headers, default BROWSER_UA
    digest      — optional "algo:hex" (e.g. GitHub's "sha256:..."; "gitblob:<sha>"
                  is a git object id); a mismatch discards the part file and
                  counts as a failed try
    tries       — attempts before giving up (1 for quick checks that must
                  not hold anything up, e.g. before a game launch)
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("downloads must use an explicit https:// URL")
    if token is None:
        token = _operation_token.get()
    if token is not None:
        token = token.for_transfer()
        token.check()
    if not digest:
        _log.debug("downloading %s with no digest to check", url)
    else:
        # A digest that can never verify (no "algo:", unknown algorithm) used to
        # surface only after the whole file was fetched, on every retry.
        _validate_digest(digest)
    part = dest + ".part"
    for _tmp in (part, part + ".meta"):
        if os.path.islink(_tmp):
            raise IOError(f"refusing to follow symlinked download file: {_tmp}")
    # The server's version of the file (ETag / Last-Modified) the .part was
    # started from. A resume sends it as If-Range, so a file that changed on
    # the server since ("latest" URLs) comes back whole instead of its tail
    # being appended to the old start. A .part that can't be checked this way
    # (no validator, no digest) isn't resumed: without a digest nothing would
    # catch the spliced result.
    meta = part + ".meta"
    attempt = 0
    restarted = False
    while attempt < tries:
        if _download_cancel_requested(cancel, token):
            raise DownloadCancelled("Download cancelled")
        resume = 0
        validator = _read_validator(meta)
        if os.path.exists(part):
            if validator or digest:
                try:
                    resume = os.path.getsize(part)
                except OSError:
                    resume = 0
            else:
                _discard(part, meta)
        try:
            hdrs = dict(headers or BROWSER_UA)
            if resume:
                hdrs["Range"] = f"bytes={resume}-"
                if validator:
                    hdrs["If-Range"] = validator
            req = urllib.request.Request(url, headers=hdrs)
            # Bound DNS before urlopen; the socket timeout does not cover it.
            dns_limit = min(float(timeout or 10), 10.0)
            if token is not None:
                rem = token.remaining()
                if rem is not None:
                    dns_limit = min(dns_limit, max(0.05, rem))
                stall = token.stall_remaining()
                if stall is not None:
                    dns_limit = min(dns_limit, max(0.05, stall))
                token.touch()
            port = parts.port or (443 if parts.scheme == "https" else 80)
            # urllib does its own resolution; preflight it with a bounded timeout
            # unless a test has replaced urlopen with an in-memory response.
            if urllib.request.urlopen is _ORIGINAL_URLOPEN:
                _resolve_host(parts.hostname, port, dns_limit, token)
            sock_timeout = timeout
            if token is not None:
                for limit in (token.remaining(), token.stall_remaining()):
                    if limit is not None:
                        sock_timeout = min(sock_timeout, max(0.1, limit))
            try:
                if urllib.request.urlopen is _ORIGINAL_URLOPEN:
                    # Use the opener with a redirect policy that rejects an
                    # https -> http hop before the second request is sent.
                    r = _HTTPS_OPENER.open(req, timeout=sock_timeout)
                else:
                    r = urllib.request.urlopen(req, timeout=sock_timeout)
            except urllib.error.HTTPError as ex:
                # 416: the .part is already as long as (or longer than) the
                # file -- a finished download that wasn't renamed, or a stale
                # one. Every retry used to fail the same way for good. Start
                # over once, without using up an attempt.
                if ex.code == 416 and resume and not restarted:
                    _log.debug("range not satisfiable for %s, restarting download", url)
                    _discard(part, meta)
                    restarted = True
                    continue
                raise
            with r:
                final_url = getattr(r, "geturl", None)
                final_url = final_url() if callable(final_url) else url
                if urllib.parse.urlsplit(final_url or url).scheme != "https":
                    raise DownloadRefused("refusing download redirected away from HTTPS")
                # 206 means the range was honored. Anything else (including
                # a plain 200) means the server sent the whole file, so the
                # part file has to be discarded rather than appended to.
                status = getattr(r, "status", None) or getattr(r, "code", None)
                if resume and status != 206:
                    resume = 0
                length = int(r.headers.get("Content-Length", 0) or 0)
                if status == 206:
                    # A partial response must match the requested offset and
                    # cover the rest of the object, not splice unrelated bytes.
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",
                                         r.headers.get("Content-Range") or "")
                    if not resume or not match or int(match[1]) != resume or \
                            int(match[2]) < resume or int(match[2]) + 1 != int(match[3]) or \
                            (length and length != int(match[2]) - resume + 1):
                        _discard(part, meta)
                        raise IOError("invalid Content-Range in partial download")
                    length = int(match[3]) - resume
                if not resume:
                    _write_validator(meta, r.headers)
                total  = resume + length if length else 0
                if total:
                    remaining = max(0, total - resume)
                    target_dir = os.path.dirname(os.path.abspath(dest)) or "."
                    try:
                        free = shutil.disk_usage(target_dir).free
                    except OSError:
                        free = None
                    if free is not None and remaining + 64 * 1024 * 1024 > free:
                        _discard(part, meta)
                        raise IOError(
                            f"Not enough free disk space for {label or os.path.basename(dest)}. "
                            f"Needs {_fmt_size(remaining)} plus working room; "
                            f"{_fmt_size(free)} is free.")
                done   = resume
                t0     = time.monotonic()
                last   = 0.0
                with _open_no_follow(part, append=bool(resume)) as f:
                    while True:
                        if _download_cancel_requested(cancel, token):
                            raise DownloadCancelled("Download cancelled")
                        if token is not None:
                            # Tighten the live socket timeout as the deadline nears.
                            limit = token.remaining()
                            stall = token.stall_remaining()
                            for candidate in (limit, stall):
                                if candidate is not None:
                                    limit = candidate if limit is None else min(limit, candidate)
                            sock = getattr(getattr(getattr(r, "fp", None), "raw", None), "_sock", None)
                            if sock is not None and limit is not None:
                                try:
                                    sock.settimeout(max(0.1, limit))
                                except OSError:
                                    pass
                        chunk = r.read(CHUNK)
                        if token is not None:
                            token.check()
                        if not chunk:
                            break
                        if token is not None:
                            token.touch()
                        f.write(chunk)
                        done += len(chunk)
                        now = time.monotonic()
                        if on_progress and now - last >= 1.0 / UPDATE_HZ:
                            last = now
                            rate = (done - resume) / max(now - t0, 0.001)
                            on_progress(int(done / total * 100) if total else 0,
                                        _detail(label, done, total, rate))
            # A stream that ends early used to look like success and get
            # renamed into place. Force a retry, which now resumes.
            if total and done < total:
                raise IOError(f"incomplete download: {done} of {total} bytes")
            if digest:
                _check_digest(part, digest)
            os.replace(part, dest)
            _discard(meta)
            if on_progress:
                on_progress(100, _detail(label, done, total or done, 0))
            return
        except (DownloadCancelled, DownloadDeadline, DownloadRefused):
            raise
        except Exception:
            if not os.path.exists(part):
                _discard(meta)          # digest mismatch removed the part
            attempt += 1
            if attempt >= tries:
                raise
            _log.debug("download retry %d for %s", attempt, url)
            time.sleep(2 ** (attempt - 1))


def sweep_stale_temp_dirs(max_age_hours: int = 24) -> int:
    """Best-effort removal of old DeckOps temp directories left by a crash.

    Only directories we created and that have not been touched for a day are
    removed. Live installs and resumable .part files are never touched here.
    """
    removed = 0
    cutoff = time.time() - max_age_hours * 3600
    root = tempfile.gettempdir()
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    for name in names:
        if not name.startswith(("deckops_ge_", "deckops_cod4x_", ".deckops_ge_", ".deckops_cod4x_")):
            continue
        path = os.path.join(root, name)
        try:
            if os.path.islink(path) or not os.path.isdir(path):
                continue
            if os.stat(path).st_mtime >= cutoff:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        except OSError:
            continue
    return removed


def safe_manifest_path(root: str, relative: str) -> str:
    """Resolve an untrusted remote path without escaping or following install symlinks.

    Manifest and archive paths use forward slashes on every platform. Reject
    ambiguous separators, drive names, empty/dot components and symlinks in
    existing parents (including an existing destination symlink).
    """
    if not isinstance(relative, str) or not relative or "\x00" in relative or "\\" in relative or ":" in relative or \
            relative.startswith("/") or any(p in ("", ".", "..") for p in relative.split("/")):
        raise ValueError(f"unsafe remote path: {relative!r}")
    current = os.path.abspath(root)
    for part in relative.split("/"):
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise ValueError(f"symlink in remote path: {relative!r}")
    if os.path.commonpath((os.path.realpath(root), os.path.realpath(current))) != os.path.realpath(root):
        raise ValueError(f"remote path escapes install: {relative!r}")
    return current


ROLLBACK_PREFIX = ".deckops_rollback_"
ROLLBACK_KEEP_MARKER = "DECKOPS_KEEP"
# A rollback folder younger than this may belong to a commit still running in
# another process, so the sweep leaves it for a later run
ROLLBACK_STALE_AGE = 15 * 60


def _sweep_stale_rollbacks(install_dir: str):
    """Remove rollback folders left by a commit that was killed mid-way.

    The finally below never runs when the process dies (prelaunch timeout,
    power button), so each such kill used to leave a backup folder in the game
    directory for good. Folders marked as kept after a failed rollback hold the
    user's only originals and are never touched.
    """
    try:
        names = os.listdir(install_dir)
    except OSError:
        return
    now = time.time()
    for name in names:
        if not name.startswith(ROLLBACK_PREFIX):
            continue
        path = os.path.join(install_dir, name)
        try:
            if os.path.islink(path) or not os.path.isdir(path):
                continue
            if os.path.lexists(os.path.join(path, ROLLBACK_KEEP_MARKER)):
                continue
            if now - os.path.getmtime(path) < ROLLBACK_STALE_AGE:
                continue
            shutil.rmtree(path)
            _log.info("removed stale update backup %s", path)
        except OSError:
            _log.warning("could not remove stale update backup %s", path, exc_info=True)


def commit_staged_files(install_dir: str, staged_dir: str, files, remove=()):
    """Replace a set of staged files, restoring originals on a failed commit.

    Both directories should be on the game filesystem. This handles ordinary
    download/extraction/commit failures, not power loss during the commit.
    """
    files = list(dict.fromkeys(files))
    remove = list(dict.fromkeys(remove))
    writes = [(safe_manifest_path(staged_dir, rel), safe_manifest_path(install_dir, rel))
              for rel in files]
    targets = {rel: safe_manifest_path(install_dir, rel) for rel in files + remove}
    for source, _ in writes:
        if not os.path.isfile(source):
            raise ValueError(f"missing staged file: {source}")
    _sweep_stale_rollbacks(install_dir)
    backup_dir = tempfile.mkdtemp(prefix=ROLLBACK_PREFIX, dir=install_dir)
    backups = {}
    changed = []
    keep_backups = False
    try:
        # A backup failure must occur before any installed file is modified.
        for rel, target in targets.items():
            if os.path.lexists(target):
                if not os.path.isfile(target):
                    raise ValueError(f"not a regular installed file: {target}")
                backup = safe_manifest_path(backup_dir, rel)
                os.makedirs(os.path.dirname(backup), exist_ok=True)
                # A hard link keeps the old file's data without a second copy
                # (replacing a target only swaps its directory entry, so the link
                # still holds the old contents): a multi-GB set such as the iw4x
                # DLC needed the same space again on a small SD card. Filesystems
                # without hard links (exFAT) fall back to a copy.
                try:
                    os.link(target, backup)
                except OSError:
                    shutil.copy2(target, backup)
                backups[rel] = backup
        try:
            for rel in remove:
                if os.path.lexists(targets[rel]):
                    changed.append(rel)
                    os.remove(targets[rel])
            for rel, (source, target) in zip(files, writes, strict=True):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                changed.append(rel)
                os.replace(source, target)
        except Exception:
            restore_error = None
            for rel in reversed(dict.fromkeys(changed)):
                try:
                    if rel in backups:
                        # Still the very file the backup links to: it was never replaced
                        if os.path.lexists(targets[rel]) and os.path.samefile(backups[rel], targets[rel]):
                            continue
                        shutil.copy2(backups[rel], targets[rel])
                    elif os.path.lexists(targets[rel]):
                        os.remove(targets[rel])
                except OSError as ex:
                    restore_error = ex
            if restore_error:
                keep_backups = True
                # Marks the folder as deliberately kept so the stale-folder
                # sweep at the next commit leaves the user's originals alone
                try:
                    with open(os.path.join(backup_dir, ROLLBACK_KEEP_MARKER), "w", encoding="utf-8") as f:
                        f.write("Rollback incomplete; these are the original files.\n")
                except OSError:
                    _log.warning("could not mark %s as kept", backup_dir, exc_info=True)
                raise RuntimeError(f"Rollback incomplete; originals kept in {backup_dir}") from restore_error
            raise
    finally:
        if not keep_backups:
            try:
                shutil.rmtree(backup_dir)
            except OSError:
                _log.warning("could not clean up update backup %s", backup_dir, exc_info=True)


def _discard(*paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def _read_validator(meta: str):
    """The If-Range value saved for a .part, or None."""
    try:
        with open(meta, encoding="utf-8") as f:
            return (json.load(f) or {}).get("if_range") or None
    except (OSError, ValueError, AttributeError):
        return None


def _open_no_follow(path: str, append: bool = False):
    """Open a download scratch file without following a planted symlink."""
    if os.path.islink(path):
        raise OSError(f"refusing to follow symlinked download file: {path}")
    flags = os.O_WRONLY | os.O_CREAT
    flags |= os.O_APPEND if append else os.O_TRUNC
    flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    return os.fdopen(fd, "ab" if append else "wb")


def _write_validator(meta: str, resp_headers):
    """Save the response's strong ETag (else Last-Modified) for a later
    If-Range resume. Weak ETags (W/...) aren't allowed in If-Range."""
    etag = resp_headers.get("ETag") or ""
    value = etag if etag and not etag.startswith("W/") else resp_headers.get("Last-Modified")
    if not value:
        _discard(meta)
        return
    try:
        payload = json.dumps({"if_range": value}).encode("utf-8")
        with _open_no_follow(meta) as f:
            f.write(payload)
    except OSError:
        _log.debug("could not save resume validator %s", meta, exc_info=True)


def _validate_digest(digest: str):
    """ValueError if digest isn't a usable "algo:hex" (checked before downloading)."""
    algo, sep, want = str(digest).partition(":")
    if not sep or not want.strip():
        raise ValueError(f"malformed digest {digest!r}: expected 'algo:hex'")
    if algo not in ("gitblob", "blake3") and algo not in hashlib.algorithms_available:
        raise ValueError(f"unsupported digest algorithm {algo!r}")


def _check_digest(path: str, digest: str):
    algo, want = digest.split(":", 1)
    if algo == "gitblob":
        # A git object id, as GitHub's contents API reports for a file:
        # sha1 over "blob <size>\0" followed by the content.
        h = hashlib.sha1(b"blob %d\0" % os.path.getsize(path))
    elif algo == "blake3":
        # The IW4x DLC manifest publishes blake3 (not in hashlib); the blake3
        # package is a separate, non-fatal install step (requirements-blake3).
        try:
            import blake3 as _blake3
        except ImportError as ex:
            raise IOError("the blake3 package is not installed; "
                          "reopen DeckOps to finish installing it") from ex
        h = _blake3.blake3()
    else:
        h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    if h.hexdigest().lower() != want.lower():
        os.remove(path)
        raise IOError(f"{algo} mismatch for {os.path.basename(path)}")


_LATEST_RELEASES = {}


def github_asset(repo: str, suffix: str, fallback: str = None, timeout: int = 30):
    """
    (url, digest) of the latest release asset of repo whose name ends with
    suffix. digest is GitHub's "sha256:..." or None. If the API lookup
    fails and fallback is given, returns (fallback, None) so an API outage
    or rate limit doesn't block the install, just skips verification.
    """
    try:
        # One lookup per repo per session: T6SP, IW-Pad
        # and IW4x asked for the same release several times, using up GitHub's
        # 60 requests an hour. Only answers that worked are kept.
        data = _LATEST_RELEASES.get(repo)
        if data is None:
            req = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/releases/latest",
                headers={"Accept": "application/vnd.github+json", "User-Agent": "DeckOps"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read())
            if isinstance(data, dict):
                _LATEST_RELEASES[repo] = data
        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected answer from GitHub for the latest {repo} release")
        for a in data.get("assets") or []:
            if isinstance(a, dict) and str(a.get("name", "")).endswith(suffix) and a.get("browser_download_url"):
                return a["browser_download_url"], a.get("digest")
        raise RuntimeError(f"No *{suffix} asset in latest {repo} release")
    except Exception as ex:
        if fallback is None:
            raise
        _log.warning("GitHub lookup for %s failed, downloading unverified: %s", repo, ex)
        return fallback, None


# Asks the git blobs API for the file's bytes as-is instead of base64 JSON.
GITHUB_RAW_HEADERS = {"Accept": "application/vnd.github.raw", "User-Agent": "DeckOps"}


def download_github_file(repo: str, path: str, dest: str, ref: str = "main",
                         fallback_url: str = None, lookup_timeout: int = 30, **kwargs):
    """
    Download one file from a GitHub repo and check it against git's own hash.

    For files in a repo's tree, not release assets (those have github_asset).
    Asks the contents API for the file's blob id at ref, then fetches that
    exact blob from the git blobs API and verifies it. Compared with
    downloading raw.githubusercontent.com/<repo>/<ref>/<path> this means:
      - the bytes are the ones the API named, so a branch that moves
        mid-download, a stale raw cache or a cut-off stream can't slip through
      - nothing from a later push is mixed in

    If the lookup fails (offline API, rate limit) and fallback_url is given,
    that URL is downloaded without a check, and the failure is logged;
    without a fallback the error is raised. If the blob download itself is
    refused (HTTP error, e.g. the rate limit hit between the two calls), the
    fallback is tried with the known hash, so it is still verified.

    kwargs go to download(): on_progress, label, timeout, tries.
    """
    api = f"https://api.github.com/repos/{repo}"
    try:
        req = urllib.request.Request(
            f"{api}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref)}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "DeckOps"})
        with urllib.request.urlopen(req, timeout=lookup_timeout) as r:
            info = json.loads(r.read())
        if not isinstance(info, dict) or info.get("type") != "file" or not info.get("sha"):
            raise RuntimeError(f"{repo}/{path} is not a file at {ref}")
        sha = info["sha"]
    except Exception as ex:
        if fallback_url is None:
            raise
        _log.warning("GitHub lookup for %s/%s failed, downloading unverified: %s", repo, path, ex)
        return download(fallback_url, dest, **kwargs)

    digest = f"gitblob:{sha}"
    try:
        return download(f"{api}/git/blobs/{sha}", dest, headers=GITHUB_RAW_HEADERS,
                        digest=digest, **kwargs)
    except urllib.error.HTTPError as ex:
        if fallback_url is None:
            raise
        _log.warning("GitHub blob download for %s/%s refused (%s), trying %s with a hash check",
                     repo, path, ex, fallback_url)
        return download(fallback_url, dest, digest=digest, **kwargs)
