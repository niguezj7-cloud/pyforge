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

## Make project (Build tab)
Turns the opened folder into a GitHub project that builds an APK:
- Detects Flet, Toga or Kivy from your imports, plus the libraries you use, and writes the build
  config (`pyproject.toml` for Flet/Toga, `buildozer.spec` for Kivy), a **Build APK** workflow,
  `.gitignore` and `README.md`. Files you wrote yourself are never overwritten; a workflow of yours
  in `.github/workflows` means no new one is added.
- Toga projects are packaged from `src/<name>/` (a copy of your files plus a launcher that runs your
  `build(app)` or `main()`); tap Make project again to refresh the copy.
- **Upload to GitHub** creates the repository (or adds a commit to an existing one) through the
  GitHub API using a token with the `repo` and `workflow` scopes, kept in app-private storage.
  Hidden files, `build/`, `dist/`, keys and APKs are not uploaded.
- jnius/android/plyer only work in Kivy builds; PyForge's compatibility layer isn't included in the others.

Untested on GitHub's runners: the generated workflows (especially `flet build apk` and Buildozer).

## Plain Python, plots and pictures
Pick **Python** in the toolbar (chosen automatically for files that don't import Flet or Toga) to run any script:
- `print()` goes to the Console. `input()` and `sys.stdin.readline()` show an input box under the Console.
- `plt.show()`, `fig.show()`, `cv2.imshow()` and `PIL.Image.show()` don't open windows on Android; the
  pictures appear in the **Preview** tab instead. Image files the script saves (`plt.savefig`, `cv2.imwrite`)
  are added too. `from pyforge import show` displays numpy/OpenCV arrays (BGR; `bgr=False` for RGB).
- `cv2.waitKey()` returns immediately and OpenCV windows are no-ops, so scripts don't hang.
- numpy, pillow, matplotlib and opencv-python are bundled at build time (Android wheels from Chaquopy).
  Not available: tkinter/turtle (use Flet or Toga) and the camera through `cv2.VideoCapture`.
- If matplotlib fails with a missing `mpl-data` file, the package must be extracted at install time:
  add to `pyproject.toml` under the Android section
  `build_gradle_extra_content = "android.defaultConfig.python { extractPackages 'matplotlib' }"` and rebuild.
