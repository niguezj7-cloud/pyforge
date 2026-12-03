#!/usr/bin/env python3
"""Write a PEP 503 'simple' index for the wheels in <root>/wheels, into <root>/simple.

    python3 tools/make_index.py pages

Layout (served by GitHub Pages): wheels/<file>.whl and simple/<name>/index.html linking to them with a
sha256 fragment, which PyForge's installer verifies. Run again after adding wheels: the index is rebuilt.
"""
import hashlib
import html
import re
import sys
from pathlib import Path


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def build(root):
    root = Path(root)
    wheels = sorted((root / "wheels").glob("*.whl"))
    by_name = {}
    for w in wheels:
        by_name.setdefault(norm(w.name.split("-")[0]), []).append(w)
    simple = root / "simple"
    simple.mkdir(parents=True, exist_ok=True)
    for name, files in by_name.items():
        d = simple / name
        d.mkdir(exist_ok=True)
        links = "\n".join(
            f'<a href="../../wheels/{html.escape(f.name)}#sha256={hashlib.sha256(f.read_bytes()).hexdigest()}">{html.escape(f.name)}</a><br>'
            for f in files)
        (d / "index.html").write_text(f"<!DOCTYPE html><html><body>\n{links}\n</body></html>\n", encoding="utf-8")
    names = "\n".join(f'<a href="{n}/">{n}</a><br>' for n in sorted(by_name))
    (simple / "index.html").write_text(f"<!DOCTYPE html><html><body>\n{names}\n</body></html>\n", encoding="utf-8")
    return sorted(by_name)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print("indexed:", ", ".join(build(sys.argv[1])) or "(no wheels)")
