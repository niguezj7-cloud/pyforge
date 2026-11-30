"""Runs the user's script with one of the backends: plain Python (console + pictures), Flet or Toga."""
import asyncio
import builtins
import contextlib
import importlib
import io
import os
import queue
import socket
import sys
import threading
import time
import traceback

from . import display, paths, procs


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Runner:
    BACKENDS = ("python", "flet", "toga")

    def __init__(self, log, host=None):
        self.log = log
        self.host = host  # object with call_ui(fn), show_toga(build), show_ide()
        self.state = {"running": False, "backend": None, "script": None, "url": None, "error": None,
                      "stuck": 0, "waiting_input": False}
        self._stdin_q = queue.Queue()
        self._saved_io = None
        self._stopping = False
        self._threads_before = procs.thread_idents()
        self._procs_before = procs.descendants()
        self._server = None
        self._thread = None
        self._lock = threading.Lock()
        self._modules_before = set(sys.modules)
        self._path_entries = []
        self._user_roots = {str(paths.workspace())}

    # ------------------------------------------------------------- public
    def run(self, script, backend):
        if backend not in self.BACKENDS:
            raise ValueError(f"unknown backend {backend!r}")
        path = paths.resolve(script)
        if not path.is_file():
            raise FileNotFoundError(script)
        self.stop()
        with self._lock:
            self.state.update(running=True, backend=backend, script=script, url=None, error=None, stuck=0,
                              waiting_input=False)
            self._stopping = False
            display.clear()
            # snapshot what already exists so Stop only kills what the script starts
            self._threads_before = procs.thread_idents()
            self._procs_before = procs.descendants()
            self._prepare_paths(path)
            self._purge_user_modules()
            self.log.info(f"--- running {script} [{backend}] ---")
            target = {"python": self._run_python, "flet": self._run_flet, "toga": self._run_toga}[backend]
            self._thread = threading.Thread(target=target, args=(path,), daemon=True, name="pyforge-run")
            self._thread.start()

    def stop(self):
        """Stop the script and everything it started: server, child processes, threads.

        Returns the number of threads that would not die (0 = clean stop).
        """
        was_running = self.state["running"]
        self._stopping = True
        with self._lock:
            srv, th = self._server, self._thread
            self._server = None
        # 1. polite: let uvicorn / the script thread finish on their own
        if srv is not None:
            srv.should_exit = True
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=3)
        # 2. firm: kill subprocesses (subprocess, multiprocessing, os.system, ...)
        killed = procs.kill_new_processes(self._procs_before)
        # 3. firmer: raise SystemExit inside every thread the script left behind
        hit = procs.interrupt_new_threads(self._threads_before)
        stuck = procs.join_all(hit, timeout=2)
        if self.state["backend"] == "toga" and self.host:
            self.host.call_ui(self.host.show_ide)
        if was_running or killed or hit:
            msg = "--- stopped"
            if killed:
                msg += f"; killed {len(killed)} process(es)"
            if hit:
                msg += f"; interrupted {len(hit)} thread(s)"
            self.log.info(msg + " ---")
        if stuck:
            self.log.info(f"{len(stuck)} thread(s) did not stop (blocked in native code). "
                          "Tap the restart button to close PyForge completely.")
        self._restore_io()
        self.state.update(running=False, url=None, stuck=len(stuck), waiting_input=False)
        return len(stuck)

    # ------------------------------------------------------------ helpers
    def _prepare_paths(self, script_path):
        """Make `import sibling` work: project root and the script's own folder go on sys.path
        (the previous project's entries are dropped so two projects can't shadow each other)."""
        for p in self._path_entries:
            while p in sys.path:
                sys.path.remove(p)
        root = str(paths.root())
        entries = [root]
        here = str(script_path.parent)
        if here != root:
            entries.append(here)
        for p in reversed(entries):
            sys.path.insert(0, p)
        self._path_entries = entries
        self._user_roots.add(root)

    def _purge_user_modules(self):
        roots = tuple(self._user_roots)
        for name in set(sys.modules) - self._modules_before:
            f = getattr(sys.modules.get(name), "__file__", None) or ""
            if f.startswith(roots):
                del sys.modules[name]

    def _exec(self, path, extra_globals=None):
        g = {"__name__": "__main__", "__file__": str(path)}
        g.update(extra_globals or {})
        os.chdir(paths.root())
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), g)
        return g

    def _fail(self, msg=None):
        if msg:
            self.log.info(msg)
        else:
            traceback.print_exc()
            hint = self.extension_hint(sys.exc_info()[1])
            if hint:
                self.log.info(hint)
        self.state.update(running=False, error=msg or "script failed (see console)")

    LIB_HINTS = {"cv2": "opencv-python", "PIL": "pillow", "numpy": "numpy", "matplotlib": "matplotlib",
                 "scipy": "scipy", "pandas": "pandas"}

    @classmethod
    def extension_hint(cls, exc):
        """A suggestion for common failures: Flet extensions, desktop-only modules, missing data libraries."""
        name = (getattr(exc, "name", None) or "").split(".")[0]
        if isinstance(exc, ModuleNotFoundError):
            if name.startswith("flet_"):
                pkg = name.replace("_", "-")
                return f"Hint: install '{pkg}' from the Packages tab, then press Run again (no rebuild needed)."
            if name in ("tkinter", "_tkinter", "turtle"):
                return "Hint: tkinter and turtle don't exist on Android. Build the interface with Flet or Toga."
            if name in cls.LIB_HINTS:
                return (f"Hint: '{cls.LIB_HINTS[name]}' isn't bundled in this build. Try installing it from the "
                        "Packages tab (needs an Android wheel), or add it to pyproject.toml and rebuild.")
        if isinstance(exc, FileNotFoundError) and "mpl-data" in str(exc):
            return ("Hint: matplotlib can't find its data files. Rebuild with extractPackages for matplotlib "
                    "(see README, 'Pictures and plots').")
        return None

    # ------------------------------------------------------------- python
    def _install_io(self):
        """Make input() and sys.stdin read from the Console tab while a plain script runs."""
        self._stdin_q = queue.Queue()
        if self._saved_io is None:
            self._saved_io = (builtins.input, sys.stdin)
        builtins.input = self._input
        sys.stdin = _Stdin(self)

    def _restore_io(self):
        if self._saved_io is not None:
            builtins.input, sys.stdin = self._saved_io
            self._saved_io = None
        self.state["waiting_input"] = False

    def _read_line(self):
        self.state["waiting_input"] = True
        try:
            while True:
                try:
                    return self._stdin_q.get(timeout=0.2)  # short waits so Stop can interrupt us
                except queue.Empty:
                    continue
        finally:
            self.state["waiting_input"] = False

    def _input(self, prompt=""):
        sys.stdout.write(str(prompt))
        self.log.flush_partial()
        return self._read_line()

    def send_input(self, text):
        if not self.state["waiting_input"]:
            raise ValueError("The script isn't waiting for input")
        self.log.info("> " + text)
        self._stdin_q.put(text)

    def _run_python(self, path):
        before = display.snapshot_images(paths.root())
        self._install_io()
        sys.argv = [str(path)]
        failed = False
        try:
            try:
                self._exec(path)
            except SystemExit as e:
                if not self._stopping and e.code not in (None, 0):
                    self.log.info(f"--- exited with code {e.code} ---")
            except BaseException:
                failed = True
                self._fail()
        finally:
            self._restore_io()
            try:
                display.collect_new_images(paths.root(), before)
            except Exception:
                pass
        if not failed and not self._stopping:
            extra = [t for t in threading.enumerate() if t.ident not in self._threads_before
                     and not procs._is_protected(t) and t.is_alive()]
            self.log.info("--- finished ---" + (f" ({len(extra)} background thread(s) still running; "
                                                  "tap Stop to end them)" if extra else ""))
        if not failed:
            self.state.update(running=False)

    # --------------------------------------------------------------- flet
    def _run_flet(self, path):
        try:
            import flet as ft
        except ImportError as e:
            return self._fail(f"Flet is not installed in this build: {e}")
        captured, originals = {}, {}

        def fake(main=None, *args, **kwargs):
            captured["target"] = main if main is not None else kwargs.get("target")
            captured["kwargs"] = kwargs

        for name in ("run", "app"):
            if hasattr(ft, name):
                originals[name] = getattr(ft, name)
                setattr(ft, name, fake)
        try:
            try:
                self._exec(path)
            except BaseException:
                return self._fail()
        finally:
            for name, fn in originals.items():
                setattr(ft, name, fn)
        target = captured.get("target")
        if target is None:
            return self._fail("The script never called ft.run(main) / ft.app(target=main).")
        try:
            asgi = self._flet_asgi(ft, originals, target)
            import uvicorn
        except BaseException:
            return self._fail()
        port = _free_port()
        server = uvicorn.Server(uvicorn.Config(asgi, host="127.0.0.1", port=port,
                                               log_level="warning", lifespan="on"))
        self._server = server
        threading.Thread(target=self._announce, args=(server, f"http://127.0.0.1:{port}/"), daemon=True,
                         name="pyforge-announce").start()
        try:
            asyncio.run(server.serve())
        except SystemExit:  # injected by Stop
            pass
        except BaseException:
            self._fail()
        self.state.update(running=False, url=None)

    def _announce(self, server, url):
        for _ in range(400):
            if server.started:
                self.state["url"] = url
                self.log.info(f"Flet app serving at {url}")
                return
            time.sleep(0.05)

    def _flet_asgi(self, ft, originals, target):
        extra = {}
        assets = paths.root() / "assets"
        if assets.is_dir():
            extra["assets_dir"] = str(assets)
        # Flet 1.x: ft.run(main, export_asgi_app=True) returns an ASGI app
        for name in ("run", "app"):
            fn = originals.get(name)
            if fn:
                try:
                    app = fn(target, export_asgi_app=True, **extra)
                    if app is not None:
                        return app
                except TypeError:
                    pass
        # Flet 0.2x: flet.fastapi / flet_web.fastapi / flet_fastapi
        for modname in ("flet.fastapi", "flet_web.fastapi", "flet_fastapi"):
            try:
                ff = importlib.import_module(modname)
            except ImportError:
                continue
            from fastapi import FastAPI

            @contextlib.asynccontextmanager
            async def lifespan(_app):
                await ff.app_manager.start()
                yield
                await ff.app_manager.shutdown()

            api = FastAPI(lifespan=lifespan)
            api.mount("/", ff.app(target, **extra))
            return api
        raise RuntimeError("This Flet version has no ASGI entry point PyForge knows about. "
                           "Install a different version from the Packages tab or update runner._flet_asgi().")

    # --------------------------------------------------------------- toga
    def _run_toga(self, path):
        if not self.host:
            return self._fail("No host window available for Toga previews.")

        def show():
            try:
                g = self._exec(path)
                build = g.get("build")
                if not callable(build):
                    return self._fail("Toga scripts must define build(app) returning a toga widget.")
                self.host.show_toga(build)
                self.log.info("Toga preview is showing. Tap 'PyForge' at the top to go back.")
            except BaseException:
                self._fail()
                self.host.show_ide()

        self.host.call_ui(show)


class _Stdin(io.TextIOBase):
    """sys.stdin replacement: each readline() waits for a line typed in the Console tab."""

    def __init__(self, runner):
        self._runner = runner

    def readable(self):
        return True

    def isatty(self):
        return False

    def readline(self, size=-1):
        return self._runner._read_line() + "\n"

    def read(self, size=-1):
        return self.readline(size)

    def __iter__(self):
        return self

    def __next__(self):
        return self.readline()
