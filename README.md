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

## Not verified yet (needs a device)
1. The build resolving Flet's dependencies for Android (pin a Flet version in `pyproject.toml` if not).
2. Flet's Flutter web client running in the Android WebView.
3. `ERR_CLEARTEXT_NOT_PERMITTED` in the WebView: check the generated AndroidManifest has `usesCleartextTraffic`.
4. plyer facades beyond vibrator/battery; those that wait for activity results won't complete.
5. Compiled wheels that need extra shared libraries.

Kivy is not included: it needs an SDL/OpenGL runtime that Chaquopy doesn't provide.

## Tests
`python -m unittest discover -s tests -v` (desktop, no Android needed).
