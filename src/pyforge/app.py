import os
import sys
from pathlib import Path

import toga
from toga.style import Pack
from toga.style.pack import COLUMN

from . import logbuf, paths, pkgmgr, runner as runner_mod, server


class PyForge(toga.App):
    def startup(self):
        paths.set_home(self.paths.data)
        compat = str(Path(__file__).parent / "compat")
        if compat not in sys.path:
            sys.path.insert(0, compat)  # provides `jnius` and `android`
        # plyer decides "am I on Android?" from this variable
        os.environ.setdefault("ANDROID_ARGUMENT", str(paths.home()))
        import _pyforge_bridge
        _pyforge_bridge.set_app(self)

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


def main():
    return PyForge("PyForge", "dev.pyforge")
