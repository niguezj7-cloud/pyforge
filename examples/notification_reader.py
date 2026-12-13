"""Notification reader for PyForge. Run mode: Toga preview."""
import asyncio
import hashlib
import json
import re
import sqlite3
import textwrap
from datetime import date, datetime, timedelta
from functools import partial
from itertools import islice
from pathlib import Path
from urllib.parse import quote

import toga
from toga.style import Pack
from toga.style.pack import COLUMN, ROW
from jnius import autoclass

Intent = autoclass("android.content.Intent")
Settings = autoclass("android.provider.Settings")
SecureSettings = autoclass("android.provider.Settings$Secure")

PAGE = 15
BG, CARD, INK, MUTED = "#EEF1F4", "#FFFFFF", "#17212B", "#5B6773"
ACCENT, WHITE = "#00796B", "#FFFFFF"
# Google's test banner. Use your own ad unit ID only for a published build.
AD_UNIT = "ca-app-pub-3940256099942544/6300978111"
ALL_APPS, ALL_DATES = "All apps", "All dates"
DAY = "date(time/1000, 'unixepoch', 'localtime')"
HOUR = "CAST(strftime('%H', time/1000, 'unixepoch', 'localtime') AS INTEGER)"
FROM_HOURS = [f"{h:02d}:00" for h in range(24)]
TO_HOURS = [f"{h:02d}:00" for h in range(1, 25)]


def clean_title(title):
    """Drop '(67 messages): ~ Sender' so one chat keeps one name."""
    return re.sub(r"\s*\(\d+ (new )?messages?\).*$|:\s*~.*$", "", title).strip()


def fingerprint(package, title, text, time):
    key = json.dumps([package, title, text, time])
    return hashlib.sha256(key.encode()).hexdigest()


def label(text, color=INK, size=14, **style):
    return toga.Label(text, style=Pack(color=color, font_size=size, **style))


def button(text, action, color=ACCENT, **style):
    return toga.Button(text, on_press=action, style=Pack(
        background_color=color, color=WHITE, **style))


# ML Kit's offline models. Twi, Ga, Ewe and Hausa are not available.
LANGUAGES = {"English": "en", "French": "fr", "Arabic": "ar", "Chinese": "zh", "Dutch": "nl",
             "German": "de", "Hindi": "hi", "Italian": "it", "Japanese": "ja", "Korean": "ko",
             "Portuguese": "pt", "Russian": "ru", "Spanish": "es", "Swahili": "sw",
             "Turkish": "tr"}
AUTO = "Auto-detect"


def translator_for(source, target):
    Builder_ = autoclass("com.google.mlkit.nl.translate.TranslatorOptions$Builder")
    options = Builder_().setSourceLanguage(source).setTargetLanguage(target).build()
    return autoclass("com.google.mlkit.nl.translate.Translation").getClient(options)


def result_of(task):
    if not task.isSuccessful():
        raise RuntimeError(str(task.getException()))
    return task.getResult()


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
        self.db.execute("CREATE INDEX IF NOT EXISTS by_time ON notes(time)")
        self.db.execute("CREATE TABLE IF NOT EXISTS read_marks (mark TEXT PRIMARY KEY)")
        # One-off tidy of titles saved by the first version
        if not self.db.execute("PRAGMA user_version").fetchone()[0]:
            with self.db:
                for key, title in self.db.execute("SELECT id, title FROM notes").fetchall():
                    self.db.execute("UPDATE OR REPLACE notes SET title=? WHERE id=?",
                                    (clean_title(title), key))
                self.db.execute("PRAGMA user_version = 1")
        self.dates = {}
        self.offset = self.total = self.last_id = self.generation = 0
        self.loading = False
        self.task = self.ad = None
        self.updating = False

    # ----- layout -----
    def picker(self, caption, items):
        selection = toga.Selection(items=items, on_change=self.refresh)
        column = toga.Box(
            children=[label(caption, MUTED, 11), selection],
            style=Pack(direction=COLUMN, flex=1, margin=(0, 4)))
        return column, selection

    def view(self):
        self.status = label("", MUTED, 12, margin=(4, 12))
        self.search = toga.TextInput(
            placeholder="Search name or message", on_change=self.refresh,
            style=Pack(color=INK, background_color=CARD, margin=(8, 8, 4, 8)))
        app_box, self.app_filter = self.picker("APP", [ALL_APPS])
        date_box, self.date_filter = self.picker("DATE", [ALL_DATES])
        from_box, self.from_filter = self.picker("FROM TIME", FROM_HOURS)
        to_box, self.to_filter = self.picker("TO TIME", TO_HOURS)
        self.to_filter.value = "24:00"
        source_box, self.from_language = self.picker(
            "TRANSLATE FROM", [AUTO] + list(LANGUAGES))
        target_box, self.to_language = self.picker("TRANSLATE TO", list(LANGUAGES))
        # choosing a language must not reload the list
        self.from_language.on_change = self.to_language.on_change = None

        self.items = toga.Box(style=Pack(direction=COLUMN, background_color=BG))
        scroller = toga.ScrollContainer(
            content=self.items, horizontal=False, on_scroll=self.scrolled,
            style=Pack(flex=1))
        self.more = button("Load more", self.load_more, margin=8)
        footer = toga.Box(children=[
            button("Reset", self.reset, MUTED, flex=1, margin=4),
            button("Access", self.open_settings, flex=1, margin=4),
            button("SMS", self.allow_sms, flex=1, margin=4),
            button("Clear", self.clear_all, "#B3261E", flex=1, margin=4),
        ], style=Pack(direction=ROW))

        self.box = toga.Box(children=[
            self.search,
            toga.Box(children=[app_box, date_box], style=Pack(direction=ROW, margin=4)),
            toga.Box(children=[from_box, to_box], style=Pack(direction=ROW, margin=4)),
            toga.Box(children=[source_box, target_box],
                     style=Pack(direction=ROW, margin=4)),
            self.status, scroller, footer, self.banner(),
        ], style=Pack(direction=COLUMN, flex=1, background_color=BG))
        self.update_choices()
        return self.box

    # ----- data -----
    def import_inbox(self, limit=50):
        """Import a small batch so the screen stays responsive."""
        count = 0
        with self.db:
            for path in islice(self.inbox.glob("*.json"), limit):
                try:
                    n = json.loads(path.read_text(encoding="utf-8"))
                    n["title"] = clean_title(n["title"])
                    # chat apps repost old messages: don't bring read ones back
                    mark = fingerprint(n["package"], n["title"], n["text"], n["time"])
                    if not self.db.execute("SELECT 1 FROM read_marks WHERE mark=?",
                                           (mark,)).fetchone():
                        self.db.execute(
                        "INSERT OR IGNORE INTO notes (package, app, title, text, time) "
                        "VALUES (:package, :app, :title, :text, :time)", n)
                    path.unlink()
                    count += 1
                except (OSError, ValueError, KeyError, sqlite3.Error) as error:
                    print("Import failed:", path.name, error)
        return count

    def banner(self):
        """A native AdMob banner inside a Toga box."""
        slot = toga.Box(style=Pack(height=50, margin_top=8))
        try:
            AdView = autoclass("com.google.android.gms.ads.AdView")
            AdSize = autoclass("com.google.android.gms.ads.AdSize")
            Builder = autoclass("com.google.android.gms.ads.AdRequest$Builder")
            Params = autoclass("android.widget.RelativeLayout$LayoutParams")
            autoclass("com.google.android.gms.ads.MobileAds").initialize(self.activity)
            self.ad = AdView(self.activity)
            self.ad.setAdSize(AdSize.BANNER)
            self.ad.setAdUnitId(AD_UNIT)
            params = Params(-2, -2)  # wrap content
            params.addRule(14)       # centre horizontally
            slot._impl.native.addView(self.ad, params)
            self.ad.loadAd(Builder().build())  # no notification data is passed
        except Exception as error:  # e.g. an APK built without the ads library
            print("Banner unavailable:", error)
            slot.style.height = 0
        return slot

    # ----- full SMS text -----
    def has_sms(self):
        return self.activity.checkSelfPermission("android.permission.READ_SMS") == 0

    def import_sms(self):
        """Copy complete SMS messages from the phone's inbox (needs READ_SMS)."""
        if not self.has_sms():
            return 0
        self.db.execute("CREATE TABLE IF NOT EXISTS sms_state (last INTEGER)")
        row = self.db.execute("SELECT last FROM sms_state").fetchone()
        last = row[0] if row else 0
        Uri = autoclass("android.net.Uri")
        cursor = self.activity.getContentResolver().query(
            Uri.parse("content://sms/inbox"), ["_id", "address", "body", "date"],
            f"_id > {int(last)}", None, "date DESC")
        if cursor is None:
            return 0
        sms_app = str(autoclass("android.provider.Telephony$Sms")
                      .getDefaultSmsPackage(self.activity))
        count, newest, read = 0, last, 0
        with self.db:
            while read < 500 and cursor.moveToNext():  # newest 500 the first time
                read += 1
                newest = max(newest, cursor.getLong(0))
                sender = str(cursor.getString(1) or "Unknown")
                body = str(cursor.getString(2) or "")
                sent = cursor.getLong(3)
                # drop the shortened notification copy of this message
                for key, text in self.db.execute(
                        "SELECT id, text FROM notes WHERE package=? AND app != 'SMS' "
                        "AND abs(time - ?) < 120000", (sms_app, sent)).fetchall():
                    preview = text.split(": ", 1)[-1].rstrip(" .\u2026")
                    if preview and preview in body:
                        self.db.execute("DELETE FROM notes WHERE id=?", (key,))
                mark = fingerprint(sms_app, sender, body, sent)
                if not self.db.execute("SELECT 1 FROM read_marks WHERE mark=?",
                                       (mark,)).fetchone():
                    count += self.db.execute(
                        "INSERT OR IGNORE INTO notes (package, app, title, text, time) "
                        "VALUES (?, 'SMS', ?, ?, ?)", (sms_app, sender, body, sent)).rowcount
            self.db.execute("DELETE FROM sms_state")
            self.db.execute("INSERT INTO sms_state VALUES (?)", (newest,))
        cursor.close()
        return count

    async def watch(self):
        self.refresh()
        while True:
            count = self.import_inbox()
            sms = self.import_sms()
            if count or sms:
                self.update_choices()
                if sms:
                    self.refresh()
                elif not self.loading:
                    self.show_new()
            await asyncio.sleep(0.1 if count == 50 else 2)
            if self.box.window is None:  # user went back to the editor
                if self.ad:
                    self.ad.destroy()
                break

    def set_items(self, selection, items):
        current = str(selection.value)
        if items != [str(item.value) if hasattr(item, "value") else str(item)
                     for item in selection.items]:
            selection.items = items
            selection.value = current if current in items else items[0]

    def update_choices(self):
        self.updating = True
        apps = [r[0] for r in self.db.execute(
            "SELECT DISTINCT app FROM notes ORDER BY app")]
        self.set_items(self.app_filter, [ALL_APPS] + apps)

        today = datetime.now().date()
        self.dates = {"Today": (today, today),
                      "Yesterday": (today - timedelta(1), today - timedelta(1)),
                      "Last 7 days": (today - timedelta(6), today)}
        for (text,) in self.db.execute(f"SELECT DISTINCT {DAY} d FROM notes ORDER BY d DESC"):
            day = date.fromisoformat(text)
            self.dates[day.strftime("%a %d %b %Y")] = (day, day)
        self.set_items(self.date_filter, [ALL_DATES] + list(self.dates))
        self.updating = False

    def where(self):
        """Turn the filters into SQL, so only matching rows are read."""
        clauses = ["(title LIKE ? OR text LIKE ?)"]
        args = [f"%{self.search.value.strip()}%"] * 2
        if str(self.app_filter.value) != ALL_APPS:
            clauses.append("app = ?")
            args.append(str(self.app_filter.value))
        days = self.dates.get(str(self.date_filter.value))
        if days:
            clauses.append(f"{DAY} BETWEEN ? AND ?")
            args += [d.isoformat() for d in days]
        start = int(str(self.from_filter.value)[:2])
        end = int(str(self.to_filter.value)[:2])
        # A start later than the end means overnight, e.g. 22:00 to 06:00
        joiner = "AND" if start < end else "OR"
        clauses.append(f"({HOUR} >= ? {joiner} {HOUR} < ?)")
        args += [start, end]
        return " AND ".join(clauses), args

    def fetch(self, extra="", values=(), limit=PAGE, offset=0):
        where, args = self.where()
        return self.db.execute(
            f"SELECT package, app, title, text, time FROM notes WHERE {where} {extra} "
            "ORDER BY time DESC, id DESC LIMIT ? OFFSET ?",
            [*args, *values, limit, offset]).fetchall()

    # ----- screen -----
    @staticmethod
    def when(ms):
        return datetime.fromtimestamp(ms / 1000).strftime("%d %b %H:%M")

    @staticmethod
    def wrap(text, width):
        """Android labels don't wrap by themselves, so add the line breaks."""
        return "\n".join(part for line in text.splitlines() or [""]
                         for part in textwrap.wrap(line, width) or [""])

    def card(self, row):
        _, name, title, text, time = row
        words = toga.Box(children=[
            label(self.wrap(f"{name}  ·  {self.when(time)}", 40), ACCENT, 11),
            label(self.wrap(title or name, 28), INK, 15, font_weight="bold"),
        ], style=Pack(direction=COLUMN, margin=8))
        message = self.wrap(text, 34)
        lines = message.split("\n")
        if len(lines) > 8:  # View opens the whole message in a scrolling box
            message = "\n".join(lines[:8]) + "\n(tap View to scroll the rest)"
        body = label(message, MUTED, 13)
        words.add(body)
        card = toga.Box(style=Pack(
            direction=COLUMN, background_color=CARD, margin=(4, 8)))
        actions = toga.Box(style=Pack(direction=ROW))
        actions.add(
            button("View", partial(self.open_item, row=row), flex=1, margin=2),
            button("Share", partial(self.share, row=row), MUTED, flex=1, margin=2),
            button("Translate", partial(self.translate, row=row), "#1565C0",
                   flex=1, margin=2),
            button("Read ✓", partial(self.mark_read, row=row, card=card),
                   "#2E7D32", flex=1, margin=2),
        )
        card.add(words, actions)
        return card

    def count(self):
        where, args = self.where()
        self.total = self.db.execute(
            f"SELECT COUNT(*) FROM notes WHERE {where}", args).fetchone()[0]
        self.last_id = self.db.execute("SELECT MAX(id) FROM notes").fetchone()[0] or 0

    def update_status(self):
        self.status.text = (
            f"Showing {self.offset} of {self.total} messages"
            if self.has_access() else "Tap 'Access' to start collecting")

    def refresh(self, widget=None, **kwargs):
        if self.updating or not hasattr(self, "more"):
            return
        self.generation += 1  # cancels any load still running
        self.loading = True
        self.task = asyncio.create_task(self.reload(self.generation))

    async def reload(self, generation):
        await asyncio.sleep(0.3)  # wait for typing to pause
        if generation != self.generation:
            return
        self.items.clear()
        self.offset = 0
        self.count()
        await self.load_page(generation)

    async def load_page(self, generation):
        self.loading = True
        if self.more in self.items.children:
            self.items.remove(self.more)
        rows = self.fetch(offset=self.offset)
        for row in rows:
            if generation != self.generation:
                return
            self.items.add(self.card(row))
            self.offset += 1
            await asyncio.sleep(0.01)  # let Android draw between cards
        if generation != self.generation:
            return
        if self.offset < self.total and rows:
            self.items.add(self.more)
        elif not self.offset:
            self.items.add(label("No messages match these filters", MUTED, margin=16))
        self.update_status()
        self.loading = False

    async def load_more(self, widget=None):
        if not self.loading and self.offset < self.total:
            await self.load_page(self.generation)

    async def scrolled(self, widget, **kwargs):
        if widget.vertical_position >= widget.max_vertical_position - 200:
            await self.load_more()

    def show_new(self):
        """Add only the new cards on top, without redrawing the list."""
        rows = self.fetch("AND id > ?", [self.last_id])
        old_total = self.total
        self.count()
        if not old_total or len(rows) == PAGE:
            self.refresh()
            return
        for row in reversed(rows):
            self.items.insert(0, self.card(row))
        self.offset += len(rows)
        self.update_status()

    def reset(self, widget):
        self.updating = True
        self.search.value = ""
        self.app_filter.value = ALL_APPS
        self.date_filter.value = ALL_DATES
        self.from_filter.value = "00:00"
        self.to_filter.value = "24:00"
        self.updating = False
        self.refresh()

    # ----- actions -----
    def has_access(self):
        enabled = SecureSettings.getString(
            self.activity.getContentResolver(), "enabled_notification_listeners")
        return str(self.activity.getPackageName()) + "/" in str(enabled or "")

    def open_settings(self, widget):
        self.activity.startActivity(
            Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))

    async def open_item(self, widget, row):
        package, name, title, text, time = row
        if await self.app.main_window.dialog(toga.QuestionDialog(
                f"{name} • {title}", f"{text}\n\n{self.when(time)}\n\nOpen {name}?")):
            intent = self.activity.getPackageManager().getLaunchIntentForPackage(package)
            if intent:
                self.activity.startActivity(intent)

    def share(self, widget, row):
        _, name, title, text, time = row
        intent = Intent(Intent.ACTION_SEND)
        intent.setType("text/plain")
        intent.putExtra(Intent.EXTRA_TEXT,
                        f"{name} • {title}\n{text}\n{self.when(time)}")
        self.activity.startActivity(Intent.createChooser(intent, "Share message"))

    async def wait(self, task, seconds=180):
        """Wait for an Android Task without freezing the screen."""
        for _ in range(seconds * 10):
            if task.isComplete():
                return result_of(task)
            await asyncio.sleep(0.1)
        raise TimeoutError("Timed out. Check your connection for the first download.")

    async def translate(self, widget, row):
        text = row[3]
        target = LANGUAGES[str(self.to_language.value)]
        choice = str(self.from_language.value)
        translator = None
        widget.enabled = False
        try:
            source = LANGUAGES.get(choice)
            if not source:
                identify = autoclass("com.google.mlkit.nl.languageid.LanguageIdentification")
                source = str(await self.wait(identify.getClient().identifyLanguage(text), 30))
            if source not in LANGUAGES.values():
                await self.offer_google(row, "Couldn't detect a supported language. "
                                             "Pick it under 'Translate from'.")
                return
            if source == target:
                message = "This message is already in that language."
            else:
                translator = translator_for(source, target)
                self.status.text = "Translating (first use downloads the language)..."
                await self.wait(translator.downloadModelIfNeeded())
                message = str(await self.wait(translator.translate(text)))
                message += "\n\nTranslated by Google"
            await self.app.main_window.dialog(toga.InfoDialog("Translation", message))
        except Exception as error:
            await self.offer_google(row, f"Offline translation failed: {str(error)[:200]}")
        finally:
            if translator:
                translator.close()
            widget.enabled = True
            self.update_status()

    async def offer_google(self, row, reason):
        if await self.app.main_window.dialog(toga.QuestionDialog(
                "Translate", f"{reason}\n\nOpen Google Translate instead?")):
            self.open_google_translate(row)

    def open_google_translate(self, row):
        """Open the message in Google Translate, or its website if the app is missing."""
        text = row[3]
        intent = Intent(Intent.ACTION_PROCESS_TEXT)
        intent.setType("text/plain")
        intent.putExtra(Intent.EXTRA_PROCESS_TEXT, text)
        intent.putExtra(Intent.EXTRA_PROCESS_TEXT_READONLY, True)
        intent.setPackage("com.google.android.apps.translate")
        try:
            self.activity.startActivity(intent)
        except Exception:  # not installed
            Uri = autoclass("android.net.Uri")
            url = "https://translate.google.com/?sl=auto&tl=en&op=translate&text="
            self.activity.startActivity(
                Intent(Intent.ACTION_VIEW, Uri.parse(url + quote(text[:3000]))))

    async def mark_read(self, widget, row, card):
        package, _, title, text, time = row
        if card not in self.items.children:
            return
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO read_marks VALUES (?)",
                            (fingerprint(package, title, text, time),))
            self.db.execute(
                "DELETE FROM notes WHERE package=? AND title=? AND text=? AND time=?",
                (package, title, text, time))
        self.items.remove(card)
        self.offset -= 1
        self.total -= 1
        chosen = (str(self.app_filter.value), str(self.date_filter.value))
        self.update_choices()
        if chosen != (str(self.app_filter.value), str(self.date_filter.value)):
            self.refresh()  # nothing left for the selected app or date
            return
        self.update_status()
        if not self.offset:
            self.refresh()

    def allow_sms(self, widget):
        self.activity.requestPermissions(["android.permission.READ_SMS"], 7)

    async def clear_all(self, widget):
        if await self.app.main_window.dialog(toga.ConfirmDialog(
                "Clear all", "Delete all saved notifications?")):
            with self.db:
                self.db.execute("DELETE FROM notes")
            self.update_choices()
            self.refresh()


def build(app):
    # Toga's Material buttons need these attributes. Light keeps text dark
    # even when the phone is in dark mode.
    activity = autoclass("org.kivy.android.PythonActivity").mActivity
    styles = autoclass("com.google.android.material.R$style")
    activity.getTheme().applyStyle(
        styles.Theme_MaterialComponents_Light_NoActionBar, True)

    reader = Reader(app)
    view = reader.view()
    app.notification_task = asyncio.create_task(reader.watch())
    return view
