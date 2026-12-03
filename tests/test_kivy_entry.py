"""Tests for the Kivy host's entry module (android_extra/kivy_host_app/src/pyforge_kivy_entry.py) and for
the pieces of the Kivy build that must agree with each other."""
import importlib.util, os, re, sys, tempfile, tomllib, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
spec = importlib.util.spec_from_file_location("pyforge_kivy_entry", ROOT / "android_extra/kivy_host_app/src/pyforge_kivy_entry.py")
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)

from pyforge import kivyhost  # noqa: E402


class Entry(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.log = self.dir / "k.log"
        self.finished = []

    def run_script(self, code, **extra):
        script = self.dir / "main.py"
        script.write_text(code)
        env = {entry.ENV_SCRIPT: str(script), entry.ENV_PROJECT: str(self.dir), entry.ENV_LOG: str(self.log), **extra}
        before = (sys.stdout, sys.stderr, sys.argv[:], sys.path[:], os.getcwd())
        rc = entry.run(env, finish=lambda: self.finished.append(1))
        self.assertEqual((sys.stdout, sys.stderr, sys.argv, sys.path, os.getcwd()), before)  # all restored
        return rc

    def test_runs_the_script_as_main_in_the_project_and_logs_output(self):
        rc = self.run_script("import os, sys\nprint('hi', __name__, os.getcwd() == os.path.dirname(__file__), sys.argv == [__file__])\n"
                             "print('oops', file=sys.stderr)\n")
        self.assertEqual(rc, 0)
        text = self.log.read_text()
        self.assertIn("hi __main__ True True", text)
        self.assertIn("oops", text)
        self.assertEqual(self.finished, [1])

    def test_traceback_goes_to_the_log_and_gives_exit_code_1(self):
        rc = self.run_script("raise ValueError('boom')\n")
        self.assertEqual(rc, 1)
        self.assertIn("ValueError: boom", self.log.read_text())
        self.assertEqual(self.finished, [1])

    def test_sys_exit_code_is_passed_on(self):
        self.assertEqual(self.run_script("import sys\nsys.exit(3)\n"), 3)
        self.assertEqual(self.run_script("import sys\nsys.exit()\n"), 0)

    def test_project_modules_can_be_imported(self):
        (self.dir / "helper.py").write_text("VALUE = 'from helper'\n")
        self.assertEqual(self.run_script("import helper\nprint(helper.VALUE)\n"), 0)
        self.assertIn("from helper", self.log.read_text())
        sys.modules.pop("helper", None)

    def test_site_packages_are_importable_but_come_last(self):
        site = self.dir / "site"
        site.mkdir()
        (site / "purepkg.py").write_text("NAME = 'pure'\n")
        rc = self.run_script("import sys, purepkg\nprint(purepkg.NAME, sys.path[0] == sys.path[0], sys.path.index(%r) > 0)\n" % str(site),
                             **{entry.ENV_SITE: str(site)})
        self.assertEqual(rc, 0)
        self.assertIn("pure", self.log.read_text())
        sys.modules.pop("purepkg", None)

    def test_missing_site_dir_is_ignored(self):
        self.assertEqual(self.run_script("print('ok')\n", **{entry.ENV_SITE: str(self.dir / "nope")}), 0)

    def test_no_script_is_reported(self):
        rc = entry.run({entry.ENV_LOG: str(self.log)}, finish=lambda: None)
        self.assertEqual(rc, 2)
        self.assertIn("PYFORGE_SCRIPT is not set", self.log.read_text())


class StaysInSync(unittest.TestCase):
    java = (ROOT / "android_extra/kivy_host/java/dev/pyforge/kivyhost/KivyActivity.java").read_text()

    def const(self, name):
        return re.search(rf'{name}\s*=\s*"([^"]+)"', self.java).group(1)

    def test_real_activity_matches_python(self):
        self.assertIn("package dev.pyforge.kivyhost;", self.java)
        self.assertIn("class KivyActivity extends PythonActivity", self.java)
        for name in ("EXTRA_SCRIPT", "EXTRA_PROJECT", "EXTRA_SITE", "STATUS_FILE", "LOG_FILE"):
            self.assertEqual(self.const(name), getattr(kivyhost, name))
        self.assertEqual(self.const("ENV_SCRIPT"), entry.ENV_SCRIPT)
        self.assertEqual(self.const("ENV_PROJECT"), entry.ENV_PROJECT)
        self.assertEqual(self.const("ENV_SITE"), entry.ENV_SITE)
        self.assertEqual(self.const("ENV_LOG"), entry.ENV_LOG)

    def test_both_activities_report_host_and_closed_state(self):
        spike = (ROOT / "android_extra/java/dev/pyforge/kivyhost/KivyActivity.java").read_text()
        for src, host in ((spike, "host=spike"), (self.java, "host=kivy")):
            self.assertIn(host, src)
            self.assertIn("state=open", src)
            self.assertIn("state=closed", src)
        # the real host writes "closed" before SDL's onDestroy, which may end the process
        self.assertLess(self.java.index("state=closed"), self.java.index("super.onDestroy()"))

    def test_process_ends_with_the_activity_so_python_is_never_started_twice(self):
        # a second CPython start in the same process leaves kivy._clock half-initialised
        self.assertIn("Process.killProcess(Process.myPid())", self.java)
        self.assertLess(self.java.index("super.onDestroy()"), self.java.index("Process.killProcess(Process.myPid())"))

    def test_env_is_set_before_the_native_launcher_starts(self):
        self.assertLess(self.java.index("Os.setenv(ENV_SCRIPT"), self.java.index("super.onCreate(savedInstanceState)"))

    def test_host_app_config(self):
        cfg = tomllib.loads((ROOT / "android_extra/kivy_host_app/pyproject.toml").read_text())
        self.assertEqual(cfg["tool"]["kivy"]["entry_point"], "main")
        self.assertEqual(cfg["tool"]["kivy"]["android"]["abis"], ["arm64_v8a"])  # the graft copies lib/arm64-v8a only
        main = (ROOT / "android_extra/kivy_host_app/src/main.py").read_text()
        self.assertIn("pyforge_kivy_entry.run()", main)

    def test_workflow_grafts_between_create_and_build_and_real_activity_wins(self):
        wf = (ROOT / ".github/workflows/build-kivy.yml").read_text()
        create, graft, build = (wf.index(s) for s in ("briefcase create android", "Graft the Kivy runtime", "briefcase build android"))
        self.assertTrue(create < graft < build)
        spike, kivy, real = (wf.index(s) for s in ("cp -r android_extra/java/.", "cp -r kivy-host/java/.", "cp -r android_extra/kivy_host/java/."))
        self.assertTrue(spike < kivy < real)  # the real KivyActivity is copied last, over the spike
        # the generated project comes from the APK's location, never from the first settings.gradle (the
        # python.org runtime's testbed has one too: that broke the first run)
        self.assertNotIn("-name 'settings.gradle", wf)  # no search for settings.gradle
        self.assertIn("gen=${apk%/app/build/outputs/apk/debug/*}", wf)
        self.assertIn("$gen/app/src/main/java/org/kivy/android/PythonActivity.java", wf)
        self.assertIn("gradle-extra.gradle", wf)
        self.assertTrue((ROOT / "android_extra/kivy_host/gradle-extra.gradle").is_file())


if __name__ == "__main__":
    unittest.main()
