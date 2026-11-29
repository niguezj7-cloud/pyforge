"""Local HTTP API + static IDE page, bound to 127.0.0.1 and guarded by a per-launch token.

Without the token any other app on the phone could connect to localhost and run
code inside PyForge, so every /api call needs the cookie set by the first page load.
"""
import importlib.metadata as md
import json
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import paths, pkgmgr
from .templates import TEMPLATES

STATIC = Path(__file__).parent / "static"
NAME_RE = re.compile(r"^[\w][\w\-. ]{0,63}$")
MAX_BODY = 2_000_000
BUNDLED = ("flet", "plyer", "toga-android", "uvicorn", "fastapi")


def _version(dist):
    try:
        return md.version(dist)
    except Exception:
        return None


def make_handler(runner, log, token):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PyForge"

        def log_message(self, *a):
            pass

        # ---- helpers
        def _send(self, code, body=b"", ctype="application/json", headers=()):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("body too large")
            return self.rfile.read(n) if n else b""

        def _json(self):
            raw = self._body()
            return json.loads(raw) if raw else {}

        def _name(self, q):
            name = (q.get("name") or [""])[0]
            if not NAME_RE.match(name) or name.startswith("."):
                raise ValueError("bad file name")
            return paths.workspace() / name

        def _authed(self):
            host_ok = (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")
            cookies = self.headers.get("Cookie") or ""
            return host_ok and f"pf={token}" in [c.strip() for c in cookies.split(";")]

        # ---- routing
        def do_GET(self):
            self._dispatch("GET")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def _dispatch(self, method):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            try:
                if u.path == "/" and method == "GET":
                    if (q.get("t") or [""])[0] == token:
                        return self._send(302, headers=[
                            ("Location", "/"),
                            ("Set-Cookie", f"pf={token}; Path=/; HttpOnly; SameSite=Strict")])
                    if not self._authed():
                        return self._send(403, {"error": "forbidden"})
                    return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
                if not self._authed():
                    return self._send(403, {"error": "forbidden"})
                if not u.path.startswith("/api/"):
                    return self._send(404, {"error": "not found"})
                self._api(method, u.path[5:], q)
            except (ValueError, FileNotFoundError, pkgmgr.InstallError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:  # noqa
                log.info(f"[server] {type(e).__name__}: {e}")
                self._send(500, {"error": str(e)})

        def _api(self, method, route, q):
            if route == "state":
                return self._send(200, dict(runner.state))
            if route == "files":
                files = sorted(p.name for p in paths.workspace().iterdir() if p.is_file())
                return self._send(200, files)
            if route == "templates":
                return self._send(200, list(TEMPLATES))
            if route == "file":
                p = self._name(q)
                if method == "GET":
                    return self._send(200, p.read_text(encoding="utf-8"), "text/plain; charset=utf-8")
                if method == "PUT":
                    p.write_text(self._body().decode("utf-8"), encoding="utf-8")
                    return self._send(200, {"ok": True})
                if method == "DELETE":
                    p.unlink()
                    return self._send(200, {"ok": True})
            if route == "new" and method == "POST":
                d = self._json()
                p = self._name({"name": [d.get("name", "")]})
                if p.exists():
                    raise ValueError("file already exists")
                p.write_text(TEMPLATES.get(d.get("template"), ""), encoding="utf-8")
                return self._send(200, {"ok": True})
            if route == "run" and method == "POST":
                d = self._json()
                runner.run(d.get("name", ""), d.get("backend", "flet"))
                return self._send(200, {"ok": True})
            if route == "stop" and method == "POST":
                runner.stop()
                return self._send(200, {"ok": True})
            if route == "log":
                nxt, lines = log.read(int((q.get("since") or ["0"])[0]))
                return self._send(200, {"next": nxt, "lines": lines})
            if route == "clearlog" and method == "POST":
                log.clear()
                return self._send(200, {"ok": True})
            if route == "packages" and method == "GET":
                bundled = [{"name": n, "version": _version(n)} for n in BUNDLED if _version(n)]
                bundled.append({"name": "pyjnius", "version": "compat layer over Chaquopy"})
                return self._send(200, {"installed": pkgmgr.list_installed(), "bundled": bundled})
            if route == "packages/install" and method == "POST":
                specs = [s for s in self._json().get("specs", []) if isinstance(s, str)]
                self._background(lambda: pkgmgr.install(specs, log), "install")
                return self._send(200, {"ok": True})
            if route == "packages/remove" and method == "POST":
                name = self._json().get("name", "")
                self._background(lambda: pkgmgr.uninstall(name, log), "remove")
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

        def _background(self, fn, what):
            def job():
                try:
                    fn()
                except Exception as e:
                    log.info(f"[pip] {what} failed: {e}")
            threading.Thread(target=job, daemon=True).start()

    return Handler


def start(runner, log):
    """Start the server thread. Returns (port, token)."""
    token = secrets.token_urlsafe(24)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(runner, log, token))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True, name="pyforge-http").start()
    return httpd.server_address[1], token, httpd
