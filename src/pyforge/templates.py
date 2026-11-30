"""Starter scripts offered by the New file button."""

TEMPLATES = {
"Python: hello": '''name = input("Your name? ")
print(f"Hello, {name}!")
for i in range(1, 4):
    print("count", i)
''',
"matplotlib: plot": '''import matplotlib.pyplot as plt
import numpy as np

x = np.linspace(0, 2 * np.pi, 200)
fig, ax = plt.subplots(figsize=(6, 4))
ax.plot(x, np.sin(x), label="sin")
ax.plot(x, np.cos(x), label="cos")
ax.set_title("Hello from matplotlib")
ax.legend()
plt.show()  # appears in the Preview tab
''',
"OpenCV: image tools": '''import cv2
import numpy as np

img = np.zeros((240, 320, 3), np.uint8)
cv2.rectangle(img, (40, 40), (200, 160), (0, 200, 255), -1)
cv2.circle(img, (230, 150), 50, (255, 120, 0), 4)
cv2.putText(img, "PyForge", (50, 210), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)

cv2.imshow("original", img)  # windows appear in the Preview tab
cv2.imshow("blurred", cv2.GaussianBlur(img, (15, 15), 0))
cv2.imshow("edges", cv2.Canny(img, 80, 160))
cv2.waitKey(0)
''',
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
}
