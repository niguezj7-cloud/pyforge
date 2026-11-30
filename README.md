# PyForge

Android Python editor. Run Flet and Toga scripts with a live preview, install libraries
from the app, and use `plyer` and `pyjnius` APIs. Built with Briefcase (Toga + Chaquopy).

## Build
GitHub Actions: push, then run **Build APK** (see `.github/workflows/build.yml`).
Locally: `pip install briefcase && briefcase package android -p debug-apk`.

## How it works
- The app is one `toga.WebView` showing an IDE page served from `127.0.0.1` (token-protected).
- **Flet**: your script's `ft.run(main)` is intercepted; PyForge serves `main` through Flet's
  ASGI app with uvicorn on a free port and shows it in the Preview tab.
- **Toga**: define `build(app)` returning a widget; it replaces the screen, with a back button.
- **Install libraries**: Packages tab. Pure-Python wheels from PyPI, Android wheels from the
  Chaquopy index, unzipped into app storage. Source-only packages can't be built on a phone.
- **plyer**: bundled. **pyjnius**: `jnius` and `android` are compatibility layers over Chaquopy's
  `java` module, including `autoclass('org.kivy.android.PythonActivity').mActivity`.

## Editor features
- **Line numbers** in the gutter, synced with scrolling.
- **Stop (■)** ends the script, then kills child processes it started and injects `SystemExit` into
  threads it left running. If a thread is stuck in native code the button becomes **↻**; tap it to
  relaunch PyForge, which ends everything.
- **Projects**: the file menu has a project selector, a mode (*Copy to workspace* / *Run in place*),
  **Open file…** and **Open folder…**.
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
  `pyproject.toml`; allow them at runtime from *Packages → Android permissions*.

## Export to GitHub
*Packages -> Export to GitHub (APK build)* writes a zip containing your active project, a `pyproject.toml`
and `.github/workflows/build-apk.yml`. Pick the app name, framework (Flet: `flet build apk`; Toga:
Briefcase), entry file and Android permissions, then choose where to save the zip (Android's save dialog,
no storage permission needed). Unzip, push to a GitHub repo, and run the **Build APK** action; the APK is
the `apk` artifact.
- Dependencies are detected from imports, `requirements.txt` and the Packages tab; edit `pyproject.toml`
  if the build complains.
- Toga entry files must define `build(app)`; a generated `__main__.py` turns it into the main window.
- Only the project's own files are exported (hidden files, `__pycache__`, `build`, `dist`, `venv` skipped;
  max 3000 files / 100 MB).
- The generated build config follows the documented Flet and Briefcase formats but could not be test-built
  here, so expect to fix small things from the Actions log on the first run.

## Flet extensions
`flet-map`, `flet-permission-handler` and `flet-ads` are bundled. Any other `flet-*` extension is a
pure-Python wheel, so install it from the Packages tab and press Run; no rebuild. A failed
`import flet_xxx` prints a hint with the package name.
Limits: the extension's Flutter half must already be in the Flet web client that ships with `flet`
(PyForge can't compile Flutter on the phone). Ads (`google_mobile_ads`) have no web implementation, so
they can't render in the WebView. Browser-style permissions don't reach Android either; use
*Packages -> Android permissions* instead.

## Not verified yet (needs a device)
0. New this round: toga-android's `intent_result` (Open file…), the runtime permission prompts,
   the all-files-access screen, and the ↻ restart.
1. The build resolving Flet's dependencies for Android (pin a Flet version in `pyproject.toml` if not).
2. Flet's Flutter web client running in the Android WebView.
3. `ERR_CLEARTEXT_NOT_PERMITTED` in the WebView: check the generated AndroidManifest has `usesCleartextTraffic`.
4. plyer facades beyond vibrator/battery; those that wait for activity results won't complete.
5. Compiled wheels that need extra shared libraries.

Kivy is not included: it needs an SDL/OpenGL runtime that Chaquopy doesn't provide.

## Tests
`python -m unittest discover -s tests -v` (desktop, no Android needed).
