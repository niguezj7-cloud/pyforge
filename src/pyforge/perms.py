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
    ("location", "Location"),
    ("contacts", "Contacts"),
    ("calendar", "Calendar"),
    ("phone", "Phone & call log"),
    ("sms", "Send SMS"),
    ("sensors", "Body & activity sensors"),
    ("bluetooth", "Bluetooth & nearby devices"),
    ("usage", "Usage access"),
    ("overlay", "Display over other apps"),
    ("write_settings", "Modify system settings"),
    ("install_apps", "Install unknown apps"),
    ("exact_alarms", "Alarms & reminders"),
    ("dnd", "Do Not Disturb access"),
    ("battery", "Ignore battery optimisation"),
)
LABELS = dict(GROUPS)

# Special-access groups: no system prompt, a Settings screen opened for PyForge instead.
SPECIAL = {
    "usage": "PACKAGE_USAGE_STATS",
    "overlay": "SYSTEM_ALERT_WINDOW",
    "write_settings": "WRITE_SETTINGS",
    "install_apps": "REQUEST_INSTALL_PACKAGES",
    "exact_alarms": "SCHEDULE_EXACT_ALARM",
    "dnd": "ACCESS_NOTIFICATION_POLICY",
    "battery": "REQUEST_IGNORE_BATTERY_OPTIMIZATIONS",
}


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
    if group == "location":
        return [P + "ACCESS_FINE_LOCATION", P + "ACCESS_COARSE_LOCATION"]
    if group == "contacts":
        return [P + "READ_CONTACTS", P + "WRITE_CONTACTS", P + "GET_ACCOUNTS"]
    if group == "calendar":
        return [P + "READ_CALENDAR", P + "WRITE_CALENDAR"]
    if group == "phone":
        out = [P + "READ_PHONE_STATE", P + "CALL_PHONE", P + "READ_CALL_LOG", P + "WRITE_CALL_LOG"]
        return out + ([P + "READ_PHONE_NUMBERS", P + "ANSWER_PHONE_CALLS"] if sdk >= 26 else [])
    if group == "sms":
        return [P + "SEND_SMS"]  # READ/RECEIVE_SMS would make Play Protect block the sideloaded install
    if group == "sensors":
        return [P + "BODY_SENSORS"] + ([P + "ACTIVITY_RECOGNITION"] if sdk >= 29 else [])
    if group == "bluetooth":
        out = []
        if sdk >= 31:
            out += [P + "BLUETOOTH_CONNECT", P + "BLUETOOTH_SCAN", P + "BLUETOOTH_ADVERTISE"]
        if sdk >= 33:
            out.append(P + "NEARBY_WIFI_DEVICES")
        return out
    if group in SPECIAL:
        return []  # a Settings screen, see request()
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
    if group in SPECIAL:
        return ap.check_permission(P + SPECIAL[group])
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
    """Ask for one group, or "all" for every runtime permission in a single prompt chain
    (special-access groups are asked one by one, each opens its own Settings screen)."""
    from android import permissions as ap
    sdk = _sdk()
    if group == "all":
        perms = sorted({p for g, _ in GROUPS for p in needed(g, sdk)})
    else:
        if group == "storage" and sdk >= 30:
            return _open_all_files_settings()
        if group in SPECIAL:
            return ap.request_permissions([P + SPECIAL[group]])
        perms = needed(group, sdk)
    perms = [p for p in perms if not ap.check_permission(p)]
    if perms:
        ap.request_permissions(perms)
