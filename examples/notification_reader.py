"""Notification reader for PyForge. Run mode: Toga preview."""
import asyncio
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import toga
from toga.style import Pack
from toga.style.pack import COLUMN, ROW
from jnius import autoclass

Intent = autoclass("android.content.Intent")
Settings = autoclass("android.provider.Settings")
SecureSettings = autoclass("android.provider.Settings$Secure")
ALL = "All apps"


class Reader:
    def __init__(self, app):
        self.app = app
        self.activity = autoclass("org.kivy.android.PythonActivity").mActivity
        files = Path(str(self.activity.getFilesDir().getAbsolutePath()))
        self.inbox = files / "notification_inbox"
        self.db = sqlite3.connect(str(files / "notifications.db"))
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS notes ("
            "id INTEGER PRIMARY KEY, package TEXT, app TEXT, title TEXT, "
            "text TEXT, time INTEGER, UNIQUE(package, title, text, time))")
        self.rows = []

    def view(self):
        self.status = toga.Label("", style=Pack(margin=8))
        self.search = toga.TextInput(placeholder="Search messages",
                                     on_change=self.refresh, style=Pack(margin=8))
        self.app_filter = toga.Selection(items=[ALL], on_change=self.refresh,
                                         style=Pack(margin=8))
        self.list = toga.DetailedList(on_select=self.open_item, style=Pack(flex=1))
        buttons = toga.Box(children=[
            toga.Button("Grant access", on_press=self.open_settings,
                        style=Pack(flex=1, margin=4)),
            toga.Button("Clear all", on_press=self.clear_all,
                        style=Pack(flex=1, margin=4)),
        ], style=Pack(direction=ROW))
        self.box = toga.Box(
            children=[self.status, self.search, self.app_filter, self.list, buttons],
            style=Pack(direction=COLUMN, flex=1))
        self.import_inbox()
        self.update_apps()
        self.refresh()
        return self.box

    async def watch(self):
        while True:
            await asyncio.sleep(2)
            if self.box.window is None:  # user went back to the editor
                break
            if self.import_inbox():
                self.update_apps()
                self.refresh()
            self.update_status()

    # ----- storage -----
    def import_inbox(self):
        count = 0
        for path in self.inbox.glob("*.json"):
            try:
                n = json.loads(path.read_text(encoding="utf-8"))
                with self.db:
                    self.db.execute(
                        "INSERT OR IGNORE INTO notes (package, app, title, text, time) "
                        "VALUES (:package, :app, :title, :text, :time)", n)
                path.unlink()
                count += 1
            except (OSError, ValueError, sqlite3.Error) as error:
                print("Import failed:", path.name, error)
        return count

    # ----- UI -----
    def has_access(self):
        enabled = SecureSettings.getString(
            self.activity.getContentResolver(), "enabled_notification_listeners")
        return str(self.activity.getPackageName()) + "/" in str(enabled or "")

    def update_status(self):
        self.status.text = (
            f"{len(self.rows)} messages" if self.has_access()
            else "Tap 'Grant access' to start collecting")

    def update_apps(self):
        current = str(self.app_filter.value or ALL)
        apps = [r[0] for r in self.db.execute(
            "SELECT DISTINCT app FROM notes ORDER BY app")]
        items = [ALL] + apps
        if items != [str(item) for item in self.app_filter.items]:
            self.app_filter.items = items
            self.app_filter.value = current if current in items else ALL

    def refresh(self, widget=None, **kwargs):
        if not hasattr(self, "list"):
            return
        query = f"%{self.search.value.strip()}%"
        app = str(self.app_filter.value or ALL)
        sql = ("SELECT package, app, title, text, time FROM notes "
               "WHERE (title LIKE ? OR text LIKE ?)")
        args = [query, query]
        if app != ALL:
            sql += " AND app = ?"
            args.append(app)
        self.rows = self.db.execute(
            sql + " ORDER BY time DESC LIMIT 200", args).fetchall()
        self.list.data = [
            {
                "title": f"{app_name} • {title}",
                "subtitle": f"{self.when(time)}  {text[:80]}",
                "icon": None,
                "index": i,
            }
            for i, (_, app_name, title, text, time) in enumerate(self.rows)
        ]
        self.update_status()

    @staticmethod
    def when(ms):
        return datetime.fromtimestamp(ms / 1000).strftime("%d %b %H:%M")

    async def open_item(self, widget, **kwargs):
        row = widget.selection
        if row is None:
            return
        package, app, title, text, time = self.rows[row.index]
        open_app = await self.app.main_window.dialog(toga.QuestionDialog(
            f"{app} • {title}",
            f"{text}\n\n{self.when(time)}\n\nOpen {app}?"))
        if open_app:
            intent = self.activity.getPackageManager().getLaunchIntentForPackage(package)
            if intent:
                self.activity.startActivity(intent)

    def open_settings(self, widget):
        self.activity.startActivity(
            Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))

    async def clear_all(self, widget):
        if await self.app.main_window.dialog(toga.ConfirmDialog(
                "Clear all", "Delete all saved notifications?")):
            with self.db:
                self.db.execute("DELETE FROM notes")
            self.update_apps()
            self.refresh()


def build(app):
    reader = Reader(app)
    view = reader.view()
    app.notification_task = asyncio.create_task(reader.watch())
    return view
