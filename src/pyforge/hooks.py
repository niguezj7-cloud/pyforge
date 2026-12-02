"""Run a patch function right after a named module is first imported (or now, if it already is).

Used to redirect things Android can't do natively: plt.show(), cv2.imshow(), Flask's app.run(), ...
"""
import importlib.abc
import importlib.util
import sys

PATCHERS = {}
_busy = set()
_installed = False


class _PatchingLoader(importlib.abc.Loader):
    def __init__(self, inner, patch):
        self.inner, self.patch = inner, patch

    def create_module(self, spec):
        return self.inner.create_module(spec)

    def exec_module(self, module):
        self.inner.exec_module(module)
        try:
            self.patch(sys.modules.get(module.__name__, module))
        except Exception:
            pass  # a broken hook must never break the user's import


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name not in PATCHERS or name in _busy:
            return None
        _busy.add(name)
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            return None
        finally:
            _busy.discard(name)
        if spec is None or spec.loader is None or not hasattr(spec.loader, "exec_module"):
            return None
        spec.loader = _PatchingLoader(spec.loader, PATCHERS[name])
        return spec


def register(name, patch):
    PATCHERS[name] = patch


def install():
    """Idempotent. Patches modules that are already imported; the finder catches the rest."""
    global _installed
    if not _installed:
        _installed = True
        sys.meta_path.insert(0, _Finder())
    for name, patch in PATCHERS.items():
        mod = sys.modules.get(name)
        if mod is not None:
            try:
                patch(mod)
            except Exception:
                pass
