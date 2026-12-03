"""Own wheel repo first, then PyPI/Chaquopy, then the wanted list; plus the index and builder tools."""
import importlib.util
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from packaging.specifiers import SpecifierSet

from pyforge import logbuf, paths, pkgmgr

ROOT = Path(__file__).resolve().parent.parent


def load_tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_wheel(path, name, version, files, requires=()):
    with zipfile.ZipFile(path, "w") as z:
        for rel, text in files.items():
            z.writestr(rel, text)
        meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
        z.writestr(f"{name}-{version}.dist-info/METADATA", meta)


ARCH = pkgmgr._android_arch()
OWN = "cp%d%d" % sys.version_info[:2]


class RepoFirst(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        paths.set_home(self.tmp)
        self.log = logbuf.LogBuffer()
        self.saved = (pkgmgr._get, pkgmgr._pick, pkgmgr._download)
        self.pages = {}
        self.pypi = {}  # name -> (version, wheel path); missing = not found anywhere else
        paths.update_settings({"wheelsIndex": "https://me.example/simple"})

        def get(url, timeout=60):
            if url in self.pages:
                return self.pages[url].encode()
            raise OSError("404")

        def pick(name, spec, log):
            if name not in self.pypi:
                raise pkgmgr.InstallError(f"{name}{spec}: no Android-compatible wheel found")
            v, w = self.pypi[name]
            return ("PyPI", v, w.name, str(w), None)

        pkgmgr._get, pkgmgr._pick = get, pick
        pkgmgr._download = lambda url, fn, sha, log: Path(url) if Path(url).exists() else self.tmp / fn

    def tearDown(self):
        pkgmgr._get, pkgmgr._pick, pkgmgr._download = self.saved
        paths.update_settings({"wheelsIndex": ""})
        sys.path[:] = [p for p in sys.path if p != str(paths.site_dir())]

    def index(self, name, *wheel_names):
        links = "".join(f'<a href="../../wheels/{w}#sha256=abc">{w}</a>' for w in wheel_names)
        self.pages[f"https://me.example/simple/{name}/"] = links

    def test_index_url_gets_a_trailing_slash(self):
        self.assertEqual(pkgmgr.wheels_index(), "https://me.example/simple/")

    def test_new_users_get_the_project_index_and_can_clear_it(self):
        home = Path(tempfile.mkdtemp())
        paths.set_home(home)
        self.assertEqual(paths.get_settings()["wheelsIndex"], paths.DEFAULT_WHEELS_INDEX)
        self.assertTrue(paths.DEFAULT_WHEELS_INDEX.endswith("/simple/"))
        self.assertEqual(pkgmgr.wheels_index(), paths.DEFAULT_WHEELS_INDEX)
        paths.update_settings({"wheelsIndex": ""})
        self.assertEqual(pkgmgr.wheels_index(), "")
        paths.set_home(self.tmp)

    def test_settings_reject_a_non_http_index(self):
        with self.assertRaises(ValueError):
            paths.update_settings({"wheelsIndex": "ftp://x"})

    def test_repo_wins_over_pypi_and_takes_both_runtime_builds(self):
        a = f"mylib-1.0-{OWN}-{OWN}-android_24_{ARCH}.whl"
        b = f"mylib-1.0-cp314-cp314-android_24_{ARCH}.whl"
        self.index("mylib", a, b, "mylib-0.9-py3-none-any.whl")
        make_wheel(self.tmp / a, "mylib", "1.0", {"mylib/__init__.py": "", f"mylib/_c.cpython-{OWN[2:]}.so": "x"})
        make_wheel(self.tmp / b, "mylib", "1.0", {"mylib/__init__.py": "", "mylib/_c.cpython-314.so": "y"})
        mp = self.tmp / "pypi_mylib.whl"
        make_wheel(mp, "mylib", "5.0", {"mylib/__init__.py": "from_pypi"})
        self.pypi["mylib"] = ("5.0", mp)
        # make the downloader find the wheels by file name
        pkgmgr._download = lambda url, fn, sha, log: self.tmp / fn
        done = pkgmgr.install(["mylib"], self.log)
        self.assertEqual(done, ["mylib 1.0"])
        site = paths.site_dir() / "mylib"
        self.assertTrue((site / f"_c.cpython-{OWN[2:]}.so").exists() and (site / "_c.cpython-314.so").exists())
        self.assertNotIn("from_pypi", (site / "__init__.py").read_text())

    def test_not_in_the_repo_falls_back_to_pypi(self):
        w = self.tmp / "p.whl"
        make_wheel(w, "plain", "2.0", {"plain/__init__.py": ""})
        self.pypi["plain"] = ("2.0", w)
        self.assertEqual(pkgmgr.install(["plain"], self.log), ["plain 2.0"])
        self.assertEqual(pkgmgr.wanted_list(), [])

    def test_unusable_repo_wheels_are_ignored(self):
        self.index("odd", "odd-1.0-cp39-cp39-manylinux_2_17_x86_64.whl", "odd-1.0.tar.gz")
        self.assertIsNone(pkgmgr._pick_repo("odd", SpecifierSet(""), self.log))

    def test_repo_respects_version_specifiers(self):
        self.index("v", "v-1.0-py3-none-any.whl", "v-2.0-py3-none-any.whl")
        self.assertEqual(pkgmgr._pick_repo("v", SpecifierSet("<2"), self.log)[0], "1.0")
        self.assertEqual(pkgmgr._pick_repo("v", SpecifierSet(""), self.log)[0], "2.0")

    def test_missing_package_is_wanted_and_dependencies_still_install(self):
        top = self.tmp / "top.whl"
        make_wheel(top, "top", "1.0", {"top/__init__.py": ""}, ["gone>=2", "ok"])
        okw = self.tmp / "ok.whl"
        make_wheel(okw, "ok", "1.0", {"ok/__init__.py": ""})
        self.pypi.update(top=("1.0", top), ok=("1.0", okw))
        with self.assertRaises(pkgmgr.InstallError) as cm:
            pkgmgr.install(["top"], self.log)
        self.assertIn("gone", str(cm.exception))
        self.assertEqual(sorted(p["name"] for p in pkgmgr.list_installed()), ["ok", "top"])  # tracked, uninstallable
        (item,) = pkgmgr.wanted_list()
        self.assertEqual((item["name"], item["spec"], item["why"]), ("gone", ">=2", "needed by top"))
        self.assertEqual(pkgmgr.wanted_text(), "gone>=2\n")

    def test_requested_again_counts_and_a_later_install_clears_it(self):
        with self.assertRaises(pkgmgr.InstallError):
            pkgmgr.install(["late"], self.log)
        with self.assertRaises(pkgmgr.InstallError):
            pkgmgr.install(["late"], self.log)
        self.assertEqual(pkgmgr.wanted_list()[0]["count"], 2)
        w = self.tmp / "l.whl"
        make_wheel(w, "late", "1.0", {"late/__init__.py": ""})
        self.pypi["late"] = ("1.0", w)
        pkgmgr.install(["late"], self.log)
        self.assertEqual(pkgmgr.wanted_list(), [])

    def test_wanted_remove_one_or_all(self):
        pkgmgr.want("a"); pkgmgr.want("B_c")
        self.assertEqual(pkgmgr.wanted_remove("b-c"), 1)
        self.assertEqual([e["name"] for e in pkgmgr.wanted_list()], ["a"])
        self.assertEqual(pkgmgr.wanted_remove(), 1)
        self.assertEqual(pkgmgr.wanted_list(), [])


class BothRuntimes(RepoFirst):
    def test_a_one_runtime_build_is_installed_but_the_gap_is_wanted(self):
        only14 = f"onlyk-1.0-cp314-cp314-android_24_{ARCH}.whl"
        self.index("onlyk", only14)
        make_wheel(self.tmp / only14, "onlyk", "1.0", {"onlyk/__init__.py": ""})
        pkgmgr.install(["onlyk"], self.log)
        self.assertTrue((paths.site_dir() / "onlyk" / "__init__.py").exists())
        if OWN != "cp314":
            (item,) = pkgmgr.wanted_list()
            self.assertEqual((item["name"], item["spec"], item["why"]),
                             ("onlyk", "==1.0", f"no {OWN} build in your wheels repo"))

    def test_both_builds_or_a_pure_wheel_leave_nothing_wanted(self):
        a, b = f"two-1.0-{OWN}-{OWN}-android_24_{ARCH}.whl", f"two-1.0-cp314-cp314-android_24_{ARCH}.whl"
        self.index("two", a, b)
        for n in (a, b):
            make_wheel(self.tmp / n, "two", "1.0", {"two/__init__.py": ""})
        pkgmgr.install(["two"], self.log)
        self.index("pure", "pure-1.0-py3-none-any.whl")
        make_wheel(self.tmp / "pure-1.0-py3-none-any.whl", "pure", "1.0", {"pure/__init__.py": ""})
        pkgmgr.install(["pure"], self.log)
        self.assertEqual(pkgmgr.wanted_list(), [])

    def test_coverage_gaps(self):
        self.assertEqual(pkgmgr._coverage_gaps([("x-1-py3-none-any.whl", "", None)]), [])
        gaps = pkgmgr._coverage_gaps([(f"x-1-cp314-cp314-android_24_{ARCH}.whl", "", None)])
        self.assertEqual(gaps, [] if OWN == "cp314" else [OWN])


class Tools(unittest.TestCase):
    def test_make_index_writes_pep503_pages_with_hashes(self):
        mi = load_tool("make_index")
        root = Path(tempfile.mkdtemp())
        (root / "wheels").mkdir()
        make_wheel(root / "wheels" / "My_Lib-1.0-py3-none-any.whl", "My_Lib", "1.0", {"x.py": ""})
        self.assertEqual(mi.build(root), ["my-lib"])
        page = (root / "simple" / "my-lib" / "index.html").read_text()
        self.assertIn('href="../../wheels/My_Lib-1.0-py3-none-any.whl#sha256=', page)
        self.assertIn("my-lib", (root / "simple" / "index.html").read_text())

    def test_index_is_readable_by_the_installer(self):
        mi = load_tool("make_index")
        root = Path(tempfile.mkdtemp())
        (root / "wheels").mkdir()
        make_wheel(root / "wheels" / "zed-3.1-py3-none-any.whl", "zed", "3.1", {"z.py": ""})
        mi.build(root)
        page = (root / "simple" / "zed" / "index.html").read_text()
        p = pkgmgr._Links()
        p.feed(page)
        (href,) = p.links
        self.assertTrue(href.startswith("../../wheels/zed-3.1-py3-none-any.whl#sha256="))

    def test_build_wheels_reads_requirements(self):
        bw = load_tool("build_wheels")
        f = Path(tempfile.mkdtemp()) / "r.txt"
        f.write_text("# c\nmaterialyoucolor>=2  # why\n\npillow\n")
        self.assertEqual(bw.read_requirements(f), ["materialyoucolor>=2", "pillow"])

    def test_chaquopy_recipe_uses_the_newest_matching_pypi_sdist(self):
        bc = load_tool("build_chaquopy_wheels")
        pypi = {"releases": {
            "1.0": [{"packagetype": "sdist"}], "2.0": [{"packagetype": "sdist"}],
            "3.0": [{"packagetype": "bdist_wheel"}],  # no source: skipped
            "4.0rc1": [{"packagetype": "sdist"}], "2.5": [{"packagetype": "sdist", "yanked": True}]}}
        fetch = lambda url: __import__("json").dumps(pypi).encode()
        self.assertEqual(bc.newest_version("Some_Pkg", fetch), ("Some_Pkg", "2.0"))
        self.assertEqual(bc.newest_version("Some_Pkg<2", fetch), ("Some_Pkg", "1.0"))
        with self.assertRaises(RuntimeError):
            bc.newest_version("Some_Pkg>9", fetch)
        d = bc.write_recipe(Path(tempfile.mkdtemp()), "Some_Pkg", "2.0")
        text = (d / "meta.yaml").read_text()
        self.assertEqual(d.name, "some-pkg")
        self.assertIn('name: some-pkg', text)
        self.assertIn('version: "2.0"', text)

    def test_workflow_builds_both_runtimes_and_publishes_one_index(self):
        import yaml
        wf = yaml.safe_load((ROOT / ".github/workflows/build-wheels.yml").read_text())
        self.assertEqual(set(wf["jobs"]), {"kivy", "chaquopy", "publish"})
        self.assertEqual(wf["jobs"]["publish"]["needs"], ["kivy", "chaquopy"])
        text = (ROOT / ".github/workflows/build-wheels.yml").read_text()
        self.assertIn("tools/build_wheels.py", text)
        self.assertIn("tools/build_chaquopy_wheels.py", text)
        self.assertIn("tools/make_index.py", text)
        self.assertTrue((ROOT / "wanted.txt").is_file())


if __name__ == "__main__":
    unittest.main()
