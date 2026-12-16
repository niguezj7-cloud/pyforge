"""Desktop tests for the parts that don't need Android: package manager, jnius shim,
HTTP API and the Flet interception. Run:  python -m unittest discover -s tests -v"""
import asyncio, contextlib, io, json, os, sys, tempfile, time, types, unittest, urllib.error, urllib.request, zipfile
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "pyforge" / "compat"))
os.environ["PYFORGE_HOME"] = tempfile.mkdtemp()

from pyforge import termcmd,  logbuf, paths, pkgmgr, runner as runner_mod, server  # noqa: E402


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
        self._pick, self._dl, self._repo = pkgmgr._pick, pkgmgr._download, pkgmgr._pick_repo
        pkgmgr._pick_repo = lambda *a: None  # the default wheels index would hit the network
        pkgmgr._pick = lambda name, spec, log: ("test", self.wheels[name][0], name + ".whl", name, None)
        pkgmgr._download = lambda url, fn, sha, log: self.wheels[url][1]

    def tearDown(self):
        pkgmgr._pick, pkgmgr._download, pkgmgr._pick_repo = self._pick, self._dl, self._repo
        sys.path[:] = [p for p in sys.path if p != str(paths.site_dir())]

    def test_install_resolves_deps_and_skips_extras_and_markers(self):
        done = pkgmgr.install(["alpha"], self.log)
        self.assertEqual(sorted(done), ["alpha 1.0", "beta 1.2"])
        self.assertTrue((paths.site_dir() / "beta" / "__init__.py").exists())
        self.assertEqual([p["name"] for p in pkgmgr.list_installed() if p["requested"]], ["alpha"])

    def test_kivy_dependency_is_left_to_the_kivy_runtime(self):
        make_wheel(self.tmp / "md.whl", "kivymd", "2.0.0", {"kivymd/__init__.py": ""}, ["kivy>=2.3.0"])
        self.wheels["kivymd"] = ("2.0.0", self.tmp / "md.whl")
        done = pkgmgr.install(["kivymd"], self.log)  # _pick has no 'kivy' entry: it would KeyError if asked
        self.assertEqual(done, ["kivymd 2.0.0"])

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
        r._threads_before, r._procs_before, r._active = procs.thread_idents(), procs.descendants(), True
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

    def test_every_requestable_permission_is_declared_in_the_manifest(self):
        """Android refuses (and hides PyForge from Settings lists) for permissions missing from the
        manifest, so everything PyForge can request must be declared in pyproject.toml."""
        import re
        import tomllib
        from pyforge import perms
        from android import permissions as ap
        cfg = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
        manifest = cfg["tool"]["briefcase"]["app"]["pyforge"]["android"]["android_manifest_extra_content"]
        declared = set(re.findall(r'uses-permission android:name="([^"]+)"', manifest))
        declared.add("android.permission.ACCESS_NETWORK_STATE")  # added by the Briefcase template itself
        wanted = {p for g, _ in perms.GROUPS for sdk in (24, 28, 29, 30, 31, 33, 34) for p in perms.needed(g, sdk)}
        wanted |= {perms.P + n for n in perms.SPECIAL.values()}
        wanted |= {v for k, v in vars(ap.Permission).items() if k.isupper() and k != "INTERNET"}
        wanted |= set(ap.SPECIAL)
        self.assertEqual(sorted(wanted - declared), [])

    def test_sms_group_includes_read_and_receive(self):
        from pyforge import perms
        self.assertEqual(sorted(perms.needed("sms", 34)),
                         sorted(perms.P + n for n in ("SEND_SMS", "RECEIVE_SMS", "READ_SMS")))

    def test_activity_result_supports_old_and_new_toga_android(self):
        import threading
        from pyforge import filepick

        class Old:
            async def intent_result(self, intent):
                return {"resultCode": -1, "resultData": "uri-old"}

        class New:
            def start_activity(self, intent, *options, on_complete=None):
                threading.Timer(0.01, on_complete, args=(-1, "uri-new")).start()  # another thread

        class Neither:
            pass

        self.assertEqual(asyncio.run(filepick._activity_result(Old(), object())), (-1, "uri-old"))
        self.assertEqual(asyncio.run(filepick._activity_result(New(), object())), (-1, "uri-new"))
        with self.assertRaises(RuntimeError):
            asyncio.run(filepick._activity_result(Neither(), object()))

    def test_special_access_groups(self):
        from pyforge import perms
        from android import permissions as ap
        for g, name in perms.SPECIAL.items():
            self.assertIn(g, perms.LABELS)
            self.assertEqual(perms.needed(g, 34), [])
            self.assertIn(perms.P + name, ap.SPECIAL)
        self.assertEqual(ap.Permission.PACKAGE_USAGE_STATS, "android.permission.PACKAGE_USAGE_STATS")
        self.assertEqual(perms.needed("bluetooth", 30), [])
        self.assertEqual(len(perms.needed("bluetooth", 33)), 4)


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
        self.assertEqual(filepick.downloads_to_path("downloads"), "/storage/emulated/0/Download")
        self.assertEqual(filepick.downloads_to_path("raw:/storage/emulated/0/Download/p"), "/storage/emulated/0/Download/p")
        for bad in ("msf:12", "raw:/data/x", "raw:/storage/../data"):
            with self.assertRaises(ValueError):
                filepick.downloads_to_path(bad)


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
            with self.assertRaises(urllib.error.HTTPError):
                call("/api/project", "POST", json.dumps({"op": "delete", "name": ".."}).encode())
            call("/api/project", "POST", json.dumps({"op": "delete", "name": "demo"}).encode())
            self.assertFalse((paths.workspace() / "demo").exists())
            self.assertEqual(paths.root(), paths.workspace())
        finally:
            httpd.shutdown()
            paths.set_root(None)


class ExtensionHint(unittest.TestCase):
    def test_hint_for_missing_flet_extension(self):
        try:
            import flet_definitely_missing_ext  # noqa
        except ImportError as e:
            self.assertIn("flet-definitely-missing-ext", runner_mod.Runner.extension_hint(e))
        self.assertIsNone(runner_mod.Runner.extension_hint(ValueError("x")))
        self.assertIsNone(runner_mod.Runner.extension_hint(ModuleNotFoundError("x", name="requests")))


class Export(unittest.TestCase):
    def setUp(self):
        import tomllib  # noqa
        self.root = Path(tempfile.mkdtemp())
        (self.root / "main.py").write_text(
            "import flet as ft\nimport helper\nimport flet_map as fm\nimport requests\nimport json, os\n"
            "from PIL import Image\nimport jnius\n\ndef main(page): pass\nft.run(main)\n")
        (self.root / "helper.py").write_text("X = 1\n")
        (self.root / "assets").mkdir()
        (self.root / "assets" / "icon.png").write_bytes(b"png")
        (self.root / "pyproject.toml").write_text("# user's own, must not leak into the export\n")
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__" / "x.pyc").write_bytes(b"")
        self.out = Path(tempfile.mkdtemp())

    def _zip(self, **kw):
        import zipfile
        from pyforge import exporter
        opts = exporter.options(self.root, kw)
        z = zipfile.ZipFile(exporter.build_zip(self.out, **opts))
        return z, {n: z.read(n) for n in z.namelist()}

    def test_flet_project_layout_and_config(self):
        import tomllib
        z, files = self._zip(name="My Cool App", framework="flet", entry="main.py", permissions=["camera", "storage"])
        self.assertIn("my-cool-app/.github/workflows/build-apk.yml", files)
        self.assertIn(b"flet build apk", files["my-cool-app/.github/workflows/build-apk.yml"])
        self.assertIn("my-cool-app/src/main.py", files)
        self.assertIn("my-cool-app/src/helper.py", files)
        self.assertIn("my-cool-app/src/assets/icon.png", files)
        self.assertFalse(any("__pycache__" in n for n in files))
        cfg = tomllib.loads(files["my-cool-app/pyproject.toml"].decode())
        self.assertEqual(cfg["project"]["name"], "my-cool-app")
        deps = cfg["project"]["dependencies"]
        self.assertEqual(deps[0], "flet")
        for want in ("flet-map", "requests", "pillow"):
            self.assertIn(want, deps)
        for no in ("helper", "jnius", "json"):
            self.assertNotIn(no, deps)
        perms = cfg["tool"]["flet"]["android"]["permission"]
        self.assertIn("android.permission.CAMERA", perms)
        self.assertNotIn("android.permission.RECORD_AUDIO", perms)
        self.assertEqual(cfg["tool"]["flet"]["android"]["feature"], {"android.hardware.camera": False})
        self.assertNotIn("own, must not leak", files["my-cool-app/pyproject.toml"].decode())

    def test_toga_project_is_a_briefcase_project(self):
        import tomllib
        (self.root / "ui.py").write_text("import toga\nimport helper\ndef build(app):\n    return toga.Label('hi')\n")
        z, files = self._zip(name="Demo", framework="toga", entry="ui.py", permissions=["microphone"])
        cfg = tomllib.loads(files["demo/pyproject.toml"].decode())
        app = cfg["tool"]["briefcase"]["app"]["demo"]
        self.assertEqual(app["sources"], ["src/demo"])
        self.assertIn("RECORD_AUDIO", app["android"]["android_manifest_extra_content"])
        self.assertIn(b"briefcase package android", files["demo/.github/workflows/build-apk.yml"])
        self.assertIn("demo/src/demo/ui.py", files)
        self.assertIn("demo/src/demo/helper.py", files)
        main = files["demo/src/demo/__main__.py"].decode()
        compile(main, "__main__.py", "exec")
        self.assertIn("import ui as user_script", main)
        self.assertIn("demo/src/demo/__init__.py", files)

    def test_validation(self):
        from pyforge import exporter
        with self.assertRaises(ValueError):
            exporter.options(self.root, {"entry": "missing.py"})
        with self.assertRaises(ValueError):
            exporter.options(self.root, {"entry": "main.py", "framework": "toga"})  # no build(app)
        with self.assertRaises(ValueError):
            exporter.options(self.root, {"entry": "../main.py"})
        self.assertEqual(exporter.slugify("123 Game!"), "app-123-game")

    def test_requirements_and_installed_packages_are_included(self):
        from pyforge import exporter
        (self.root / "requirements.txt").write_text("rich==13.7.1  # pretty\n-r other.txt\n")
        files = exporter.project_files(self.root)
        deps = exporter.detect_dependencies(files, (self.root / "requirements.txt").read_text(), ["numpy"])
        self.assertIn("rich==13.7.1", deps)
        self.assertIn("numpy", deps)

    def test_export_route_passes_validated_options_to_host(self):
        import threading
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        (paths.workspace() / "main.py").write_text("x = 1\n")
        got = []
        host = types.SimpleNamespace(export_state={"pending": False, "error": None, "saved": None},
                                     export_project=lambda o: got.append(o))
        fake = types.SimpleNamespace(state={"running": False}, host=host, stop=lambda: 0)
        httpd = __import__("http.server", fromlist=["x"]).ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(fake, logbuf.LogBuffer(), "t"))
        threading.Thread(target=httpd.serve_forever, daemon=True, name="pyforge-http").start()
        url = f"http://127.0.0.1:{httpd.server_address[1]}/api/export"
        try:
            req = urllib.request.Request(url, data=json.dumps({"name": "X", "entry": "main.py", "permissions": ["camera", "bogus"]}).encode(),
                                         method="POST", headers={"Cookie": "pf=t"})
            self.assertFalse(json.loads(urllib.request.urlopen(req).read())["pending"])
            self.assertEqual(got[0]["permissions"], ["camera"])
            bad = urllib.request.Request(url, data=b'{"entry":"nope.py"}', method="POST", headers={"Cookie": "pf=t"})
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(bad)
        finally:
            httpd.shutdown()


class ConsoleAndTerminal(unittest.TestCase):
    def setUp(self):
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        self.log = logbuf.LogBuffer()
        self._streams = (sys.stdout, sys.stderr)
        self.log.install()  # like the app: script output lands in the log
        self.r = runner_mod.Runner(self.log)

    def tearDown(self):
        self.r.stop()
        sys.stdout, sys.stderr = self._streams

    def wait(self, cond, secs=5):
        end = time.time() + secs
        while time.time() < end and not cond():
            time.sleep(0.02)
        self.assertTrue(cond())

    def text(self):
        return "\n".join(self.log.read()[1]) + self.log.partial_text()

    def test_console_script_with_input(self):
        (paths.workspace() / "hi.py").write_text("name = input('Name: ')\nprint('Hello', name)\nimport sys\nprint(sys.argv[1:])\n")
        self.r.run_path(paths.resolve("hi.py"), "console", ["hi.py", "x"])
        self.wait(lambda: self.r.state["waiting"])
        self.assertEqual(self.log.partial_text(), "Name: ")  # prompt visible before the newline
        term = termcmd.Terminal(self.r, self.log)
        term.submit("Ada")  # goes to the script, not the shell
        self.wait(lambda: not self.r.state["running"])
        out = self.text()
        self.assertIn("Name: Ada", out)
        self.assertIn("Hello Ada", out)
        self.assertIn("['x']", out)
        self.assertIn("--- finished ---", out)
        self.assertIs(sys.stdin.__class__.__name__ == "ConsoleInput", False)  # restored

    def test_console_error_and_stop(self):
        (paths.workspace() / "bad.py").write_text("raise ValueError('boom')\n")
        self.r.run_path(paths.resolve("bad.py"), "console")
        self.wait(lambda: not self.r.state["running"])
        self.assertIn("ValueError: boom", self.text())
        (paths.workspace() / "wait.py").write_text("input()\n")
        self.r.run_path(paths.resolve("wait.py"), "console")
        self.wait(lambda: self.r.state["waiting"])
        self.assertEqual(self.r.stop(), 0)
        self.assertFalse(self.r.state["running"])

    def test_terminal_builtins(self):
        (paths.workspace() / "sub").mkdir()
        (paths.workspace() / "a.txt").write_text("hello\n")
        term = termcmd.Terminal(self.r, self.log)
        for cmd in ("ls", "cat a.txt", "cd sub", "pwd", "touch n.py", "ls", "cd ..", "mkdir -p x/y", "mv a.txt b.txt",
                    "cp b.txt c.txt", "rm c.txt", "rm x", "rm -r x", "echo hi there", "pip list", "nosuchcmd_zzz"):
            term.execute(cmd)
        out = self.text()
        self.assertIn("sub/", out)
        self.assertIn("hello", out)
        self.assertIn("/sub", out)
        self.assertIn("n.py", out)
        self.assertIn("is a directory", out)
        self.assertIn("hi there", out)
        self.assertTrue((paths.workspace() / "b.txt").exists())
        self.assertFalse((paths.workspace() / "c.txt").exists())
        self.assertFalse((paths.workspace() / "x").exists())
        self.assertIn("nothing installed", out)
        self.assertEqual(term.prompt(), "~")

    def test_terminal_python_command_and_shell_fallback(self):
        (paths.workspace() / "p.py").write_text("print('ran', 6*7)\n")
        term = termcmd.Terminal(self.r, self.log)
        term.execute("python p.py")
        self.wait(lambda: not self.r.state["running"])
        self.assertIn("ran 42", self.text())
        term.execute('python -c "print(\'snippet\', 1+1)"')
        self.wait(lambda: not self.r.state["running"] and "snippet 2" in self.text())
        term.execute("printf shellok")
        self.assertIn("shellok", self.text())


class FsAndSettings(unittest.TestCase):
    def test_tree_fs_and_settings_routes(self):
        import threading
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        (paths.workspace() / "main.py").write_text("x=1\n")
        fake = types.SimpleNamespace(state={"running": False}, stop=lambda: 0)
        httpd = __import__("http.server", fromlist=["x"]).ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(fake, logbuf.LogBuffer(), "t"))
        threading.Thread(target=httpd.serve_forever, daemon=True, name="pyforge-http").start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}/api/"

        def call(path, body=None):
            req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                         method="GET" if body is None else "POST", headers={"Cookie": "pf=t"})
            return json.loads(urllib.request.urlopen(req).read())

        try:
            call("fs", {"op": "mkdir", "name": "pkg/inner"})
            call("fs", {"op": "rename", "name": "main.py", "to": "pkg/app.py"})
            tree = call("tree")
            self.assertEqual([(e["path"], e["dir"]) for e in tree],
                             [("pkg", True), ("pkg/inner", True), ("pkg/app.py", False)])
            with self.assertRaises(urllib.error.HTTPError):
                call("fs", {"op": "rename", "name": "pkg/app.py", "to": "pkg"})
            with self.assertRaises(urllib.error.HTTPError):
                call("fs", {"op": "delete", "name": "../.."})
            call("fs", {"op": "delete", "name": "pkg"})
            self.assertEqual(call("tree"), [])
            self.assertEqual(call("settings")["mode"], "console")
            self.assertEqual(call("settings", {"theme": "light", "fontSize": 99})["fontSize"], 24)
            with self.assertRaises(urllib.error.HTTPError):
                call("settings", {"mode": "nope"})
            self.assertEqual(call("settings")["theme"], "light")
            self.assertIn("prompt", call("state"))
        finally:
            httpd.shutdown()


class Visuals(unittest.TestCase):
    def setUp(self):
        from pyforge import visuals
        self.v = visuals
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        visuals.clear()

    PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20

    def test_store_keyed_updates_delete_and_cap(self):
        a = self.v.add_png(self.PNG, "one")
        k1 = self.v.add_png(self.PNG, "live", key="k")
        k2 = self.v.add_png(self.PNG, "live", key="k")
        self.assertEqual(k1, k2)
        self.assertEqual([i["rev"] for i in self.v.listing()], [1, 2])
        self.v.finalize("k")
        self.assertNotEqual(self.v.add_png(self.PNG, "live", key="k"), k1)
        self.v.delete(a)
        self.assertEqual(len(self.v.listing()), 2)
        with self.assertRaises(KeyError):
            self.v.path_of(a)
        for i in range(60):
            self.v.add_png(self.PNG, f"n{i}")
        self.assertEqual(len(self.v.listing()), self.v.MAX_ITEMS)
        ver = self.v.version()
        self.v.clear()
        self.assertEqual(self.v.listing(), [])
        self.assertGreater(self.v.version(), ver)

    def test_hooks_catch_late_imports_in_a_fresh_process(self):
        import subprocess, textwrap
        home = tempfile.mkdtemp()
        code = textwrap.dedent(f"""
            import sys, json
            sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / "src")!r})
            from pyforge import paths, visuals
            paths.set_home({home!r})
            visuals.install()
            import matplotlib.pyplot as plt, numpy as np, cv2
            from PIL import Image
            plt.plot([1, 2, 3]); plt.title("My plot"); plt.show()
            img = np.zeros((20, 20, 3), np.uint8)
            cv2.namedWindow("w"); cv2.imshow("w", img); img[:] = 255; cv2.imshow("w", img)
            print("key", cv2.waitKey(1)); cv2.destroyAllWindows()
            Image.new("RGB", (8, 8), "red").show(title="pil")
            Image.new("P", (8, 8)).show()
            print("ITEMS", json.dumps(visuals.listing()))
            print("OPEN_FIGS", len(plt.get_fignums()), "BACKEND", plt.get_backend())
        """)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-1500:])
        items = json.loads(out.stdout.split("ITEMS ")[1].splitlines()[0])
        self.assertEqual([i["title"] for i in items], ["My plot", "w", "pil", "Image"])
        self.assertEqual(items[1]["rev"], 2)  # same OpenCV window updated in place
        self.assertIn("key -1", out.stdout)
        self.assertIn("OPEN_FIGS 0", out.stdout)
        self.assertIn("backend agg", out.stdout.lower())
        for i in items:
            data = (Path(home) / "cache" / "visuals" / f"{i['id']}.png").read_bytes()
            self.assertTrue(data.startswith(b"\x89PNG"))

    def test_console_script_plots_and_live_pause(self):
        log = logbuf.LogBuffer()
        streams = (sys.stdout, sys.stderr)
        log.install()
        r = runner_mod.Runner(log)
        try:
            (paths.workspace() / "plot.py").write_text(
                "import matplotlib.pyplot as plt\n"
                "for i in range(3):\n"
                "    plt.clf(); plt.plot([0, i, 2]); plt.title('live'); plt.pause(0.01)\n"
                "plt.show()\n"
                "plt.figure(); plt.bar([1, 2], [3, 4]); plt.suptitle('bars'); plt.show()\n")
            r.run("plot.py", "console")
            end = time.time() + 30
            while time.time() < end and r.state["running"]:
                time.sleep(0.05)
            self.assertFalse(r.state["running"], log.read()[1])
            self.assertEqual([i["title"] for i in self.v.listing()], ["live", "bars"])  # live frame finalised, not duplicated
            self.assertEqual(self.v.listing()[0]["rev"], 4)  # 3 pauses + final show
            r.run("plot.py", "console")  # a new run starts with a clean slate
            time.sleep(0.05)
        finally:
            r.stop()
            sys.stdout, sys.stderr = streams

    def test_visual_routes_and_raw_images(self):
        import threading
        (paths.workspace() / "pic.png").write_bytes(self.PNG)
        (paths.workspace() / "a.py").write_text("x = 1\n")
        fake = types.SimpleNamespace(state={"running": False}, stop=lambda: 0)
        httpd = __import__("http.server", fromlist=["x"]).ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(fake, logbuf.LogBuffer(), "t"))
        threading.Thread(target=httpd.serve_forever, daemon=True, name="pyforge-http").start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}/api/"

        def call(path, body=None, raw=False):
            req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                         method="GET" if body is None else "POST", headers={"Cookie": "pf=t"})
            resp = urllib.request.urlopen(req)
            return (resp.read(), resp.headers["Content-Type"]) if raw else json.loads(resp.read())

        try:
            iid = self.v.add_png(self.PNG, "chart")
            self.assertEqual(call("visuals")["items"][0]["title"], "chart")
            self.assertEqual(call(f"visual?id={iid}", raw=True), (self.PNG, "image/png"))
            self.assertEqual(call("raw?name=pic.png", raw=True), (self.PNG, "image/png"))
            self.assertEqual(call("state")["visuals"], self.v.version())
            with self.assertRaises(urllib.error.HTTPError):
                call("raw?name=a.py", raw=True)  # only images are served raw
            with self.assertRaises(urllib.error.HTTPError):
                call("visual?id=9999", raw=True)
            call("visuals", {"op": "delete", "id": iid})
            self.assertEqual(call("visuals")["items"], [])
        finally:
            httpd.shutdown()


class WebPreview(unittest.TestCase):
    def setUp(self):
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        self.log = logbuf.LogBuffer()
        self._streams = (sys.stdout, sys.stderr)
        self.log.install()
        self.r = runner_mod.Runner(self.log)

    def tearDown(self):
        self.r.stop()
        sys.stdout, sys.stderr = self._streams

    def wait(self, cond, secs=15):
        end = time.time() + secs
        while time.time() < end and not cond():
            time.sleep(0.05)
        self.assertTrue(cond(), self.log.read()[1][-8:])

    def get(self, path="", data=None):
        url = self.r.state["url"] + path.lstrip("/")
        return urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=10)

    def test_flask_app_run_is_served_and_stop_closes_the_port(self):
        (paths.workspace() / "app.py").write_text(
            "from flask import Flask, request, render_template_string\n"
            "app = Flask(__name__)\n"
            "@app.route('/')\n"
            "def index():\n"
            "    return render_template_string('<h1>Hi {{ n }}</h1>', n=1 + 1)\n"
            "@app.post('/echo')\n"
            "def echo():\n"
            "    return {'got': request.form['x']}\n"
            "if __name__ == '__main__':\n"
            "    app.run(host='0.0.0.0', port=5000, debug=True)\n")
        self.r.run("app.py", "web")
        self.wait(lambda: self.r.state.get("url"))
        self.assertIn(b"<h1>Hi 2</h1>", self.get("/").read())
        self.assertEqual(json.loads(self.get("/echo", data=b"x=42").read()), {"got": "42"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/nope")
        self.assertEqual(cm.exception.code, 404)
        self.assertIn("serving at http://127.0.0.1:", "\n".join(self.log.read()[1]))
        self.assertIn("GET / HTTP/1.1", "\n".join(self.log.read()[1]))  # request log in the terminal
        url = self.r.state["url"]
        self.assertEqual(self.r.stop(), 0)
        self.assertFalse(self.r.state["running"])
        with self.assertRaises(OSError):
            urllib.request.urlopen(url, timeout=2)

    def test_app_defined_but_not_run_is_discovered(self):
        (paths.workspace() / "quiet.py").write_text(
            "from flask import Flask\napp = Flask(__name__)\n@app.route('/')\ndef i():\n    return 'discovered'\n")
        self.r.run("quiet.py", "web")
        self.wait(lambda: self.r.state.get("url"))
        self.assertEqual(self.get("/").read(), b"discovered")

    def test_plain_wsgi_function_and_nothing_to_serve(self):
        (paths.workspace() / "w.py").write_text(
            "def application(environ, start_response):\n"
            "    start_response('200 OK', [('Content-Type', 'text/plain'), ('X-Frame-Options', 'DENY')])\n"
            "    return [b'plain wsgi']\n")
        self.r.run("w.py", "web")
        self.wait(lambda: self.r.state.get("url"))
        resp = self.get("/")
        self.assertEqual(resp.read(), b"plain wsgi")
        self.assertIsNone(resp.headers.get("X-Frame-Options"))  # would blank the Preview iframe
        self.r.stop()
        (paths.workspace() / "none.py").write_text("x = 1\n")
        self.r.run("none.py", "web")
        self.wait(lambda: not self.r.state["running"])
        self.assertIn("No web app found", "\n".join(self.log.read()[1]))
        self.assertTrue(self.r.state["error"])

    def test_django_runserver_is_served_other_commands_are_not(self):
        calls = []
        mods = {}
        for name in ("django", "django.core", "django.core.management", "django.core.wsgi", "django.conf"):
            mods[name] = types.ModuleType(name)
        mods["django.core.management"].execute_from_command_line = lambda argv=None: calls.append(list(argv or []))

        def wsgi_app(environ, start_response):
            start_response("200 OK", [("Content-Type", "text/plain"), ("X-Frame-Options", "DENY")])
            return [b"django says hi"]

        mods["django.core.wsgi"].get_wsgi_application = lambda: wsgi_app
        mods["django.conf"].settings = types.SimpleNamespace(DEBUG=False, INSTALLED_APPS=[])
        saved = {n: sys.modules.get(n) for n in mods}
        sys.modules.update(mods)
        try:
            (paths.workspace() / "manage.py").write_text(
                "import sys\nfrom django.core.management import execute_from_command_line\n"
                "execute_from_command_line(sys.argv)\n")
            self.r.run_path(paths.resolve("manage.py"), "web", ["manage.py"])
            self.wait(lambda: self.r.state.get("url"))
            resp = self.get("/")
            self.assertEqual(resp.read(), b"django says hi")
            self.assertIsNone(resp.headers.get("X-Frame-Options"))
            self.assertEqual(calls, [])
            self.r.stop()
            self.r.run_path(paths.resolve("manage.py"), "web", ["manage.py", "migrate"])  # not a server command
            self.wait(lambda: calls == [["manage.py", "migrate"]])
        finally:
            for n, m in saved.items():
                if m is None:
                    sys.modules.pop(n, None)
                else:
                    sys.modules[n] = m

    def test_web_mode_is_a_valid_setting(self):
        self.assertEqual(paths.update_settings({"mode": "web"})["mode"], "web")


class StopCleanup(unittest.TestCase):
    """Stop must not cry "restart PyForge" for threads that are merely parked, and must wake the ones it can."""

    def setUp(self):
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        self.log = logbuf.LogBuffer()
        self._streams = (sys.stdout, sys.stderr)
        self.log.install()
        self.r = runner_mod.Runner(self.log)
        self.probe = types.ModuleType("pf_probe")
        self.probe.event, self.probe.done = __import__("threading").Event(), []
        sys.modules["pf_probe"] = self.probe

    def tearDown(self):
        self.r.stop()
        sys.stdout, sys.stderr = self._streams
        sys.modules.pop("pf_probe", None)

    def run_script(self, body):
        (paths.workspace() / "s.py").write_text(body)
        self.r.run("s.py", "console")
        time.sleep(0.6)

    def text(self):
        return "\n".join(self.log.read()[1])

    def test_idle_pool_workers_are_shut_down_quietly(self):
        self.run_script("import time\nfrom concurrent.futures import ThreadPoolExecutor\n"
                        "pool = ThreadPoolExecutor(3)\n[pool.submit(time.sleep, 0.01) for _ in range(3)]\n"
                        "while True: time.sleep(0.05)\n")
        self.assertEqual(self.r.stop(), 0)
        self.assertFalse([t for t in __import__("threading").enumerate() if t.name.startswith("ThreadPoolExecutor")])
        self.assertNotIn("Exception in worker", self.text())
        self.assertIn("thread pool(s) shut down", self.text())

    def test_background_event_loop_thread_is_stopped(self):
        self.run_script("import asyncio, threading, time\nloop = asyncio.new_event_loop()\n"
                        "threading.Thread(target=loop.run_forever, name='bgloop', daemon=True).start()\n"
                        "while True: time.sleep(0.05)\n")
        self.assertEqual(self.r.stop(), 0)
        self.assertFalse([t for t in __import__("threading").enumerate() if t.name == "bgloop"])

    def test_parked_thread_is_harmless_and_is_not_killed_later(self):
        self.run_script("import threading, time, pf_probe\n"
                        "def worker():\n    pf_probe.event.wait()\n    pf_probe.done.append('still alive and well')\n"
                        "threading.Thread(target=worker, name='parkedworker', daemon=True).start()\n"
                        "while True: time.sleep(0.05)\n")
        self.assertEqual(self.r.stop(), 0)  # no restart prompt
        self.assertIn("idle thread(s) left waiting", self.text())
        self.probe.event.set()  # later something wakes it: it must not die from a stale SystemExit
        end = time.time() + 3
        while time.time() < end and not self.probe.done:
            time.sleep(0.05)
        self.assertEqual(self.probe.done, ["still alive and well"])

    def test_timed_wait_server_loop_is_still_killed(self):
        self.run_script("import threading, time\nfrom http.server import HTTPServer, BaseHTTPRequestHandler\n"
                        "srv = HTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler)\n"
                        "threading.Thread(target=srv.serve_forever, name='httpd', daemon=True).start()\n"
                        "while True: time.sleep(0.05)\n")
        self.assertEqual(self.r.stop(), 0)
        self.assertFalse([t for t in __import__("threading").enumerate() if t.name == "httpd"])  # died, not "parked"

    def test_busy_native_thread_is_reported_with_its_location_and_dies_when_it_wakes(self):
        self.run_script("import threading, time, pf_probe\n"
                        "def busy_worker():\n    time.sleep(5.0)\n    pf_probe.done.append('should never run')\n"
                        "threading.Thread(target=busy_worker, name='busy', daemon=True).start()\n"
                        "while True: time.sleep(0.05)\n")
        self.assertEqual(self.r.stop(), 1)
        self.assertEqual(self.r.state["stuck"], 1)
        self.assertRegex(self.text(), r"busy: s\.py:\d+ busy_worker")
        time.sleep(3.0)  # sleep ends -> pending SystemExit fires -> the work after it never happens
        self.assertEqual(self.probe.done, [])

    def test_thread_blocked_in_accept_holds_a_port_so_it_counts_as_stuck(self):
        self.run_script("import socket, threading, time, pf_probe\n"
                        "srv = socket.socket(); srv.bind(('127.0.0.1', 0)); srv.listen()\n"
                        "pf_probe.port = srv.getsockname()[1]\n"
                        "threading.Thread(target=srv.accept, name='acceptor', daemon=True).start()\n"
                        "while True: time.sleep(0.05)\n")
        self.assertEqual(self.r.stop(), 1)
        self.assertIn("accept", self.text())
        __import__("socket").create_connection(("127.0.0.1", self.probe.port), timeout=3).close()  # wake it so it can exit

    def test_asyncio_script_blocked_in_a_loop_stops_without_a_fake_failure(self):
        self.run_script("import asyncio\nasyncio.run(asyncio.sleep(60))\n")
        t0 = time.time()
        self.assertEqual(self.r.stop(), 0)
        self.assertLess(time.time() - t0, 4)
        self.assertIsNone(self.r.state["error"])
        self.assertNotIn("Traceback", self.text())

    def test_uvicorn_style_server_gets_should_exit_and_force_exit(self):
        srv = types.SimpleNamespace(should_exit=False, force_exit=False)
        self.r._server = srv
        self.r.stop()
        self.assertTrue(srv.should_exit and srv.force_exit)


class KivySide(unittest.TestCase):
    GOOD = ("from kivy.app import App\nfrom kivy.uix.label import Label\n\n\nclass DemoApp(App):\n"
            "    def build(self):\n        return Label(text='hi')\n\n\nDemoApp().run()\n")

    def setUp(self):
        from pyforge import kivytools
        self.k = kivytools
        self.root = Path(tempfile.mkdtemp())
        self.out = Path(tempfile.mkdtemp())

    def levels(self, entry="main.py"):
        return self.k.check_project(self.root, entry)

    def test_a_good_project_is_clean_and_kv_autoloads(self):
        (self.root / "main.py").write_text(self.GOOD)
        (self.root / "demo.kv").write_text("<Label>:\n    font_size: sp(20)\n")
        res = self.levels()
        self.assertEqual([lv for lv, _ in res if lv != "ok"], [])
        self.assertTrue(any("demo.kv loads automatically for DemoApp" in t for _, t in res))
        self.assertEqual(self.k.kv_name_for("FooBarApp"), "foobar.kv")
        self.assertEqual(self.k.kv_name_for("Demo"), "demo.kv")

    def test_problems_are_reported_with_places_and_fixes(self):
        (self.root / "main.py").write_text("import tkinter\nimport pandas\nfrom kivy.app import App\nclass MyApp(App):\n    pass\n")
        (self.root / "other.kv").write_text("<Label>:\n\t    text: 'x'\n")
        (self.root / "broken.py").write_text("def f(:\n    pass\n")
        res = self.levels()
        text = "\n".join(f"{lv}: {t}" for lv, t in res)
        self.assertIn("error: broken.py:1:", text)
        self.assertIn("error: import tkinter", text)
        self.assertIn("warn: import pandas", text)
        self.assertIn("warn: main.py never calls .run()", text)
        self.assertIn("error: other.kv:2: tabs and spaces mixed", text)
        self.assertIn("warn: other.kv will not be loaded: rename it to my.kv or call Builder.load_file('other.kv')", text)
        (self.root / "main.py").write_text("x = 1\n")
        self.assertIn("No App subclass found", "\n".join(t for _, t in self.levels()))

    def test_requirements_detection(self):
        (self.root / "main.py").write_text("import os, requests, jnius, android\nfrom PIL import Image\nimport kivy\nfrom kivy.app import App\n")
        files = [("main.py", self.root / "main.py")]
        self.assertEqual(self.k.requirements(files),
                         ["python3", "kivy", "pillow", "requests", "urllib3", "chardet", "idna", "certifi"])

    def test_export_zip_has_buildozer_spec_workflow_and_assets(self):
        import configparser, zipfile
        from pyforge import exporter
        (self.root / "main.py").write_text(self.GOOD)
        (self.root / "demo.kv").write_text("<Label>:\n    font_size: sp(20)\n")
        (self.root / "icon.png").write_bytes(b"png")
        (self.root / "assets").mkdir()
        (self.root / "assets" / "logo.png").write_bytes(b"png")
        (self.root / "assets" / "levels.xyz").write_bytes(b"data")
        (self.root / "bin").mkdir()
        (self.root / "bin" / "old.apk").write_bytes(b"apk")
        (self.root / "buildozer.spec").write_text("# the user's own spec, MUST NOT LEAK\n")
        opts = exporter.options(self.root, {"name": "Space Game", "framework": "kivy", "entry": "main.py",
                                            "orientation": "landscape", "permissions": ["camera", "storage"]})
        z = zipfile.ZipFile(exporter.build_zip(self.out, **opts))
        names = z.namelist()
        for want in ("space-game/main.py", "space-game/demo.kv", "space-game/assets/logo.png", "space-game/buildozer.spec",
                     "space-game/.github/workflows/build-apk.yml", "space-game/.gitignore", "space-game/README.md"):
            self.assertIn(want, names)
        self.assertFalse(any("old.apk" in n for n in names))
        spec_text = z.read("space-game/buildozer.spec").decode()
        self.assertNotIn("MUST NOT LEAK", spec_text)
        cp = configparser.RawConfigParser()
        cp.optionxform = str
        cp.read_string(spec_text)
        app = cp["app"]
        self.assertEqual((app["title"], app["package.name"], app["orientation"]), ("Space Game", "spacegame", "landscape"))
        self.assertEqual(app["requirements"], "python3,kivy")
        for ext in ("kv", "png", "xyz", "py"):
            self.assertIn(ext, app["source.include_exts"].split(","))  # a custom extension would otherwise be dropped from the APK
        self.assertEqual(app["icon.filename"], "%(source.dir)s/icon.png")
        perms = app["android.permissions"]
        for p in ("android.permission.INTERNET", "android.permission.CAMERA", "android.permission.MANAGE_EXTERNAL_STORAGE"):
            self.assertIn(p, perms)
        self.assertNotIn("RECORD_AUDIO", perms)
        wf = z.read("space-game/.github/workflows/build-apk.yml").decode()
        self.assertIn("buildozer android debug", wf)
        self.assertIn("bin/*.apk", wf)

    def test_entry_other_than_main_gets_a_wrapper_but_not_when_main_exists(self):
        import zipfile
        from pyforge import exporter
        (self.root / "game.py").write_text(self.GOOD)
        opts = exporter.options(self.root, {"name": "G", "framework": "kivy", "entry": "game.py"})
        z = zipfile.ZipFile(exporter.build_zip(self.out, **opts))
        wrapper = z.read("g/main.py").decode()
        compile(wrapper, "main.py", "exec")
        self.assertIn("runpy.run_path('game.py'", wrapper)
        self.assertIn("g/game.py", z.namelist())
        (self.root / "main.py").write_text("x = 1\n")
        with self.assertRaises(ValueError) as cm:
            exporter.options(self.root, {"framework": "kivy", "entry": "game.py"})
        self.assertIn("already has one", str(cm.exception))

    def test_syntax_errors_block_the_export_but_warnings_do_not(self):
        from pyforge import exporter
        (self.root / "main.py").write_text("x = 1\n")  # no App class: only a warning
        exporter.options(self.root, {"framework": "kivy", "entry": "main.py"})
        (self.root / "main.py").write_text("def broken(:\n")
        with self.assertRaises(ValueError) as cm:
            exporter.options(self.root, {"framework": "kivy", "entry": "main.py"})
        self.assertIn("Fix this before exporting: main.py:1", str(cm.exception))
        with self.assertRaises(ValueError):
            exporter.options(self.root, {"framework": "kivy", "entry": "main.py", "orientation": "upside-down"})

    def test_kivy_run_mode_checks_instead_of_running(self):
        paths.set_home(tempfile.mkdtemp())
        paths.set_root(None)
        (paths.workspace() / "main.py").write_text(self.GOOD)
        log = logbuf.LogBuffer()
        r = runner_mod.Runner(log)
        r.run("main.py", "kivy")
        end = time.time() + 5
        while time.time() < end and r.state["running"]:
            time.sleep(0.02)
        out = "\n".join(log.read()[1])
        self.assertFalse(r.state["running"])
        self.assertIn("no Kivy runtime", out)
        self.assertIn("[ok]    App class: DemoApp", out)
        self.assertIn("0 error(s), 0 warning(s)", out)
        self.assertNotIn("GitHub", out)  # the export path is on hold; Run is about the preview
        self.assertEqual(paths.update_settings({"mode": "kivy"})["mode"], "kivy")

    def test_kivy_templates_pass_their_own_check(self):
        from pyforge.templates import TEMPLATES
        kivy = {k: v for k, v in TEMPLATES.items() if k.startswith("Kivy")}
        self.assertGreaterEqual(len(kivy), 3)
        for k, v in kivy.items():
            d = Path(tempfile.mkdtemp())
            (d / "main.py").write_text(v)
            self.assertEqual([x for x in self.k.check_project(d) if x[0] != "ok"], [], k)

if __name__ == "__main__":
    unittest.main()
