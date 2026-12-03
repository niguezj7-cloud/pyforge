"""Kivy support that does not need Kivy installed.

Kivy apps run on Android through python-for-android (SDL2), a different runtime from the one PyForge
itself runs on, so they cannot be launched inside PyForge. What PyForge can do is write them (templates,
.kv highlighting), check them, and generate a GitHub repo that builds the APK with Buildozer.
"""
import ast
import re
from pathlib import Path

from . import paths

# imports that python-for-android cannot give you (or that are heavy enough to be a build risk)
UNSUPPORTED = {
    "tkinter": "Tk has no Android build; use Kivy widgets",
    "Tkinter": "Tk has no Android build; use Kivy widgets",
    "PyQt5": "Qt is not available in python-for-android", "PyQt6": "Qt is not available in python-for-android",
    "PySide2": "Qt is not available in python-for-android", "PySide6": "Qt is not available in python-for-android",
    "wx": "wxPython is not available in python-for-android",
    "flet": "Flet apps build with the Flet framework, not Buildozer",
    "toga": "Toga apps build with Briefcase, not Buildozer",
}
HEAVY = {
    "pandas": "has a recipe but builds slowly and is large", "scipy": "needs a recipe and a long build",
    "matplotlib": "needs a recipe and a long build", "cv2": "needs the opencv recipe (long build)",
    "sklearn": "no reliable recipe", "tensorflow": "no recipe", "torch": "no recipe",
}
# python-for-android does not resolve dependencies: list the ones these packages need
P4A_EXTRA = {"requests": ["urllib3", "chardet", "idna", "certifi"], "beautifulsoup4": ["soupsieve"]}
BASE_EXTS = ["py", "png", "jpg", "jpeg", "gif", "webp", "kv", "atlas", "json", "txt", "ttf", "otf", "mp3", "wav", "ogg", "csv"]
ORIENTATIONS = ("portrait", "landscape", "all")
KV_WORDS = {"self", "root", "app", "args", "True", "False", "None"}


# ------------------------------------------------------------------ reading the project
def _py_files(root):
    return sorted(p for p in Path(root).rglob("*.py")
                  if not any(part.startswith(".") or part in paths.SKIP_DIRS or part in ("bin", "build", "dist")
                             for part in p.relative_to(root).parts[:-1]))


def _kv_files(root):
    return sorted(p for p in Path(root).rglob("*.kv")
                  if not any(part.startswith(".") or part in paths.SKIP_DIRS or part in ("bin", "build", "dist")
                             for part in p.relative_to(root).parts[:-1]))


def kv_name_for(cls):
    """The .kv file Kivy loads automatically for an App class: FooBarApp -> foobar.kv."""
    return (cls[:-3] if cls.endswith("App") and len(cls) > 3 else cls).lower() + ".kv"


def _base_name(node):
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def find_apps(tree):
    """[(class name, line)] of classes that look like Kivy apps (a base class named *App)."""
    return [(n.name, n.lineno) for n in ast.walk(tree)
            if isinstance(n, ast.ClassDef) and any(_base_name(b).endswith("App") for b in n.bases)]


def calls_run(tree):
    """True when the file calls something like MyApp().run() or app.run() with no arguments."""
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "run" and not n.args
               and not n.keywords for n in ast.walk(tree))


def kv_loaded_names(tree):
    """File names passed to Builder.load_file("...") in a module."""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "load_file" and n.args \
                and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
            out.add(Path(n.args[0].value).name)
    return out


def kv_problems(text):
    """Cheap structural checks for a .kv file: [(line, message)]."""
    probs, indents = [], set()
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        lead = line[: len(line) - len(line.lstrip())]
        if "\t" in lead and " " in lead:
            probs.append((i, "tabs and spaces mixed in the indentation"))
        elif lead:
            indents.add(len(lead.replace("\t", "    ")))
    if len(indents) > 1:
        unit = min(indents)
        bad = sorted(n for n in indents if n % unit)
        if bad:
            probs.append((0, f"inconsistent indentation (steps of {unit}, but found {bad[0]})"))
    return probs


# ------------------------------------------------------------------ the project check
def check_project(root, entry="main.py"):
    """[(level, text)] with level 'ok' | 'warn' | 'error'. Only 'error' items stop an export."""
    root, out = Path(root), []
    trees, imports = {}, set()
    for p in _py_files(root):
        rel = p.relative_to(root).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError as e:
            out.append(("error", f"{rel}:{e.lineno}: {e.msg}"))
            continue
        except UnicodeDecodeError:
            out.append(("error", f"{rel}: not valid UTF-8 text"))
            continue
        trees[rel] = tree
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                imports.update(a.name.split(".")[0] for a in n.names)
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                imports.add(n.module.split(".")[0])
    if not any(lv == "error" for lv, _ in out):
        out.append(("ok", f"{len(trees)} Python file(s) parse without errors"))

    entry_tree = trees.get(entry)
    apps = [(rel, cls, ln) for rel, t in trees.items() for cls, ln in find_apps(t)]
    if not apps:
        out.append(("warn", "No App subclass found (expected something like: class MyApp(App): def build(self): ...)"))
    else:
        out.append(("ok", "App class: " + ", ".join(f"{c} ({r}:{ln})" for r, c, ln in apps)))
    if entry_tree is not None:
        if not calls_run(entry_tree):
            out.append(("warn", f"{entry} never calls .run() (for example MyApp().run()), so the app would not start"))
        else:
            out.append(("ok", f"{entry} starts the app with .run()"))
        if entry != "main.py":
            out.append(("ok", f"Buildozer needs main.py: a small main.py that runs {entry} will be generated"))

    kvs = _kv_files(root)
    loaded = set().union(*(kv_loaded_names(t) for t in trees.values())) if trees else set()
    expected = {kv_name_for(c): c for _, c, _ in apps}
    for kv in kvs:
        rel = kv.relative_to(root).as_posix()
        try:
            problems = kv_problems(kv.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            out.append(("error", f"{rel}: not valid UTF-8 text"))
            continue
        for ln, msg in problems:
            out.append(("error", f"{rel}" + (f":{ln}" if ln else "") + f": {msg}"))
        if kv.name in expected:
            out.append(("ok", f"{rel} loads automatically for {expected[kv.name]}"))
        elif kv.name in loaded:
            out.append(("ok", f"{rel} is loaded with Builder.load_file"))
        else:
            hint = (f"rename it to {next(iter(expected))} or " if expected else "") + f"call Builder.load_file('{kv.name}')"
            out.append(("warn", f"{rel} will not be loaded: {hint}"))

    for mod in sorted(imports & UNSUPPORTED.keys()):
        out.append(("error", f"import {mod}: {UNSUPPORTED[mod]}"))
    for mod in sorted(imports & HEAVY.keys()):
        out.append(("warn", f"import {mod}: {HEAVY[mod]}"))
    return out


# ------------------------------------------------------------------ Buildozer
def requirements(files, requirements_text="", installed=()):
    """Buildozer `requirements` list: python3, kivy, then third-party imports (plus the packages
    python-for-android would not pull in by itself)."""
    from . import exporter  # late: exporter imports this module
    deps = [d for d in exporter.detect_dependencies(files, requirements_text, installed)
            if exporter._norm(re.split(r"[<>=!~]", d)[0]) not in ("kivy", "python3")]
    out = ["python3", "kivy"]
    for d in deps:
        for x in [d] + P4A_EXTRA.get(exporter._norm(d), []):
            if exporter._norm(x) not in {exporter._norm(y) for y in out}:
                out.append(x)
    return out


def package_name(slug):
    return re.sub(r"[^a-z0-9]", "", slug.lower()) or "app"


def buildozer_spec(name, slug, reqs, perm_names, orientation, files):
    """The buildozer.spec for a project whose files sit at the repo root."""
    exts = sorted(set(BASE_EXTS) | {Path(r).suffix.lstrip(".").lower() for r, _ in files if Path(r).suffix})
    exts = [e for e in exts if e and e not in ("pyc", "apk")]
    rels = {r for r, _ in files}
    lines = ["[app]", f"title = {name}", f"package.name = {package_name(slug)}", "package.domain = org.pyforge",
             "source.dir = .", "source.include_exts = " + ",".join(exts),
             "source.exclude_dirs = bin, build, dist, venv, tests, __pycache__",
             "version = 0.1", "requirements = " + ",".join(reqs),
             "# python-for-android does not install dependencies of dependencies: add them above if the app",
             "# crashes with an ImportError.",
             f"orientation = {orientation}", "fullscreen = 0"]
    if "icon.png" in rels:
        lines.append("icon.filename = %(source.dir)s/icon.png")
    if "presplash.png" in rels:
        lines.append("presplash.filename = %(source.dir)s/presplash.png")
    perms = ["android.permission.INTERNET"] + [p for p in perm_names if p != "android.permission.INTERNET"]
    lines += ["android.permissions = " + ", ".join(perms), "android.api = 33", "android.minapi = 21",
              "android.archs = arm64-v8a", "android.accept_sdk_license = True", "android.allow_backup = True",
              "", "[buildozer]", "log_level = 2", "warn_on_root = 1", ""]
    return "\n".join(lines)


KIVY_WORKFLOW = """name: Build APK

on:
  workflow_dispatch:
  push:
    branches: [main]

jobs:
  apk:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Cache Buildozer
        uses: actions/cache@v4
        with:
          path: .buildozer
          key: buildozer-${{ hashFiles('buildozer.spec') }}

      - name: Build with Buildozer
        uses: ArtemSBulgakov/buildozer-action@v1
        id: buildozer
        with:
          command: buildozer android debug
          buildozer_version: stable

      - uses: actions/upload-artifact@v4
        with:
          name: apk
          path: bin/*.apk
          if-no-files-found: error
"""

KIVY_GITIGNORE = """__pycache__/
*.pyc
.venv/
venv/
.buildozer/
bin/
*.apk
*.aab
.DS_Store
"""


def wrapper_main(entry):
    return f'''"""Generated by PyForge: Buildozer starts main.py, which runs {entry}."""
import runpy

runpy.run_path({entry!r}, run_name="__main__")
'''


def report(root, entry):
    """Human-readable lines for the Terminal (Kivy run mode)."""
    marks = {"ok": "[ok]   ", "warn": "[warn] ", "error": "[ERROR]"}
    items = check_project(root, entry)
    lines = [f"{marks[lv]} {text}" for lv, text in items]
    errs = sum(lv == "error" for lv, _ in items)
    warns = sum(lv == "warn" for lv, _ in items)
    lines.append(f"--- {errs} error(s), {warns} warning(s) ---")
    return lines
