"""Desktop tests for the second-Activity spike (src/pyforge/kivyhost.py): the Android side is faked."""
import os, re, sys, tempfile, time, tomllib, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "src" / "pyforge" / "compat"))
os.environ.setdefault("PYFORGE_HOME", tempfile.mkdtemp())

from pyforge import kivyhost, logbuf, runner as runner_mod  # noqa: E402


class FakeIntent:
    made = []

    def __init__(self):
        self.component = None
        self.extras = {}
        FakeIntent.made.append(self)

    def setClassName(self, pkg, cls):
        self.component = (pkg, cls)

    def putExtra(self, key, value):
        self.extras[key] = value


class FakeFile:
    def __init__(self, path):
        self.path = path

    def getAbsolutePath(self):
        return str(self.path)


class FakeActivity:
    """Stands in for the MainActivity. `on_start(intent)` plays the part of the :kivy process."""

    def __init__(self, files_dir, on_start=None, start_error=None):
        self.files_dir, self.on_start, self.start_error = files_dir, on_start, start_error
        self.started = []

    def getFilesDir(self):
        return FakeFile(self.files_dir)

    def getPackageName(self):
        return "dev.pyforge.pyforge"

    def startActivity(self, intent):
        if self.start_error:
            raise self.start_error
        self.started.append(intent)
        if self.on_start:
            self.on_start(intent)


def reporting(files_dir, pid, process="dev.pyforge.pyforge:kivy", host="kivy"):
    def write(intent):
        (Path(files_dir) / kivyhost.STATUS_FILE).write_text(
            f"host={host}\nprocess={process}\npid={pid}\nscript={intent.extras[kivyhost.EXTRA_SCRIPT]}\nstate=open\n")
    return write


def fake_jclass(name):
    assert name == "android.content.Intent"
    return FakeIntent


class Launch(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        FakeIntent.made.clear()
        kivyhost._last_files_dir = None

    def launch(self, act, **kw):
        return kivyhost.launch("/p/main.py", "/p", get_activity=lambda: act, jclass=fake_jclass,
                               sleep=lambda s: None, **kw)

    def test_separate_process_is_reported(self):
        act = FakeActivity(self.dir, reporting(self.dir, os.getpid() + 1))
        lines = self.launch(act)
        self.assertIn("running in process 'dev.pyforge.pyforge:kivy'", lines[0])
        self.assertEqual(lines[1], "  separate process: OK")
        intent = FakeIntent.made[0]
        self.assertEqual(intent.component, ("dev.pyforge.pyforge", kivyhost.ACTIVITY_CLASS))
        self.assertEqual(intent.extras, {kivyhost.EXTRA_SCRIPT: "/p/main.py", kivyhost.EXTRA_PROJECT: "/p"})

    def test_host_kind_is_reported(self):
        for host in ("kivy", "spike"):
            act = FakeActivity(self.dir, reporting(self.dir, os.getpid() + 1, host=host))
            res = kivyhost.launch_result("/p/m.py", "/p", get_activity=lambda: act, jclass=fake_jclass,
                                         sleep=lambda s: None)
            self.assertEqual(res.host, host)

    def test_site_dir_is_passed_only_when_given(self):
        act = FakeActivity(self.dir, reporting(self.dir, os.getpid() + 1))
        kivyhost.launch_result("/p/m.py", "/p", site="/s/site-packages", get_activity=lambda: act,
                               jclass=fake_jclass, sleep=lambda s: None)
        self.assertEqual(FakeIntent.made[-1].extras[kivyhost.EXTRA_SITE], "/s/site-packages")
        kivyhost.launch_result("/p/m.py", "/p", get_activity=lambda: act, jclass=fake_jclass, sleep=lambda s: None)
        self.assertNotIn(kivyhost.EXTRA_SITE, FakeIntent.made[-1].extras)

    def test_same_process_is_flagged(self):
        act = FakeActivity(self.dir, reporting(self.dir, os.getpid()))
        lines = self.launch(act)
        self.assertIn("WARNING: same process", lines[1])

    def test_stale_status_file_is_not_mistaken_for_success(self):
        (self.dir / kivyhost.STATUS_FILE).write_text("process=old\npid=1\n")
        act = FakeActivity(self.dir)  # the Activity never reports in
        lines = self.launch(act, wait=0.3)
        self.assertIn("has not reported in", lines[0])
        self.assertFalse((self.dir / kivyhost.STATUS_FILE).exists())

    def test_start_failure_names_the_class(self):
        act = FakeActivity(self.dir, start_error=RuntimeError("ActivityNotFoundException"))
        lines = self.launch(act)
        self.assertIn("could not start (RuntimeError: ActivityNotFoundException)", lines[0])
        self.assertIn(kivyhost.ACTIVITY_CLASS, lines[1])

    def test_skipped_without_android(self):
        def no_activity():
            raise RuntimeError("No Android activity available")
        lines = kivyhost.launch("m.py", "/p", get_activity=no_activity, jclass=fake_jclass)
        self.assertEqual(lines, ["second Activity: skipped (not running on Android)"])

    def test_desktop_default_does_not_raise(self):
        self.assertTrue(kivyhost.launch("m.py", "/p")[0].startswith("second Activity:"))


class FakeInfo:
    def __init__(self, name, pid):
        self.processName, self.pid = name, pid


class FakeManager:
    def __init__(self, procs):
        self.procs = procs

    def getRunningAppProcesses(self):
        return self.procs


class Stop(unittest.TestCase):
    def setUp(self):
        kivyhost._last_files_dir = None  # never SIGKILL a pid left over from another test

    def run_stop(self, procs):
        killed = []

        class Proc:
            @staticmethod
            def killProcess(pid):
                killed.append(pid)

        class Act:
            def getSystemService(self, name):
                assert name == "activity"
                return FakeManager(procs)

        jc = lambda name: Proc if name == "android.os.Process" else object  # noqa: E731
        n = kivyhost.stop(get_activity=lambda: Act(), jclass=jc, cast=lambda cls, obj: obj)
        return n, killed

    def test_kills_only_the_kivy_process(self):
        n, killed = self.run_stop([FakeInfo("dev.pyforge.pyforge", 10), FakeInfo("dev.pyforge.pyforge:kivy", 11)])
        self.assertEqual((n, killed), (1, [11]))

    def test_nothing_running(self):
        self.assertEqual(self.run_stop(None), (0, []))
        self.assertEqual(self.run_stop([FakeInfo("dev.pyforge.pyforge", 10)]), (0, []))

    def test_safe_without_android(self):
        self.assertEqual(kivyhost.stop(), 0)

    def test_runner_stop_kills_the_host_only_in_kivy_mode(self):
        calls = []
        real = kivyhost.stop
        kivyhost.stop = lambda **kw: calls.append(1) or 1
        try:
            log = logbuf.LogBuffer()
            r = runner_mod.Runner(log)
            r.state["backend"] = "flet"
            r.stop()
            self.assertEqual(calls, [])
            r.state["backend"] = "kivy"
            r.stop()
            self.assertEqual(calls, [1])
            self.assertIn("1 Kivy host process(es) killed", "\n".join(log.read()[1]))
        finally:
            kivyhost.stop = real


class StatusFile(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(kivyhost.parse_status("process=a:kivy\npid=7\njunk\n=x\nscript=/a=b.py\n"),
                         {"process": "a:kivy", "pid": "7", "script": "/a=b.py"})


class StaysInSync(unittest.TestCase):
    """The Java class, the manifest entry and the workflow must agree with kivyhost.py."""
    java = (ROOT / "android_extra/java/dev/pyforge/kivyhost/KivyActivity.java").read_text()

    def const(self, name):
        return re.search(rf'{name}\s*=\s*"([^"]+)"', self.java).group(1)

    def test_java_constants_match_python(self):
        self.assertEqual(self.const("EXTRA_SCRIPT"), kivyhost.EXTRA_SCRIPT)
        self.assertEqual(self.const("EXTRA_PROJECT"), kivyhost.EXTRA_PROJECT)
        self.assertEqual(self.const("STATUS_FILE"), kivyhost.STATUS_FILE)
        self.assertIn("package dev.pyforge.kivyhost;", self.java)
        self.assertIn("class KivyActivity extends Activity", self.java)

    def test_manifest_entry_matches(self):
        cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())
        xml = cfg["tool"]["briefcase"]["app"]["pyforge"]["android"]["android_manifest_application_extra_content"]
        self.assertIn(f'android:name="{kivyhost.ACTIVITY_CLASS}"', xml)
        self.assertIn(f'android:process="{kivyhost.PROCESS_SUFFIX}"', xml)

    def test_workflow_copies_the_java_sources_between_create_and_build(self):
        wf = (ROOT / ".github/workflows/build.yml").read_text()
        create, copy, build = (wf.index(s) for s in ("briefcase create android", "cp -r android_extra/java", "briefcase build android"))
        self.assertTrue(create < copy < build)


if __name__ == "__main__":
    unittest.main()


class FollowLog(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.log = self.dir / kivyhost.LOG_FILE

    def test_emits_lines_as_they_are_written_then_drains_at_the_end(self):
        got, ticks = [], iter(range(10))
        steps = [lambda: self.log.write_text("one\ntw"),            # partial line stays pending
                 lambda: self.log.write_text("one\ntwo\r\nthree"),  # last line has no newline yet
                 lambda: None]

        def alive():
            n = next(ticks)
            if n < len(steps):
                steps[n]()
            return n < len(steps)

        kivyhost.follow_log(self.dir, got.append, alive, sleep=lambda s: None)
        self.assertEqual(got, ["one", "two", "three"])

    def test_missing_log_is_not_an_error(self):
        got = []
        calls = iter([True, False])
        kivyhost.follow_log(self.dir, got.append, lambda: next(calls), sleep=lambda s: None)
        self.assertEqual(got, [])


def dead_pid():
    import subprocess
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class IsRunning(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        kivyhost._last_files_dir = None

    def write(self, **fields):
        (self.dir / kivyhost.STATUS_FILE).write_text("".join(f"{k}={v}\n" for k, v in fields.items()))

    def test_open_activity_with_a_live_process(self):
        self.write(pid=os.getpid(), state="open")
        self.assertTrue(kivyhost.is_running(self.dir))

    def test_closed_state_means_not_running_even_if_the_process_lingers(self):
        self.write(pid=os.getpid(), state="closed")
        self.assertFalse(kivyhost.is_running(self.dir))

    def test_dead_process_or_no_status_means_not_running(self):
        self.write(pid=dead_pid(), state="open")
        self.assertFalse(kivyhost.is_running(self.dir))
        self.assertFalse(kivyhost.is_running(Path(tempfile.mkdtemp())))
        self.write(pid="garbage")
        self.assertFalse(kivyhost.is_running(self.dir))

    def test_defaults_to_the_last_launch_dir_and_is_false_without_one(self):
        self.assertFalse(kivyhost.is_running())
        self.write(pid=os.getpid(), state="open")
        kivyhost._last_files_dir = self.dir
        self.assertTrue(kivyhost.is_running())
        kivyhost._last_files_dir = None


class StopByPid(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        kivyhost._last_files_dir = None

    def test_kills_the_recorded_process_when_the_process_list_has_nothing(self):
        import subprocess
        child = subprocess.Popen(["sleep", "30"])
        try:
            (self.dir / kivyhost.STATUS_FILE).write_text(f"pid={child.pid}\nstate=open\n")
            self.assertEqual(kivyhost.stop(files_dir=self.dir), 1)
            self.assertIsNotNone(child.wait(timeout=5))
        finally:
            child.kill()

    def test_never_kills_itself_or_a_closed_activity(self):
        (self.dir / kivyhost.STATUS_FILE).write_text(f"pid={os.getpid()}\nstate=open\n")
        self.assertEqual(kivyhost.stop(files_dir=self.dir), 0)
        (self.dir / kivyhost.STATUS_FILE).write_text("pid=1\nstate=closed\n")
        self.assertEqual(kivyhost.stop(files_dir=self.dir), 0)


class LaunchResult(unittest.TestCase):
    def test_returns_started_flag_and_files_dir_and_clears_the_old_log(self):
        d = Path(tempfile.mkdtemp())
        (d / kivyhost.LOG_FILE).write_text("old run\n")
        act = FakeActivity(d, reporting(d, os.getpid() + 1))
        res = kivyhost.launch_result("/p/m.py", "/p", get_activity=lambda: act,
                                     jclass=fake_jclass, sleep=lambda s: None)
        self.assertTrue(res.started)
        self.assertEqual(res.files_dir, d)
        self.assertFalse((d / kivyhost.LOG_FILE).exists())
        silent = FakeActivity(d)
        self.assertFalse(kivyhost.launch_result("m", "/p", get_activity=lambda: silent, jclass=fake_jclass,
                                                wait=0.2, sleep=lambda s: None).started)


class RunnerKivyMode(unittest.TestCase):
    """Run in Kivy mode with the Android side replaced: what shows up in the Terminal."""
    GOOD = "from kivy.app import App\n\n\nclass DemoApp(App):\n    pass\n\n\nDemoApp().run()\n"

    def run_mode(self, launched, is_running):
        from pyforge import paths
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        (paths.workspace() / "main.py").write_text(self.GOOD)
        saved = kivyhost.launch_result, kivyhost.is_running, kivyhost.stop
        kivyhost.launch_result = lambda *a, **k: launched
        kivyhost.is_running = is_running
        kivyhost.stop = lambda **k: 0
        try:
            log = logbuf.LogBuffer()
            r = runner_mod.Runner(log)
            r.run("main.py", "kivy")
            end = time.time() + 5
            while time.time() < end and r.state["running"]:
                time.sleep(0.02)
            self.assertFalse(r.state["running"])
            return "\n".join(log.read()[1])
        finally:
            kivyhost.launch_result, kivyhost.is_running, kivyhost.stop = saved

    def test_real_host_streams_output_until_it_closes(self):
        d = Path(tempfile.mkdtemp())
        (d / kivyhost.LOG_FILE).write_text("hello from kivy\nsecond line\n")
        polls = iter([True, True, False])
        out = self.run_mode(kivyhost.Launched(True, ["second Activity: running in process 'x:kivy' (pid 5)"], d, "kivy"),
                            lambda files_dir=None: next(polls, False))
        self.assertIn("Checking the Kivy project:", out)
        self.assertIn("[ok]    App class: DemoApp", out)
        self.assertIn("hello from kivy", out)
        self.assertIn("second line", out)
        self.assertIn("--- Kivy closed ---", out)
        self.assertNotIn("GitHub", out)
        self.assertNotIn("no Kivy runtime", out)

    def test_spike_build_points_at_the_github_build(self):
        out = self.run_mode(kivyhost.Launched(True, ["second Activity: running"], Path(tempfile.mkdtemp()), "spike"),
                            lambda files_dir=None: False)
        self.assertIn("no Kivy runtime", out)
        self.assertNotIn("GitHub", out)
        self.assertNotIn("--- Kivy closed ---", out)
