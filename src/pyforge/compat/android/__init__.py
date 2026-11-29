"""Minimal stand-in for python-for-android's ``android`` module (used by plyer & friends)."""


class config:
    JAVA_NAMESPACE = "org.kivy.android"
    ACTIVITY_CLASS_NAME = "org.kivy.android.PythonActivity"
    SERVICE_CLASS_NAME = "org.kivy.android.PythonService"


def __getattr__(name):
    if name == "mActivity":
        import _pyforge_bridge
        return _pyforge_bridge.get_activity()
    raise AttributeError(name)
