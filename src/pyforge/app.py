import asyncio
import os
import sys
from pathlib import Path

import toga
from toga.style import Pack
from toga.style.pack import COLUMN

from . import exporter, filepick, logbuf, procs, paths, pkgmgr, runner as runner_mod, server


class PyForge(toga.App):
    def startup(self):
        paths.set_home(self.paths.data)
        paths.load_root()
        compat = str(Path(__file__).parent / "compat")
        if compat not in sys.path:
            sys.path.insert(0, compat)  # provides `jnius` and `android`
        # plyer decides "am I on Android?" from this variable
        os.environ.setdefault("ANDROID_ARGUMENT", str(paths.home()))
        import _pyforge_bridge
        _pyforge_bridge.set_app(self)

        self.pick = {"pending": False, "files": [], "error": None}
        self.export_state = {"pending": False, "error": None, "saved": None}
        self.save_state = {"pending": False, "error": None, "saved": None}
        self.log = logbuf.LogBuffer()
        self.log.install()
        pkgmgr.ensure_on_path()

        self.runner = runner_mod.Runner(self.log, host=self)
        port, token, self._httpd = server.start(self.runner, self.log)
        self.web = toga.WebView(url=f"http://127.0.0.1:{port}/?t={token}", style=Pack(flex=1))
        self.main_window = toga.MainWindow(title=self.formal_name)
        self.main_window.content = self.web
        self.main_window.show()
        self._seed_workspace()

    def _seed_workspace(self):
        ws = paths.workspace()
        if not any(ws.iterdir()):
            from .templates import TEMPLATES
            (ws / "main.py").write_text(TEMPLATES["Flet: counter"], encoding="utf-8")

    # ---- host interface used by Runner
    def call_ui(self, fn):
        self.loop.call_soon_threadsafe(fn)

    def show_toga(self, build):
        widget = build(self)
        back = toga.Button("PyForge (back to editor)", on_press=lambda w: self.show_ide())
        self.main_window.content = toga.Box(children=[back, widget], style=Pack(direction=COLUMN, flex=1))

    def show_ide(self, *a):
        self.main_window.content = self.web

    # ---- open file/folder picker (polled by the page: the WebView may be paused while the picker is up)
    def pick_files(self, kind="file", mode="copy"):
        if self.pick["pending"]:
            return
        self.pick = {"pending": True, "files": [], "error": None}
        asyncio.run_coroutine_threadsafe(self._pick(kind, mode), self.loop)

    async def _pick(self, kind, mode):
        try:
            new_root, names = await filepick.pick(self, kind, mode)
            if new_root is not None:
                # leave the old project cleanly: stop its script before the root changes
                await asyncio.get_running_loop().run_in_executor(procs.EXECUTOR, self.runner.stop)
                paths.set_root(new_root)
                self.log.info(f"[open] project: {new_root}" + (" (run in place)" if mode == "inplace" else ""))
            if names:
                self.log.info("[open] added " + ", ".join(names))
            self.pick = {"pending": False, "files": names, "error": None, "switched": new_root is not None}
        except Exception as e:  # noqa
            self.log.info(f"[open] {type(e).__name__}: {e}")
            self.pick = {"pending": False, "files": [], "error": str(e)}

    # ---- export the project as a GitHub repo zip (polled by the page, like the picker)
    def export_project(self, opts):
        if self.export_state["pending"]:
            return
        self.export_state = {"pending": True, "error": None, "saved": None}
        asyncio.run_coroutine_threadsafe(self._export(opts), self.loop)

    async def _export(self, opts):
        zip_path = None
        try:
            loop = asyncio.get_running_loop()
            zip_path = await loop.run_in_executor(procs.EXECUTOR, lambda: exporter.build_zip(paths.cache_dir(), **opts))
            saved = await filepick.save_document(self, zip_path.name, zip_path)
            if saved:
                self.log.info(f"[export] saved {zip_path.name}")
            self.export_state = {"pending": False, "error": None, "saved": zip_path.name if saved else None}
        except Exception as e:  # noqa
            self.log.info(f"[export] {type(e).__name__}: {e}")
            self.export_state = {"pending": False, "error": str(e), "saved": None}
        finally:
            if zip_path is not None:
                zip_path.unlink(missing_ok=True)

    # ---- "save image to phone" from the Plots & images screen
    def save_file(self, path, filename, mime):
        if self.save_state["pending"]:
            return
        self.save_state = {"pending": True, "error": None, "saved": None}
        asyncio.run_coroutine_threadsafe(self._save_file(path, filename, mime), self.loop)

    async def _save_file(self, path, filename, mime):
        try:
            ok = await filepick.save_document(self, filename, path, mime)
            self.save_state = {"pending": False, "error": None, "saved": filename if ok else None}
        except Exception as e:  # noqa
            self.log.info(f"[save] {type(e).__name__}: {e}")
            self.save_state = {"pending": False, "error": str(e), "saved": None}

    # ---- last resort for Stop: relaunch the whole app (kills every thread and process)
    def restart(self):
        import _pyforge_bridge
        from java import jclass
        act = _pyforge_bridge.get_activity()
        intent = act.getPackageManager().getLaunchIntentForPackage(act.getPackageName())
        intent.addFlags(0x10000000 | 0x00008000)  # NEW_TASK | CLEAR_TASK
        act.startActivity(intent)
        Process = jclass("android.os.Process")
        Process.killProcess(Process.myPid())


def main():
    return PyForge("PyForge", "dev.pyforge")
