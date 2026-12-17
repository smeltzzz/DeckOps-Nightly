"""Managed subprocesses so closing DeckOps does not orphan Wine/tar/downloaders."""

import atexit
import os
import signal
import subprocess
import threading

_LOCK = threading.Lock()
_CHILDREN = set()


def _register(proc):
    with _LOCK:
        _CHILDREN.add(proc)
    return proc


def _unregister(proc):
    with _LOCK:
        _CHILDREN.discard(proc)


def _new_group_kwargs(kwargs):
    if os.name == "posix":
        kwargs.setdefault("start_new_session", True)
    return kwargs


def popen(cmd, **kwargs):
    """Popen in its own process group so descendants can be stopped together."""
    proc = subprocess.Popen(cmd, **_new_group_kwargs(kwargs))
    return _register(proc)


def terminate_tree(proc, grace: float = 2.0):
    """Terminate a child and its process group, escalating to kill."""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except OSError:
        return
    def _term():
        action = getattr(proc, "terminate", None) or getattr(proc, "kill", None)
        if action is not None:
            action()

    def _kill():
        action = getattr(proc, "kill", None)
        if action is not None:
            action()

    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            _term()
    except (OSError, ProcessLookupError):
        try:
            _term()
        except (OSError, AttributeError):
            return
    try:
        proc.wait(timeout=grace)
        return
    except (subprocess.TimeoutExpired, OSError):
        pass
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            _kill()
    except (OSError, ProcessLookupError, AttributeError):
        pass
    try:
        proc.wait(timeout=2)
    except (subprocess.TimeoutExpired, OSError):
        pass


def _token():
    try:
        from net import current_operation_token
        return current_operation_token()
    except Exception:
        return None


def wait(proc, timeout=None, poll: float = 0.1):
    """Wait for proc while honoring the active NetworkOperation cancellation."""
    import time
    token = _token()
    deadline = (time.monotonic() + timeout) if timeout is not None else None
    try:
        while True:
            if token is not None:
                # A subprocess may legitimately run or wait for user input
                # longer than a download's stall allowance. Honor cancellation
                # and the operation deadline, not the transfer stall clock.
                token.check(include_stall=False)
            wait_for = poll
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(getattr(proc, "args", "process"), timeout)
                wait_for = min(wait_for, left)
            try:
                return proc.wait(timeout=wait_for)
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        terminate_tree(proc)
        raise


def run(cmd, *, timeout=None, check=False, **kwargs):
    """subprocess.run replacement that kills the whole group on timeout,
    cancellation, or when DeckOps exits."""
    import time
    capture = kwargs.pop("capture_output", False)
    if capture:
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)
    proc = popen(cmd, **kwargs)
    token = _token()
    deadline = (time.monotonic() + timeout) if timeout is not None else None
    out = err = None
    try:
        while True:
            if token is not None:
                token.check(include_stall=False)
            wait_for = 0.1
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                wait_for = min(wait_for, left)
            try:
                out, err = proc.communicate(timeout=wait_for)
                break
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        terminate_tree(proc)
        try:
            proc.communicate(timeout=1)
        except Exception:
            pass
        raise
    finally:
        _unregister(proc)
    result = subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    if check:
        result.check_returncode()
    return result


def terminate_all(grace: float = 1.0):
    with _LOCK:
        children = [p for p in _CHILDREN if p.poll() is None]
    for proc in children:
        terminate_tree(proc, grace=grace)
    with _LOCK:
        _CHILDREN.clear()


atexit.register(terminate_all)
