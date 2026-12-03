"""Start (and stop) the second-process Activity that will host Kivy.

The Activity (dev.pyforge.kivyhost.KivyActivity, declared with ``android:process=":kivy"``) comes in two
builds with the same name. The spike (android_extra/java) runs no Python: it only reports which process
it is in, through a status file in the app's files dir. The real host (android_extra/kivy_host, built by
.github/workflows/build-kivy.yml) extends kivyforge's PythonActivity and runs the script in a Python 3.14
runtime with Kivy; its stdout/stderr come back through a log file that PyForge tails into the Terminal.

Everything Android-specific is injected (``get_activity``, ``jclass``, ``cast``), so the logic is
tested on the desktop with fakes. Nothing here raises on a desktop or when the Activity is missing:
failures come back as log lines.
"""
import os
import time
from pathlib import Path

# These must match KivyActivity.java and pyproject.toml (tests/test_kivyhost.py checks it).
ACTIVITY_CLASS = "dev.pyforge.kivyhost.KivyActivity"
PROCESS_SUFFIX = ":kivy"
EXTRA_SCRIPT = "dev.pyforge.extra.SCRIPT"
EXTRA_PROJECT = "dev.pyforge.extra.PROJECT"
STATUS_FILE = "pyforge_kivy_status.txt"
LOG_FILE = "pyforge_kivy.log"


def parse_status(text):
    """'key=value' lines -> dict. Lines without '=' are ignored."""
    out = {}
    for line in str(text).splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip():
            out[key.strip()] = value.strip()
    return out


def _android():
    """(get_activity, jclass, cast), or raises when we are not running on Android."""
    import _pyforge_bridge
    from java import cast, jclass
    return _pyforge_bridge.get_activity, jclass, cast


def _files_dir(act):
    return Path(str(act.getFilesDir().getAbsolutePath()))


def launch(script, project, **kw):
    """Start the second Activity and wait for it to report in. Returns log lines."""
    return launch_result(script, project, **kw)[1]


def launch_result(script, project, *, get_activity=None, jclass=None, wait=5.0, sleep=time.sleep):
    """Like launch(), but returns (started, log lines, files dir) so the caller can follow the log."""
    try:
        if get_activity is None or jclass is None:
            get_activity, jclass, _ = _android()
        act = get_activity()
        status = _files_dir(act) / STATUS_FILE
    except Exception:  # noqa: not on Android (no java module / no activity)
        return False, ["second Activity: skipped (not running on Android)"], None

    files = status.parent
    for stale in (status, files / LOG_FILE):  # an old status file would fake a success, an old log would repeat
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            return False, [f"second Activity: cannot clear {stale.name} ({e})"], files

    try:
        intent = jclass("android.content.Intent")()
        intent.setClassName(act.getPackageName(), ACTIVITY_CLASS)
        # /data/data/<pkg> is a symlink to /data/user/0/<pkg>: send one spelling of each path
        intent.putExtra(EXTRA_SCRIPT, str(Path(script).resolve()))
        intent.putExtra(EXTRA_PROJECT, str(Path(project).resolve()))
        act.startActivity(intent)
    except Exception as e:  # noqa: ActivityNotFoundException, SecurityException, ...
        return False, [f"second Activity: could not start ({type(e).__name__}: {e})",
                       f"  check that {ACTIVITY_CLASS} is in the APK and declared in the manifest"], files

    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if status.is_file():
            info = parse_status(status.read_text(encoding="utf-8", errors="replace"))
            if info.get("pid"):
                break
        sleep(0.2)
    else:
        return False, [f"second Activity: start requested, but it has not reported in after {wait:g}s",
                       "  it may be crashing: check `adb logcat` for the :kivy process"], files

    mine, theirs = os.getpid(), info["pid"]
    lines = [f"second Activity: running in process '{info.get('process', '?')}' (pid {theirs}); PyForge is pid {mine}"]
    if str(mine) == theirs:
        lines.append("  WARNING: same process. android:process=\":kivy\" is missing from the manifest entry")
    else:
        lines.append("  separate process: OK")
    return True, lines, files


def _kivy_processes(get_activity, jclass, cast):
    """The running ':kivy' process records of this app."""
    if get_activity is None or jclass is None or cast is None:
        get_activity, jclass, cast = _android()
    act = get_activity()
    manager = cast(jclass("android.app.ActivityManager"), act.getSystemService("activity"))
    running = manager.getRunningAppProcesses()
    if running is None:
        return [], jclass
    return [i for i in list(running) if str(i.processName).endswith(PROCESS_SUFFIX)], jclass


def is_running(*, get_activity=None, jclass=None, cast=None):
    """True while the ':kivy' process exists."""
    try:
        return bool(_kivy_processes(get_activity, jclass, cast)[0])
    except Exception:  # noqa: not on Android, or the platform refused
        return False


def stop(*, get_activity=None, jclass=None, cast=None):
    """Kill the ':kivy' process if it is running. Returns how many processes were killed."""
    try:
        procs, jc = _kivy_processes(get_activity, jclass, cast)
        killer = jc("android.os.Process")
        for info in procs:
            killer.killProcess(info.pid)
        return len(procs)
    except Exception:  # noqa: not on Android, or the platform refused
        return 0


def follow_log(files_dir, emit, alive, *, sleep=time.sleep, poll=0.25):
    """Pass the Kivy process's output to emit(), line by line, until alive() turns false.

    The log file appears when the Python side starts, so a missing file just means 'not yet'. A last
    drain after alive() turns false catches what the process wrote just before it ended."""
    path = Path(files_dir) / LOG_FILE
    pos, pending = 0, ""

    def drain(final=False):
        nonlocal pos, pending
        try:
            with open(path, "rb") as f:
                f.seek(pos)
                data = f.read()
        except FileNotFoundError:
            return
        pos += len(data)
        pending += data.decode("utf-8", errors="replace")
        *lines, pending = pending.split("\n")
        for line in lines:
            emit(line.rstrip("\r"))
        if final and pending:
            emit(pending)
            pending = ""

    while alive():
        drain()
        sleep(poll)
    drain(final=True)
