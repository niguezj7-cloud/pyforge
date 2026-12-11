"""Open files from the phone into the workspace using Android's system file picker.

A WebView <input type=file> does nothing inside Toga's WebView (no file-chooser hook), so
this goes through the Storage Access Framework (ACTION_OPEN_DOCUMENT) instead. Toga-android
returns the activity result via ``intent_result`` (older) or ``start_activity(on_complete=)``
(current), see ``_activity_result``. The picked files are
copied into the workspace, so they can be edited and run like any other file.
"""
import asyncio
import os
from pathlib import Path

from . import paths, procs

RESULT_OK = -1
MAX_BYTES = 50 * 1024 * 1024        # per file
MAX_TREE_BYTES = 300 * 1024 * 1024  # per copied folder
MAX_TREE_FILES = 3000
DIR_MIME = "vnd.android.document/directory"
EXTERNAL_AUTHORITY = "com.android.externalstorage.documents"


def _display_name(resolver, uri):
    cur = None
    try:
        cur = resolver.query(uri, None, None, None, None)
        if cur is not None and cur.moveToFirst():
            i = cur.getColumnIndex("_display_name")
            if i >= 0:
                return cur.getString(i)
    except Exception:
        pass
    finally:
        if cur is not None:
            cur.close()
    return uri.getLastPathSegment()


def _copy(resolver, uri, dest):
    from java import jarray, jbyte
    stream = resolver.openInputStream(uri)
    if stream is None:
        raise RuntimeError("Could not open the selected file")
    buf = jarray(jbyte)(65536)
    total = 0
    try:
        with open(dest, "wb") as out:
            while True:
                n = stream.read(buf)
                if n < 0:
                    break
                total += n
                if total > MAX_BYTES:
                    raise RuntimeError("File is larger than 50 MB")
                out.write(bytes(b & 0xFF for b in buf[:n]))
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    finally:
        stream.close()


def docid_to_path(doc_id):
    """ExternalStorageProvider document id ("primary:Download/proj") -> real path."""
    vol, _, rel = doc_id.partition(":")
    if not vol or ".." in rel.split("/"):
        raise ValueError("unsupported location")
    base = "/storage/emulated/0" if vol == "primary" else f"/storage/{vol}"
    return os.path.join(base, rel) if rel else base


def _uri_path(uri, tree):
    """Real filesystem path of a picked URI, or a clear error when that isn't possible."""
    from java import jclass
    DC = jclass("android.provider.DocumentsContract")
    if uri.getAuthority() != EXTERNAL_AUTHORITY:
        raise RuntimeError("Run in place only works for files on device storage or an SD card, "
                           "not Downloads/Drive. Use 'Copy to workspace' for this one.")
    doc_id = DC.getTreeDocumentId(uri) if tree else DC.getDocumentId(uri)
    return Path(docid_to_path(doc_id))


def _check_readable(folder):
    try:
        os.listdir(folder)
    except OSError:
        raise RuntimeError("PyForge can't read that folder directly. Allow Storage in "
                           "the Permissions screen (All files access), or use 'Copy to workspace'.")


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


def _children(resolver, tree_uri, parent_id):
    """[(document_id, name, is_dir)] directly inside one folder of a picked tree."""
    from java import jclass
    DC = jclass("android.provider.DocumentsContract")
    cur = resolver.query(DC.buildChildDocumentsUriUsingTree(tree_uri, parent_id), None, None, None, None)
    out = []
    if cur is None:
        return out
    try:
        i_id, i_name, i_mime = (cur.getColumnIndex(c) for c in ("document_id", "_display_name", "mime_type"))
        while cur.moveToNext():
            out.append((cur.getString(i_id), cur.getString(i_name), cur.getString(i_mime) == DIR_MIME))
    finally:
        cur.close()
    return out


def _copy_tree(resolver, tree_uri, dest):
    """Copy the whole picked folder into `dest`. Returns the number of files."""
    from java import jclass
    DC = jclass("android.provider.DocumentsContract")
    stats = {"files": 0, "bytes": 0}

    def walk(doc_id, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        for child_id, name, is_dir in _children(resolver, tree_uri, doc_id):
            clean = paths.safe_name(name, default="unnamed")
            if is_dir:
                if clean.startswith(".") or name in paths.SKIP_DIRS or name.startswith("."):
                    continue
                walk(child_id, out_dir / clean)
            else:
                if name.startswith("."):
                    continue
                stats["files"] += 1
                if stats["files"] > MAX_TREE_FILES:
                    raise RuntimeError(f"Folder has more than {MAX_TREE_FILES} files; pick a smaller project folder")
                target = out_dir / paths.unique_name(out_dir, clean)
                _copy(resolver, DC.buildDocumentUriUsingTree(tree_uri, child_id), target)
                stats["bytes"] += target.stat().st_size
                if stats["bytes"] > MAX_TREE_BYTES:
                    raise RuntimeError("Folder is larger than 300 MB; pick a smaller project folder")

    walk(DC.getTreeDocumentId(tree_uri), dest)
    return stats["files"]


async def pick(app, kind, mode):
    """Show the system picker and bring the choice into PyForge.

    Returns ``(new_root, names)``: `new_root` is a folder to make the active project (None = leave it
    alone), `names` are files, relative to the resulting project, to open in the editor.
    """
    from java import jclass
    Intent = jclass("android.content.Intent")
    loop = asyncio.get_running_loop()
    inplace = mode == "inplace"

    if kind == "folder":
        got = await _ask(app, Intent.ACTION_OPEN_DOCUMENT_TREE)
        if got is None:
            return None, []
        data, resolver = got
        tree = data.getData()
        if inplace:
            folder = _uri_path(tree, tree=True)
            _check_readable(folder)
            return folder, []
        DC = jclass("android.provider.DocumentsContract")
        tail = DC.getTreeDocumentId(tree).rpartition(":")[2].rstrip("/").rpartition("/")[2] or "project"

        def work():
            dest = paths.workspace() / paths.unique_name(paths.workspace(), paths.safe_name(tail, "project"))
            try:
                _copy_tree(resolver, tree, dest)
            except BaseException:
                import shutil
                shutil.rmtree(dest, ignore_errors=True)
                raise
            return dest

        dest = await loop.run_in_executor(procs.EXECUTOR, work)
        return dest, []

    got = await _ask(app, Intent.ACTION_OPEN_DOCUMENT, multiple=True)
    if got is None:
        return None, []
    data, resolver = got
    clip = data.getClipData()
    if clip is not None:
        uris = [clip.getItemAt(i).getUri() for i in range(clip.getItemCount())]
    elif data.getData() is not None:
        uris = [data.getData()]
    else:
        return None, []

    if inplace:  # run straight from the file's own folder, so sibling imports just work
        real = [_uri_path(u, tree=False) for u in uris]
        folder = real[0].parent
        if any(p.parent != folder for p in real):
            raise RuntimeError("Pick files from a single folder for 'Run in place'.")
        _check_readable(folder)
        return folder, [p.name for p in real]

    # copy mode: into the current project if it lives in the workspace, else the workspace
    dest_dir = paths.workspace() if paths.project_info()["inplace"] else paths.root()
    new_root = paths.workspace() if paths.project_info()["inplace"] else None

    def work():
        names = []
        for uri in uris:
            name = paths.unique_name(dest_dir, paths.safe_name(_display_name(resolver, uri)))
            _copy(resolver, uri, dest_dir / name)
            names.append(name)
        return names

    return new_root, await loop.run_in_executor(procs.EXECUTOR, work)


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
