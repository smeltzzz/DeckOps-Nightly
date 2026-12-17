"""
log.py — DeckOps centralised logging

Provides a single rotating file logger that every module can import.
Only imports from identity.py (which itself has zero internal imports),
so it can still be loaded early without circular-dependency risk.

Usage in any module:

    from log import get_logger
    _log = get_logger(__name__)

    _log.info("prefix created")
    _log.debug("detail: %s", value)
    _log.warning("file missing: %s", path)
    _log.error("operation failed", exc_info=True)

Call setup_logging() once from each long-lived entry point (main.py,
prelaunch.py, cache_cleanup.py) before any other work. Short CLI helpers
that the uninstaller runs (save_backup.py) skip it: the
log directory is about to be deleted, and their warnings already reach the
terminal through Python's default stderr handler. launcher_plut_win.py is a
standalone Windows exe and writes its own .lan_launch.log instead.
"""

import logging
import os
import re
import time
from logging.handlers import RotatingFileHandler

from identity import LOG_DIR as _LOG_DIR

_LOG_PATH = os.path.join(_LOG_DIR, "install.log")

# 2 MB per file, keep 3 old copies (install.log.1, .2, .3)
_MAX_BYTES = 2 * 1024 * 1024
_BACKUP_COUNT = 3

_FORMAT = "[%(asctime)s] %(name)s  %(levelname)s  %(message)s"
_DATE_FMT = "%Y-%m-%d %H:%M:%S"

_setup_done = False

# Logs get pasted publicly (Copy Log -> Discord), so personal data is masked
# on the way out: Linux user name (home and media paths, native and Wine),
# Steam account name, Steam account IDs, Deck serial. Path structure stays.
_REDACT = [
    (re.compile(r"(?:/var)?/home/[^/\s'\"]+"), "~"),
    (re.compile(r"([A-Za-z]:\\+)(?:var\\+)?home\\+[^\\\s'\"]+"), r"\1~"),
    (re.compile(r"(/(?:run/)?media/)[^/\s'\"]+"), r"\1<user>"),
    (re.compile(r"(-username\s+)\S+"), r"\1***"),
    (re.compile(r"(Logging ')[^']+(' into Steam3)"), r"\1***\2"),
    (re.compile(r"((?:userdata|Steam Controller Configs)[/\\]+)\d+"), r"\1<uid>"),
    (re.compile(r"\b((?:uid|user) )\d{3,}\b"), r"\1<uid>"),
    (re.compile(r"(configset_)(?!controller_)[^./\s'\"]+(\.vdf)"), r"\1<serial>\2"),
]
_secrets = set()


def redact_also(word: str):
    """Mask this exact word in all later log output (e.g. a captured Steam
    account name). Ignored under 3 chars to avoid masking ordinary text."""
    if word and len(word) >= 3:
        _secrets.add(re.escape(word))


# Terminal/console QR renders use block-drawing characters. Never let a live
# Steam sign-in challenge survive in a log copied for support.
_QR_LINE = re.compile(r"(?m)^.*(?=[\u2580-\u259f])[\u2580-\u259f \t]{8,}.*$")


def redact(text: str) -> str:
    text = _QR_LINE.sub("[QR code redacted]", text)
    for pat, rep in _REDACT:
        text = pat.sub(rep, text)
    # A snapshot: redact_also() can add to the set from a worker thread, and
    # joining the live set raised "Set changed size during iteration" inside the
    # formatter (dropping the log line). Longest first so a word inside another wins.
    secrets = sorted(list(_secrets), key=len, reverse=True)
    if secrets:
        text = re.sub(r"\b(?:" + "|".join(secrets) + r")\b", "***", text)
    return text


class _RedactingFormatter(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


def _scrub_old_logs():
    # One-time pass over logs written before masking existed.
    marker = os.path.join(_LOG_DIR, ".masked2")
    if os.path.exists(marker):
        return
    for p in [_LOG_PATH] + [f"{_LOG_PATH}.{i}" for i in range(1, _BACKUP_COUNT + 1)]:
        tmp = p + ".masking"
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                text = f.read()
            # Temp file + rename: a crash mid-rewrite used to leave a cut-off log
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(redact(text))
            os.replace(tmp, p)
        except OSError:
            try: os.remove(tmp)
            except OSError: pass
    try:
        open(marker, "w").close()
    except OSError:
        pass


def _process_log_path() -> str:
    """Main app rotates install.log; helper processes get private files.

    Qt's main window, prelaunch.py, cache_cleanup.py and fovwatch.py all log.
    They must not rotate the same file: process-local rotation can rename or
    delete another process's open inode. Each helper role uses its own file.
    """
    import sys
    stem = os.path.splitext(os.path.basename(sys.argv[0] or ""))[0].lower()
    app_names = ("main", "ui_qt", "deckops", "deckops-nightly", "python", "pythonw")
    if stem in app_names or stem.startswith("deckops"):
        return _LOG_PATH
    safe = re.sub(r"[^a-z0-9_.-]+", "-", stem)[:40] or "helper"
    return os.path.join(_LOG_DIR, f"helper-{safe}.log")


def _sweep_old_helper_logs(days: int = 7):
    try:
        cutoff = time.time() - days * 86400
        for name in os.listdir(_LOG_DIR):
            if name.startswith("helper-") and name.endswith(".log"):
                path = os.path.join(_LOG_DIR, name)
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
    except OSError:
        pass


def setup_logging(level: int | None = None):
    if level is None:
        level = logging.DEBUG if os.environ.get("DECKOPS_LOG_DEBUG") == "1" else logging.INFO
    process_log = _process_log_path()
    is_main_log = process_log == _LOG_PATH
    """Initialise the root 'deckops' logger with a rotating file handler
    and a stderr stream handler.  Safe to call more than once (no-op on
    subsequent calls).

    Call this at the top of every entry-point script before any other
    import that might log:

        from log import setup_logging
        setup_logging()
    """
    global _setup_done
    if _setup_done:
        return
    _setup_done = True

    # An unwritable install dir (read-only mount, full disk) must not stop DeckOps
    # from starting: the file handler below already falls back to stderr only.
    try:
        os.makedirs(_LOG_DIR, exist_ok=True)
        if is_main_log:
            _scrub_old_logs()
            _sweep_old_helper_logs()
    except OSError:
        pass

    root = logging.getLogger("deckops")
    root.setLevel(level)

    # File handler — rotating
    try:
        fh = RotatingFileHandler(
            process_log,
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        fh.setLevel(level)
        fh.setFormatter(_RedactingFormatter(_FORMAT, datefmt=_DATE_FMT))
        root.addHandler(fh)
    except OSError:
        pass  # filesystem issue — fall through to stderr only

    # Stderr handler — visible when running from terminal / SSH
    sh = logging.StreamHandler()
    sh.setLevel(logging.INFO)
    sh.setFormatter(_RedactingFormatter(_FORMAT, datefmt=_DATE_FMT))
    root.addHandler(sh)


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the 'deckops' namespace.

    Typical call:  _log = get_logger(__name__)
    Produces loggers like 'deckops.shortcut', 'deckops.config', etc.
    """
    # Strip leading package path — we just want the module name
    short = name.rsplit(".", 1)[-1] if "." in name else name
    return logging.getLogger(f"deckops.{short}")
