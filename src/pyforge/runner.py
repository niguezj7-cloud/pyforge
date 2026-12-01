"""Runs the user's script with one of the preview backends (flet, toga)."""
import asyncio
import contextlib
import importlib
import os
import socket
import sys
import threading
import time
import traceback

from . import consoleio, paths, procs, visuals


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Runner:
    BACKENDS = ("console", "flet", "toga")

    def __init__(self, log, host=None):
        self.log = log
        self.host = host  # object with call_ui(fn), show_toga(build), show_ide()
        self.state = {"running": False, "backend": None, "script": None, "url": None, "error": None,
                      "stuck": 0, "waiting": False}
        self._stdin = None
        self._argv = None
        self._active = False  # a script has been started since the last Stop
        self._threads_before = procs.thread_idents()
        self._procs_before = procs.descendants()
        self._server = None
        self._thread = None
        self._lock = threading.Lock()
        self._modules_before = set(sys.modules)
        self._path_entries = []
        self._user_roots = {str(paths.workspace())}

    # ------------------------------------------------------------- public
    def run(self, script, backend, argv=None):
        path = paths.resolve(script)
        if not path.is_file():
            raise FileNotFoundError(script)
        self.run_path(path, backend, argv)

    def run_path(self, path, backend, argv=None):
        """Run any script file. `argv` becomes sys.argv in console mode."""
        if backend not in self.BACKENDS:
            raise ValueError(f"unknown backend {backend!r}")
        path = path.resolve() if hasattr(path, "resolve") else path
        self.stop()
        with self._lock:
            try:
                name = path.relative_to(paths.root()).as_posix()
            except ValueError:
                name = str(path)
            if path.name == "_snippet.py" and path.parent == paths.cache_dir().resolve():
                name = "python -c"
            self._active = True
            self.state.update(running=True, backend=backend, script=name, url=None, error=None, stuck=0,
                              waiting=False)
            self._argv = list(argv) if argv else [str(path)]
            # snapshot what already exists so Stop only kills what the script starts
            self._threads_before = procs.thread_idents()
            self._procs_before = procs.descendants()
            visuals.install()
            visuals.on_run_start()
            self._prepare_paths(path)
            self._purge_user_modules()
            self.log.info(f"--- running {name} [{backend}] ---")
            target = {"flet": self._run_flet, "toga": self._run_toga, "console": self._run_console}[backend]
            self._thread = threading.Thread(target=target, args=(path,), daemon=True, name="pyforge-run")
            self._thread.start()

    def feed_input(self, line):
        """Hand a typed line to a console script's input(). False when no script is running."""
        if self._stdin is not None and self.state["running"]:
            self._stdin.feed(line)
            return True
        return False

    def stop(self):
        """Stop the script and everything it started: server, child processes, threads.

        Returns the number of threads that would not die (0 = clean stop).
        """
        was_running = self.state["running"]
        with self._lock:
            srv, th = self._server, self._thread
            self._server = None
        # 1. polite: let uvicorn / the script thread finish on their own
        if srv is not None:
            srv.should_exit = True
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=3)
        killed, hit, stuck = [], [], []
        if self._active:  # never touch threads/processes unless a script started since the last Stop
            self._active = False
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
        self.state.update(running=False, url=None, stuck=len(stuck), waiting=False)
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

    @staticmethod
    def extension_hint(exc):
        """Flet extensions (flet_map, flet_ads, ...) are ordinary pure-Python wheels: no rebuild needed."""
        name = getattr(exc, "name", None) or ""
        if isinstance(exc, ModuleNotFoundError) and name.startswith("flet_"):
            pkg = name.split(".")[0].replace("_", "-")
            return f"Hint: install '{pkg}' from the Pip screen, then press Run again (no rebuild needed)."
        return None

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
                           "Install a different version from the Pip screen or update runner._flet_asgi().")

    # ------------------------------------------------------------ console
    def _run_console(self, path):
        stdin = consoleio.ConsoleInput(self.log, self.state)
        self._stdin = stdin
        old_in, old_argv = sys.stdin, sys.argv
        sys.stdin, sys.argv = stdin, self._argv
        try:
            try:
                self._exec(path)
            except SystemExit:  # sys.exit() or Stop
                pass
            except BaseException:
                return self._fail()
            self.log.info("--- finished ---")
        finally:
            stdin.closed = True
            sys.stdin, sys.argv = old_in, old_argv
            self._stdin = None
            self.state.update(running=False, waiting=False)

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
