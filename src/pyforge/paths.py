"""Where PyForge keeps user files, installed packages and caches."""
import os
from pathlib import Path

_home = None


def set_home(path):
    global _home
    _home = Path(path)
    for sub in ("workspace", "site-packages", "cache"):
        (_home / sub).mkdir(parents=True, exist_ok=True)


def home() -> Path:
    if _home is None:
        set_home(os.environ.get("PYFORGE_HOME") or Path.home() / ".pyforge")
    return _home


def workspace() -> Path:
    return home() / "workspace"


# ---- active project root: the workspace itself, a folder copied into it, or any folder run in place
SKIP_DIRS = {"__pycache__", "node_modules", "venv", "env"}
_root = None


def root() -> Path:
    return _root or workspace()


def set_root(path=None):
    """Switch the active project. None = the workspace. Remembered across app restarts."""
    global _root
    p = Path(path) if path else None
    if p is not None and p.resolve() == workspace().resolve():
        p = None
    _root = p
    try:
        (home() / "root.txt").write_text(str(p) if p else "", encoding="utf-8")
    except OSError:
        pass


def load_root():
    try:
        t = (home() / "root.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return
    global _root
    _root = Path(t) if t and Path(t).is_dir() else None


def project_info():
    r = root()
    if r == workspace():
        return {"name": "Workspace", "path": str(r), "current": "", "inplace": False}
    if r.parent == workspace():
        return {"name": r.name, "path": str(r), "current": r.name, "inplace": False}
    return {"name": r.name, "path": str(r), "current": "@", "inplace": True}


def list_projects():
    """Folders inside the workspace (including copies made by older versions)."""
    try:
        return sorted(p.name for p in workspace().iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []


def _seg_ok(s):
    return bool(s) and len(s) <= 128 and s[0] not in " ." and not any(ord(c) < 32 or c in "/\\" for c in s)


def resolve(rel) -> Path:
    """Path of `rel` (relative, "/" separated) inside the active project; never escapes it."""
    rel = str(rel or "")
    parts = rel.replace("\\", "/").split("/")
    if len(rel) > 300 or not all(_seg_ok(p) for p in parts):
        raise ValueError("bad file name")
    base = root()
    p = base.joinpath(*parts)
    try:
        p.resolve().relative_to(base.resolve())
    except ValueError:
        raise ValueError("bad file name")
    return p


def list_files(limit=500, max_depth=6):
    """Relative paths of every file in the active project (hidden and cache folders skipped)."""
    base, out = root(), []
    for dirpath, dirs, files in os.walk(base):
        depth = len(Path(dirpath).relative_to(base).parts)
        dirs[:] = sorted(d for d in dirs if _seg_ok(d) and d not in SKIP_DIRS) if depth < max_depth else []
        for f in sorted(files):
            if _seg_ok(f):
                out.append((Path(dirpath) / f).relative_to(base).as_posix())
        if len(out) >= limit:
            break
    return sorted(out)[:limit]


def site_dir() -> Path:
    return home() / "site-packages"


def cache_dir() -> Path:
    return home() / "cache"


def safe_name(name, default="picked_file"):
    """Make a device file name acceptable to the workspace (letters, digits, _ - . space; max 64)."""
    import re
    name = re.sub(r"[^\w\-. ]", "_", (name or "").strip().replace("\\", "/").split("/")[-1])
    name = name.lstrip(" .-")
    if len(name) > 64:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:64 - len(ext) - 1] + "." + ext) if dot and len(ext) < 16 else name[:64]
    return name or default


def unique_name(directory, name):
    """name, or name_1.ext, name_2.ext ... so an import never overwrites an existing file."""
    directory = Path(directory)
    if not (directory / name).exists():
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    for i in range(1, 1000):
        cand = f"{stem}_{i}" + (f".{ext}" if ext else "")
        if not (directory / cand).exists():
            return cand
    raise ValueError("too many files with that name")


def list_tree(limit=800, max_depth=6):
    """[{path, dir}] for the project browser: folders (even empty ones) and files, folders first."""
    base, out = root(), []
    for dirpath, dirs, files in os.walk(base):
        rel_dir = Path(dirpath).relative_to(base)
        if len(rel_dir.parts) >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if _seg_ok(d) and d not in SKIP_DIRS]
        for d in dirs:
            out.append({"path": (rel_dir / d).as_posix(), "dir": True})
        out.extend({"path": (rel_dir / f).as_posix(), "dir": False} for f in files if _seg_ok(f))
        if len(out) >= limit:
            break

    def key(e):
        parts = e["path"].split("/")
        return [(0 if (i < len(parts) - 1 or e["dir"]) else 1, x.lower()) for i, x in enumerate(parts)]

    return sorted(out, key=key)[:limit]


DEFAULT_WHEELS_INDEX = "https://niguezj7-cloud.github.io/pyForge-wheels/simple/"  # the project's wheel repo (Build wheels workflow)
SETTINGS_DEFAULTS = {"theme": "dark", "fontSize": 14, "mode": "console", "wheelsIndex": DEFAULT_WHEELS_INDEX}
SETTINGS_CHOICES = {"theme": ("auto", "dark", "light"), "mode": ("console", "flet", "toga", "web", "kivy")}


def get_settings():
    import json
    try:
        saved = json.loads((home() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    out = dict(SETTINGS_DEFAULTS)
    out.update({k: v for k, v in saved.items() if k in SETTINGS_DEFAULTS})
    return out


def update_settings(changes):
    import json
    cur = get_settings()
    for k, v in changes.items():
        if k == "fontSize":
            cur[k] = max(10, min(24, int(v)))
        elif k == "wheelsIndex":
            v = str(v or "").strip()
            if v and not v.lower().startswith(("http://", "https://")):
                raise ValueError("the wheels index must be an http(s) address")
            cur[k] = v
        elif k in SETTINGS_CHOICES:
            if v not in SETTINGS_CHOICES[k]:
                raise ValueError(f"bad value for {k}")
            cur[k] = v
    (home() / "settings.json").write_text(json.dumps(cur), encoding="utf-8")
    return cur
