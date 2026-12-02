"""Tear down everything a user script started: child processes and stray threads.

Python can't kill a thread outright, so threads get a SystemExit injected; it lands the
next time they run Python code. Anything stuck in a long C call survives, and Runner
reports that so the UI can offer a full app restart.
"""
import asyncio
import ctypes
import gc
import os
import signal
import sys
import threading
import time
import weakref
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


# ---------------------------------------------------------------- waking threads that can't be interrupted
# SystemExit only lands when a thread next runs Python code, so a thread blocked in a C-level wait
# (idle pool worker, queue.get(), Event.wait(), epoll) would survive it. Wake those properly instead.
def _candidates(baseline):
    return [t for t in threading.enumerate()
            if t.ident is not None and t.ident not in baseline and t.is_alive() and not _is_protected(t)]


def release_pools(baseline):
    """Shut down ThreadPoolExecutors the script created (their idle workers wake up and exit).
    Returns the worker threads, so the caller can wait for them."""
    workers = []
    for t in _candidates(baseline):
        args = getattr(t, "_args", None) or ()
        ref = args[0] if args else None
        if isinstance(ref, weakref.ReferenceType):
            ex = ref()
            if isinstance(ex, ThreadPoolExecutor) and ex is not EXECUTOR:
                ex.shutdown(wait=False, cancel_futures=True)
                workers.append(t)
    return workers


def stop_loops(baseline):
    """Ask asyncio event loops running in the script's threads to stop. Returns how many were asked."""
    idents = {t.ident for t in _candidates(baseline)}
    if not idents:
        return 0
    n = 0
    for o in gc.get_objects():
        try:
            if isinstance(o, asyncio.AbstractEventLoop) and o.is_running() and getattr(o, "_thread_id", None) in idents:
                o.call_soon_threadsafe(o.stop)
                n += 1
        except Exception:
            pass
    return n


def settle(threads, timeout=2.0, grace=0.8):
    """Wait for `threads` to die. Returns early once every survivor has sat in an idle wait for `grace`
    seconds (long enough for a thread in a timed wait, like serve_forever's 0.5s poll, to wake and exit)."""
    end = time.monotonic() + timeout
    parked_since = {}
    while True:
        alive = [t for t in threads if t.is_alive()]
        if not alive or time.monotonic() >= end:
            return alive
        now = time.monotonic()
        for t in alive:
            if is_parked(t):
                parked_since.setdefault(t.ident, now)
            else:
                parked_since.pop(t.ident, None)
        if all(now - parked_since.get(t.ident, now + 1) >= grace for t in alive):
            return alive
        time.sleep(0.05)


# ---------------------------------------------------------------- what is left, and is it a problem?
# A thread whose innermost Python frame is one of these is just waiting: it uses no CPU and holds no port.
PARKED = {("threading.py", "wait"), ("threading.py", "_wait_for_tstate_lock"), ("threading.py", "join"),
          ("queue.py", "get"), ("selectors.py", "select"), ("thread.py", "_worker")}


def is_parked(t):
    f = sys._current_frames().get(t.ident)
    return f is not None and (os.path.basename(f.f_code.co_filename), f.f_code.co_name) in PARKED


def describe(t):
    """'name: file:line func <- file:line func ...' for a thread's current stack (innermost first)."""
    f, parts = sys._current_frames().get(t.ident), []
    while f is not None and len(parts) < 4:
        parts.append(f"{os.path.basename(f.f_code.co_filename)}:{f.f_lineno} {f.f_code.co_name}")
        f = f.f_back
    return f"{t.name}: " + (" <- ".join(parts) or "no Python frames (native code)")


def partition(survivors):
    """Split threads that outlived Stop into (parked, busy). A parked thread gets its pending SystemExit
    cleared, otherwise it would die in the middle of unrelated work when something later wakes it."""
    parked, busy = [], []
    for t in survivors:
        if is_parked(t):
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(t.ident), None)
            parked.append(t)
        else:
            busy.append(t)
    return parked, busy
