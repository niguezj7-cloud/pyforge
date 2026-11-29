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
    """Folders copied into the workspace."""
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
