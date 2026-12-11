"""python-for-android style ``android.permissions`` for scripts run inside PyForge.

Every request is made by PyForge itself (package ``dev.pyforge``), so Android lists PyForge in its
permission screens. PyForge declares the whole permission catalogue in its own manifest, which is
why a script never needs a manifest of its own.

Three kinds of permission are handled:

* runtime ("dangerous") ones: the normal system prompt;
* special access (usage access, overlay, write settings, all files, install apps, exact alarms,
  notification policy, battery optimisation): the matching Settings screen opens already pointed
  at PyForge;
* everything else (normal permissions) is granted at install time and reports as granted.
"""
import sys
import threading
import time

_P = "android.permission."


class Permission:
    """Constants for every permission PyForge declares (``Permission.CAMERA`` ...)."""
    INTERNET = _P + "INTERNET"


_NAMES = """
ACCESS_NETWORK_STATE ACCESS_WIFI_STATE CHANGE_NETWORK_STATE CHANGE_WIFI_STATE BLUETOOTH BLUETOOTH_ADMIN NFC
VIBRATE WAKE_LOCK FLASHLIGHT TRANSMIT_IR USE_BIOMETRIC USE_FINGERPRINT MODIFY_AUDIO_SETTINGS
RECEIVE_BOOT_COMPLETED EXPAND_STATUS_BAR SET_WALLPAPER REORDER_TASKS KILL_BACKGROUND_PROCESSES
QUERY_ALL_PACKAGES FOREGROUND_SERVICE FOREGROUND_SERVICE_SPECIAL_USE FOREGROUND_SERVICE_DATA_SYNC
FOREGROUND_SERVICE_LOCATION FOREGROUND_SERVICE_MICROPHONE FOREGROUND_SERVICE_CAMERA
READ_SYNC_SETTINGS WRITE_SYNC_SETTINGS
CAMERA RECORD_AUDIO POST_NOTIFICATIONS ACCESS_FINE_LOCATION ACCESS_COARSE_LOCATION ACCESS_BACKGROUND_LOCATION
ACCESS_MEDIA_LOCATION READ_CONTACTS WRITE_CONTACTS GET_ACCOUNTS READ_CALENDAR WRITE_CALENDAR
READ_PHONE_STATE READ_PHONE_NUMBERS CALL_PHONE ANSWER_PHONE_CALLS READ_CALL_LOG WRITE_CALL_LOG
SEND_SMS RECEIVE_SMS READ_SMS BODY_SENSORS ACTIVITY_RECOGNITION
BLUETOOTH_CONNECT BLUETOOTH_SCAN BLUETOOTH_ADVERTISE NEARBY_WIFI_DEVICES
READ_EXTERNAL_STORAGE WRITE_EXTERNAL_STORAGE READ_MEDIA_IMAGES READ_MEDIA_VIDEO READ_MEDIA_AUDIO
READ_MEDIA_VISUAL_USER_SELECTED
PACKAGE_USAGE_STATS SYSTEM_ALERT_WINDOW WRITE_SETTINGS MANAGE_EXTERNAL_STORAGE REQUEST_INSTALL_PACKAGES
SCHEDULE_EXACT_ALARM ACCESS_NOTIFICATION_POLICY REQUEST_IGNORE_BATTERY_OPTIMIZATIONS USE_FULL_SCREEN_INTENT
""".split()
for _n in _NAMES:
    setattr(Permission, _n, _P + _n)

# Permissions that are not granted by a system prompt but on a Settings screen.
SPECIAL = {
    _P + "PACKAGE_USAGE_STATS": "usage",
    _P + "SYSTEM_ALERT_WINDOW": "overlay",
    _P + "WRITE_SETTINGS": "write_settings",
    _P + "MANAGE_EXTERNAL_STORAGE": "all_files",
    _P + "REQUEST_INSTALL_PACKAGES": "install_apps",
    _P + "SCHEDULE_EXACT_ALARM": "exact_alarms",
    _P + "ACCESS_NOTIFICATION_POLICY": "dnd",
    _P + "REQUEST_IGNORE_BATTERY_OPTIMIZATIONS": "battery",
}

# Normal (install-time) permissions: nothing to ask, always "granted" once declared.
_NORMAL = {_P + n for n in (
    "INTERNET ACCESS_NETWORK_STATE ACCESS_WIFI_STATE CHANGE_NETWORK_STATE CHANGE_WIFI_STATE BLUETOOTH "
    "BLUETOOTH_ADMIN NFC VIBRATE WAKE_LOCK FLASHLIGHT TRANSMIT_IR USE_BIOMETRIC USE_FINGERPRINT "
    "MODIFY_AUDIO_SETTINGS RECEIVE_BOOT_COMPLETED EXPAND_STATUS_BAR SET_WALLPAPER REORDER_TASKS "
    "KILL_BACKGROUND_PROCESSES QUERY_ALL_PACKAGES FOREGROUND_SERVICE FOREGROUND_SERVICE_SPECIAL_USE "
    "FOREGROUND_SERVICE_DATA_SYNC FOREGROUND_SERVICE_LOCATION FOREGROUND_SERVICE_MICROPHONE "
    "FOREGROUND_SERVICE_CAMERA READ_SYNC_SETTINGS WRITE_SYNC_SETTINGS USE_FULL_SCREEN_INTENT").split()}


def _activity():
    import _pyforge_bridge
    return _pyforge_bridge.get_activity()


def _jclass(name):
    from java import jclass
    return jclass(name)


def _sdk():
    return int(_jclass("android.os.Build$VERSION").SDK_INT)


def _warn(msg):
    try:
        print("[pyforge] " + msg, file=sys.stderr)
    except Exception:
        pass


# ---------------------------------------------------------------- declared in the manifest?
_declared_cache = None


def declared_permissions():
    """Set of permissions PyForge's installed manifest declares (cached)."""
    global _declared_cache
    if _declared_cache is None:
        act = _activity()
        pm = act.getPackageManager()
        flag = _jclass("android.content.pm.PackageManager").GET_PERMISSIONS
        info = pm.getPackageInfo(act.getPackageName(), flag)
        _declared_cache = {str(p) for p in (info.requestedPermissions or [])}
    return _declared_cache


def is_declared(permission):
    try:
        return permission in declared_permissions()
    except Exception:
        return True  # cannot tell: let Android decide


# ---------------------------------------------------------------- special access: check / open
def _special_granted(permission):
    act = _activity()
    ctx_cls = _jclass("android.content.Context")
    if permission == Permission.PACKAGE_USAGE_STATS:
        ops_cls = _jclass("android.app.AppOpsManager")
        ops = act.getSystemService(ctx_cls.APP_OPS_SERVICE)
        mode = ops.checkOpNoThrow(ops_cls.OPSTR_GET_USAGE_STATS, _jclass("android.os.Process").myUid(),
                                  act.getPackageName())
        return mode == ops_cls.MODE_ALLOWED
    if permission == Permission.SYSTEM_ALERT_WINDOW:
        return bool(_jclass("android.provider.Settings").canDrawOverlays(act))
    if permission == Permission.WRITE_SETTINGS:
        return bool(_jclass("android.provider.Settings$System").canWrite(act))
    if permission == Permission.MANAGE_EXTERNAL_STORAGE:
        return bool(_jclass("android.os.Environment").isExternalStorageManager()) if _sdk() >= 30 else True
    if permission == Permission.REQUEST_INSTALL_PACKAGES:
        return bool(act.getPackageManager().canRequestPackageInstalls())
    if permission == Permission.SCHEDULE_EXACT_ALARM:
        if _sdk() < 31:
            return True
        return bool(act.getSystemService(ctx_cls.ALARM_SERVICE).canScheduleExactAlarms())
    if permission == Permission.ACCESS_NOTIFICATION_POLICY:
        return bool(act.getSystemService(ctx_cls.NOTIFICATION_SERVICE).isNotificationPolicyAccessGranted())
    if permission == Permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS:
        return bool(act.getSystemService(ctx_cls.POWER_SERVICE).isIgnoringBatteryOptimizations(
            act.getPackageName()))
    return True


def _settings_action(permission):
    S = _jclass("android.provider.Settings")
    return {
        Permission.PACKAGE_USAGE_STATS: S.ACTION_USAGE_ACCESS_SETTINGS,
        Permission.SYSTEM_ALERT_WINDOW: S.ACTION_MANAGE_OVERLAY_PERMISSION,
        Permission.WRITE_SETTINGS: S.ACTION_MANAGE_WRITE_SETTINGS,
        Permission.MANAGE_EXTERNAL_STORAGE: (S.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION
                                             if _sdk() >= 30 else None),
        Permission.REQUEST_INSTALL_PACKAGES: S.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
        Permission.SCHEDULE_EXACT_ALARM: (S.ACTION_REQUEST_SCHEDULE_EXACT_ALARM if _sdk() >= 31 else None),
        Permission.ACCESS_NOTIFICATION_POLICY: S.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS,
        Permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS: S.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
    }.get(permission)


def open_special_settings(permission):
    """Open the Settings screen for a special-access permission, pointed at PyForge when Android allows."""
    act = _activity()
    action = _settings_action(permission)
    if not action:
        return False
    Intent, Uri = _jclass("android.content.Intent"), _jclass("android.net.Uri")
    # Usage access and the notification-policy list have no per-app page on old Android; try the
    # per-app form first and fall back to the plain list.
    for with_pkg in (True, False):
        try:
            intent = Intent(action)
            if with_pkg and permission != Permission.ACCESS_NOTIFICATION_POLICY:
                intent.setData(Uri.parse("package:" + act.getPackageName()))
            act.startActivity(intent)
            return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------- public API (p4a-compatible)
def check_permission(permission):
    if permission in SPECIAL:
        try:
            return _special_granted(permission)
        except Exception:
            return False
    if permission in _NORMAL:
        return is_declared(permission)
    return _activity().checkSelfPermission(permission) == 0  # PERMISSION_GRANTED


def request_permissions(permissions, callback=None):
    """Ask Android for permissions as PyForge. No manifest entry is needed in your project: PyForge
    declares them all. Special-access permissions open their Settings screen instead of a prompt.
    ``callback(permissions, results)`` is called once everything is granted or after ~60 s."""
    import java
    perms = list(dict.fromkeys(permissions))
    missing = [p for p in perms if not is_declared(p)]
    for p in missing:
        _warn(f"{p} is not declared in this PyForge build's manifest, so Android will refuse it. "
              "Add it to android_manifest_extra_content in pyproject.toml and rebuild PyForge.")
    perms = [p for p in perms if p not in missing]
    special = [p for p in perms if p in SPECIAL and not check_permission(p)]
    runtime = [p for p in perms if p not in SPECIAL and p not in _NORMAL and not check_permission(p)]
    if runtime:
        arr = java.jarray(java.jclass("java.lang.String"))(runtime)
        _activity().requestPermissions(arr, 1)
    for p in special:  # one Settings screen per permission; the last one asked ends up on top
        if not open_special_settings(p):
            _warn(f"Could not open the Settings screen for {p}.")
    if callback:
        def poll():
            for _ in range(240):  # up to ~60 s
                time.sleep(0.25)
                if all(check_permission(p) for p in perms):
                    break
            callback(perms, [check_permission(p) for p in perms])
        threading.Thread(target=poll, daemon=True).start()


def request_permission(permission, callback=None):
    request_permissions([permission], callback)


def check_permissions(permissions):
    return {p: check_permission(p) for p in permissions}
