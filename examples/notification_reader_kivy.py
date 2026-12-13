"""Notification reader, Kivy version. PyForge run mode: Kivy (needs the Kivy build)."""
import hashlib
import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from itertools import islice
from pathlib import Path
from urllib.parse import quote

from jnius import PythonJavaClass, autoclass, java_method
from kivy.app import App
from kivy.clock import Clock
from kivy.core.text import Label as CoreLabel
from kivy.core.window import Window
from kivy.factory import Factory
from kivy.lang import Builder
from kivy.metrics import dp, sp

PAGE = 30
AD_UNIT = "ca-app-pub-3940256099942544/6300978111"  # Google's test banner
DAY = "date(time/1000, 'unixepoch', 'localtime')"
HOUR = "CAST(strftime('%H', time/1000, 'unixepoch', 'localtime') AS INTEGER)"

KV = """
#:set ink (.09, .13, .17, 1)
#:set green (0, .47, .42, 1)
<Btn@Button>:
    background_normal: ''
    background_color: green
<Txt@Label>:
    color: ink
    text_size: self.width, None
    shorten: True
    shorten_from: 'right'
<Pick@Spinner>:
    background_normal: ''
    background_color: .35, .4, .45, 1
<Card>:
    orientation: 'vertical'
    padding: dp(10), dp(6)
    canvas.before:
        Color:
            rgba: 1, 1, 1, 1
        Rectangle:
            pos: self.x, self.y + dp(3)
            size: self.width, self.height - dp(6)
    Txt:
        size_hint_y: None
        height: dp(20)
        text: root.head
        font_size: sp(12)
        color: green
    Txt:
        size_hint_y: None
        height: dp(22)
        text: root.title
        bold: True
    ScrollView:
        id: body
        do_scroll_x: False
        bar_width: dp(4)
        scroll_type: ['bars', 'content']
        Label:
            text: root.preview
            color: ink
            font_size: sp(13)
            size_hint_y: None
            height: self.texture_size[1]
            text_size: self.width, None
    BoxLayout:
        size_hint_y: None
        height: dp(38)
        spacing: dp(6)
        Btn:
            text: 'View'
            on_release: app.view(root.row)
        Btn:
            text: 'Share'
            background_color: .35, .4, .45, 1
            on_release: app.share(root.row)
        Btn:
            text: 'Translate'
            background_color: .08, .4, .75, 1
            on_release: app.translate(root.row)
        Btn:
            text: 'Mark read'
            background_color: .18, .49, .2, 1
            on_release: app.mark_read(root.row)

BoxLayout:
    orientation: 'vertical'
    padding: dp(8), dp(8), dp(8), dp(62)
    spacing: dp(6)
    TextInput:
        id: search
        hint_text: 'Search name or message'
        multiline: False
        size_hint_y: None
        height: dp(44)
        on_text: app.later()
    GridLayout:
        cols: 2
        size_hint_y: None
        height: dp(88)
        spacing: dp(6)
        Pick:
            id: app_name
            text: 'All apps'
            on_text: app.later()
        Pick:
            id: day
            text: 'All dates'
            values: ['All dates', 'Today', 'Yesterday', 'Last 7 days']
            on_text: app.later()
        Pick:
            id: start
            text: 'From 00:00'
            values: ['From %02d:00' % h for h in range(24)]
            on_text: app.later()
        Pick:
            id: end
            text: 'To 24:00'
            values: ['To %02d:00' % h for h in range(1, 25)]
            on_text: app.later()
    BoxLayout:
        size_hint_y: None
        height: dp(40)
        spacing: dp(6)
        Pick:
            id: from_language
            text: 'Auto-detect'
            values: ['Auto-detect'] + ['English', 'French', 'Arabic', 'Chinese', 'Dutch', 'German', 'Hindi', 'Italian', 'Japanese', 'Korean', 'Portuguese', 'Russian', 'Spanish', 'Swahili', 'Turkish']
        Pick:
            id: to_language
            text: 'English'
            values: ['English', 'French', 'Arabic', 'Chinese', 'Dutch', 'German', 'Hindi', 'Italian', 'Japanese', 'Korean', 'Portuguese', 'Russian', 'Spanish', 'Swahili', 'Turkish']
    Txt:
        id: status
        size_hint_y: None
        height: dp(22)
    MessageList:
        id: list
        viewclass: 'Card'
        on_scroll_y: app.scrolled(self)
        RecycleBoxLayout:
            orientation: 'vertical'
            default_size: None, dp(128)
            key_size: 'card_size'
            default_size_hint: 1, None
            size_hint_y: None
            height: self.minimum_height
    BoxLayout:
        size_hint_y: None
        height: dp(44)
        spacing: dp(6)
        Btn:
            text: 'Reset'
            on_release: app.reset()
        Btn:
            text: 'Access'
            on_release: app.open_access()
        Btn:
            text: 'SMS'
            on_release: app.allow_sms()
        Btn:
            text: 'Clear'
            background_color: .7, .15, .12, 1
            on_release: app.confirm_clear()

<Dialog>:
    size_hint: .92, .6
    BoxLayout:
        orientation: 'vertical'
        spacing: dp(8)
        TextInput:
            text: root.message
            readonly: True
        BoxLayout:
            size_hint_y: None
            height: dp(44)
            spacing: dp(8)
            Btn:
                text: 'Close'
                on_release: root.dismiss()
            Btn:
                text: root.action
                on_release: root.confirm(); root.dismiss()
"""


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


class Card(Factory.BoxLayout):
    head = Factory.StringProperty()
    title = Factory.StringProperty()
    preview = Factory.StringProperty()
    row = Factory.ObjectProperty(allownone=True)

    def on_row(self, *args):
        if "body" in self.ids:  # a reused card starts at the top again
            self.ids.body.scroll_y = 1


class MessageList(Factory.RecycleView):
    """Sends drags that start on a long message to that message, not the list."""

    def on_touch_down(self, touch):
        if self.collide_point(*touch.pos) and self.children:
            for card in self.children[0].children:
                body = card.ids.get("body")
                if not body or body.children[0].height <= body.height:
                    continue
                if body.collide_point(*body.parent.to_widget(*touch.pos)):
                    touch.push()
                    touch.apply_transform_2d(body.parent.to_widget)
                    handled = body.on_touch_down(touch)
                    touch.pop()
                    return handled
        return super().on_touch_down(touch)


class Dialog(Factory.Popup):
    message = Factory.StringProperty()
    action = Factory.StringProperty("OK")
    confirm = Factory.ObjectProperty()


def fingerprint(package, title, text, time):
    return hashlib.sha256(json.dumps([package, title, text, time]).encode()).hexdigest()


def plain(text):
    """Kivy's default font can't draw emoji, so leave them out on screen."""
    return "".join(c for c in text if not (
        ord(c) >= 0x1F000 or 0x2600 <= ord(c) <= 0x27BF or c in "\ufe0f\u200d"))


def when(ms):
    return datetime.fromtimestamp(ms / 1000).strftime("%d %b %H:%M")


class UiTask(PythonJavaClass):
    """Runs a Python function on Android's UI thread."""
    __javainterfaces__ = ["java/lang/Runnable"]
    __javacontext__ = "app"

    def __init__(self, function):
        super().__init__()
        self.function = function

    @java_method("()V")
    def run(self):
        try:
            self.function()
        except Exception as error:
            print("Banner unavailable:", error)


class NotificationReaderApp(App):
    def build(self):
        Window.clearcolor = (.93, .95, .96, 1)
        Window.softinput_mode = "below_target"
        self.activity = autoclass("org.kivy.android.PythonActivity").mActivity
        self.Intent = autoclass("android.content.Intent")
        files = Path(self.activity.getFilesDir().getAbsolutePath())
        self.inbox = files / "notification_inbox"
        self.db = sqlite3.connect(str(files / "notifications.db"))
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, package TEXT, "
            "app TEXT, title TEXT, text TEXT, time INTEGER, UNIQUE(package, title, text, time))")
        self.db.execute("CREATE TABLE IF NOT EXISTS read_marks (mark TEXT PRIMARY KEY)")
        self.total, self.pending = 0, None
        return Builder.load_string(KV)

    def on_start(self):
        self.import_inbox()
        self.reload()
        Clock.schedule_interval(self.tick, 2)
        self.banner_task = UiTask(self.show_banner)  # keep a reference
        self.activity.runOnUiThread(self.banner_task)

    def on_pause(self):
        return True

    def show_banner(self):
        # Ads use WebView; this second process needs its own WebView folder
        try:
            autoclass("android.webkit.WebView").setDataDirectorySuffix("kivy")
        except Exception as error:
            print("WebView suffix:", error)
        autoclass("com.google.android.gms.ads.MobileAds").initialize(self.activity)
        ad = autoclass("com.google.android.gms.ads.AdView")(self.activity)
        ad.setAdSize(autoclass("com.google.android.gms.ads.AdSize").BANNER)
        ad.setAdUnitId(AD_UNIT)
        Params = autoclass("android.widget.FrameLayout$LayoutParams")
        self.activity.addContentView(ad, Params(-2, -2, 81))  # bottom centre
        ad.loadAd(autoclass("com.google.android.gms.ads.AdRequest$Builder")().build())
        self.ad = ad

    # ----- data -----
    def import_inbox(self):
        count = 0
        with self.db:
            for path in islice(self.inbox.glob("*.json"), 50):
                try:
                    n = json.loads(path.read_text(encoding="utf-8"))
                    n["title"] = re.sub(r"\s*\(\d+ (new )?messages?\).*$|:\s*~.*$", "",
                                        n["title"]).strip()
                    mark = fingerprint(n["package"], n["title"], n["text"], n["time"])
                    if not self.db.execute("SELECT 1 FROM read_marks WHERE mark=?",
                                           (mark,)).fetchone():
                        count += self.db.execute(
                            "INSERT OR IGNORE INTO notes (package, app, title, text, time) "
                            "VALUES (:package, :app, :title, :text, :time)", n).rowcount
                    path.unlink()
                except (OSError, ValueError, KeyError, sqlite3.Error) as error:
                    print("Import failed:", path.name, error)
        return count

    def where(self):
        ids = self.root.ids
        clauses, args = ["(title LIKE ? OR text LIKE ?)"], [f"%{ids.search.text.strip()}%"] * 2
        if ids.app_name.text != "All apps":
            clauses.append("app = ?")
            args.append(ids.app_name.text)
        today = date.today()
        days = {"Today": (today, today), "Yesterday": (today - timedelta(1),) * 2,
                "Last 7 days": (today - timedelta(6), today)}.get(ids.day.text)
        if ids.day.text[:1].isdigit():
            days = (ids.day.text,) * 2
        if days:
            clauses.append(f"{DAY} BETWEEN ? AND ?")
            args += [str(d) for d in days]
        start, end = int(ids.start.text[5:7]), int(ids.end.text[3:5])
        joiner = "AND" if start < end else "OR"  # OR covers overnight ranges
        clauses.append(f"({HOUR} >= ? {joiner} {HOUR} < ?)")
        return " AND ".join(clauses), args + [start, end]

    def page(self, offset):
        where, args = self.where()
        rows = self.db.execute(
            f"SELECT package, app, title, text, time FROM notes WHERE {where} "
            "ORDER BY time DESC, id DESC LIMIT ? OFFSET ?", [*args, PAGE, offset])
        return [self.item(r) for r in rows]

    def item(self, row):
        """Card data, with a height that fits the whole message."""
        text = plain(row[3])
        if len(text) > 2000:  # a single huge label can fail to draw
            text = text[:2000] + "\n(tap View for the rest)"
        measure = CoreLabel(text=text or " ", font_size=sp(13),
                            text_size=(Window.width - dp(36), None))
        measure.refresh()
        return {"row": row, "head": f"{row[1]}  ·  {when(row[4])}",
                "title": plain(row[2] or row[1]), "preview": text,
                "card_size": (0, dp(96) + min(measure.texture.size[1], dp(120)))}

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

    # ----- screen -----
    def later(self):
        """Wait for typing to pause before searching."""
        if self.pending:
            self.pending.cancel()
        self.pending = Clock.schedule_once(lambda dt: self.reload(), .3)

    def reload(self):
        ids = self.root.ids
        ids.app_name.values = ["All apps"] + [r[0] for r in self.db.execute(
            "SELECT DISTINCT app FROM notes ORDER BY app")]
        ids.day.values = ["All dates", "Today", "Yesterday", "Last 7 days"] + [
            r[0] for r in self.db.execute(f"SELECT DISTINCT {DAY} d FROM notes ORDER BY d DESC")]
        where, args = self.where()
        self.total = self.db.execute(
            f"SELECT COUNT(*) FROM notes WHERE {where}", args).fetchone()[0]
        ids.list.data = self.page(0)
        ids.list.scroll_y = 1
        self.update_status()

    def update_status(self):
        enabled = autoclass("android.provider.Settings$Secure").getString(
            self.activity.getContentResolver(), "enabled_notification_listeners")
        self.root.ids.status.text = (
            f"{self.total} messages" if self.activity.getPackageName() + "/" in (enabled or "")
            else "Tap 'Access' to start collecting")

    def scrolled(self, view):
        """Lazy loading: fetch the next page near the bottom."""
        shown = len(view.data)
        extra = view.children[0].height - view.height if view.children else 0
        if view.scroll_y > .05 or shown >= self.total or extra <= 0:
            return
        from_top = (1 - view.scroll_y) * extra
        view.data = view.data + self.page(shown)

        def keep_place(dt):
            view.scroll_y = max(0, 1 - from_top / (view.children[0].height - view.height))
        Clock.schedule_once(keep_place)

    def tick(self, dt):
        count = self.import_inbox()
        if self.import_sms() + count:
            if self.root.ids.list.scroll_y >= .99:
                self.reload()
            else:
                self.root.ids.status.text = "New messages: tap Reset to see them"

    def reset(self):
        ids = self.root.ids
        ids.search.text = ""
        ids.app_name.text, ids.day.text = "All apps", "All dates"
        ids.start.text, ids.end.text = "From 00:00", "To 24:00"
        self.reload()

    # ----- actions -----
    def open_access(self):
        Settings = autoclass("android.provider.Settings")
        self.activity.startActivity(
            self.Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))

    def view(self, row):
        package, name, title, text, time = row

        def open_app():
            intent = self.activity.getPackageManager().getLaunchIntentForPackage(package)
            if intent:
                self.activity.startActivity(intent)

        Factory.Dialog(title=plain(f"{name} • {title}"), action="Open app", confirm=open_app,
                       message=plain(f"{text}\n\n{when(time)}")).open()

    def share(self, row):
        _, name, title, text, time = row
        intent = self.Intent(self.Intent.ACTION_SEND)
        intent.setType("text/plain")
        intent.putExtra(self.Intent.EXTRA_TEXT, f"{name} • {title}\n{text}\n{when(time)}")
        String = autoclass("java.lang.String")
        self.activity.startActivity(
            self.Intent.createChooser(intent, String("Share message")))

    def when_done(self, task, then, failed, seconds=180):
        """Poll an Android Task so the screen stays responsive."""
        left = [seconds * 5]

        def check(dt):
            left[0] -= 1
            if not task.isComplete() and left[0] > 0:
                return True
            try:
                if not task.isComplete():
                    raise TimeoutError("Timed out. Check your connection.")
                value = result_of(task)
                then(value if value is None or isinstance(value, str) else value.toString())
            except Exception as error:
                failed(f"Offline translation failed: {str(error)[:200]}")
            return False

        Clock.schedule_interval(check, .2)

    def translate(self, row):
        text = row[3]
        ids = self.root.ids
        target = LANGUAGES[ids.to_language.text]
        chosen = LANGUAGES.get(ids.from_language.text)

        def failed(reason):
            self.update_status()
            Factory.Dialog(title="Translate", action="Google Translate",
                           message=reason + "\n\nYou can use Google Translate instead.",
                           confirm=lambda: self.open_google_translate(row)).open()

        def show(message):
            self.update_status()
            Factory.Dialog(title="Translation", message=plain(message)).open()

        def start(source):
            if source not in LANGUAGES.values():
                return failed("Couldn't detect a supported language. Pick it under 'From'.")
            if source == target:
                return show("This message is already in that language.")
            translator = translator_for(source, target)

            def done(translated):
                translator.close()
                show(translated + "\n\nTranslated by Google")

            def stop(reason):
                translator.close()
                failed(reason)

            ids.status.text = "Translating (first use downloads the language)..."
            self.when_done(translator.downloadModelIfNeeded(),
                           lambda _: self.when_done(translator.translate(text), done, stop), stop)

        try:
            try:  # this second process has to start ML Kit itself
                autoclass("com.google.mlkit.common.MlKit").initialize(self.activity)
            except Exception:
                pass  # already started
            if chosen:
                start(chosen)
            else:
                identify = autoclass("com.google.mlkit.nl.languageid.LanguageIdentification")
                self.when_done(identify.getClient().identifyLanguage(text), start, failed, 30)
        except Exception as error:
            failed(f"Offline translation unavailable: {str(error)[:200]}")

    def open_google_translate(self, row):
        """Open the message in Google Translate, or its website if the app is missing."""
        text = row[3]
        intent = self.Intent(self.Intent.ACTION_PROCESS_TEXT)
        intent.setType("text/plain")
        intent.putExtra(self.Intent.EXTRA_PROCESS_TEXT, text)
        intent.putExtra(self.Intent.EXTRA_PROCESS_TEXT_READONLY, True)
        intent.setPackage("com.google.android.apps.translate")
        try:
            self.activity.startActivity(intent)
        except Exception:  # not installed
            Uri = autoclass("android.net.Uri")
            url = "https://translate.google.com/?sl=auto&tl=en&op=translate&text="
            self.activity.startActivity(
                self.Intent(self.Intent.ACTION_VIEW, Uri.parse(url + quote(text[:3000]))))

    def mark_read(self, row):
        package, _, title, text, time = row
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO read_marks VALUES (?)",
                            (fingerprint(package, title, text, time),))
            self.db.execute("DELETE FROM notes WHERE package=? AND title=? AND text=? AND time=?",
                            (package, title, text, time))
        view = self.root.ids.list
        view.data = [item for item in view.data if item["row"] != row]
        self.total -= 1
        self.update_status()
        if not view.data and self.total:
            self.reload()

    def allow_sms(self):
        self.activity.requestPermissions(["android.permission.READ_SMS"], 7)

    def confirm_clear(self):
        def clear():
            with self.db:
                self.db.execute("DELETE FROM notes")
            self.reset()

        Factory.Dialog(title="Clear all", message="Delete all saved notifications?",
                       action="Delete", confirm=clear).open()


if __name__ == "__main__":
    NotificationReaderApp().run()
