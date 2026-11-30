"""Create a GitHub repository and upload the project in a single commit (no git needed).

Uses the REST API with a personal access token (classic: `repo` + `workflow` scopes). The token
is kept in the app's private storage and is never written into project files or the console.
"""
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request

from . import paths

API = "https://api.github.com"
REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
BATCH_FILES, BATCH_BYTES = 150, 3 * 1024 * 1024


class GitHubError(Exception):
    pass


def _file():
    return paths.home() / "github.json"


def load():
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def status():
    d = load()
    return {"connected": bool(d.get("token")), "user": d.get("user")}


def forget():
    try:
        _file().unlink()
    except OSError:
        pass


def _scrub(text, token):
    return str(text).replace(token, "***") if token else str(text)


def _request(method, path, token, body=None, timeout=60):
    """Returns (parsed json, response headers). Raises GitHubError with a readable message."""
    req = urllib.request.Request(
        API + path if path.startswith("/") else path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "PyForge",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return (json.loads(raw) if raw else {}), r.headers
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("message", "")
        except Exception:
            msg = ""
        hint = ""
        if e.code == 401:
            hint = " (the token was rejected: check it or make a new one)"
        elif e.code in (403, 404) and method != "GET":
            hint = " (the token needs the repo and workflow scopes)"
        err = GitHubError(f"GitHub {e.code}: {_scrub(msg, token)}{hint}")
        err.code = e.code
        raise err
    except urllib.error.URLError as e:
        raise GitHubError(f"Can't reach GitHub: {_scrub(e.reason, token)}")


def connect(token):
    """Check a token and remember it. Returns the GitHub username."""
    token = (token or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]{20,255}", token):
        raise GitHubError("That doesn't look like a GitHub token")
    user, headers = _request("GET", "/user", token)
    scopes = headers.get("X-OAuth-Scopes")  # classic tokens only
    if scopes is not None:
        have = {s.strip() for s in scopes.split(",")}
        missing = [s for s in ("repo", "workflow") if s not in have]
        if missing:
            raise GitHubError("Token is missing the scope(s): " + ", ".join(missing))
    path = _file()
    path.write_text(json.dumps({"token": token, "user": user["login"]}), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return user["login"]


def _is_text(data):
    if not data or b"\0" in data:
        return False
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def publish(files, repo, private, message, log, sleep=time.sleep):
    """Create (or reuse) `repo` and commit `files` [(path, bytes)] to its default branch."""
    cfg = load()
    token, user = cfg.get("token"), cfg.get("user")
    if not token:
        raise GitHubError("Connect GitHub first (paste a token)")
    if not REPO_RE.match(repo or "") or repo in (".", ".."):
        raise GitHubError("Repository name: letters, digits, - _ . only")
    if not files:
        raise GitHubError("Nothing to upload")
    slug = f"{user}/{repo}"

    try:
        info, _ = _request("GET", f"/repos/{slug}", token)
        log.info(f"[github] {slug} exists; adding a commit")
        created = False
    except GitHubError as e:
        if getattr(e, "code", None) != 404:
            raise
        log.info(f"[github] creating {slug} ({'private' if private else 'public'})")
        info, _ = _request("POST", "/user/repos", token, {
            "name": repo, "private": bool(private), "auto_init": True,
            "description": "Built with PyForge"})
        created = True
    branch = info.get("default_branch") or "main"

    head = None
    for _ in range(10 if created else 1):
        try:
            head = _request("GET", f"/repos/{slug}/git/ref/heads/{branch}", token)[0]["object"]["sha"]
            break
        except GitHubError:
            sleep(1)
    if not head:
        raise GitHubError("That repository is empty. Delete it on GitHub (or tick 'Add a README' when "
                          "creating it) so PyForge can add the first commit."
                          if not created else f"Branch {branch} not found yet; try again in a moment")
    base_tree = _request("GET", f"/repos/{slug}/git/commits/{head}", token)[0]["tree"]["sha"]

    tree, batch, size, n = base_tree, [], 0, 0

    def flush():
        nonlocal tree, batch, size
        if batch:
            tree = _request("POST", f"/repos/{slug}/git/trees", token, {"base_tree": tree, "tree": batch})[0]["sha"]
            batch, size = [], 0

    log.info(f"[github] uploading {len(files)} files")
    for path, data in files:
        entry = {"path": path, "mode": "100644", "type": "blob"}
        if _is_text(data):
            entry["content"] = data.decode("utf-8")
        else:
            entry["sha"] = _request("POST", f"/repos/{slug}/git/blobs", token,
                                    {"content": base64.b64encode(data).decode(), "encoding": "base64"})[0]["sha"]
        batch.append(entry)
        size += len(data)
        n += 1
        if len(batch) >= BATCH_FILES or size >= BATCH_BYTES:
            flush()
            log.info(f"[github] {n}/{len(files)} files")
    flush()

    if tree == base_tree:
        log.info("[github] nothing changed since the last commit")
        commit = head
    else:
        commit = _request("POST", f"/repos/{slug}/git/commits", token,
                          {"message": message, "tree": tree, "parents": [head]})[0]["sha"]
        _request("PATCH", f"/repos/{slug}/git/refs/heads/{branch}", token, {"sha": commit, "force": False})
        log.info(f"[github] committed {commit[:7]} to {branch}")
    url = f"https://github.com/{slug}"
    return {"repo": slug, "url": url, "actions": url + "/actions", "branch": branch, "commit": commit}


def latest_run(slug, commit, log, wait=30, sleep=time.sleep):
    """Best effort: report the workflow run the push started."""
    token = load().get("token")
    for _ in range(max(1, wait // 3)):
        try:
            runs = _request("GET", f"/repos/{slug}/actions/runs?head_sha={commit}&per_page=1", token)[0]["workflow_runs"]
        except GitHubError:
            return None
        if runs:
            r = runs[0]
            log.info(f"[github] build started: {r['name']} #{r['run_number']} ({r['status']}) {r['html_url']}")
            return r["html_url"]
        sleep(3)
    log.info("[github] no build run yet; open the Actions tab on GitHub in a minute")
    return None
