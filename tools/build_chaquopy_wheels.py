#!/usr/bin/env python3
"""Build Android wheels for Chaquopy's Python 3.12 (PyForge's own interpreter), arm64, with Chaquopy's build-wheel.py.

    python3 tools/build_chaquopy_wheels.py wanted.txt wheelhouse path/to/chaquopy-checkout

The tool lives in the Chaquopy repository (server/pypi/build-wheel.py, documented in README-old.md there). It
takes a recipe directory per package: for each requirement this writes a minimal one (``meta.yaml`` with the
name and the newest matching PyPI version; the sources are then taken from PyPI), runs the tool and copies the
wheel to the output folder. A failure is reported and does not stop the others. Needs Linux x86-64, the Android
SDK (ANDROID_HOME), ``patch``, ``patchelf``, the tool's requirements.txt and the Chaquopy target downloaded
(see .github/workflows/build-wheels.yml). Packages whose own build needs other compiled packages (scipy needs
numpy, say) need those built first and put in the checkout's ``server/pypi/dist/<name>``.
Exit code: 0 = at least one wheel built (or nothing was asked), 1 = every package failed.
"""
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

PYTHON = "3.12"
ABI = "arm64-v8a"


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def read_requirements(path):
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def newest_version(req_text, fetch=None):
    """(name, version): the newest PyPI release with a source distribution that satisfies the requirement."""
    from packaging.requirements import Requirement
    from packaging.version import InvalidVersion, Version
    req = Requirement(req_text)
    fetch = fetch or (lambda url: urllib.request.urlopen(url, timeout=60).read())
    data = json.loads(fetch(f"https://pypi.org/pypi/{req.name}/json"))
    best = None
    for ver, files in data.get("releases", {}).items():
        try:
            v = Version(ver)
        except InvalidVersion:
            continue
        if v.is_prerelease and not req.specifier.prereleases:
            continue
        if not req.specifier.contains(v, prereleases=True):
            continue
        if not any(f["packagetype"] == "sdist" and not f.get("yanked") for f in files):
            continue
        if best is None or v > best:
            best = v
    if best is None:
        raise RuntimeError(f"no source release of {req.name} matches {req.specifier or 'any version'}")
    return req.name, str(best)


def write_recipe(pypi_dir, name, version):
    d = Path(pypi_dir) / "packages" / norm(name)
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.yaml").write_text(f"package:\n  name: {norm(name)}\n  version: \"{version}\"\n\nbuild:\n  number: 0\n",
                                 encoding="utf-8")
    return d


def build_one(req, pypi_dir, out):
    """Wheel names copied to `out` for one requirement; raises on failure."""
    pypi_dir = Path(pypi_dir)
    name, version = newest_version(req)
    write_recipe(pypi_dir, name, version)
    dist = pypi_dir / "dist"
    before = set(dist.rglob("*.whl")) if dist.exists() else set()
    subprocess.run([sys.executable, "build-wheel.py", "--python", PYTHON, "--abi", ABI, norm(name)],
                   cwd=pypi_dir, check=True)
    new = sorted(set(dist.rglob("*.whl")) - before)
    if not new:
        raise RuntimeError("the tool finished but produced no wheel")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for w in new:
        shutil.copy2(w, out / w.name)
    return [w.name for w in new]


def main(argv):
    if len(argv) != 4:
        sys.exit(__doc__)
    reqs, out, checkout = read_requirements(argv[1]), Path(argv[2]), Path(argv[3])
    pypi_dir = checkout / "server" / "pypi"
    out.mkdir(parents=True, exist_ok=True)
    built, failed = [], []
    for req in reqs:
        print(f"\n=== {req} (Chaquopy {PYTHON}) ===", flush=True)
        try:
            built += build_one(req, pypi_dir, out)
        except Exception as e:  # noqa: report and carry on
            print(f"FAILED {req}: {e}", flush=True)
            failed.append(req)
    print("\nBuilt:", ", ".join(built) or "-")
    print("Failed:", ", ".join(failed) or "-")
    return 1 if reqs and not built else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
