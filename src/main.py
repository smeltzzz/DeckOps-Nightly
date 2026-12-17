"""
main.py — DeckOps entry point

Recovers interrupted updates before loading the app, then hands off
to the Qt UI.
"""

from contextlib import ExitStack
import os
import sys

# Ensure src/ is on the path when run directly
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _tell(message, error=True):
    """Show a message before Qt is loaded (standard library only).

    zenity is missing on some supported desktops, where a failed start used to
    say nothing at all: fall back to kdialog, then a notification, and always
    print it for a terminal or the journal.
    """
    import shutil
    import subprocess
    print(f"DeckOps: {message}", file=sys.stderr)
    attempts = (
        ["zenity", "--error" if error else "--info", "--title=DeckOps", "--width=380", f"--text={message}"],
        ["kdialog", "--title", "DeckOps", "--error" if error else "--msgbox", message],
        ["notify-send", "--app-name=DeckOps", "DeckOps", message],
    )
    for cmd in attempts:
        if not shutil.which(cmd[0]):
            continue
        try:
            if subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0:
                return
        except OSError:
            continue


# Recover before importing anything an interrupted update may have touched.
# Take the instance lock while still holding the update lock, so shell writers
# either run before recovery starts or see an open app. Check the instance first
# so we never roll back modules under another app (including during a relaunch).
_install_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    from update_manifest import instance_lock, recover_update, update_lock
    with ExitStack() as _startup:
        _can_recover = True
        try:
            _startup.enter_context(update_lock(_install_dir))
        except BlockingIOError:
            raise
        except OSError:
            # Preserve offline startup on a read-only install without a journal.
            if os.path.lexists(os.path.join(_install_dir, ".update", "transaction.json")):
                raise
            _can_recover = False
        try:
            # Don't wait for an instance that may itself need the update lock.
            _instance_lock = instance_lock(_install_dir, wait=0)
        except BlockingIOError:
            _instance_lock = None
            _already_open = True
        else:
            _already_open = False
        _rolled_back = not _already_open and _can_recover and recover_update(_install_dir)
except Exception as ex:
    print(f"DeckOps could not open safely: {ex}", file=sys.stderr)
    _tell("Another DeckOps update is running. Wait for it to finish before opening DeckOps again."
          if isinstance(ex, BlockingIOError) else
          "Could not restore an interrupted update. Your files were kept; please contact DeckOps support before reinstalling.")
    sys.exit(1)

if _already_open:
    _tell("DeckOps is already open.", error=False)
    sys.exit(0)

if _rolled_back:
    # The current main.py was loaded before rollback. The instance lock closes
    # on exec, and the restored entry point runs the startup checks again.
    os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), *sys.argv[1:]])

from log import setup_logging, get_logger
setup_logging()

# Best-effort cleanup of download temp directories orphaned by a crash.
try:
    from net import sweep_stale_temp_dirs
    sweep_stale_temp_dirs()
except Exception:
    pass

# Uncaught exceptions (any thread) and hard crashes go to the log from here on
import crash
crash.install()

# Icons from older installers bypass the launcher, which can repair a broken
# venv. This start worked, so the launcher is there to switch them to.
try:
    from update_manifest import upgrade_desktop_entries
    for _icon in upgrade_desktop_entries(_install_dir):
        get_logger(__name__).info("desktop icon now opens through launcher.sh: %s", _icon)
except Exception:
    get_logger(__name__).warning("desktop icon upgrade skipped", exc_info=True)


def _ensure_qt6():
    # Updates only copy files, so venvs made before the PyQt6 move still
    # have PyQt5 alone. Any failure leaves the app on PyQt5 (qt.py).
    try:
        import PyQt6.QtWidgets  # noqa: F401
        return
    except ImportError:
        pass
    # A working PyQt5 installation can open DeckOps right now. Upgrading it
    # here would block every offline launch on pip's network timeout.
    try:
        import PyQt5.QtWidgets  # noqa: F401
        return
    except ImportError:
        pass
    import shutil, subprocess
    log = get_logger(__name__)
    # Only ever install into the virtualenv this process runs from. Started
    # with the distro interpreter (a stray `python3 src/main.py`, a desktop
    # file from an older installer), dirname(dirname(sys.executable)) is /usr:
    # /usr/bin/pip exists on most images, so this put PyQt6 into the OS Python
    # and the uninstall two blocks down would remove distro packages. PEP 668
    # images refuse, but the failure was only logged.
    if sys.prefix == sys.base_prefix:
        log.info("not running from a virtualenv: PyQt6 upgrade skipped")
        return
    venv = sys.prefix
    pip = os.path.join(venv, "bin", "pip")
    # Set when the wheel installed but could not open a window here
    marker = os.path.join(venv, ".qt6_unsupported")
    if not os.path.exists(pip) or os.path.exists(marker):
        return
    z = None
    if shutil.which("zenity"):
        z = subprocess.Popen(["zenity", "--progress", "--pulsate", "--no-cancel", "--auto-close",
                              "--title=DeckOps", "--text=Updating DeckOps components...", "--width=320"],
                             stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        # Prefer the pinned requirement shipped beside the app; an old or
        # hand-run venv without that file still falls back to the package name.
        try:
            req = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(pip))),
                               "requirements.txt")
        except AttributeError:
            req = ""
        spec = ["-r", req] if req and os.path.exists(req) else ["PyQt6"]
        ok = subprocess.run([pip, "install", "--quiet", "--disable-pip-version-check", *spec],
                            capture_output=True, timeout=900).returncode == 0
        # A wheel that installs but can't load the platform plugin would abort the app, so try it in a child
        if ok and subprocess.run([sys.executable, "-c", "from PyQt6.QtWidgets import QApplication; QApplication([])"],
                                 capture_output=True, timeout=60).returncode != 0:
            # Bounded like the install above: a hung pip must not keep DeckOps from opening
            subprocess.run([pip, "uninstall", "-y", "-q", "PyQt6", "PyQt6-Qt6", "PyQt6-sip"],
                           capture_output=True, timeout=300)
            open(marker, "w").close()
            log.warning("PyQt6 installed but could not open a window, staying on PyQt5")
            return
        if ok:
            import importlib; importlib.invalidate_caches()
        log.info("PyQt6 installed" if ok else "PyQt6 install failed, staying on PyQt5 (retry next launch)")
    except Exception as ex:
        log.warning("PyQt6 install skipped: %s", ex)
    finally:
        if z:
            # Zenity may already have exited (auto-close, a closed session, or a
            # failed pulse). Cleaning it up must not turn a successful component
            # install into a startup crash via BrokenPipeError/ProcessLookupError.
            try:
                if z.stdin:
                    z.stdin.close()
            except OSError:
                pass
            try:
                z.terminate()
            except OSError:
                pass
            try:
                z.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass


_ensure_qt6()

# Whole-interface scaling must be set before QApplication exists. Respect an
# explicit environment override from the user/launcher.
try:
    import config as _cfg
    _scale = _cfg.get_ui_scale()
    if _scale != 1.0:
        os.environ.setdefault("QT_SCALE_FACTOR", f"{_scale:g}")
    if _cfg.get_high_contrast():
        os.environ["DECKOPS_HIGH_CONTRAST"] = "1"
    else:
        os.environ.pop("DECKOPS_HIGH_CONTRAST", None)
    os.environ.setdefault("DECKOPS_LOCALE", _cfg.get_language())
except Exception:
    try:
        get_logger(__name__).warning("could not apply UI scale", exc_info=True)
    except Exception:
        pass  # a missing config/logging helper must not block startup

from ui_qt import run

if __name__ == "__main__":
    run()
