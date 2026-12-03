"""Runtime package installer.

Chaquopy only installs packages at build time, so PyForge does it itself:
download a wheel, verify its hash, unzip it into ``site-packages`` and put that
folder on ``sys.path``. Where a wheel comes from, in order:

1. the user's own wheel repo (Settings -> "Wheels index": a PEP 503 index built by the *Build wheels*
   workflow, with Android wheels for both runtimes: Chaquopy's cp312 and the Kivy process's cp314),
2. pure-Python wheels on PyPI,
3. compiled wheels on Chaquopy's Android index.

Source-only packages cannot be built on a phone. A package found nowhere goes on the *wanted list*
(``wanted.json``; Pip -> WANTED), which the *Build wheels* workflow reads to build them later.
"""
import hashlib
import importlib
import importlib.metadata as md
import json
import os
import platform
import re
import shutil
import sys
import threading
import time
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from . import paths

PYPI_JSON = "https://pypi.org/pypi/{name}/json"
NATIVE_INDEX = os.environ.get("PYFORGE_NATIVE_INDEX", "https://chaquo.com/pypi-13.1/")
LOCK = threading.Lock()
_WLOCK = threading.Lock()
KIVY_TAG = "cp314"  # the Kivy process's Python (second process), next to Chaquopy's own


class InstallError(Exception):
    pass


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


# ---------------------------------------------------------------- registry
def _reg_path():
    return paths.home() / "installed.json"


def _load():
    try:
        return json.loads(_reg_path().read_text())
    except Exception:
        return {}


def _save(reg):
    _reg_path().write_text(json.dumps(reg, indent=1))


def ensure_on_path():
    p = str(paths.site_dir())
    if p not in sys.path:
        sys.path.append(p)  # appended: bundled packages keep priority


def list_installed():
    return [
        {"name": v["name"], "version": v["version"], "requested": v.get("requested", False)}
        for v in sorted(_load().values(), key=lambda v: v["name"].lower())
    ]


def bundled_elsewhere():
    """Normalized names of distributions that are NOT in our site-packages."""
    site = str(paths.site_dir())
    out = {}
    for d in md.distributions():
        try:
            if str(d.locate_file("")).startswith(site):
                continue
            out[norm(d.metadata["Name"])] = d.version
        except Exception:
            continue
    return out


# ------------------------------------------------------------------ network
def _get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "PyForge"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _pyver():
    return sys.version_info.major, sys.version_info.minor


def _wheel_tags(filename):
    parts = filename[:-4].split("-")
    return parts[-3], parts[-2], parts[-1]  # python, abi, platform


def _is_pure(filename):
    py, abi, plat = _wheel_tags(filename)
    if abi != "none" or plat != "any":
        return False
    if py in ("py3", "py2.py3"):
        return True
    m = re.fullmatch(r"py3(\d+)", py)
    return bool(m and int(m.group(1)) <= _pyver()[1])


def _android_arch():
    m = platform.machine().lower()
    return {
        "aarch64": "arm64_v8a", "arm64": "arm64_v8a", "x86_64": "x86_64",
        "armv7l": "armeabi_v7a", "armv8l": "armeabi_v7a", "i686": "x86",
    }.get(m, m)


def _runtime_tags():
    """CPython tags whose compiled wheels PyForge can use: its own (Chaquopy) and the Kivy process's."""
    own = "cp%d%d" % _pyver()
    return [own] if own == KIVY_TAG else [own, KIVY_TAG]


def _is_native(filename, tag=None):
    py, abi, plat = _wheel_tags(filename)
    tag = tag or "cp%d%d" % _pyver()
    return (py == tag and abi in (tag, "abi3") and plat.startswith("android")
            and plat.endswith(_android_arch()))


def _ver(v):
    from packaging.version import Version
    return Version(v)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href", ""))


def _candidates_pypi(name):
    """[(version, filename, url, sha256)] of pure wheels on PyPI."""
    try:
        data = json.loads(_get(PYPI_JSON.format(name=name)))
    except Exception as e:
        raise InstallError(f"{name}: not found on PyPI ({e})")
    out = []
    for ver, files in data.get("releases", {}).items():
        for f in files:
            if f["filename"].endswith(".whl") and not f.get("yanked") and _is_pure(f["filename"]):
                out.append((ver, f["filename"], f["url"], f["digests"].get("sha256")))
    return out


def _candidates_native(name):
    try:
        html = _get(urljoin(NATIVE_INDEX, norm(name) + "/")).decode("utf-8", "replace")
    except Exception:
        return []
    p = _Links()
    p.feed(html)
    out = []
    for href in p.links:
        url, _, frag = urljoin(urljoin(NATIVE_INDEX, norm(name) + "/"), href).partition("#")
        fn = url.rsplit("/", 1)[-1]
        if fn.endswith(".whl") and _is_native(fn):
            sha = frag.split("=", 1)[1] if frag.startswith("sha256=") else None
            out.append((fn.split("-")[1], fn, url, sha))
    return out


# ------------------------------------------------------------------ own wheel repo
def wheels_index():
    """Base URL of the user's PEP 503 index ('' = not configured)."""
    url = os.environ.get("PYFORGE_WHEELS_INDEX") or paths.get_settings().get("wheelsIndex", "")
    url = (url or "").strip()
    return url if not url or url.endswith("/") else url + "/"


def _usable(filename):
    """A wheel from the own repo: pure Python, or Android-compiled for one of the two runtimes."""
    if not filename.endswith(".whl"):
        return False
    return _is_pure(filename) or any(_is_native(filename, t) for t in _runtime_tags())


def _pick_repo(name, spec, log):
    """(version, [(filename, url, sha256), ...]) from the own wheel repo, or None.

    Takes every usable wheel of the best matching version: a compiled package may ship a cp312 and a cp314
    build. Their extension modules carry the Python tag in the file name, so both live in one folder."""
    base = wheels_index()
    if not base:
        return None
    page = urljoin(base, norm(name) + "/")
    try:
        html = _get(page, timeout=30).decode("utf-8", "replace")
    except Exception:
        return None  # not there (404) or offline: fall through to PyPI / Chaquopy
    parser = _Links()
    parser.feed(html)
    by_version = {}
    for href in parser.links:
        url, _, frag = urljoin(page, href).partition("#")
        fn = url.rsplit("/", 1)[-1]
        if not _usable(fn):
            continue
        ver = fn.split("-")[1]
        try:
            if not spec.contains(ver, prereleases=bool(spec.prereleases)):
                continue
        except Exception:
            continue
        sha = frag.split("=", 1)[1] if frag.startswith("sha256=") else None
        by_version.setdefault(ver, []).append((fn, url, sha))
    if not by_version:
        return None
    best = sorted(by_version, key=_ver)[-1]
    return best, by_version[best]


def _coverage_gaps(wheels):
    """Runtime tags (cp312 = PyForge, cp314 = Kivy preview) that none of these wheels can serve."""
    names = [w[0] for w in wheels]
    if any(_is_pure(n) for n in names):
        return []
    return [t for t in _runtime_tags() if not any(_is_native(n, t) for n in names)]


# ------------------------------------------------------------------ wanted list
def _wanted_path():
    return paths.home() / "wanted.json"


def _wanted_load():
    try:
        return json.loads(_wanted_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _wanted_save(data):
    _wanted_path().write_text(json.dumps(data, indent=1), encoding="utf-8")


def want(name, spec="", why="requested"):
    """Remember a package nobody could provide, so it can be built later."""
    key = norm(name)
    with _WLOCK:
        data = _wanted_load()
        e = data.get(key) or {"name": name, "first": time.strftime("%Y-%m-%d"), "count": 0}
        e.update(name=name, spec=str(spec or ""), why=why, last=time.strftime("%Y-%m-%d"), count=e.get("count", 0) + 1)
        data[key] = e
        _wanted_save(data)


def unwant(name):
    key = norm(name)
    with _WLOCK:
        data = _wanted_load()
        if data.pop(key, None) is not None:
            _wanted_save(data)


def wanted_list():
    with _WLOCK:
        return sorted(_wanted_load().values(), key=lambda e: e["name"].lower())


def wanted_remove(name=None):
    """Drop one package from the list, or the whole list when name is None. Returns how many were removed."""
    with _WLOCK:
        data = _wanted_load()
        n = len(data)
        if name is None:
            data = {}
        else:
            data.pop(norm(name), None)
        _wanted_save(data)
        return n - len(data)


def wanted_text():
    """The list as requirement lines (``name`` or ``name>=1``), the input of the Build wheels workflow."""
    return "".join(f"{e['name']}{e.get('spec', '')}\n" for e in wanted_list())


def _pick(name, spec, log):
    best = None
    for source, getter in (("PyPI", _candidates_pypi), ("Chaquopy index", _candidates_native)):
        try:
            cands = getter(name)
        except InstallError:
            if source == "PyPI":
                cands = []
            else:
                raise
        ok = []
        for c in cands:
            try:
                if spec.contains(c[0], prereleases=bool(spec.prereleases)):
                    ok.append(c)
            except Exception:
                continue
        if ok:
            ok.sort(key=lambda c: _ver(c[0]))
            best = (source,) + ok[-1]
            break
    if not best:
        raise InstallError(
            f"{name}{spec}: no Android-compatible wheel found (pure-Python on PyPI "
            f"or compiled on the Chaquopy index). Source-only packages can't be built on-device."
        )
    return best


def _download(url, filename, sha256, log):
    dest = paths.cache_dir() / filename
    if not dest.exists():
        log.info(f"[pip] downloading {filename}")
        data = _get(url, timeout=300)
        if sha256 and hashlib.sha256(data).hexdigest() != sha256.lower():
            raise InstallError(f"hash mismatch for {filename}")
        dest.write_bytes(data)
    return dest


# ------------------------------------------------------------------ install
def _map(member):
    parts = member.split("/")
    if parts[0].endswith(".data"):
        if len(parts) > 2 and parts[1] in ("purelib", "platlib"):
            return "/".join(parts[2:])
        return None
    return member


def _extract(whl, target):
    target = target.resolve()
    files = []
    with zipfile.ZipFile(whl) as z:
        for info in z.infolist():
            rel = _map(info.filename)
            if not rel or info.is_dir():
                continue
            dest = (target / rel).resolve()
            if target not in dest.parents:
                raise InstallError(f"unsafe path in wheel: {info.filename}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            files.append(rel)
        meta = next((n for n in z.namelist() if n.endswith(".dist-info/METADATA")), None)
        text = z.read(meta).decode("utf-8", "replace") if meta else ""
    return files, text


def _requires(metadata_text, extras):
    from packaging.requirements import Requirement
    out = []
    for line in metadata_text.splitlines():
        if not line.startswith("Requires-Dist:"):
            continue
        try:
            r = Requirement(line.split(":", 1)[1].strip())
        except Exception:
            continue
        if r.marker is not None:
            envs = [{"extra": e} for e in ({""} | set(extras))]
            if not any(r.marker.evaluate(e) for e in envs):
                continue
        out.append(r)
    return out


def install(specs, log):
    """Install requirement strings (and their dependencies). Returns summary list.

    A package that no source can provide does not stop the others: it goes on the wanted list, and an
    InstallError naming everything that is missing is raised at the end (the rest stays installed)."""
    from packaging.requirements import Requirement
    with LOCK:
        ensure_on_path()
        reg = _load()
        elsewhere = bundled_elsewhere()
        done, queue, missing = [], [], []
        for s in specs:
            s = s.strip()
            if s and not s.startswith("#"):
                try:
                    queue.append((Requirement(s), True, None))
                except Exception:
                    raise InstallError(f"can't parse requirement: {s!r}")
        seen = set()
        try:
            while queue:
                req, requested, parent = queue.pop(0)
                key = norm(req.name)
                if key in seen:
                    continue
                seen.add(key)
                if key in elsewhere:
                    log.info(f"[pip] {req.name} is bundled with PyForge ({elsewhere[key]}), skipping")
                    continue
                if key in ("pyjnius", "jnius", "android"):
                    log.info(f"[pip] {req.name}: PyForge provides a compatibility layer, skipping")
                    continue
                if key == "kivy":
                    log.info(f"[pip] {req.name}: Kivy 2.3.1 comes with the Kivy runtime (second process), skipping")
                    continue
                if key in reg and reg[key]["version"] and req.specifier.contains(reg[key]["version"], prereleases=True):
                    if requested:
                        reg[key]["requested"] = True
                    log.info(f"[pip] {req.name} {reg[key]['version']} already installed")
                    continue
                wheels = None
                repo = _pick_repo(req.name, req.specifier, log)
                if repo:
                    version, wheels, source = repo[0], repo[1], "your wheels"
                else:
                    try:
                        source, version, fn, url, sha = _pick(req.name, req.specifier, log)
                    except InstallError as e:
                        why = "requested" if requested else f"needed by {parent}"
                        want(req.name, req.specifier, why)
                        missing.append(req.name)
                        log.info(f"[pip] {e}")
                        log.info(f"[pip] {req.name}: added to the wanted list ({why}); build it with the Build wheels workflow")
                        continue
                    wheels = [(fn, url, sha)]
                log.info(f"[pip] {req.name} {version} ({source})")
                if key in reg:
                    _remove_files(reg, key)
                files, meta = [], ""
                for fn, url, sha in wheels:
                    whl = _download(url, fn, sha, log)
                    got, text = _extract(whl, paths.site_dir())
                    files.extend(f for f in got if f not in files)
                    meta = meta or text
                reg[key] = {"name": req.name, "version": version, "files": files, "requested": requested}
                unwant(req.name)
                for tag in (_coverage_gaps(wheels) if repo else []):  # only the own repo is expected to cover both
                    use = "the Kivy preview" if tag == KIVY_TAG else "PyForge's own Python"
                    log.info(f"[pip] {req.name}: your wheels repo has no {tag} build, so it won't import in {use}; "
                             "added to the wanted list")
                    want(req.name, f"=={version}", f"no {tag} build in your wheels repo")
                done.append(f"{req.name} {version}")
                for dep in _requires(meta, req.extras):
                    queue.append((dep, False, req.name))
        finally:
            _save(reg)  # also when something failed half way: the files already unzipped must stay tracked
            importlib.invalidate_caches()
        log.info("[pip] done: " + (", ".join(done) if done else "nothing to install"))
        if missing:
            raise InstallError("not installed: " + ", ".join(missing) + " (added to the wanted list: Pip -> WANTED)")
        return done


def _remove_files(reg, key):
    entry = reg.pop(key, None)
    if not entry:
        return
    keep = {f for v in reg.values() for f in v["files"]}
    site = paths.site_dir()
    for rel in entry["files"]:
        if rel in keep:
            continue
        try:
            (site / rel).unlink()
        except FileNotFoundError:
            pass
    for d in sorted((p for p in site.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        try:
            d.rmdir()
        except OSError:
            pass


def uninstall(name, log):
    with LOCK:
        reg = _load()
        key = norm(name)
        if key not in reg:
            raise InstallError(f"{name} is not installed")
        _remove_files(reg, key)
        _save(reg)
        importlib.invalidate_caches()
        log.info(f"[pip] removed {name} (restart PyForge if it was already imported)")
