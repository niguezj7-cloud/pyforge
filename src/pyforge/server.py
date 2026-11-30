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

from . import display, ghpush, paths, perms, pkgmgr, projectgen
from .templates import TEMPLATES

STATIC = Path(__file__).parent / "static"
NAME_RE = re.compile(r"^[\w][\w\-. ]{0,63}$")
MAX_BODY = 2_000_000
BUNDLED = ("flet", "flet-web", "websockets", "flet-map", "flet-permission-handler", "flet-ads", "plyer", "numpy", "pillow", "matplotlib",
           "opencv-python", "toga-android", "uvicorn", "fastapi")


BUILD = {"running": False, "step": "", "error": None, "report": None, "repo": None, "url": None, "actions": None}
BUILD_LOCK = threading.Lock()


def _make_project(opts, log):
    """Background job: write the build files, then optionally create the GitHub repo and upload."""
    root = paths.root()
    try:
        log.info(f"[project] {root}")
        BUILD.update(step="Writing project files")
        report = projectgen.generate(root, opts)
        for rel in report["written"]:
            log.info(f"[project] wrote {rel}")
        for rel in report["kept"]:
            log.info(f"[project] kept your existing {rel}")
        for w in report["warnings"]:
            log.info(f"[project] note: {w}")
        BUILD["report"] = report
        if opts.get("publish"):
            BUILD.update(step="Uploading to GitHub")
            files = projectgen.collect_files(root)
            res = ghpush.publish(files, str(opts.get("repo", "")).strip(), bool(opts.get("private", True)),
                                 f"Update {opts.get('name', 'app')} from PyForge", log)
            BUILD.update(repo=res["repo"], url=res["url"], actions=res["actions"])
            BUILD.update(step="Waiting for the build to start")
            run_url = ghpush.latest_run(res["repo"], res["commit"], log)
            if run_url:
                BUILD["actions"] = run_url
        log.info("[project] done")
    except Exception as e:  # noqa
        BUILD["error"] = str(e)
        log.info(f"[project] failed: {e}")
    finally:
        BUILD.update(running=False, step="")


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
            except (ValueError, FileNotFoundError, pkgmgr.InstallError, ghpush.GitHubError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:  # noqa
                log.info(f"[server] {type(e).__name__}: {e}")
                self._send(500, {"error": str(e)})

        def _api(self, method, route, q):
            if route == "state":
                return self._send(200, dict(runner.state))
            if route == "files":
                return self._send(200, paths.list_files())
            if route == "project":
                if method == "POST":
                    name = str(self._json().get("name", ""))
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
                runner.run(d.get("name", ""), d.get("backend", "flet"))
                return self._send(200, {"ok": True})
            if route == "stop" and method == "POST":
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
                    mode = d.get("mode", "copy")
                    if kind not in ("file", "folder") or mode not in ("copy", "inplace"):
                        raise ValueError("bad pick request")
                    host.pick_files(kind, mode)
                return self._send(200, dict(host.pick))
            if route == "project/detect" and method == "GET":
                return self._send(200, projectgen.detect(paths.root()))
            if route == "project/make" and method == "POST":
                opts = self._json()
                with BUILD_LOCK:
                    if BUILD["running"]:
                        raise ValueError("A project build is already running")
                    BUILD.update(running=True, step="Starting", error=None, report=None, repo=None, url=None, actions=None)
                threading.Thread(target=_make_project, args=(opts, log), daemon=True, name="pyforge-make").start()
                return self._send(200, {"ok": True})
            if route == "project/status" and method == "GET":
                return self._send(200, dict(BUILD))
            if route == "github" and method == "GET":
                return self._send(200, ghpush.status())
            if route == "github/token" and method == "POST":
                try:
                    user = ghpush.connect(self._json().get("token", ""))
                except ghpush.GitHubError as e:
                    raise ValueError(str(e))
                return self._send(200, {"connected": True, "user": user})
            if route == "github/forget" and method == "POST":
                ghpush.forget()
                return self._send(200, {"connected": False, "user": None})
            if route == "openurl" and method == "POST":
                url = str(self._json().get("url", ""))
                host = getattr(runner, "host", None)
                if not re.match(r"^https://github\.com/[A-Za-z0-9._/?=&%,\-#]*$", url):
                    raise ValueError("only github.com links can be opened")
                if not hasattr(host, "open_url"):
                    raise ValueError("opening links is only available on Android")
                host.open_url(url)
                return self._send(200, {"ok": True})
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
                return self._send(200, {"next": nxt, "lines": lines, "partial": log.tail()})
            if route == "outputs" and method == "GET":
                return self._send(200, display.listing())
            if route == "output" and method == "GET":
                try:
                    item = display.get(int((q.get("id") or ["0"])[0]))
                except ValueError:
                    item = None
                if item is None:
                    raise FileNotFoundError("no such picture")
                return self._send(200, item[1], item[0])
            if route == "stdin" and method == "POST":
                runner.send_input(str(self._json().get("text", ""))[:10000])
                return self._send(200, {"ok": True})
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
            threading.Thread(target=job, daemon=True, name="pyforge-pip").start()

    return Handler


def start(runner, log):
    """Start the server thread. Returns (port, token)."""
    token = secrets.token_urlsafe(24)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(runner, log, token))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True, name="pyforge-http").start()
    return httpd.server_address[1], token, httpd
