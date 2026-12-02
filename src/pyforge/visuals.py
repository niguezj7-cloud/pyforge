"""Plots and images from scripts: matplotlib ``plt.show()``, OpenCV ``cv2.imshow()`` and PIL ``Image.show()``.

Android has no desktop windows, so these calls are redirected into a small image store that the
*Plots & images* screen displays. Hooks are installed once; modules that are already imported are
patched immediately, the rest right after they are first imported.
"""
import io
import itertools
import os
import sys
import threading
import time

from . import hooks, paths

MAX_ITEMS = 40
_lock = threading.Lock()
_items = []
_ids = itertools.count(1)
_version = 0


# ------------------------------------------------------------------ the store
def _dir():
    d = paths.cache_dir() / "visuals"
    d.mkdir(parents=True, exist_ok=True)
    return d


def add_png(data, title="Figure", key=None):
    """Store a PNG. With `key`, an existing item with that key is updated in place (live views)."""
    global _version
    with _lock:
        item = next((i for i in _items if key and i["key"] == key), None)
        if item is None:
            item = {"id": next(_ids), "key": key, "rev": 0}
            _items.append(item)
        item["rev"] += 1
        item["title"] = str(title)[:80]
        (_dir() / f"{item['id']}.png").write_bytes(data)
        while len(_items) > MAX_ITEMS:
            old = _items.pop(0)
            (_dir() / f"{old['id']}.png").unlink(missing_ok=True)
        _version += 1
        return item["id"]


def finalize(key):
    """Detach a live item from its key so the next figure with that key becomes a new item."""
    with _lock:
        for i in _items:
            if i["key"] == key:
                i["key"] = None


def listing():
    with _lock:
        return [{"id": i["id"], "title": i["title"], "rev": i["rev"]} for i in _items]


def version():
    return _version


def path_of(item_id):
    with _lock:
        if not any(i["id"] == item_id for i in _items):
            raise KeyError(item_id)
    return _dir() / f"{item_id}.png"


def delete(item_id):
    global _version
    with _lock:
        for i in list(_items):
            if i["id"] == item_id:
                _items.remove(i)
                (_dir() / f"{i['id']}.png").unlink(missing_ok=True)
                _version += 1


def clear():
    global _version
    with _lock:
        for i in _items:
            (_dir() / f"{i['id']}.png").unlink(missing_ok=True)
        if _items:
            _version += 1
        _items.clear()


def on_run_start():
    """Fresh output for each run; leftover matplotlib figures from the last run are dropped."""
    clear()
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is not None:
        try:
            plt.close("all")
        except Exception:
            pass


# ------------------------------------------------------------------ matplotlib
def _fig_title(fig):
    sup = getattr(fig, "_suptitle", None)
    if sup is not None and sup.get_text():
        return sup.get_text()
    for ax in fig.axes:
        if ax.get_title():
            return ax.get_title()
    return fig.get_label() or f"Figure {getattr(fig, 'number', '')}".strip()


def _fig_png(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight", facecolor=fig.get_facecolor())
    return buf.getvalue()


def _render_fig(fig, live):
    num = getattr(fig, "number", id(fig))
    key = f"mpl{num}"
    add_png(_fig_png(fig), _fig_title(fig), key=key)
    if not live:
        finalize(key)


def patch_pyplot(plt):
    if getattr(plt, "_pyforge_patched", False):
        return
    plt._pyforge_patched = True

    def show(*args, **kwargs):
        for num in plt.get_fignums():
            _render_fig(plt.figure(num), live=False)
        plt.close("all")

    def pause(interval=0.01):
        for num in plt.get_fignums():
            _render_fig(plt.figure(num), live=True)
        time.sleep(max(interval, 0.001))

    plt.show, plt.pause = show, pause
    try:
        from matplotlib.figure import Figure
        Figure.show = lambda self, warn=True: _render_fig(self, live=False)
    except Exception:
        pass


# ------------------------------------------------------------------ OpenCV
def patch_cv2(cv2):
    if getattr(cv2, "_pyforge_patched", False):
        return
    try:
        cv2._pyforge_patched = True
    except Exception:
        return

    def imshow(winname, mat):
        ok, buf = cv2.imencode(".png", mat)
        if ok:
            add_png(buf.tobytes(), winname, key=f"cv2:{winname}")

    def wait_key(delay=0):
        time.sleep(min(delay, 1000) / 1000 if delay and delay > 0 else 0.05)  # 0 would block forever
        return -1

    noop = lambda *a, **k: None  # noqa: E731
    cv2.imshow, cv2.waitKey, cv2.waitKeyEx = imshow, wait_key, wait_key
    for name in ("namedWindow", "destroyWindow", "destroyAllWindows", "resizeWindow", "moveWindow",
                 "setWindowTitle", "setMouseCallback", "startWindowThread"):
        setattr(cv2, name, noop)


# ------------------------------------------------------------------ Pillow
def patch_pil(image_mod):
    cls = image_mod.Image
    if getattr(cls, "_pyforge_patched", False):
        return
    cls._pyforge_patched = True

    def show(self, title=None, command=None):
        buf = io.BytesIO()
        try:
            self.save(buf, format="PNG")
        except (OSError, ValueError):
            buf = io.BytesIO()
            self.convert("RGBA").save(buf, format="PNG")
        add_png(buf.getvalue(), title or "Image")

    cls.show = show


for _name, _fn in (("matplotlib.pyplot", patch_pyplot), ("cv2", patch_cv2), ("PIL.Image", patch_pil)):
    hooks.register(_name, _fn)


def install():
    """Idempotent. Call before running a script."""
    os.environ.setdefault("MPLBACKEND", "Agg")  # no GUI toolkit on Android
    hooks.install()
    mpl = sys.modules.get("matplotlib")
    if mpl is not None:
        try:
            mpl.use("Agg", force=True)
        except Exception:
            pass
