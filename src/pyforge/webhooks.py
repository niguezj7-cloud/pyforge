"""Flask / Django / plain WSGI apps in the Preview screen.

``app.run()`` (Flask) and ``manage.py runserver`` (Django) are intercepted so the app is served by
PyForge on a free local port instead of starting a second server; apps that only define ``app`` or
``application`` are found after the script finishes. Only active in *Web* run mode: in console mode the
original ``app.run()`` runs untouched.
"""
import socketserver
import sys
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

from . import hooks

_serve = None  # set by the Runner while a Web-mode script is running: serve(app)


def set_server(fn):
    global _serve
    _serve = fn


# ------------------------------------------------------------------ Flask
def patch_flask(mod):
    cls = mod.Flask
    if getattr(cls, "_pyforge_patched", False):
        return
    cls._pyforge_patched = True
    orig = cls.run

    def run(self, host=None, port=None, debug=None, load_dotenv=True, **options):
        if _serve is None:
            return orig(self, host=host, port=port, debug=debug, load_dotenv=load_dotenv, **options)
        if debug is not None:
            self.debug = bool(debug)
        _serve(self)

    cls.run = run


# ------------------------------------------------------------------ Django
def django_app():
    """The WSGI application `manage.py runserver` would serve (static files included in DEBUG)."""
    from django.conf import settings
    from django.core.wsgi import get_wsgi_application
    app = get_wsgi_application()
    if settings.DEBUG and "django.contrib.staticfiles" in settings.INSTALLED_APPS:
        from django.contrib.staticfiles.handlers import StaticFilesHandler
        app = StaticFilesHandler(app)
    return app


def patch_django(mod):
    if getattr(mod, "_pyforge_patched", False):
        return
    mod._pyforge_patched = True
    orig = mod.execute_from_command_line

    def execute_from_command_line(argv=None):
        a = list(argv if argv is not None else sys.argv)
        if _serve is not None and (len(a) < 2 or a[1] == "runserver"):
            print("Starting Django. If you see 'no such table', run: python manage.py migrate")
            return _serve(django_app())
        return orig(argv)

    mod.execute_from_command_line = execute_from_command_line


hooks.register("flask.app", patch_flask)
hooks.register("django.core.management", patch_django)


# ------------------------------------------------------------------ finding an app nobody ran
def discover(g):
    """The WSGI app a script defined but did not start: a Flask instance, or `application` / `app`."""
    flask = sys.modules.get("flask")
    if flask is not None:
        for v in g.values():
            if isinstance(v, flask.Flask):
                return v
    for name in ("application", "app"):
        v = g.get(name)
        if callable(v) and not isinstance(v, type):
            return v
    return None


# ------------------------------------------------------------------ the server
FRAME_HEADERS = {"x-frame-options"}


def allow_framing(app):
    """Django sends X-Frame-Options: DENY, which would blank the Preview iframe (different port = another origin)."""
    def wrapped(environ, start_response):
        def sr(status, headers, exc_info=None):
            headers = [(k, v) for k, v in headers if k.lower() not in FRAME_HEADERS]
            return start_response(status, headers, exc_info) if exc_info else start_response(status, headers)
        return app(environ, sr)
    return wrapped


class _Server(socketserver.ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):  # skip the reverse-DNS lookup HTTPServer does
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = host, port
        self.setup_environ()


class _Handler(WSGIRequestHandler):
    def log_message(self, fmt, *args):
        print(f"{self.client_address[0]} - {fmt % args}")


def make_server(app, port):
    srv = _Server(("127.0.0.1", port), _Handler)
    srv.set_app(allow_framing(app))
    return srv
