import threading
import time


class Permission:
    INTERNET = "android.permission.INTERNET"
    VIBRATE = "android.permission.VIBRATE"
    CAMERA = "android.permission.CAMERA"
    RECORD_AUDIO = "android.permission.RECORD_AUDIO"
    ACCESS_FINE_LOCATION = "android.permission.ACCESS_FINE_LOCATION"
    ACCESS_COARSE_LOCATION = "android.permission.ACCESS_COARSE_LOCATION"
    READ_EXTERNAL_STORAGE = "android.permission.READ_EXTERNAL_STORAGE"
    WRITE_EXTERNAL_STORAGE = "android.permission.WRITE_EXTERNAL_STORAGE"
    READ_CONTACTS = "android.permission.READ_CONTACTS"
    POST_NOTIFICATIONS = "android.permission.POST_NOTIFICATIONS"
    BLUETOOTH_CONNECT = "android.permission.BLUETOOTH_CONNECT"


def _activity():
    import _pyforge_bridge
    return _pyforge_bridge.get_activity()


def check_permission(permission):
    return _activity().checkSelfPermission(permission) == 0  # PERMISSION_GRANTED


def request_permissions(permissions, callback=None):
    """Ask Android for permissions. The permission must also be declared in the
    app manifest (android_manifest_extra_content in pyproject.toml)."""
    import java
    perms = list(permissions)
    arr = java.jarray(java.jclass("java.lang.String"))(perms)
    _activity().requestPermissions(arr, 1)
    if callback:
        def poll():
            for _ in range(240):  # up to ~60 s
                time.sleep(0.25)
                if all(check_permission(p) for p in perms):
                    break
            callback(perms, [check_permission(p) for p in perms])
        threading.Thread(target=poll, daemon=True).start()
