"""Local HTTP API + static IDE page, bound to 127.0.0.1 and guarded by a per-launch token.

Without the token any other app on the phone could connect to localhost and run
code inside PyForge, so every /api call needs the cookie set by the first page load.
"""
import importlib.metadata as md
import json
import re
import secrets
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import mimetypes

from . import exporter, paths, perms, pkgmgr, termcmd, visuals
from .templates import TEMPLATES

STATIC = Path(__file__).parent / "static"
NAME_RE = re.compile(r"^[\w][\w\-. ]{0,63}$")
MAX_BODY = 2_000_000
BUNDLED = ("flet", "flet-map", "flet-permission-handler", "flet-ads", "plyer", "toga-android", "uvicorn", "fastapi")


def _version(dist):
    try:
        return md.version(dist)
    except Exception:
        return None


def make_handler(runner, log, token):
    term = termcmd.Terminal(runner, log)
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
            return paths.resolve((q.get("name") or [""])[0])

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
                return self._send(200, dict(runner.state, prompt=term.prompt(), busy=term.busy, visuals=visuals.version()))
            if route == "files":
                return self._send(200, paths.list_files())
            if route == "visuals":
                if method == "POST":
                    d = self._json()
                    if d.get("op") == "clear":
                        visuals.clear()
                    elif d.get("op") == "delete":
                        visuals.delete(int(d.get("id", 0)))
                    else:
                        raise ValueError("unknown operation")
                return self._send(200, {"version": visuals.version(), "items": visuals.listing()})
            if route == "visual":
                try:
                    p = visuals.path_of(int((q.get("id") or ["0"])[0]))
                except (KeyError, ValueError):
                    return self._send(404, {"error": "no such image"})
                return self._send(200, p.read_bytes(), "image/png")
            if route == "raw":
                p = self._name(q)
                ctype = mimetypes.guess_type(p.name)[0] or ""
                if not ctype.startswith("image/") or not p.is_file():
                    raise ValueError("not an image file")
                return self._send(200, p.read_bytes(), ctype)
            if route == "visual/save":
                host = getattr(runner, "host", None)
                if not hasattr(host, "save_file"):
                    raise ValueError("saving is only available on Android")
                if method == "POST":
                    d = self._json()
                    if d.get("id") is not None:
                        iid = int(d["id"])
                        title = next((i["title"] for i in visuals.listing() if i["id"] == iid), "image")
                        p, fname, ctype = visuals.path_of(iid), paths.safe_name(title, "image") + ".png", "image/png"
                    else:
                        p = self._name({"name": [d.get("name", "")]})
                        fname, ctype = p.name, mimetypes.guess_type(p.name)[0] or "image/png"
                        if not ctype.startswith("image/") or not p.is_file():
                            raise ValueError("not an image file")
                    host.save_file(p, fname, ctype)
                return self._send(200, dict(host.save_state))
            if route == "tree":
                return self._send(200, paths.list_tree())
            if route == "settings":
                if method == "POST":
                    return self._send(200, paths.update_settings(self._json()))
                return self._send(200, paths.get_settings())
            if route == "fs" and method == "POST":
                d = self._json()
                op = d.get("op")
                if op == "mkdir":
                    paths.resolve(d.get("name", "")).mkdir(parents=True, exist_ok=False)
                elif op == "rename":
                    src, dst = paths.resolve(d.get("name", "")), paths.resolve(d.get("to", ""))
                    if not src.exists():
                        raise ValueError("nothing to rename")
                    if dst.exists():
                        raise ValueError("that name is already taken")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    src.rename(dst)
                elif op == "delete":
                    p = paths.resolve(d.get("name", ""))
                    if p.is_dir():
                        shutil.rmtree(p)
                    elif p.is_file():
                        p.unlink()
                    else:
                        raise ValueError("nothing to delete")
                else:
                    raise ValueError("unknown operation")
                return self._send(200, {"ok": True})
            if route == "term" and method == "POST":
                term.submit(str(self._json().get("cmd", "")))
                return self._send(200, {"ok": True})
            if route == "project":
                if method == "POST":
                    d = self._json()
                    name = str(d.get("name", ""))
                    if d.get("op") == "delete":  # a leftover copy in the workspace
                        if name not in paths.list_projects():
                            raise ValueError("no such project")
                        runner.stop()
                        if paths.root().resolve().is_relative_to((paths.workspace() / name).resolve()):
                            paths.set_root(None)
                        shutil.rmtree(paths.workspace() / name)
                        return self._send(200, {"ok": True})
                    target = None
                    if name:
                        target = paths.workspace() / name
                        if name not in paths.list_projects():
                            raise ValueError("no such project")
                    runner.stop()  # a running script must not keep using the old project
                    paths.set_root(target)
                d = paths.project_info()
                d["projects"] = paths.list_projects()
                return self._send(200, d)
            if route == "templates":
                return self._send(200, list(TEMPLATES))
            if route == "file":
                p = self._name(q)
                if method == "GET":
                    try:
                        text = p.read_text(encoding="utf-8")
                    except UnicodeDecodeError:
                        raise ValueError(f"{p.name} is not a text file, so it can't be edited here "
                                         "(scripts can still read it from the workspace)")
                    return self._send(200, text, "text/plain; charset=utf-8")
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
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(TEMPLATES.get(d.get("template"), ""), encoding="utf-8")
                return self._send(200, {"ok": True})
            if route == "run" and method == "POST":
                d = self._json()
                runner.run(d.get("name", ""), d.get("backend", "console"))
                return self._send(200, {"ok": True})
            if route == "stop" and method == "POST":
                term.interrupt()
                return self._send(200, {"ok": True, "stuck": runner.stop() or 0})
            if route == "restart" and method == "POST":
                host = getattr(runner, "host", None)
                if not hasattr(host, "restart"):
                    raise ValueError("restart is only available on Android")
                self._send(200, {"ok": True})
                threading.Timer(0.3, host.restart).start()  # let the response go out first
                return
            if route == "pick":
                host = getattr(runner, "host", None)
                if not hasattr(host, "pick_files"):
                    raise ValueError("file picker is only available on Android")
                if method == "POST":
                    d = self._json()
                    kind = d.get("kind", "file")
                    if kind not in ("file", "folder"):
                        raise ValueError("bad pick request")
                    host.pick_files(kind)
                return self._send(200, dict(host.pick))
            if route == "export":
                host = getattr(runner, "host", None)
                if not hasattr(host, "export_project"):
                    raise ValueError("export is only available on Android")
                if method == "POST":
                    installed = [p["name"] for p in pkgmgr.list_installed() if p.get("requested")]
                    host.export_project(exporter.options(paths.root(), self._json(), installed))
                return self._send(200, dict(host.export_state))
            if route == "permissions" and method == "GET":
                return self._send(200, perms.snapshot())
            if route == "permissions/request" and method == "POST":
                group = str(self._json().get("group", ""))
                if group != "all" and group not in perms.LABELS:
                    raise ValueError("unknown permission group")
                try:
                    perms.request(group)
                except ImportError:
                    raise ValueError("permissions can only be requested on Android")
                return self._send(200, {"ok": True})
            if route == "log":
                nxt, lines = log.read(int((q.get("since") or ["0"])[0]))
                return self._send(200, {"next": nxt, "lines": lines, "partial": log.partial_text()})
            if route == "clearlog" and method == "POST":
                log.clear()
                return self._send(200, {"ok": True})
            if route == "packages" and method == "GET":
                bundled = [{"name": n, "version": _version(n)} for n in BUNDLED if _version(n)]
                bundled.append({"name": "pyjnius", "version": "compat layer over Chaquopy"})
                return self._send(200, {"installed": pkgmgr.list_installed(), "bundled": bundled})
            if route == "packages/wanted" and method == "GET":
                return self._send(200, {"items": pkgmgr.wanted_list(), "text": pkgmgr.wanted_text(),
                                        "index": pkgmgr.wheels_index()})
            if route == "packages/wanted/remove" and method == "POST":
                name = self._json().get("name")
                return self._send(200, {"removed": pkgmgr.wanted_remove(name if isinstance(name, str) else None)})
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
            threading.Thread(target=job, daemon=True, name="pyforge-pip").start()

    return Handler


def start(runner, log):
    """Start the server thread. Returns (port, token)."""
    token = secrets.token_urlsafe(24)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(runner, log, token))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True, name="pyforge-http").start()
    return httpd.server_address[1], token, httpd
