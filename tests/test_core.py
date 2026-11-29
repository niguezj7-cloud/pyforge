"""Desktop tests for the parts that don't need Android: package manager, jnius shim,
HTTP API and the Flet interception. Run:  python -m unittest discover -s tests -v"""
import asyncio, contextlib, io, json, os, sys, tempfile, time, types, unittest, urllib.error, urllib.request, zipfile
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "pyforge" / "compat"))
os.environ["PYFORGE_HOME"] = tempfile.mkdtemp()

from pyforge import logbuf, paths, pkgmgr, runner as runner_mod, server  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
