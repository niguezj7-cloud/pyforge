"""Start (and stop) the second-process Activity that will host Kivy.

Spike stage: the Activity (android_extra/java/.../KivyActivity.java, declared with
``android:process=":kivy"``) runs no Python yet. It only reports which process it is in, through a
status file in the app's files dir. That answers the first question of the Kivy plan: can PyForge
start a second Activity, in its own process, from inside the Briefcase/Chaquopy app?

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


def launch(script, project, *, get_activity=None, jclass=None, wait=5.0, sleep=time.sleep):
    """Start the second Activity and wait for it to report in. Returns log lines."""
    try:
        if get_activity is None or jclass is None:
            get_activity, jclass, _ = _android()
        act = get_activity()
        status = _files_dir(act) / STATUS_FILE
    except Exception:  # noqa: not on Android (no java module / no activity)
        return ["second Activity: skipped (not running on Android)"]

    try:
        status.unlink()  # a stale file from an earlier run would fake a success
    except FileNotFoundError:
        pass
    except OSError as e:
        return [f"second Activity: cannot clear the old status file ({e})"]

    try:
        intent = jclass("android.content.Intent")()
        intent.setClassName(act.getPackageName(), ACTIVITY_CLASS)
        intent.putExtra(EXTRA_SCRIPT, str(script))
        intent.putExtra(EXTRA_PROJECT, str(project))
        act.startActivity(intent)
    except Exception as e:  # noqa: ActivityNotFoundException, SecurityException, ...
        return [f"second Activity: could not start ({type(e).__name__}: {e})",
                f"  check that {ACTIVITY_CLASS} is in the APK and declared in the manifest"]

    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if status.is_file():
            info = parse_status(status.read_text(encoding="utf-8", errors="replace"))
            if info.get("pid"):
                break
        sleep(0.2)
    else:
        return [f"second Activity: start requested, but it has not reported in after {wait:g}s",
                "  it may be crashing: check `adb logcat` for the :kivy process"]

    mine, theirs = os.getpid(), info["pid"]
    lines = [f"second Activity: running in process '{info.get('process', '?')}' (pid {theirs}); PyForge is pid {mine}"]
    if str(mine) == theirs:
        lines.append("  WARNING: same process. android:process=\":kivy\" is missing from the manifest entry")
    else:
        lines.append("  separate process: OK")
    return lines


def stop(*, get_activity=None, jclass=None, cast=None):
    """Kill the ':kivy' process if it is running. Returns how many processes were killed."""
    try:
        if get_activity is None or jclass is None or cast is None:
            get_activity, jclass, cast = _android()
        act = get_activity()
        manager = cast(jclass("android.app.ActivityManager"), act.getSystemService("activity"))
        running = manager.getRunningAppProcesses()
        if running is None:
            return 0
        killer = jclass("android.os.Process")
        killed = 0
        for info in list(running):
            if str(info.processName).endswith(PROCESS_SUFFIX):
                killer.killProcess(info.pid)
                killed += 1
        return killed
    except Exception:  # noqa: not on Android, or the platform refused
        return 0
