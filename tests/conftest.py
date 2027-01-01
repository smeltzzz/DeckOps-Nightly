"""Shared pytest hooks.

Qt test files each reuse one QApplication, but a widget a test leaves visible
stays alive for the rest of the run. A later ``QApplication.setStyleSheet``
repolishes every visible top-level widget, and on Windows that touched widgets
whose patches and parents from another file were already gone, crashing the
run with an access violation. Closing leftover top-level widgets after each
test keeps the tests isolated. (Deleting them is not safe: Python may still
own the wrappers.)
"""

import os
import sys
import tempfile

import pytest


def _redirect_home_to_temp():
    """Point HOME at a throwaway directory for the whole test session.

    src/identity.py derives every install path (deckops.json, logs, the VDF
    ledger) from ``~`` at import time, and this conftest runs before any
    test module imports it. Without the redirect, a stray config write from
    a path a test forgot to patch -- usually a background thread that
    finishes after the test's own patches came off -- lands in the real
    ``~/DeckOps-Nightly/deckops.json`` whenever the checkout *is* the
    install tree (the normal Deck/dev layout), silently resetting the
    player's saved setup to defaults. Tests that need a home tree set
    HOME themselves or patch the path constants, as they already do.
    Subprocesses spawned by the shell tests inherit the redirect too.
    """
    if os.environ.get("DECKOPS_TEST_HOME"):
        return
    if os.name != "posix":
        return  # ntpath.expanduser ignores HOME; redirecting it would be a no-op at best
    home = tempfile.mkdtemp(prefix="deckops-test-home-")
    os.environ["HOME"] = home
    os.environ["DECKOPS_TEST_HOME"] = home


_redirect_home_to_temp()


def _close_leftovers():
    qt = sys.modules.get("qt")
    app_cls = getattr(qt, "QApplication", None) if qt else None
    app = app_cls.instance() if app_cls is not None else None
    if app is None:
        return
    for w in list(app.topLevelWidgets()):
        try:
            w.close()
        except RuntimeError:  # C++ side already deleted
            pass
    app.processEvents()


def pytest_runtest_teardown(item, nextitem):
    _close_leftovers()


_EXIT = {"status": None}


def pytest_sessionfinish(session, exitstatus):
    _close_leftovers()
    _EXIT["status"] = int(exitstatus)


def _save_coverage():
    """Write coverage data before the hard exit in pytest_unconfigure.

    os._exit skips atexit handlers, which is how `coverage run` normally
    saves its data file -- without this, a coverage run produced no data
    at all and coverage could not be measured or gated. Subprocesses get
    their own data files via coverage's COVERAGE_PROCESS_START startup
    when that environment variable is set (CI does this); `coverage
    combine` merges them afterwards.
    """
    try:
        import coverage
    except ImportError:
        return
    cov = coverage.Coverage.current()
    if cov is not None:
        try:
            cov.save()
        except Exception:
            pass


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    # PyQt tears down the QApplication and the module-level widget wrappers in
    # an arbitrary order at interpreter exit, which intermittently segfaults on
    # Windows after every test has passed. Once pytest has reported, leave
    # without that teardown so the exit code is the real result.
    qt = sys.modules.get("qt")
    app_cls = getattr(qt, "QApplication", None) if qt else None
    if _EXIT["status"] is not None and app_cls is not None and app_cls.instance() is not None:
        _save_coverage()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(_EXIT["status"])
