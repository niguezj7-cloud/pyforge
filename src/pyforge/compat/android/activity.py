"""Stub of android.activity. Callbacks are stored but Android never calls them:
Toga's MainActivity doesn't forward onActivityResult/onNewIntent to us, so plyer
facades that wait for a result (camera, file chooser) won't complete yet."""
import sys

_callbacks = {}


def bind(**kwargs):
    _callbacks.update(kwargs)
    print("[android.activity] bind(%s): results are not wired up on PyForge yet" % ", ".join(kwargs),
          file=sys.stderr)


def unbind(**kwargs):
    for k in kwargs:
        _callbacks.pop(k, None)
