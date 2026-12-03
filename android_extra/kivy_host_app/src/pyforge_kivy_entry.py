"""Runs the script PyForge asked for, inside the Kivy runtime (Python 3.14, second process).

KivyActivity sets PYFORGE_SCRIPT, PYFORGE_PROJECT and PYFORGE_LOG before CPython starts. run() executes
the script as __main__ and mirrors stdout/stderr to the log file that PyForge tails into its Terminal.
Kept free of Android imports so it can be tested on the desktop.
"""
import os
import runpy
import sys
import traceback

ENV_SCRIPT = "PYFORGE_SCRIPT"
ENV_PROJECT = "PYFORGE_PROJECT"
ENV_SITE = "PYFORGE_SITE"
ENV_LOG = "PYFORGE_LOG"


class _Tee:
    """Write to the real stream and to the log file."""

    def __init__(self, stream, logfile):
        self._stream, self._logfile = stream, logfile
        self.encoding = getattr(stream, "encoding", None) or "utf-8"

    def write(self, text):
        try:
            if self._stream is not None:
                self._stream.write(text)
        except Exception:  # noqa: logcat side may be gone; the log file matters more
            pass
        self._logfile.write(text)
        return len(text)

    def flush(self):
        try:
            if self._stream is not None:
                self._stream.flush()
        except Exception:  # noqa
            pass
        self._logfile.flush()

    def isatty(self):
        return False


def _finish_activity():
    """Close the Activity so the user lands back in PyForge instead of on a blank surface."""
    try:
        from jnius import autoclass
        autoclass("org.kivy.android.PythonActivity").mActivity.finish()
    except Exception:  # noqa: not on Android, or pyjnius is not ready
        pass


def run(env=None, finish=_finish_activity):
    """Run the requested script. Returns the exit code (0 ok, 1 error, 2 nothing to run)."""
    env = os.environ if env is None else env
    script, project, log = env.get(ENV_SCRIPT), env.get(ENV_PROJECT), env.get(ENV_LOG)
    site = env.get(ENV_SITE)
    logfile = open(log, "w", encoding="utf-8", buffering=1) if log else open(os.devnull, "w")
    saved = (sys.stdout, sys.stderr, sys.argv[:], sys.path[:], os.getcwd())
    sys.stdout, sys.stderr = _Tee(saved[0], logfile), _Tee(saved[1], logfile)
    code = 0
    try:
        if not script:
            print(f"{ENV_SCRIPT} is not set: nothing to run")
            return 2
        if site and os.path.isdir(site):
            sys.path.append(site)  # last: the bundled Kivy wins. Pure-Python packages work; Chaquopy's compiled wheels do not
        if project:
            sys.path.insert(0, project)
            os.chdir(project)
        sys.argv = [script]
        runpy.run_path(script, run_name="__main__")
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:  # noqa: report everything the script did wrong
        traceback.print_exc()
        code = 1
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            sys.stdout, sys.stderr, sys.argv = saved[0], saved[1], saved[2]
            sys.path[:] = saved[3]
            os.chdir(saved[4])
            logfile.close()
        finish()
    return code
