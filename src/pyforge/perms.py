"""Runtime permission groups shown on the Permissions screen.

Declaring a permission in the manifest (pyproject.toml) is not enough for the dangerous ones:
Android also wants a runtime prompt. Which permissions exist depends on the Android version,
so ``needed()`` takes the SDK level and is plain Python (unit-testable on a desktop).
"""
P = "android.permission."

GROUPS = (
    ("camera", "Camera"),
    ("microphone", "Microphone"),
    ("storage", "Storage (all files)"),
    ("notifications", "Notifications"),
    ("media", "Photos, video & audio"),
)
LABELS = dict(GROUPS)


def needed(group, sdk):
    """Runtime permission strings to request for `group` on Android API level `sdk`.
    Empty list: nothing to ask (or, for storage on API 30+, the special all-files screen)."""
    if group == "camera":
        return [P + "CAMERA"]
    if group == "microphone":
        return [P + "RECORD_AUDIO"]
    if group == "notifications":
        return [P + "POST_NOTIFICATIONS"] if sdk >= 33 else []
    if group == "media":
        if sdk >= 33:
            return [P + "READ_MEDIA_IMAGES", P + "READ_MEDIA_VIDEO", P + "READ_MEDIA_AUDIO"]
        return [P + "READ_EXTERNAL_STORAGE"]
    if group == "storage":
        if sdk >= 30:
            return []  # needs "All files access" (MANAGE_EXTERNAL_STORAGE), a settings screen
        return [P + "READ_EXTERNAL_STORAGE"] + ([P + "WRITE_EXTERNAL_STORAGE"] if sdk <= 29 else [])
    raise ValueError(f"unknown permission group {group!r}")


def _sdk():
    from java import jclass
    return int(jclass("android.os.Build$VERSION").SDK_INT)


def _all_files_granted():
    from java import jclass
    return bool(jclass("android.os.Environment").isExternalStorageManager())


def _granted(group, sdk):
    from android import permissions as ap
    if group == "storage" and sdk >= 30:
        return _all_files_granted()
    return all(ap.check_permission(p) for p in needed(group, sdk))


def snapshot():
    """[{id, label, granted}] ; granted is None when not running on Android."""
    try:
        sdk = _sdk()
    except Exception:
        return [{"id": g, "label": label, "granted": None} for g, label in GROUPS]
    out = []
    for g, label in GROUPS:
        try:
            out.append({"id": g, "label": label, "granted": _granted(g, sdk)})
        except Exception:
            out.append({"id": g, "label": label, "granted": None})
    return out


def _open_all_files_settings():
    import _pyforge_bridge
    from java import jclass
    act = _pyforge_bridge.get_activity()
    Settings, Intent, Uri = (jclass(c) for c in ("android.provider.Settings", "android.content.Intent",
                                                "android.net.Uri"))
    intent = Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                    Uri.parse("package:" + act.getPackageName()))
    act.startActivity(intent)


def request(group):
    """Ask for one group, or "all" for every runtime permission in a single prompt chain."""
    from android import permissions as ap
    sdk = _sdk()
    if group == "all":
        perms = sorted({p for g, _ in GROUPS for p in needed(g, sdk)})
    else:
        if group == "storage" and sdk >= 30:
            return _open_all_files_settings()
        perms = needed(group, sdk)
    perms = [p for p in perms if not ap.check_permission(p)]
    if perms:
        ap.request_permissions(perms)
