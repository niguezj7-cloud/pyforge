#!/usr/bin/env python3
"""Build Android wheels (Python 3.14, arm64: the Kivy process's runtime) for a list of requirements.

    python3 tools/build_wheels.py wanted.txt wheelhouse

One requirement per line (``#`` starts a comment). Each one: its source distribution is downloaded from
PyPI and built with cibuildwheel's Android support. A failure is reported and does not stop the others.
Needs ``pip install cibuildwheel`` and, on the CI runner, the Android SDK that ubuntu-latest has.
Exit code: 0 = at least one wheel built (or nothing was asked), 1 = every package failed.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BUILD = "cp314-android_arm64_v8a"


def read_requirements(path):
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def build_one(req, work, out):
    """Wheel file names added to `out` for one requirement; raises on failure."""
    src = Path(work) / "sdist"
    src.mkdir(parents=True, exist_ok=True)
    before = set(src.iterdir())
    subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps", "--no-binary", ":all:", "-d", str(src), req],
                   check=True)
    sdists = [p for p in src.iterdir() if p not in before]
    if not sdists:
        raise RuntimeError("no source distribution downloaded")
    names = set(p.name for p in Path(out).glob("*.whl"))
    env = dict(os.environ, CIBW_BUILD=BUILD)
    subprocess.run([sys.executable, "-m", "cibuildwheel", "--platform", "android", "--archs", "arm64_v8a",
                    "--output-dir", str(out), str(sdists[0])], check=True, env=env)
    return sorted(p.name for p in Path(out).glob("*.whl") if p.name not in names)


def main(argv):
    if len(argv) != 3:
        sys.exit(__doc__)
    reqs, out = read_requirements(argv[1]), Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    built, failed = [], []
    with tempfile.TemporaryDirectory() as work:
        for req in reqs:
            print(f"\n=== {req} ===", flush=True)
            try:
                built += build_one(req, work, out)
            except Exception as e:  # noqa: report and carry on
                print(f"FAILED {req}: {e}", flush=True)
                failed.append(req)
    print("\nBuilt:", ", ".join(built) or "-")
    print("Failed:", ", ".join(failed) or "-")
    return 1 if reqs and not built else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
