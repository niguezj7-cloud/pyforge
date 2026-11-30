"""Desktop tests for the parts that don't need Android: package manager, jnius shim,
HTTP API and the Flet interception. Run:  python -m unittest discover -s tests -v"""
import asyncio, contextlib, io, json, os, sys, tempfile, time, types, unittest, urllib.error, urllib.request, zipfile
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "pyforge" / "compat"))
os.environ["PYFORGE_HOME"] = tempfile.mkdtemp()

from pyforge import display, ghpush, logbuf, paths, pkgmgr, projectgen, runner as runner_mod, server  # noqa: E402


def make_wheel(path, name, version, files, requires=()):
    with zipfile.ZipFile(path, "w") as z:
        for rel, text in files.items():
            z.writestr(rel, text)
        meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
        z.writestr(f"{name}-{version}.dist-info/METADATA", meta)


class PkgMgr(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        paths.set_home(self.tmp)
        self.log = logbuf.LogBuffer()
        make_wheel(self.tmp / "a.whl", "alpha", "1.0", {"alpha/__init__.py": "X=1", "shared/s.py": ""}, ["beta>=1", "gamma; extra == 'x'", "delta; python_version < '3'"])
        make_wheel(self.tmp / "b.whl", "beta", "1.2", {"beta/__init__.py": "", "shared/s.py": ""})
        self.wheels = {"alpha": ("1.0", self.tmp / "a.whl"), "beta": ("1.2", self.tmp / "b.whl")}
        self._pick, self._dl = pkgmgr._pick, pkgmgr._download
        pkgmgr._pick = lambda name, spec, log: ("test", self.wheels[name][0], name + ".whl", name, None)
        pkgmgr._download = lambda url, fn, sha, log: self.wheels[url][1]

    def tearDown(self):
        pkgmgr._pick, pkgmgr._download = self._pick, self._dl
        sys.path[:] = [p for p in sys.path if p != str(paths.site_dir())]

    def test_install_resolves_deps_and_skips_extras_and_markers(self):
        done = pkgmgr.install(["alpha"], self.log)
        self.assertEqual(sorted(done), ["alpha 1.0", "beta 1.2"])
        self.assertTrue((paths.site_dir() / "beta" / "__init__.py").exists())
        self.assertEqual([p["name"] for p in pkgmgr.list_installed() if p["requested"]], ["alpha"])

    def test_uninstall_keeps_files_shared_with_other_packages(self):
        pkgmgr.install(["alpha"], self.log)
        pkgmgr.uninstall("alpha", self.log)
        self.assertFalse((paths.site_dir() / "alpha").exists())
        self.assertTrue((paths.site_dir() / "shared" / "s.py").exists())  # still owned by beta
        pkgmgr.uninstall("beta", self.log)
        self.assertFalse((paths.site_dir() / "shared").exists())

    def test_rejects_path_traversal(self):
        make_wheel(self.tmp / "evil.whl", "evil", "1", {"../escape.py": "x"})
        with self.assertRaises(pkgmgr.InstallError):
            pkgmgr._extract(self.tmp / "evil.whl", paths.site_dir())

    def test_wheel_tag_classification(self):
        self.assertTrue(pkgmgr._is_pure("six-1.16.0-py2.py3-none-any.whl"))
        self.assertTrue(pkgmgr._is_pure("rich-13.7.1-py3-none-any.whl"))
        self.assertFalse(pkgmgr._is_pure("numpy-1.26.4-cp311-cp311-manylinux_2_17_x86_64.whl"))
        tag = "cp%d%d" % sys.version_info[:2]
        self.assertTrue(pkgmgr._is_native(f"numpy-1.26.2-{tag}-{tag}-android_21_{pkgmgr._android_arch()}.whl"))
        self.assertFalse(pkgmgr._is_native(f"numpy-1.26.2-{tag}-{tag}-android_21_x86.whl"))


class FakeJava(types.ModuleType):
    pass


class JniusShim(unittest.TestCase):
    def setUp(self):
        class Meta(type):
            pass

        def dynamic_proxy(*ifaces):
            return Meta("Proxy", (), {"ifaces": ifaces})

        j = FakeJava("java")
        j.jclass = lambda n: ("jclass", n)
        j.cast = lambda t, o: ("cast", t, o)
        j.dynamic_proxy = dynamic_proxy
        sys.modules["java"] = j
        bridge = types.ModuleType("_pyforge_bridge")
        bridge.get_activity = lambda: "ACTIVITY"
        sys.modules["_pyforge_bridge"] = bridge
        sys.modules.pop("jnius", None)
        import jnius
        self.jnius = jnius

    def test_activity_idiom(self):
        self.assertEqual(self.jnius.autoclass("org.kivy.android.PythonActivity").mActivity, "ACTIVITY")
        self.assertEqual(self.jnius.autoclass("org/renpy/android/PythonActivity").mActivity, "ACTIVITY")

    def test_plain_class_and_cast(self):
        self.assertEqual(self.jnius.autoclass("java/lang/String"), ("jclass", "java.lang.String"))
        self.assertEqual(self.jnius.cast("android.app.Activity", 1), ("cast", ("jclass", "android.app.Activity"), 1))

    def test_python_java_class_builds_proxy_with_aliases(self):
        J = self.jnius

        class R(J.PythonJavaClass):
            __javainterfaces__ = ["java/lang/Runnable"]

            @J.java_method("()V", name="run")
            def go(self):
                return 42

        self.assertEqual(R.ifaces, (("jclass", "java.lang.Runnable"),))
        self.assertEqual(R().run(), 42)

    def test_low_level_api_gives_clear_error(self):
        with self.assertRaises(NotImplementedError):
            self.jnius.MetaJavaClass


class Server(unittest.TestCase):
    def setUp(self):
        paths.set_home(tempfile.mkdtemp())
        self.log = logbuf.LogBuffer()
        self.calls = []
        fake = types.SimpleNamespace(state={"running": False}, run=lambda n, b: self.calls.append((n, b)), stop=lambda: None)
        self.port, self.token, self.httpd = server.start(fake, self.log)
        self.base = f"http://127.0.0.1:{self.port}"
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def tearDown(self):
        self.httpd.shutdown()

    def req(self, path, method="GET", data=None, opener=None):
        r = urllib.request.Request(self.base + path, data=data, method=method)
        return (opener or self.opener).open(r)

    def test_requires_token(self):
        for opener in (urllib.request.build_opener(),):
            with self.assertRaises(urllib.error.HTTPError) as c:
                self.req("/api/files", opener=opener)
            self.assertEqual(c.exception.code, 403)
        self.assertEqual(self.req(f"/?t={self.token}").status, 200)  # sets cookie, redirects to /
        self.assertEqual(json.load(self.req("/api/files")), [])

    def test_files_and_run(self):
        self.req(f"/?t={self.token}")
        self.req("/api/file?name=a.py", "PUT", b"print(1)")
        self.assertEqual(self.req("/api/file?name=a.py").read(), b"print(1)")
        with self.assertRaises(urllib.error.HTTPError):
            self.req("/api/file?name=../x.py", "PUT", b"x")
        self.req("/api/run", "POST", json.dumps({"name": "a.py", "backend": "flet"}).encode())
        self.assertEqual(self.calls, [("a.py", "flet")])
        self.req("/api/new", "POST", json.dumps({"name": "t.py", "template": "Toga: hello"}).encode())
        self.assertIn(b"def build(app)", self.req("/api/file?name=t.py").read())


class FletInterception(unittest.TestCase):
    def test_captures_target_and_serves_asgi(self):
        paths.set_home(tempfile.mkdtemp())
        sentinel = object()
        ft = types.ModuleType("flet")
        ft.run = lambda main=None, **kw: sentinel if kw.get("export_asgi_app") else self.fail("real run() must not start a server")
        ft.app = ft.run
        servers = []

        class Server_:
            started = True
            should_exit = False

            def __init__(self, config):
                self.config = config
                servers.append(self)

            async def serve(self):
                while not self.should_exit:
                    await asyncio.sleep(0.01)

        uv = types.ModuleType("uvicorn")
        uv.Config = lambda app, **kw: types.SimpleNamespace(app=app, **kw)
        uv.Server = Server_
        sys.modules.update(flet=ft, uvicorn=uv)
        (paths.workspace() / "m.py").write_text("import flet as ft\ndef main(page): pass\nft.run(main)\nprint('ran')\n")
        log = logbuf.LogBuffer()
        r = runner_mod.Runner(log)
        with contextlib.redirect_stdout(log):
            r.run("m.py", "flet")
            for _ in range(200):
                if r.state["url"]:
                    break
                time.sleep(0.02)
        self.assertTrue(r.state["url"].startswith("http://127.0.0.1:"))
        self.assertIs(servers[0].config.app, sentinel)
        self.assertIn("ran", log.read()[1])
        r.stop()
        self.assertTrue(servers[0].should_exit)
        self.assertIsNot(ft.run, None)

    def test_script_without_run_reports_error(self):
        paths.set_home(tempfile.mkdtemp())
        ft = types.ModuleType("flet")
        ft.run = ft.app = lambda *a, **k: None
        sys.modules["flet"] = ft
        (paths.workspace() / "n.py").write_text("x = 1\n")
        log = logbuf.LogBuffer()
        r = runner_mod.Runner(log)
        r.run("n.py", "flet")
        time.sleep(0.3)
        self.assertIn("never called", " ".join(log.read()[1]))
        self.assertFalse(r.state["running"])



class StopKillsEverything(unittest.TestCase):
    """Stop must end child processes and stray threads, but leave PyForge's own threads alone."""

    def test_kills_child_process_and_thread(self):
        import subprocess, threading
        from pyforge import procs
        t_before, p_before = procs.thread_idents(), procs.descendants()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        stop = threading.Event()

        def spin():
            while not stop.is_set():
                time.sleep(0.01)

        th = threading.Thread(target=spin, daemon=True)
        th.start()
        self.assertIn(child.pid, procs.descendants())
        killed = procs.kill_new_processes(p_before)
        left = procs.join_all(procs.interrupt_new_threads(t_before), 2)
        child.wait(timeout=5)
        self.assertIn(child.pid, killed)
        self.assertIsNotNone(child.returncode)
        self.assertEqual(left, [])
        th.join(2)
        self.assertFalse(th.is_alive())

    def test_protected_threads_survive(self):
        import threading
        from pyforge import procs
        before = procs.thread_idents()
        stop = threading.Event()
        keep = threading.Thread(target=lambda: stop.wait(5), daemon=True, name="pyforge-pip")
        keep.start()
        self.assertEqual(procs.interrupt_new_threads(before), [])
        self.assertTrue(keep.is_alive())
        stop.set()
        keep.join(2)

    def test_runner_stop_cleans_up_after_script(self):
        import threading
        from pyforge import procs
        r = runner_mod.Runner(logbuf.LogBuffer())
        r._threads_before, r._procs_before = procs.thread_idents(), procs.descendants()
        g = {}
        exec(compile(
            "import subprocess, sys, threading, time\n"
            "CHILD = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "def spin():\n    while True: time.sleep(0.01)\n"
            "threading.Thread(target=spin, daemon=True, name='userthread').start()\n", "s", "exec"), g)
        self.assertEqual(r.stop(), 0)
        g["CHILD"].wait(timeout=5)
        self.assertFalse(any(t.name == "userthread" and t.is_alive() for t in threading.enumerate()))


class FileNamesAndPerms(unittest.TestCase):
    def test_safe_and_unique_names(self):
        self.assertEqual(paths.safe_name("my script (1).py"), "my script _1_.py")
        self.assertEqual(paths.safe_name("../../x.py"), "x.py")
        self.assertEqual(paths.safe_name(""), "picked_file")
        self.assertTrue(server.NAME_RE.match(paths.safe_name("a" * 200 + ".py")))
        d = Path(tempfile.mkdtemp())
        (d / "a.py").write_text("")
        self.assertEqual(paths.unique_name(d, "a.py"), "a_1.py")
        (d / "a_1.py").write_text("")
        self.assertEqual(paths.unique_name(d, "a.py"), "a_2.py")
        self.assertEqual(paths.unique_name(d, "b.py"), "b.py")

    def test_permission_groups_by_android_version(self):
        from pyforge import perms
        self.assertEqual(perms.needed("camera", 34), ["android.permission.CAMERA"])
        self.assertEqual(perms.needed("microphone", 28), ["android.permission.RECORD_AUDIO"])
        self.assertEqual(perms.needed("notifications", 32), [])
        self.assertEqual(perms.needed("notifications", 33), ["android.permission.POST_NOTIFICATIONS"])
        self.assertEqual(len(perms.needed("media", 33)), 3)
        self.assertEqual(perms.needed("media", 31), ["android.permission.READ_EXTERNAL_STORAGE"])
        self.assertEqual(perms.needed("storage", 33), [])  # special all-files screen
        self.assertEqual(len(perms.needed("storage", 28)), 2)
        self.assertEqual({g["granted"] for g in perms.snapshot()}, {None})  # not on Android


class Projects(unittest.TestCase):
    def setUp(self):
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)

    def tearDown(self):
        paths.set_root(None)

    def test_script_can_import_siblings_and_read_data_files(self):
        proj = Path(tempfile.mkdtemp())  # lives outside the workspace: "run in place"
        (proj / "pkg").mkdir()
        (proj / "pkg" / "__init__.py").write_text("VALUE = 41\n")
        (proj / "helper.py").write_text("def add(): return 1\n")
        (proj / "data.txt").write_text("hello")
        (proj / "main.py").write_text(
            "import helper\nfrom pkg import VALUE\nOUT = (helper.add() + VALUE, open('data.txt').read())\n")
        paths.set_root(proj)
        self.assertEqual(paths.project_info()["inplace"], True)
        self.assertEqual(paths.list_files(), ["data.txt", "helper.py", "main.py", "pkg/__init__.py"])
        r = runner_mod.Runner(logbuf.LogBuffer())
        path = paths.resolve("main.py")
        r._prepare_paths(path)
        try:
            self.assertEqual(r._exec(path)["OUT"], (42, "hello"))
        finally:
            for m in ("helper", "pkg"):
                sys.modules.pop(m, None)
            r._prepare_paths(path)
            for e in r._path_entries:
                sys.path.remove(e)

    def test_switching_projects_does_not_leak_modules_between_them(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (a / "util.py").write_text("WHO = 'a'\n")
        (b / "util.py").write_text("WHO = 'b'\n")
        for d in (a, b):
            (d / "main.py").write_text("import util\nOUT = util.WHO\n")
        r = runner_mod.Runner(logbuf.LogBuffer())
        got = []
        for d in (a, b):
            paths.set_root(d)
            path = paths.resolve("main.py")
            r._prepare_paths(path)
            r._purge_user_modules()
            got.append(r._exec(path)["OUT"])
        for e in r._path_entries:
            sys.path.remove(e)
        sys.modules.pop("util", None)
        self.assertEqual(got, ["a", "b"])

    def test_paths_cannot_escape_the_project(self):
        for bad in ("../x.py", "pkg/../../x.py", "/etc/passwd", ".hidden", ""):
            with self.assertRaises(ValueError):
                paths.resolve(bad)
        self.assertEqual(paths.resolve("pkg/mod.py").name, "mod.py")

    def test_docid_to_path(self):
        from pyforge import filepick
        self.assertEqual(filepick.docid_to_path("primary:Download/proj/main.py"), "/storage/emulated/0/Download/proj/main.py")
        self.assertEqual(filepick.docid_to_path("1A2B-3C4D:code"), "/storage/1A2B-3C4D/code")
        self.assertEqual(filepick.docid_to_path("primary:"), "/storage/emulated/0")
        with self.assertRaises(ValueError):
            filepick.docid_to_path("primary:../../data")


class ProjectApi(unittest.TestCase):
    def test_project_routes_and_nested_files(self):
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        (paths.workspace() / "demo" / "sub").mkdir(parents=True)
        (paths.workspace() / "demo" / "sub" / "m.py").write_text("x = 1")
        stopped = []
        fake = types.SimpleNamespace(state={"running": False}, run=lambda n, b: None, stop=lambda: stopped.append(1))
        token = "tok"
        httpd = __import__("http.server", fromlist=["x"]).ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(fake, logbuf.LogBuffer(), token))
        import threading
        threading.Thread(target=httpd.serve_forever, daemon=True, name="pyforge-http").start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def call(path, method="GET", body=None):
            req = urllib.request.Request(base + path, data=body, method=method, headers={"Cookie": f"pf={token}"})
            return json.loads(urllib.request.urlopen(req).read() or b"null")

        try:
            self.assertEqual(call("/api/project")["projects"], ["demo"])
            call("/api/project", "POST", json.dumps({"name": "demo"}).encode())
            self.assertEqual(call("/api/files"), ["sub/m.py"])
            self.assertEqual(stopped, [1])  # switching stops the running script
            with self.assertRaises(urllib.error.HTTPError):
                call("/api/project", "POST", json.dumps({"name": "nope"}).encode())
            call("/api/new", "POST", json.dumps({"name": "sub/deeper/n.py"}).encode())
            self.assertIn("sub/deeper/n.py", call("/api/files"))
        finally:
            httpd.shutdown()
            paths.set_root(None)



class ProjectGen(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.log = logbuf.LogBuffer()

    def write(self, rel, text="", root=None):
        p = (root or self.root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def opts(self, **kw):
        base = {"name": "Demo App", "app_id": "dev.pyforge.demo_app", "framework": "flet", "entry": "main.py",
                "libs": ["requests"], "repo": "demo-app", "private": True}
        base.update(kw)
        return base

    def test_detect_framework_libs_and_entry(self):
        self.write("main.py", "import flet as ft\nimport helper\nimport requests\nimport cv2\nfrom PIL import Image\nimport os\n")
        self.write("helper.py", "import numpy\n")
        self.write("requirements.txt", "rich==13.7.1  # pretty\n-r other.txt\n")
        d = projectgen.detect(self.root)
        self.assertEqual((d["framework"], d["entry"]), ("flet", "main.py"))
        for lib in ("requests", "opencv-python", "pillow", "numpy", "rich==13.7.1"):
            self.assertIn(lib, d["libs"])
        for not_lib in ("flet", "helper", "os"):
            self.assertNotIn(not_lib, d["libs"])
        self.assertEqual(d["app_id"].split(".")[:2], ["dev", "pyforge"])

    def test_detect_other_frameworks_and_warnings(self):
        self.write("a.py", "import toga\n")
        self.assertEqual(projectgen.detect(self.root)["framework"], "toga")
        k = Path(tempfile.mkdtemp())
        self.write("app.py", "from kivymd.app import MDApp\nfrom jnius import autoclass\n", root=k)
        d = projectgen.detect(k)
        self.assertEqual((d["framework"], d["entry"]), ("kivy", "app.py"))
        self.assertTrue(any("jnius" in w for w in d["warnings"]))
        self.assertEqual(projectgen.detect(Path(tempfile.mkdtemp()))["framework_guess"], False)

    def test_flet_project_files_are_valid(self):
        import tomllib
        import yaml
        self.write("main.py", "import flet as ft\n")
        self.write("other.py", "import flet as ft\n")
        r = projectgen.generate(self.root, self.opts(entry="other.py"))
        self.assertIn(".github/workflows/build.yml", r["written"])
        cfg = tomllib.loads((self.root / "pyproject.toml").read_text())
        self.assertTrue(any(d.startswith("flet") for d in cfg["project"]["dependencies"]))
        self.assertIn("requests", cfg["project"]["dependencies"])
        self.assertEqual(cfg["tool"]["flet"]["org"], "dev.pyforge")
        self.assertEqual(cfg["tool"]["flet"]["app"]["module"], "other.py")
        wf = yaml.safe_load((self.root / ".github/workflows/build.yml").read_text())
        steps = wf["jobs"]["apk"]["steps"]
        self.assertTrue(any("flet build apk" in st.get("run", "") and "--module-name other.py" in st["run"] for st in steps))
        self.assertTrue(any(st.get("uses", "").startswith("actions/upload-artifact") for st in steps))
        self.assertEqual(json.loads((self.root / "pyforge.json").read_text())["entry"], "other.py")

    def test_kivy_project_files(self):
        import configparser
        import yaml
        self.write("app.py", "from kivy.app import App\n")
        r = projectgen.generate(self.root, self.opts(framework="kivy", entry="app.py", libs=["kivymd", "requests>=2", "pymunk==6.6.0"]))
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(self.root / "buildozer.spec")
        self.assertEqual(cp["app"]["package.name"], "demo_app")
        self.assertEqual(cp["app"]["package.domain"], "dev.pyforge")
        self.assertEqual(cp["app"]["requirements"], "python3,kivy,kivymd,requests,pymunk==6.6.0")
        self.assertTrue(any("version range" in w for w in r["warnings"]))
        self.assertIn("app.py", (self.root / "main.py").read_text())  # main.py shim
        wf = yaml.safe_load((self.root / ".github/workflows/build.yml").read_text())
        self.assertTrue(any("buildozer" in st.get("run", "") for st in wf["jobs"]["apk"]["steps"]))
        # a main.py of the user's own is never replaced by the shim
        k = Path(tempfile.mkdtemp())
        self.write("main.py", "print('mine')\n", root=k)
        self.write("app.py", "from kivy.app import App\n", root=k)
        with self.assertRaises(ValueError):
            projectgen.generate(k, self.opts(framework="kivy", entry="app.py"))

    def test_toga_project_copy_and_launcher(self):
        import tomllib
        self.write("main.py", "import toga\nclass W:\n    pass\ndef build(app):\n    return 'WIDGET'\n")
        self.write("data/x.txt", "hi")
        self.write("notes.apk", "x")
        projectgen.generate(self.root, self.opts(framework="toga", libs=[]))
        cfg = tomllib.loads((self.root / "pyproject.toml").read_text())
        app = cfg["tool"]["briefcase"]["app"]["demo_app"]
        self.assertEqual(app["sources"], ["src/demo_app"])
        self.assertEqual(cfg["tool"]["briefcase"]["bundle"], "dev.pyforge")
        self.assertTrue((self.root / "LICENSE").exists())
        pkg = self.root / "src" / "demo_app"
        self.assertTrue((pkg / "main.py").exists() and (pkg / "data" / "x.txt").exists())
        self.assertFalse((pkg / "notes.apk").exists())
        # the generated launcher really runs the entry's build(app)
        toga = types.ModuleType("toga")

        class App:
            def __init__(self, name, app_id):
                self.formal_name, self.app_id = name, app_id

        class MainWindow:
            def __init__(self, title):
                self.title, self.content = title, None

            def show(self):
                pass

        toga.App, toga.MainWindow = App, MainWindow
        saved = sys.modules.get("toga")
        sys.modules["toga"] = toga
        sys.path.insert(0, str(self.root / "src"))
        try:
            import importlib
            mod = importlib.import_module("demo_app.pyforge_app")
            app = mod.main()
            app.startup()
            self.assertEqual(app.main_window.content, "WIDGET")
            self.assertEqual(app.main_window.title, "Demo App")
        finally:
            sys.path.remove(str(self.root / "src"))
            for m in [m for m in sys.modules if m.startswith("demo_app")]:
                del sys.modules[m]
            if saved is not None:
                sys.modules["toga"] = saved
            else:
                sys.modules.pop("toga", None)
        # regenerating refreshes the copy and stays idempotent
        self.write("extra.py", "x = 1\n")
        projectgen.generate(self.root, self.opts(framework="toga", libs=[]))
        self.assertTrue((pkg / "extra.py").exists())
        self.assertEqual(sum(1 for _ in (self.root / "src").iterdir()), 1)

    def test_users_own_files_are_kept(self):
        self.write("main.py", "import flet as ft\n")
        self.write("pyproject.toml", "[project]\nname='mine'\n")
        self.write(".github/workflows/mine.yml", "name: mine\n")
        r = projectgen.generate(self.root, self.opts())
        self.assertIn("pyproject.toml", r["kept"])
        self.assertEqual((self.root / "pyproject.toml").read_text(), "[project]\nname='mine'\n")
        self.assertFalse((self.root / ".github/workflows/build.yml").exists())
        self.assertTrue(any("mine.yml" in w for w in r["warnings"]))
        # our own generated files do get refreshed
        d = Path(tempfile.mkdtemp())
        self.write("main.py", "import flet as ft\n", root=d)
        projectgen.generate(d, self.opts())
        projectgen.generate(d, self.opts(name="Renamed"))
        self.assertIn("Renamed", (d / "pyproject.toml").read_text())

    def test_bad_options_are_rejected(self):
        self.write("main.py", "import flet as ft\n")
        self.write("sub/x.py", "import flet as ft\n")
        for bad in ({"app_id": "Bad.Id"}, {"app_id": "single"}, {"name": ""}, {"framework": "qt"},
                    {"entry": "missing.py"}, {"entry": "../x.py"}, {"libs": ['evil"\nx = 1']},
                    {"entry": "sub/x.py"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                projectgen.generate(self.root, self.opts(**bad))
        self.assertFalse((self.root / "pyproject.toml").exists())

    def test_collect_files_filters(self):
        for rel in ("main.py", ".gitignore", ".github/workflows/build.yml", "assets/a.png", "pkg/m.py"):
            self.write(rel, "x")
        for rel in (".env", "build/out.txt", ".git/config", "__pycache__/m.pyc", "app.apk", "release.keystore", ".secret", "venv/x.py"):
            self.write(rel, "secret")
        got = sorted(p for p, _ in projectgen.collect_files(self.root))
        self.assertEqual(got, [".github/workflows/build.yml", ".gitignore", "assets/a.png", "main.py", "pkg/m.py"])
        old = dict(projectgen.LIMITS)
        projectgen.LIMITS.update(files=2)
        try:
            with self.assertRaises(ValueError):
                projectgen.collect_files(self.root)
        finally:
            projectgen.LIMITS.update(old)


class FakeGitHub:
    """Just enough of the GitHub REST API for ghpush.publish()."""

    def __init__(self, exists=False, same_tree=False):
        self.exists, self.same_tree, self.calls, self.n = exists, same_tree, [], 0

    def __call__(self, method, path, token, body=None, timeout=60):
        self.calls.append((method, path, body))
        if method == "GET" and path == "/repos/me/proj":
            if not self.exists:
                e = ghpush.GitHubError("Not Found")
                e.code = 404
                raise e
            return {"default_branch": "main"}, {}
        if method == "POST" and path == "/user/repos":
            return {"default_branch": "main"}, {}
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "c0"}}, {}
        if path.endswith("/git/commits/c0"):
            return {"tree": {"sha": "t0"}}, {}
        if path.endswith("/git/blobs"):
            self.n += 1
            return {"sha": f"b{self.n}"}, {}
        if path.endswith("/git/trees"):
            self.n += 1
            return {"sha": "t0" if self.same_tree else f"t{self.n}"}, {}
        if path.endswith("/git/commits"):
            return {"sha": "c1abcdef"}, {}
        if method == "PATCH":
            return {}, {}
        raise AssertionError((method, path))


class GitHubPush(unittest.TestCase):
    def setUp(self):
        paths.set_home(tempfile.mkdtemp())
        self.log = logbuf.LogBuffer()
        self._req, self._batch = ghpush._request, ghpush.BATCH_FILES
        ghpush._file().write_text(json.dumps({"token": "ghp_" + "x" * 30, "user": "me"}))

    def tearDown(self):
        ghpush._request, ghpush.BATCH_FILES = self._req, self._batch

    def test_creates_repo_and_commits_in_batches(self):
        fake = ghpush._request = FakeGitHub()
        ghpush.BATCH_FILES = 2
        files = [("a.py", b"print(1)"), ("b.py", b"print(2)"), ("c.py", b"print(3)"),
                 ("img.png", b"\x89PNG\0\1"), ("empty.txt", b"")]
        res = ghpush.publish(files, "proj", True, "msg", self.log, sleep=lambda s: None)
        calls = fake.calls
        create = next(b for m, p, b in calls if p == "/user/repos")
        self.assertEqual((create["name"], create["private"], create["auto_init"]), ("proj", True, True))
        blobs = [b for m, p, b in calls if p.endswith("/git/blobs")]
        self.assertEqual(len(blobs), 2)  # binary + empty file; text goes inline in the tree
        trees = [b for m, p, b in calls if p.endswith("/git/trees")]
        self.assertGreaterEqual(len(trees), 2)
        self.assertEqual(trees[0]["base_tree"], "t0")
        self.assertNotEqual(trees[1]["base_tree"], "t0")  # batches chain on the previous tree
        inline = [e for t in trees for e in t["tree"] if "content" in e]
        self.assertEqual({e["path"] for e in inline}, {"a.py", "b.py", "c.py"})
        commit = next(b for m, p, b in calls if p.endswith("/git/commits") and m == "POST")
        self.assertEqual(commit["parents"], ["c0"])
        patch = next(b for m, p, b in calls if m == "PATCH")
        self.assertEqual(patch, {"sha": "c1abcdef", "force": False})
        self.assertEqual((res["repo"], res["actions"]), ("me/proj", "https://github.com/me/proj/actions"))
        self.assertNotIn("ghp_", "\n".join(self.log.read()[1]))

    def test_existing_repo_and_no_change(self):
        fake = ghpush._request = FakeGitHub(exists=True, same_tree=True)
        res = ghpush.publish([("a.py", b"x")], "proj", False, "m", self.log, sleep=lambda s: None)
        self.assertFalse(any(p == "/user/repos" for m, p, b in fake.calls))
        self.assertFalse(any(m == "PATCH" for m, p, b in fake.calls))  # nothing to commit
        self.assertEqual(res["commit"], "c0")

    def test_validation_and_token_storage(self):
        with self.assertRaises(ghpush.GitHubError):
            ghpush.publish([("a", b"x")], "bad name!", True, "m", self.log)
        ghpush.forget()
        self.assertEqual(ghpush.status(), {"connected": False, "user": None})
        with self.assertRaises(ghpush.GitHubError):
            ghpush.publish([("a", b"x")], "proj", True, "m", self.log)

        class H(dict):
            def get(self, k, d=None):
                return dict.get(self, k, d)
        ghpush._request = lambda *a, **k: ({"login": "me"}, H({"X-OAuth-Scopes": "repo, workflow"}))
        self.assertEqual(ghpush.connect("ghp_" + "y" * 30), "me")
        self.assertEqual(ghpush.status(), {"connected": True, "user": "me"})
        self.assertEqual(oct(ghpush._file().stat().st_mode & 0o777), "0o600")
        ghpush._request = lambda *a, **k: ({"login": "me"}, H({"X-OAuth-Scopes": "repo"}))
        with self.assertRaises(ghpush.GitHubError) as c:
            ghpush.connect("ghp_" + "z" * 30)
        self.assertIn("workflow", str(c.exception))
        with self.assertRaises(ghpush.GitHubError):
            ghpush.connect("not a token")


class BuildApi(unittest.TestCase):
    def test_make_project_route_and_openurl(self):
        paths.set_home(tempfile.mkdtemp())
        proj = Path(tempfile.mkdtemp())
        (proj / "main.py").write_text("import flet as ft\n")
        paths.set_root(proj)
        opened = []
        fake = types.SimpleNamespace(state={"running": False}, run=lambda n, b: None, stop=lambda: None,
                                     host=types.SimpleNamespace(open_url=opened.append))
        log = logbuf.LogBuffer()
        token = "tok"
        httpd = __import__("http.server", fromlist=["x"]).ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(fake, log, token))
        import threading
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def call(path, method="GET", body=None):
            req = urllib.request.Request(base + path, data=body, method=method, headers={"Cookie": f"pf={token}"})
            return json.loads(urllib.request.urlopen(req).read() or b"null")

        try:
            d = call("/api/project/detect")
            self.assertEqual((d["framework"], d["entry"]), ("flet", "main.py"))
            call("/api/project/make", "POST", json.dumps({**d, "publish": False}).encode())
            for _ in range(100):
                st = call("/api/project/status")
                if not st["running"]:
                    break
                time.sleep(0.05)
            self.assertIsNone(st["error"])
            self.assertIn("pyproject.toml", st["report"]["written"])
            self.assertTrue((proj / ".github/workflows/build.yml").exists())
            self.assertIn("[project] wrote pyproject.toml", "\n".join(log.read()[1]))
            # publishing without a connected token reports a clear error instead of crashing
            call("/api/project/make", "POST", json.dumps({**d, "publish": True}).encode())
            for _ in range(100):
                st = call("/api/project/status")
                if not st["running"]:
                    break
                time.sleep(0.05)
            self.assertIn("Connect GitHub", st["error"])
            self.assertEqual(call("/api/github"), {"connected": False, "user": None})
            call("/api/openurl", "POST", json.dumps({"url": "https://github.com/me/proj/actions"}).encode())
            self.assertEqual(opened, ["https://github.com/me/proj/actions"])
            for bad in ("https://evil.example/x", "http://github.com/x", "https://github.com.evil.com/x", "javascript:alert(1)"):
                with self.assertRaises(urllib.error.HTTPError):
                    call("/api/openurl", "POST", json.dumps({"url": bad}).encode())
        finally:
            httpd.shutdown()
            paths.set_root(None)



class ConsoleBuffer(unittest.TestCase):
    def test_carriage_returns_and_unfinished_lines(self):
        b = logbuf.LogBuffer()
        b.write("loading\r 10%\r 50%\r100%\nnext\r\nprompt> ")
        self.assertEqual(b.read()[1], ["100%", "next"])
        self.assertEqual(b.tail(), "prompt> ")
        b.flush_partial()
        self.assertEqual(b.read()[1][-1], "prompt> ")
        self.assertEqual(b.tail(), "")
        b.write("\r  1%")
        b.write("\r  2%")
        self.assertEqual(b.tail(), "  2%")  # a progress bar shows its latest state only


@unittest.skipUnless(all(__import__("importlib").util.find_spec(m) for m in ("numpy", "PIL", "matplotlib", "cv2")),
                     "needs numpy, pillow, matplotlib and opencv")
class Pictures(unittest.TestCase):
    def setUp(self):
        display.clear()
        display.install_hooks()

    def png_size(self, mime_data):
        from PIL import Image
        return Image.open(io.BytesIO(mime_data[1])).size

    def test_show_accepts_arrays_pil_figures_bytes_and_paths(self):
        import numpy as np
        from PIL import Image
        bgr = np.zeros((10, 20, 3), np.uint8)
        bgr[:, :, 0] = 255  # blue in OpenCV's BGR
        def last():
            return display.get(display.listing()[-1]["id"])

        display.show(bgr, title="cv")
        img = Image.open(io.BytesIO(last()[1])).convert("RGB")
        self.assertEqual(img.getpixel((0, 0)), (0, 0, 255))  # shown as blue, not red
        display.show(bgr, title="rgb", bgr=False)
        self.assertEqual(Image.open(io.BytesIO(last()[1])).convert("RGB").getpixel((0, 0)), (255, 0, 0))
        display.show(np.random.rand(8, 8), title="float")
        display.show(np.ones((8, 8), bool), title="mask")
        display.show((np.random.rand(8, 8) * 60000).astype(np.uint16), title="u16")
        display.show(Image.new("CMYK", (6, 6)), title="cmyk")
        import matplotlib.pyplot as plt
        fig = plt.figure()
        plt.plot([1, 2, 3])
        display.show(fig, title="fig")
        display.show(plt, title="plt")
        plt.close("all")
        buf = io.BytesIO()
        Image.new("RGB", (5, 5)).save(buf, "JPEG")
        display.show(buf.getvalue(), title="jpg")
        self.assertEqual(last()[0], "image/jpeg")
        f = Path(tempfile.mkdtemp()) / "x.png"
        Image.new("RGB", (7, 3)).save(f)
        display.show(f, title="file")
        self.assertEqual(self.png_size(last()), (7, 3))
        with self.assertRaises(TypeError):
            display.show(object())
        with self.assertRaises(ValueError):
            display.show(np.zeros((2, 2, 2, 2)))

    def test_titles_replace_for_windows_but_stay_unique_for_figures(self):
        a = display.add("w", b"1", replace=True)
        b = display.add("w", b"2", replace=True)
        self.assertEqual(a, b)
        self.assertEqual(display.listing()[0]["rev"], 2)
        display.add("Figure 1", b"x")
        display.add("Figure 1", b"y")
        self.assertEqual([i["title"] for i in display.listing()], ["w", "Figure 1", "Figure 1 (2)"])
        for _ in range(display.MAX_ITEMS + 5):
            display.add("n", b"z")
        self.assertLessEqual(len(display.listing()), display.MAX_ITEMS)

    def test_pyplot_cv2_and_pil_are_redirected(self):
        import cv2
        import matplotlib.pyplot as plt
        import numpy as np
        from PIL import Image
        plt.figure()
        plt.plot([1, 2])
        plt.show()
        self.assertEqual(plt.get_fignums(), [])  # shown figures are closed, like a real window closing
        fig = plt.figure(label="mine")
        fig.show()
        img = np.zeros((4, 4, 3), np.uint8)
        cv2.imshow("win", img)
        cv2.imshow("win", img)
        self.assertEqual(cv2.waitKey(0), -1)
        cv2.destroyAllWindows()
        Image.new("RGB", (3, 3)).show(title="pil")
        titles = [i["title"] for i in display.listing()]
        self.assertEqual(titles, ["Figure 1", "mine", "win", "pil"])
        plt.close("all")

    def test_saved_image_files_are_collected(self):
        from PIL import Image
        root = Path(tempfile.mkdtemp())
        Image.new("RGB", (4, 4)).save(root / "old.png")
        before = display.snapshot_images(root)
        (root / "sub").mkdir()
        Image.new("RGB", (4, 4)).save(root / "sub" / "new.png")
        (root / "notes.txt").write_text("x")
        self.assertEqual(display.collect_new_images(root, before), 1)
        self.assertEqual([i["title"] for i in display.listing()], ["sub/new.png"])

    def test_post_import_hook_patches_a_module_after_it_loads(self):
        d = Path(tempfile.mkdtemp())
        (d / "pf_hooked_mod.py").write_text("VALUE = 1\n")
        sys.path.insert(0, str(d))
        display.PATCHERS["pf_hooked_mod"] = lambda m: setattr(m, "VALUE", 2)
        try:
            import importlib
            self.assertEqual(importlib.import_module("pf_hooked_mod").VALUE, 2)
        finally:
            display.PATCHERS.pop("pf_hooked_mod")
            sys.path.remove(str(d))
            sys.modules.pop("pf_hooked_mod", None)


class PythonBackend(unittest.TestCase):
    def setUp(self):
        paths.set_home(tempfile.mkdtemp())
        self.proj = Path(tempfile.mkdtemp())
        paths.set_root(self.proj)
        display.clear()
        self.log = logbuf.LogBuffer()
        self.r = runner_mod.Runner(self.log)

    def tearDown(self):
        self.r.stop()
        paths.set_root(None)

    def run_script(self, code, wait=True):
        (self.proj / "s.py").write_text(code)
        with contextlib.redirect_stdout(self.log), contextlib.redirect_stderr(self.log):
            self.r.run("s.py", "python")
            if wait:
                for _ in range(200):
                    if not self.r.state["running"]:
                        break
                    time.sleep(0.02)
        return "\n".join(self.log.read()[1])

    def test_output_arguments_cwd_and_finish(self):
        (self.proj / "data.txt").write_text("hello")
        out = self.run_script("import sys\nprint(open('data.txt').read(), len(sys.argv), __name__)\n")
        self.assertIn("hello 1 __main__", out)
        self.assertIn("--- finished ---", out)
        self.assertFalse(self.r.state["running"])

    def test_input_and_stdin_read_from_the_console(self):
        code = "import sys\nname = input('name? ')\nline = sys.stdin.readline()\nprint('got', name, line.strip())\n"
        with contextlib.redirect_stdout(self.log), contextlib.redirect_stderr(self.log):
            (self.proj / "s.py").write_text(code)
            self.r.run("s.py", "python")
            for text in ("Ada", "second"):
                for _ in range(200):
                    if self.r.state["waiting_input"]:
                        break
                    time.sleep(0.02)
                self.assertTrue(self.r.state["waiting_input"])
                self.r.send_input(text)
            for _ in range(200):
                if not self.r.state["running"]:
                    break
                time.sleep(0.02)
        out = "\n".join(self.log.read()[1])
        self.assertIn("name? ", out)
        self.assertIn("got Ada second", out)
        with self.assertRaises(ValueError):
            self.r.send_input("nobody is asking")
        import builtins
        self.assertIsNot(builtins.input, self.r._input)  # restored afterwards

    def test_exit_codes_and_errors(self):
        self.assertIn("--- exited with code 3 ---", self.run_script("import sys\nsys.exit(3)\n"))
        self.log.clear()
        self.assertNotIn("exited with code", self.run_script("import sys\nsys.exit(0)\n"))
        self.log.clear()
        out = self.run_script("print('before')\n1/0\n")
        self.assertIn("ZeroDivisionError", out)
        self.assertNotIn("--- finished ---", out)
        self.assertEqual(self.r.state["error"], "script failed (see console)")

    def test_hints_for_common_failures(self):
        hint = runner_mod.Runner.extension_hint
        self.assertIn("tkinter and turtle don't exist", hint(ModuleNotFoundError("x", name="tkinter")))
        self.assertIn("opencv-python", hint(ModuleNotFoundError("x", name="cv2")))
        self.assertIn("extractPackages", hint(FileNotFoundError("/a/mpl-data/matplotlibrc")))

    def test_stop_interrupts_a_busy_loop_and_a_waiting_input(self):
        self.run_script("import time\nwhile True:\n    time.sleep(0.01)\n", wait=False)
        time.sleep(0.3)
        self.assertTrue(self.r.state["running"])
        self.assertEqual(self.r.stop(), 0)
        self.assertFalse(self.r.state["running"])
        self.run_script("input('stuck? ')\n", wait=False)
        for _ in range(100):
            if self.r.state["waiting_input"]:
                break
            time.sleep(0.02)
        self.assertEqual(self.r.stop(), 0)
        self.assertFalse(self.r.state["waiting_input"])

    @unittest.skipUnless(__import__("importlib").util.find_spec("PIL"), "needs pillow")
    def test_saved_pictures_land_in_the_gallery(self):
        self.run_script("from PIL import Image\nImage.new('RGB', (5, 5)).save('out.png')\n")
        self.assertEqual([i["title"] for i in display.listing()], ["out.png"])


class PictureApi(unittest.TestCase):
    def test_outputs_output_and_stdin_routes(self):
        paths.set_home(tempfile.mkdtemp())
        display.clear()
        display.add("one", b"\x89PNG\r\n\x1a\nxxxx")
        sent = []
        fake = types.SimpleNamespace(state={"running": False}, run=lambda n, b: None, stop=lambda: None,
                                     send_input=sent.append)
        log = logbuf.LogBuffer()
        log.write("half a line")
        token = "tok"
        httpd = __import__("http.server", fromlist=["x"]).ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(fake, log, token))
        import threading
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def call(path, method="GET", body=None, raw=False):
            req = urllib.request.Request(base + path, data=body, method=method, headers={"Cookie": f"pf={token}"})
            r = urllib.request.urlopen(req)
            return (r.headers["Content-Type"], r.read()) if raw else json.loads(r.read() or b"null")

        try:
            self.assertEqual(call("/api/outputs"), [{"id": 1, "title": "one", "rev": 1}])
            ctype, data = call("/api/output?id=1", raw=True)
            self.assertEqual((ctype, data[:4]), ("image/png", b"\x89PNG"))
            for bad in ("/api/output?id=99", "/api/output?id=abc", "/api/output"):
                with self.assertRaises(urllib.error.HTTPError):
                    call(bad)
            call("/api/stdin", "POST", json.dumps({"text": "hello"}).encode())
            self.assertEqual(sent, ["hello"])
            self.assertEqual(call("/api/log")["partial"], "half a line")
        finally:
            httpd.shutdown()


class ExtensionHint(unittest.TestCase):
    def test_hint_for_missing_flet_extension(self):
        try:
            import flet_definitely_missing_ext  # noqa
        except ImportError as e:
            self.assertIn("flet-definitely-missing-ext", runner_mod.Runner.extension_hint(e))
        self.assertIsNone(runner_mod.Runner.extension_hint(ValueError("x")))
        self.assertIsNone(runner_mod.Runner.extension_hint(ModuleNotFoundError("x", name="requests")))

if __name__ == "__main__":
    unittest.main()
