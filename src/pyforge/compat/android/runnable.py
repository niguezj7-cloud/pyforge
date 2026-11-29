import functools
import traceback

_runner_cls = None


def _make_runner():
    global _runner_cls
    if _runner_cls is None:
        import java

        class _Runner(java.dynamic_proxy(java.jclass("java.lang.Runnable"))):
            def __init__(self, fn):
                super().__init__()
                self.fn = fn

            def run(self):
                try:
                    self.fn()
                except Exception:
                    traceback.print_exc()

        _runner_cls = _Runner
    return _runner_cls


def run_on_ui_thread(fn):
    """Decorator: run the function on Android's UI thread."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        import _pyforge_bridge
        _pyforge_bridge.get_activity().runOnUiThread(_make_runner()(lambda: fn(*args, **kwargs)))
    return wrapper
