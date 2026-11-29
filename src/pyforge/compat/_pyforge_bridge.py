"""Gives the jnius/android compatibility layer access to the running Android activity."""
_app = None


def set_app(app):
    global _app
    _app = app


def get_activity():
    try:
        return _app._impl.native  # toga-android: the MainActivity
    except Exception:
        pass
    try:
        from java import jclass
        return jclass("org.beeware.android.MainActivity").singletonThis
    except Exception:
        raise RuntimeError("No Android activity available (are you running on Android?)")
