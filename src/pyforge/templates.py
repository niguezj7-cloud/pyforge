"""Starter scripts offered by the New file button."""

TEMPLATES = {
"Flet: counter": '''import flet as ft


def main(page: ft.Page):
    page.title = "Counter"
    count = ft.Text("0", size=48)

    def inc(e):
        count.value = str(int(count.value) + 1)
        page.update()

    page.add(count, ft.ElevatedButton("Add", on_click=inc))


# works on Flet 1.x (ft.run) and 0.2x (ft.app)
(getattr(ft, "run", None) or ft.app)(main)
''',
"Flet + plyer": '''import flet as ft


def main(page: ft.Page):
    status = ft.Text("tap a button")

    def vibrate(e):
        try:
            from plyer import vibrator
            vibrator.vibrate(0.3)
            status.value = "vibrated"
        except Exception as ex:
            status.value = f"{type(ex).__name__}: {ex}"
        page.update()

    def battery(e):
        try:
            from plyer import battery
            status.value = str(battery.status)
        except Exception as ex:
            status.value = f"{type(ex).__name__}: {ex}"
        page.update()

    page.add(status,
             ft.ElevatedButton("Vibrate (plyer)", on_click=vibrate),
             ft.ElevatedButton("Battery (plyer)", on_click=battery))


(getattr(ft, "run", None) or ft.app)(main)
''',
"Toga: hello": '''import toga
from toga.style import Pack
from toga.style.pack import COLUMN


def build(app):
    label = toga.Label("Hello from Toga", style=Pack(font_size=24))

    def on_press(widget):
        label.text = "Pressed!"

    return toga.Box(
        children=[label, toga.Button("Press me", on_press=on_press)],
        style=Pack(direction=COLUMN, flex=1),
    )
''',
"jnius: toast + device info": '''from jnius import autoclass
from android.runnable import run_on_ui_thread

Build = autoclass("android.os.Build")
Toast = autoclass("android.widget.Toast")
activity = autoclass("org.kivy.android.PythonActivity").mActivity

print("Device:", Build.MANUFACTURER, Build.MODEL)
print("Android SDK:", autoclass("android.os.Build$VERSION").SDK_INT)


@run_on_ui_thread
def toast(msg):
    Toast.makeText(activity, msg, Toast.LENGTH_SHORT).show()


toast("Hello from pyjnius on PyForge")
''',
"Kivy: hello": """from kivy.app import App
from kivy.lang import Builder

KV = '''
BoxLayout:
    orientation: "vertical"
    padding: dp(24)
    spacing: dp(12)

    Label:
        id: lbl
        text: "Hello from Kivy"
        font_size: sp(28)

    Button:
        text: "Tap me"
        size_hint_y: None
        height: dp(56)
        on_release: lbl.text = "Tapped!"
'''


class HelloApp(App):
    def build(self):
        return Builder.load_string(KV)


if __name__ == "__main__":
    HelloApp().run()
""",
"Kivy: counter (KV rules)": """from kivy.app import App
from kivy.lang import Builder
from kivy.properties import NumericProperty
from kivy.uix.boxlayout import BoxLayout

KV = '''
<Counter>:
    orientation: "vertical"
    padding: dp(24)
    spacing: dp(16)

    Label:
        text: str(root.count)
        font_size: sp(64)

    Button:
        text: "Add"
        size_hint_y: None
        height: dp(64)
        on_release: root.count += 1

    Button:
        text: "Reset"
        size_hint_y: None
        height: dp(48)
        on_release: root.count = 0
'''


class Counter(BoxLayout):
    count = NumericProperty(0)


class CounterApp(App):
    def build(self):
        Builder.load_string(KV)
        return Counter()


if __name__ == "__main__":
    CounterApp().run()
""",
"Kivy: screens (+ counter.kv)": """# The KV rules live in their own file: create counter.kv next to this script.
# Kivy loads it automatically for CounterApp (class name minus "App", lowercase).
#
# counter.kv:
#   <Home>:
#       BoxLayout:
#           orientation: "vertical"
#           Label:
#               text: str(root.count)
#           Button:
#               text: "Add"
#               on_release: root.count += 1
#           Button:
#               text: "Settings"
#               on_release: app.root.current = "settings"
#   <Settings>:
#       Button:
#           text: "Back"
#           on_release: app.root.current = "home"
from kivy.app import App
from kivy.properties import NumericProperty
from kivy.uix.screenmanager import Screen, ScreenManager


class Home(Screen):
    count = NumericProperty(0)


class Settings(Screen):
    pass


class CounterApp(App):
    def build(self):
        sm = ScreenManager()
        sm.add_widget(Home(name="home"))
        sm.add_widget(Settings(name="settings"))
        return sm


if __name__ == "__main__":
    CounterApp().run()
""",
}
