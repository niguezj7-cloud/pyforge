"""Tear down everything a user script started: child processes and stray threads.

Python can't kill a thread outright, so threads get a SystemExit injected; it lands the
next time they run Python code. Anything stuck in a long C call survives, and Runner
reports that so the UI can offer a full app restart.
"""
import ctypes
import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

# Threads PyForge itself owns; never touched by Stop.
PROTECTED_PREFIXES = ("pyforge-http", "pyforge-pip", "pyforge-announce", "pyforge-term", "pyforge-exec", "asyncio_")
# PyForge's own blocking work (file picker copies, zip export) runs here so Stop never touches it.
EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pyforge-exec")


def _children_map():
    """{ppid: [pid, ...]} read from /proc (works on Android and Linux)."""
    out = {}
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for p in pids:
        try:
            with open(f"/proc/{p}/stat", "rb") as f:
                data = f.read().decode("utf-8", "replace")
            # format: pid (comm) state ppid ...; comm may contain spaces/parens
            ppid = int(data[data.rindex(")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        out.setdefault(ppid, []).append(int(p))
    return out


def descendants(root=None):
    """All pids below `root` (default: this process), children, grandchildren, ..."""
    kids = _children_map()
    seen, stack = set(), [root or os.getpid()]
    while stack:
        for c in kids.get(stack.pop(), []):
            if c not in seen:
                seen.add(c)
                stack.append(c)
    return seen


def kill_new_processes(baseline):
    """SIGKILL descendants that did not exist in `baseline`. Returns the pids killed."""
    killed = []
    for pid in descendants() - set(baseline):
        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except OSError:
            pass
    if killed:  # reap so they don't linger as zombies
        for pid in killed:
            try:
                os.waitpid(pid, os.WNOHANG)
            except OSError:
                pass
    return killed


def thread_idents():
    return {t.ident for t in threading.enumerate()}


def _is_protected(t):
    if t is threading.current_thread() or t is threading.main_thread():
        return True
    if isinstance(t, threading._DummyThread):  # foreign (Java/UI) threads
        return True
    if "process_request_thread" in t.name:  # HTTP request handlers, incl. the one serving Stop
        return True
    return t.name.startswith(PROTECTED_PREFIXES)


def interrupt_new_threads(baseline, exc=SystemExit):
    """Inject `exc` into every non-protected thread that wasn't running at `baseline`."""
    hit = []
    for t in threading.enumerate():
        if t.ident in baseline or t.ident is None or _is_protected(t) or not t.is_alive():
            continue
        n = ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(t.ident), ctypes.py_object(exc))
        if n == 1:
            hit.append(t)
        elif n > 1:  # should never happen; undo
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(t.ident), None)
    return hit


def join_all(threads, timeout):
    """Wait up to `timeout` seconds total; returns the threads still alive."""
    end = time.monotonic() + timeout
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    return [t for t in threads if t.is_alive()]
