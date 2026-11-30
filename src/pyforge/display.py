"""Pictures a script produces, shown in the Preview tab.

Covers matplotlib figures (plt.show), OpenCV windows (cv2.imshow), PIL images (Image.show),
image files the script saved, and ``pyforge.show(obj)`` for numpy arrays and the rest.
"""
import importlib.abc
import importlib.util
import io
import os
import sys
import threading
from pathlib import Path

from . import paths

MAX_ITEMS = 40
MAX_BYTES = 60 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
IMAGE_EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
              ".webp": "image/webp", ".bmp": "image/bmp"}

_lock = threading.Lock()
_items = []
_next = 1


# ------------------------------------------------------------------- store
def clear():
    with _lock:
        _items.clear()


def listing():
    with _lock:
        return [{"id": i["id"], "title": i["title"], "rev": i["rev"]} for i in _items]


def get(item_id):
    with _lock:
        for i in _items:
            if i["id"] == item_id:
                return i["mime"], i["data"]
    return None


def add(title, data, mime="image/png", replace=False):
    """Add a picture. replace=True updates an existing one with the same title (a window);
    otherwise a clashing title gets a number so nothing is lost."""
    global _next
    with _lock:
        existing = next((i for i in _items if i["title"] == title), None)
        if existing and replace:
            existing.update(data=data, mime=mime, rev=existing["rev"] + 1)
            return existing["id"]
        if existing:
            n = 2
            while any(i["title"] == f"{title} ({n})" for i in _items):
                n += 1
            title = f"{title} ({n})"
        _items.append({"id": _next, "title": title, "mime": mime, "data": data, "rev": 1})
        _next += 1
        while len(_items) > MAX_ITEMS or sum(len(i["data"]) for i in _items) > MAX_BYTES:
            if len(_items) <= 1:
                break
            _items.pop(0)
        return _items[-1]["id"]


# ---------------------------------------------------------------- encoding
def _sniff(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:2] == b"\xff\xd8":
        return "image/jpeg"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return "image/png"


def _array_png(arr, bgr):
    import numpy as np
    a = np.asarray(arr)
    if a.dtype != np.uint8:
        if a.dtype == bool:
            a = a.astype(np.uint8) * 255
        elif a.dtype.kind == "f":
            a = np.nan_to_num(a)
            if a.size and a.max() <= 1.0:
                a = a * 255
            a = np.clip(a, 0, 255).astype(np.uint8)
        elif a.dtype == np.uint16:
            a = (a >> 8).astype(np.uint8)
        else:
            a = np.clip(a, 0, 255).astype(np.uint8)
    if a.ndim == 3 and a.shape[2] == 1:
        a = a[:, :, 0]
    if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] not in (3, 4)):
        raise ValueError(f"can't show an array of shape {tuple(a.shape)}")
    if a.ndim == 3 and bgr:
        a = a[..., [2, 1, 0] + ([3] if a.shape[2] == 4 else [])]
    a = np.ascontiguousarray(a)
    try:
        from PIL import Image
    except ImportError:
        import cv2  # OpenCV also writes PNGs
        ok, buf = cv2.imencode(".png", a[..., [2, 1, 0]] if a.ndim == 3 and a.shape[2] == 3 else a)
        if not ok:
            raise ValueError("could not encode the image")
        return buf.tobytes()
    out = io.BytesIO()
    Image.fromarray(a).save(out, "PNG")
    return out.getvalue()


def encode(obj, bgr=True):
    """-> (bytes, mime) for anything show() accepts."""
    if isinstance(obj, (bytes, bytearray)):
        data = bytes(obj)
        return data, _sniff(data)
    if isinstance(obj, (str, os.PathLike)):
        p = Path(obj)
        return p.read_bytes(), IMAGE_EXTS.get(p.suffix.lower()) or _sniff(p.read_bytes()[:16])
    if hasattr(obj, "gcf") and hasattr(obj, "figure"):  # the pyplot module itself
        return encode(obj.gcf())
    if hasattr(obj, "savefig"):  # matplotlib Figure
        out = io.BytesIO()
        obj.savefig(out, format="png", bbox_inches="tight")
        return out.getvalue(), "image/png"
    if hasattr(obj, "save") and hasattr(obj, "mode"):  # PIL image
        img = obj if obj.mode in ("1", "L", "LA", "P", "RGB", "RGBA") else obj.convert("RGB")
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue(), "image/png"
    if hasattr(obj, "shape") and hasattr(obj, "dtype"):  # numpy / OpenCV
        return _array_png(obj, bgr), "image/png"
    raise TypeError("show() takes a matplotlib figure, PIL image, numpy/OpenCV array, "
                    "PNG/JPEG bytes or an image file path")


def show(obj, title=None, bgr=True, replace=False):
    """Show a picture in PyForge's Preview tab. Arrays are treated as OpenCV images (BGR);
    pass bgr=False for RGB arrays."""
    data, mime = encode(obj, bgr)
    add(str(title or "image"), data, mime, replace=replace)


# ------------------------------------------------------------- saved files
def snapshot_images(root, max_depth=3, limit=3000):
    """{path: mtime_ns} of image files under root, to spot what a script writes."""
    out, root = {}, Path(root)
    for dirpath, dirs, files in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirs[:] = [] if depth >= max_depth else sorted(
            d for d in dirs if d not in paths.SKIP_DIRS and not d.startswith("."))
        for f in files:
            if Path(f).suffix.lower() in IMAGE_EXTS:
                p = Path(dirpath) / f
                try:
                    out[str(p)] = p.stat().st_mtime_ns
                except OSError:
                    pass
        if len(out) >= limit:
            break
    return out


def collect_new_images(root, before, limit=20):
    """Add images created or changed since `before` (a snapshot) to the gallery."""
    added = 0
    for path, mtime in sorted(snapshot_images(root).items()):
        if before.get(path) == mtime or added >= limit:
            continue
        p = Path(path)
        try:
            if p.stat().st_size > MAX_FILE:
                continue
            add(p.relative_to(root).as_posix(), p.read_bytes(), IMAGE_EXTS[p.suffix.lower()], replace=True)
            added += 1
        except OSError:
            continue
    return added


# ------------------------------------------------- patches for third-party libs
def _patch_cv2(cv2):
    if getattr(cv2, "_pyforge_patched", False):
        return

    def imshow(winname, mat):
        show(mat, title=str(winname), bgr=True, replace=True)

    cv2.imshow = imshow
    cv2.waitKey = cv2.waitKeyEx = lambda delay=0: -1  # never block on a window that doesn't exist
    for name in ("destroyAllWindows", "destroyWindow", "namedWindow", "resizeWindow", "moveWindow",
                 "startWindowThread", "setWindowTitle", "setWindowProperty", "setMouseCallback", "createTrackbar"):
        if hasattr(cv2, name):
            setattr(cv2, name, lambda *a, **k: None)
    cv2._pyforge_patched = True


def _patch_pil_image(mod):
    if getattr(mod.Image, "_pyforge_patched", False):
        return

    def _show(self, title=None, command=None):
        show(self, title=title or "image")

    mod.Image.show = _show
    mod.Image._pyforge_patched = True


def _patch_pyplot(plt):
    if getattr(plt, "_pyforge_patched", False):
        return

    def show_all(*args, **kwargs):
        for num in plt.get_fignums():
            fig = plt.figure(num)
            show(fig, title=fig.get_label() or f"Figure {num}")
        plt.close("all")

    plt.show = show_all
    plt._pyforge_patched = True


def _patch_figure(mod):
    if getattr(mod.Figure, "_pyforge_patched", False):
        return

    def fig_show(self, warn=True):
        show(self, title=self.get_label() or "Figure")

    mod.Figure.show = fig_show
    mod.Figure._pyforge_patched = True


PATCHERS = {
    "cv2": _patch_cv2,
    "PIL.Image": _patch_pil_image,
    "matplotlib.pyplot": _patch_pyplot,
    "matplotlib.figure": _patch_figure,
}


class _PostImport(importlib.abc.MetaPathFinder):
    """Runs a patcher right after the named module finishes importing."""

    def __init__(self):
        self.busy = set()

    def find_spec(self, name, path=None, target=None):
        if name not in PATCHERS or name in self.busy:
            return None
        self.busy.add(name)
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            spec = None
        finally:
            self.busy.discard(name)
        loader = getattr(spec, "loader", None)
        if loader is None or not hasattr(loader, "exec_module"):
            return None
        original = loader.exec_module

        def exec_module(module, _orig=original, _name=name):
            _orig(module)
            try:
                PATCHERS[_name](module)
            except Exception as e:  # noqa
                print(f"[pyforge] could not adapt {_name}: {e}", file=sys.stderr)

        try:
            loader.exec_module = exec_module
        except (AttributeError, TypeError):
            return None
        return spec


def install_hooks():
    """Patch cv2 / PIL / matplotlib now if loaded, and as soon as they are imported otherwise."""
    if not any(isinstance(f, _PostImport) for f in sys.meta_path):
        sys.meta_path.insert(0, _PostImport())
    for name, patch in PATCHERS.items():
        mod = sys.modules.get(name)
        if mod is not None:
            try:
                patch(mod)
            except Exception:
                pass
