# PyForge

Android Python editor. Run Flet and Toga scripts with a live preview, install libraries
from the app, and use `plyer` and `pyjnius` APIs. Built with Briefcase (Toga + Chaquopy).

## Build
GitHub Actions: push, then run **Build APK** (see `.github/workflows/build.yml`).
Locally: `pip install briefcase && briefcase package android -p debug-apk`.

## How it works
- The app is one `toga.WebView` showing an IDE page served from `127.0.0.1` (token-protected).
- **Flet**: your script's `ft.run(main)` is intercepted; PyForge serves `main` through Flet's
  ASGI app with uvicorn on a free port and shows it in the Preview screen.
- **Toga**: define `build(app)` returning a widget; it replaces the screen, with a back button.
- **Install libraries**: Pip screen (menu → Pip). Pure-Python wheels from PyPI, Android wheels from the
  Chaquopy index, unzipped into app storage. Source-only packages can't be built on a phone.
- **plyer**: bundled. **pyjnius**: `jnius` and `android` are compatibility layers over Chaquopy's
  `java` module, including `autoclass('org.kivy.android.PythonActivity').mActivity`.

## Screens (Pydroid-3-style)
Open the **☰ menu** for: New file, Files, Open file…, Open folder…, Terminal, Pip, Permissions, Export to GitHub, Settings.
- **Main tabs** (under the top bar): **Editor · Preview · Terminal**. Tap to switch; nothing reloads, so a Flet/Flask page keeps its
  state while you edit code. A green dot on Preview means an app is being served, an amber dot on Terminal means unread output.
  Run jumps to Preview (Flet/Web) or Terminal (Python console); switch back any time. ☰ on any main tab opens the menu; other
  screens (Files, Pip, Plots & images, ...) show a back arrow that returns to the tab you came from.
- **Editor**: dark (or light) theme, syntax colours, line numbers, current-line highlight, auto-indent, undo/redo,
  open-file tabs, a symbol row above the keyboard, autosave (💾 saves now). The yellow ▶ runs the file; while it runs
  it turns into a red ■ (↻ if a thread can't be stopped; tap it to relaunch PyForge). Tap the subtitle to pick the
  run mode: **Python console** (plain scripts), **Flet preview**, or **Toga preview**.
- **Terminal**: shows script output and takes input. While a script waits for `input()`, what you type goes to the
  script; otherwise it is a command line: `python FILE`, `python -c "code"`, `pip install/uninstall/list/freeze/show`,
  `ls cd pwd cat echo touch mkdir rm mv cp clear`, and anything else is passed to the Android shell.
- **Pip**: INSTALL (type names, or tap a Quick install entry) and INSTALLED (uninstall with the bin icon), with live output.
- **Files**: project tree (folders collapse; ⋮ on a row → Run / Rename / Delete), new file / new folder, project switcher,
  and *Open file… / Open folder…* with the *copy to workspace* / *run in place* choice.
- **Kivy preview**: Kivy needs SDL and OpenGL, which Chaquopy (PyForge's own Python) doesn't provide, so Kivy apps run in
  a **second Activity in its own process** (`android:process=":kivy"`) with a separate Python 3.14 runtime and Kivy 2.3.1,
  like Toga previews they open full screen and *Back* returns here. Set the run mode to *Kivy*: Run first checks the project
  (Python syntax, an `App` class and `.run()` call, `.kv` auto-load naming, `.kv` indentation), then starts the app and
  tails its stdout/stderr into the Terminal until it is closed; Stop kills the process. Starter templates (New file) and
  `.kv` syntax highlighting are included. The first launch unpacks the Python runtime and is slow.
  This needs the **Kivy build** of PyForge: the *Build APK with Kivy* workflow (run by hand) builds
  `android_extra/kivy_host_app` with kivyforge, grafts its Java sources, native libraries and `_python_bundle` assets into
  the generated Gradle project, and the real `KivyActivity` (extends kivyforge's `PythonActivity`) replaces the spike of the
  same name. `pyforge_kivy_entry.py` runs your script as `__main__`. The normal `build.yml` build only has the spike
  Activity (no Python in it), and then Kivy Run says there is no Kivy runtime in this build.
  Packages from the Pip screen: the Kivy process has its own Python 3.14, so pure-Python ones are importable (PyForge's
  site-packages folder is put last on its path) but compiled ones (built for Chaquopy's 3.12) are not.
  *Export -> Kivy app* (Buildozer repo + GitHub Actions workflow) still exists but is on hold while the preview is finished.
- **Web mode (Flask / Django)**: set the run mode to *Web* (tap the editor subtitle, or Settings). `app.run()` in a Flask
  script is intercepted and the app is served by PyForge on a free local port and shown in **Preview** (with an address
  bar for other pages, e.g. `/admin/`). A script that only defines `app` / `application` (any WSGI app) works too. For
  Django run `manage.py` (no arguments or `runserver`): other commands such as `migrate` run normally, so do
  `python manage.py migrate` in the Terminal first. Request logs appear in the Terminal. Install `flask` or `django`
  from the Pip screen. The `X-Frame-Options` header is removed so Django pages can show in the preview frame.
  In Python console mode `app.run()` is left alone. (FastAPI/ASGI apps are not covered.)
- **Plots & images** (menu, or the image icon in the Terminal bar): `plt.show()`, `plt.pause()` (live updating), `Figure.show()`,
  `cv2.imshow()` (a window name keeps updating in place, `waitKey` just sleeps) and PIL `Image.show()` are redirected into
  a gallery with a full-screen viewer (pinch / double-tap to zoom, save to phone, remove). The screen opens by itself when
  the first image of a run arrives. matplotlib runs on the Agg backend. Image files in Files open in the same viewer.
  For OpenCV install `opencv-python-headless` from the Pip screen.
- **Permissions**: PyForge declares the whole Android permission catalogue in its own manifest (`android_manifest_extra_content`
  in `pyproject.toml`), so scripts never need a manifest of their own and every request is made *as PyForge* (the Kivy preview
  process is the same package, so it is covered too). Android only grants or lists a permission that is declared, which is why
  PyForge now appears under *Usage access*, *Display over other apps*, *Modify system settings* and so on. Dangerous ones show the
  system prompt; special-access ones (usage access, overlay, write settings, all files, install apps, exact alarms, Do Not Disturb,
  battery optimisation) open their Settings screen already pointed at PyForge. `android.permissions.request_permissions([...])`
  does both, and prints a warning in the Terminal if you ask for something the build does not declare. Menu -> Permissions lists
  every group. A new permission needs one line in `pyproject.toml` and a rebuild (a test checks the two stay in sync).
  `READ_SMS` / `RECEIVE_SMS` are declared too, so Google Play Protect (in the markets where it is active) blocks tapping the APK
  open from a browser or file manager: install with `adb install PyForge-*.apk` instead, or delete those two lines.
- **Settings**: theme (Auto/Dark/Light), editor font size, default run mode.

- **Stop (■)** ends the script and everything it started: the preview server, child processes, thread pools (shut down),
  background event loops (stopped), and any thread still running its code (`SystemExit`). Threads that are only *waiting*
  (idle workers of a web server, say) are left parked; they use no CPU and need no restart, and Stop says how many. Only a
  thread still running native code gets reported, with where it is (file:line function) in the Terminal; then the button
  becomes **↻**, which relaunches PyForge.
- **Projects**: the Files screen has a project chip, an open-mode chip (*copy to workspace* / *run in place*),
  and **Open file…** / **Open folder…**.
  - *Open folder + Copy*: the whole folder (subfolders included) is copied to `workspace/<name>` and becomes
    the active project. Skips hidden files, `__pycache__`, `venv`, `node_modules`; max 3000 files / 300 MB.
    Re-opening the same folder creates `name_1` rather than overwriting your edits.
  - *Open folder + Run in place*: runs straight from the real folder (`/storage/emulated/0/...`), so edits
    made elsewhere show up immediately. Needs *Storage* allowed (All files access) and a folder on device
    storage or SD card (not Downloads/Drive providers).
  - *Open file + Run in place*: uses the file's own folder as the project. *Open file + Copy* copies only
    that file, so imports of its siblings will fail; use a folder for multi-file projects.
  - The active project root and the script's folder are put on `sys.path` and the working directory is the
    project root, so `import helper` and `open("data.txt")` work. The choice is remembered across restarts.
- **Permissions**: camera, microphone, notifications, media and storage are declared in
  `pyproject.toml`; allow them at runtime from *menu → Permissions*.

## Packages that Chaquopy and PyPI don't have
Pip looks for a package in this order: **your wheels repo** (Settings -> Wheels index), pure-Python wheels on **PyPI**, the
**Chaquopy** index. If none has it, it goes on the **wanted list** (Pip -> WANTED, with who asked and how often). A dependency
that can't be found doesn't stop the rest: everything else installs, and the install ends with the list of what is missing.
`kivy` is never installed from Pip (it ships with the Kivy runtime).
- **Build them:** run the **Build wheels** workflow (Actions, by hand). Leave *packages* empty to use `wanted.txt`, or paste the
  list from the WANTED tab. It builds each package **for both Pythons**, in two parallel jobs, and publishes everything as a
  PEP 503 index on the `gh-pages` branch:
  - *kivy*: Python 3.14 / arm64 for the Kivy preview, with cibuildwheel's Android support (`tools/build_wheels.py`);
  - *chaquopy*: Python 3.12 / arm64 for PyForge's own interpreter, with Chaquopy's `build-wheel.py`
    (`tools/build_chaquopy_wheels.py`; the *chaquopy_target* input picks the 3.12 target it builds against).
- **Use them:** one-time, enable Pages for `gh-pages`, then set Settings -> Wheels index to
  `https://<owner>.github.io/<repo>/simple/`. Installing the package again finds it there; it leaves the wanted list.
- **Both runtimes, one folder:** a compiled package gets its cp312 and its cp314 wheel unzipped together (the Python tag is in
  each `.so` name, so they don't clash) and each interpreter imports its own. If the repo only has one of them, the package is
  still installed and the missing build goes back on the wanted list (`==<version>`) so the next run builds it.
- Limits: a package whose build needs other compiled packages (scipy needs numpy) needs those built first for the Chaquopy job
  (see the docstring of `tools/build_chaquopy_wheels.py`); Rust/Fortran/system-library packages may need a recipe by hand.

## Export to GitHub
*menu → Export to GitHub* writes a zip containing your active project, a `pyproject.toml`
and `.github/workflows/build-apk.yml`. Pick the app name, framework (Flet: `flet build apk`; Toga:
Briefcase; Kivy: Buildozer), entry file and Android permissions, then choose where to save the zip (Android's save dialog,
no storage permission needed). Unzip, push to a GitHub repo, and run the **Build APK** action; the APK is
the `apk` artifact.
- Dependencies are detected from imports, `requirements.txt` and the Pip screen; edit `pyproject.toml`
  if the build complains.
- Toga entry files must define `build(app)`; a generated `__main__.py` turns it into the main window.
- Only the project's own files are exported (hidden files, `__pycache__`, `build`, `dist`, `venv` skipped;
  max 3000 files / 100 MB).
- The generated build config follows the documented Flet and Briefcase formats but could not be test-built
  here, so expect to fix small things from the Actions log on the first run.

## Flet extensions
`flet-map`, `flet-permission-handler` and `flet-ads` are bundled. Any other `flet-*` extension is a
pure-Python wheel, so install it from the Pip screen and press Run; no rebuild. A failed
`import flet_xxx` prints a hint with the package name.
Limits: the extension's Flutter half must already be in the Flet web client that ships with `flet`
(PyForge can't compile Flutter on the phone). Ads (`google_mobile_ads`) have no web implementation, so
they can't render in the WebView. Browser-style permissions don't reach Android either; use
*menu → Permissions* instead.

## Not verified yet (needs a device)
0. New this round: toga-android's `intent_result` (Open file…), the runtime permission prompts,
   the all-files-access screen, and the ↻ restart.
1. The build resolving Flet's dependencies for Android (pin a Flet version in `pyproject.toml` if not).
2. Flet's Flutter web client running in the Android WebView.
3. `ERR_CLEARTEXT_NOT_PERMITTED` in the WebView: check the generated AndroidManifest has `usesCleartextTraffic`.
4. plyer facades beyond vibrator/battery; those that wait for activity results won't complete.
5. Compiled wheels that need extra shared libraries.
6. The second-process Activity: that it launches, that the Terminal reports a different pid, and that the Gradle step
   finds the generated project (the workflow looks for `src/main/AndroidManifest.xml` under `build/`).
7. Whether a second Python runtime's native libraries can share the APK with Chaquopy's (duplicate file names).
8. The grafted Kivy build: that the Gradle snippet is accepted by this Briefcase's Android Gradle Plugin
   (`androidResources`/`packaging` are the AGP 8+ names), that the host app builds with kivyforge's pre-release,
   and that a Kivy script opens and prints to the Terminal.
   Settle this with the **Probe native libs** workflow (Actions -> run by hand). It builds this APK and kivyforge's
   hello-android example (Python 3.14, Kivy 2.3.1), then `tools/compare_native_libs.py` lists any `lib/<abi>/*.so`
   that both ship under the same name with different contents. Chaquopy here is Python 3.12, so the two `libpython`
   files should not clash; the check covers everything else.


9. The **Build wheels** workflow: the *chaquopy* job (Chaquopy's `build-wheel.py` with a generated minimal recipe, and that the
   `chaquopy_target` default fits your Chaquopy), then cibuildwheel's Android support with `CIBW_BUILD=cp314-android_arm64_v8a` on ubuntu-latest, that
   `pip download --no-binary` gets the sdist, and that the gh-pages push and Pages index work. Then that a built wheel
   (try `materialyoucolor`, then `kivymd`) installs from the Pip screen and imports in the Kivy preview.

## Tests
`python -m unittest discover -s tests -v` (desktop, no Android needed).
