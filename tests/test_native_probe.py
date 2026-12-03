"""Tests for tools/compare_native_libs.py using small synthetic APKs."""
import importlib.util, io, sys, tempfile, unittest, zipfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("compare_native_libs", ROOT / "tools" / "compare_native_libs.py")
cnl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cnl)


def apk(files):
    path = Path(tempfile.mkdtemp()) / "x.apk"
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return str(path)


CHAQUOPY = {"lib/arm64-v8a/libpython3.12.so": b"py312", "lib/arm64-v8a/libchaquopy_java.so": b"j",
            "lib/arm64-v8a/libc++_shared.so": b"cxx", "assets/x.txt": b"ignored", "lib/arm64-v8a/notes.txt": b"ignored"}
KIVY = {"lib/arm64-v8a/libpython3.14.so": b"py314", "lib/arm64-v8a/libSDL2.so": b"sdl",
        "lib/arm64-v8a/libmain.so": b"m", "lib/arm64-v8a/libc++_shared.so": b"cxx", "lib/x86_64/libSDL2.so": b"sdl"}


class Compare(unittest.TestCase):
    def test_lists_only_native_libs_per_abi(self):
        libs = cnl.native_libs(apk(CHAQUOPY))
        self.assertEqual(sorted(libs["arm64-v8a"]), ["libc++_shared.so", "libchaquopy_java.so", "libpython3.12.so"])
        self.assertEqual(cnl.python_versions(libs), ["3.12"])

    def test_different_python_versions_and_identical_shared_lib_is_ok(self):
        code, text = cnl.report("a", cnl.native_libs(apk(CHAQUOPY)), "b", cnl.native_libs(apk(KIVY)))
        self.assertEqual(code, 0)
        self.assertIn("same file in both (merge keeps one): arm64-v8a/libc++_shared.so", text)
        self.assertIn("CPython 3.12", text)
        self.assertIn("CPython 3.14", text)
        self.assertIn("no conflicting library names", text)

    def test_same_name_different_bytes_is_a_conflict(self):
        clash = dict(KIVY, **{"lib/arm64-v8a/libpython3.12.so": b"other build"})
        code, text = cnl.report("a", cnl.native_libs(apk(CHAQUOPY)), "b", cnl.native_libs(apk(clash)))
        self.assertEqual(code, 1)
        self.assertIn("CONFLICT arm64-v8a/libpython3.12.so", text)

    def test_no_common_abi(self):
        code, text = cnl.report("a", cnl.native_libs(apk(CHAQUOPY)), "b",
                                cnl.native_libs(apk({"lib/x86_64/libSDL2.so": b"s"})))
        self.assertEqual(code, 2)
        self.assertIn("No ABI in common", text)

    def test_main_exit_codes(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cnl.main(["x", apk(CHAQUOPY), apk(KIVY)]), 0)
            self.assertEqual(cnl.main(["x"]), 2)


if __name__ == "__main__":
    unittest.main()


class ProbeWorkflow(unittest.TestCase):
    def test_probe_reuses_the_build_and_compares_both_apks(self):
        wf = (ROOT / ".github/workflows/native-libs-probe.yml").read_text()
        build = (ROOT / ".github/workflows/build.yml").read_text()
        self.assertIn("workflow_call:", build)
        self.assertIn("uses: ./.github/workflows/build.yml", wf)
        self.assertIn("needs: [pyforge, kivy-runtime]", wf)
        for name in ("pyforge-debug-apk", "kivy-runtime-apk"):
            self.assertIn(f"name: {name}", wf if name == "kivy-runtime-apk" else build)
            self.assertIn(name, wf)
        self.assertIn("tools/compare_native_libs.py", wf)


class RetryScript(unittest.TestCase):
    def run_retry(self, attempts, script):
        import os, subprocess
        env = dict(os.environ, RETRY_SLEEP="0")
        return subprocess.run(["bash", str(ROOT / "tools/retry.sh"), str(attempts), "bash", "-c", script],
                              capture_output=True, text=True, env=env)

    def test_retries_until_the_command_succeeds(self):
        counter = Path(tempfile.mkdtemp()) / "n"
        script = f'n=$(cat {counter} 2>/dev/null || echo 0); echo $((n+1)) > {counter}; [ "$n" -ge 2 ]'
        r = self.run_retry(5, script)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.count("failed"), 2)

    def test_gives_up_after_the_last_attempt(self):
        r = self.run_retry(2, "exit 7")
        self.assertEqual(r.returncode, 1)
        self.assertIn("attempt 2/2 failed", r.stdout)

    def test_workflows_use_it_for_the_gradle_builds(self):
        for name in ("build.yml", "build-kivy.yml"):
            wf = (ROOT / ".github/workflows" / name).read_text()
            self.assertIn("tools/retry.sh 3 briefcase build android --no-input", wf)
        self.assertIn("retry.sh\" 3 kivyforge build", (ROOT / ".github/workflows/build-kivy.yml").read_text())
