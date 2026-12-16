"""Open files and folders from the phone using Android's system file picker.

A WebView <input type=file> does nothing inside Toga's WebView (no file-chooser hook), so
this goes through the Storage Access Framework (ACTION_OPEN_DOCUMENT) instead. Toga-android
returns the activity result via ``intent_result`` (older) or ``start_activity(on_complete=)``
(current), see ``_activity_result``. Whatever is picked is opened in its real folder: nothing
is copied, so edits change the original files.
"""
import asyncio
import os
from pathlib import Path

from . import paths, perms, procs

RESULT_OK = -1
EXTERNAL_AUTHORITY = "com.android.externalstorage.documents"
DOWNLOADS_AUTHORITY = "com.android.providers.downloads.documents"
DOWNLOADS_DIR = "/storage/emulated/0/Download"


def docid_to_path(doc_id):
    """ExternalStorageProvider document id ("primary:Download/proj") -> real path."""
    vol, _, rel = doc_id.partition(":")
    if not vol or ".." in rel.split("/"):
        raise ValueError("unsupported location")
    base = "/storage/emulated/0" if vol == "primary" else f"/storage/{vol}"
    return os.path.join(base, rel) if rel else base


def downloads_to_path(doc_id):
    """Downloads provider id -> real path, for the ids that carry one."""
    if doc_id == "downloads":
        return DOWNLOADS_DIR
    kind, _, path = doc_id.partition(":")
    if kind == "raw" and path.startswith("/storage/") and ".." not in path.split("/"):
        return path
    raise ValueError("unsupported location")


def _uri_path(uri, tree):
    """Real filesystem path of a picked URI, or a clear error when that isn't possible."""
    from java import jclass
    DC = jclass("android.provider.DocumentsContract")
    authority = uri.getAuthority()
    convert = {EXTERNAL_AUTHORITY: docid_to_path, DOWNLOADS_AUTHORITY: downloads_to_path}.get(authority)
    if convert:
        try:
            return Path(convert(DC.getTreeDocumentId(uri) if tree else DC.getDocumentId(uri)))
        except ValueError:
            pass
    raise RuntimeError("PyForge can only open items on device storage or an SD card. In the picker, "
                       "choose your phone's storage from the side menu (not Recent or Drive).")


def _require_storage():
    """Without storage access Android hides most files, so ask for it before opening anything."""
    if next(p["granted"] for p in perms.snapshot() if p["id"] == "storage") is False:
        perms.request("storage")
        raise RuntimeError("Allow storage access for PyForge, then open again.")


def _check_readable(folder):
    try:
        os.listdir(folder)
    except OSError:
        raise RuntimeError("PyForge can't read that folder. Allow Storage in the Permissions screen "
                           "(All files access), then open again.")


async def _activity_result(impl, intent):
    """Start `intent` and wait for its result. Returns (resultCode, resultData).

    toga-android has had two ways to do this: the awaitable ``intent_result(intent)`` (older
    releases, returns a dict) and ``start_activity(intent, on_complete=cb)`` (current releases,
    ``cb(result_code, data)``). Use whichever this build has."""
    if hasattr(impl, "intent_result"):
        result = await impl.intent_result(intent)
        return result["resultCode"], result["resultData"]
    if hasattr(impl, "start_activity"):
        loop = asyncio.get_running_loop()
        fut = loop.create_future()

        def done(result_code, data=None, *_):
            loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result((result_code, data)))

        impl.start_activity(intent, on_complete=done)
        return await fut
    raise RuntimeError("This toga-android version cannot return activity results; update toga-android.")


def _resolver(impl):
    try:
        return impl.native.getContentResolver()
    except Exception:
        import _pyforge_bridge
        return _pyforge_bridge.get_activity().getContentResolver()


async def _ask(app, action, multiple=False):
    from java import jclass
    impl = app._impl
    Intent = jclass("android.content.Intent")
    intent = Intent(action)
    if action != Intent.ACTION_OPEN_DOCUMENT_TREE:
        intent.addCategory(Intent.CATEGORY_OPENABLE)
        intent.setType("*/*")
        intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, multiple)
    code, data = await _activity_result(impl, intent)
    if code != RESULT_OK or data is None:
        return None  # cancelled
    return data, _resolver(impl)


async def pick(app, kind):
    """Show the system picker and locate the choice on the device.

    Returns ``(new_root, names)``: `new_root` is the folder to make the active project (None =
    cancelled), `names` are files, relative to it, to open in the editor.
    """
    from java import jclass
    Intent = jclass("android.content.Intent")
    _require_storage()

    if kind == "folder":
        got = await _ask(app, Intent.ACTION_OPEN_DOCUMENT_TREE)
        if got is None:
            return None, []
        folder = _uri_path(got[0].getData(), tree=True)
        _check_readable(folder)
        return folder, []

    got = await _ask(app, Intent.ACTION_OPEN_DOCUMENT, multiple=True)
    if got is None:
        return None, []
    data = got[0]
    clip = data.getClipData()
    if clip is not None:
        uris = [clip.getItemAt(i).getUri() for i in range(clip.getItemCount())]
    elif data.getData() is not None:
        uris = [data.getData()]
    else:
        return None, []

    # the file's own folder becomes the project, so sibling imports just work
    real = [_uri_path(u, tree=False) for u in uris]
    folder = real[0].parent
    if any(p.parent != folder for p in real):
        raise RuntimeError("Pick files from a single folder.")
    _check_readable(folder)
    return folder, [p.name for p in real]


async def save_document(app, filename, src_path, mime="application/zip"):
    """Let the user choose where to save `src_path` (Android 'save as' dialog, no storage permission
    needed). Returns True when written, False when cancelled."""
    from java import jclass
    impl = app._impl
    Intent = jclass("android.content.Intent")
    intent = Intent(Intent.ACTION_CREATE_DOCUMENT)
    intent.addCategory(Intent.CATEGORY_OPENABLE)
    intent.setType(mime)
    intent.putExtra(Intent.EXTRA_TITLE, filename)
    code, data = await _activity_result(impl, intent)
    if code != RESULT_OK or data is None:
        return False
    uri = data.getData()
    resolver = _resolver(impl)

    def work():
        out = resolver.openOutputStream(uri)
        if out is None:
            raise RuntimeError("Could not write to the chosen location")
        try:
            with open(src_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
        finally:
            out.close()

    await asyncio.get_running_loop().run_in_executor(procs.EXECUTOR, work)
    return True
