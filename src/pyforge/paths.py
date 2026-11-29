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


def site_dir() -> Path:
    return home() / "site-packages"


def cache_dir() -> Path:
    return home() / "cache"
