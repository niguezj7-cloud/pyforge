"""pyjnius-compatible API implemented on top of Chaquopy's ``java`` module.

Real pyjnius is built for python-for-android and expects Kivy's PythonActivity.
PyForge runs on Chaquopy, so this module keeps the common pyjnius calls working:
autoclass, cast, java_method, PythonJavaClass, and the org.kivy.android
PythonActivity.mActivity idiom that plyer and most snippets rely on.
"""
import java

import _pyforge_bridge as _bridge

__version__ = "1.6.1+pyforge"

_ACTIVITY = {"org.kivy.android.PythonActivity", "org.renpy.android.PythonActivity"}
_SERVICE = {"org.kivy.android.PythonService", "org.renpy.android.PythonService"}


class _PythonActivity:
    @property
    def mActivity(self):
        return _bridge.get_activity()

    def __getattr__(self, name):
        return getattr(self.mActivity, name)


class _PythonService:
    mService = None  # no p4a services under Chaquopy


def autoclass(name, include_protected=True, include_private=True):
    name = name.replace("/", ".")
    if name in _ACTIVITY:
        return _PythonActivity()
    if name in _SERVICE:
        return _PythonService()
    return java.jclass(name)


def cast(target, obj):
    if isinstance(target, str):
        target = java.jclass(target.replace("/", "."))
    return java.cast(target, obj)


def java_method(signature, name=None, multi=False):
    def deco(fn):
        fn._java_name = name
        fn._java_signature = signature
        return fn
    return deco


class _ProxyMeta(type):
    def __new__(mcs, cls_name, bases, ns):
        ifaces = ns.get("__javainterfaces__")
        if not ifaces:
            return super().__new__(mcs, cls_name, bases, ns)
        for key, val in list(ns.items()):
            alias = getattr(val, "_java_name", None)
            if alias and alias not in ns:
                ns[alias] = val
        proxy = java.dynamic_proxy(*[java.jclass(i.replace("/", ".")) for i in ifaces])
        rest = tuple(b for b in bases if not isinstance(b, _ProxyMeta) or b.__dict__.get("__javainterfaces__"))
        return type(proxy)(cls_name, (proxy,) + rest, ns)


class PythonJavaClass(metaclass=_ProxyMeta):
    """Subclass and set __javainterfaces__ to implement Java interfaces in Python."""
    __javainterfaces__ = []
    __javacontext__ = None


def detach():
    pass


def __getattr__(name):
    if name in ("JavaClass", "MetaJavaClass", "JavaMethod", "JavaStaticMethod",
                "JavaField", "JavaStaticField", "JavaMultipleMethod"):
        raise NotImplementedError(
            f"jnius.{name} is the low-level pyjnius API and is not supported on Chaquopy; "
            "use autoclass(), or `from java import jclass` directly.")
    raise AttributeError(name)
