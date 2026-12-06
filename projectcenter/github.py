# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""GitHub: "Sign in with GitHub" (OAuth device flow), the saved sign-in, and the few API calls Project Center makes.

Device flow means no password and no copied tokens: the app shows a short code, you enter it on github.com,
and GitHub hands the app a token. The token is saved in the app's own folder, readable only by you,
and is sent to git one command at a time through the environment (see gitops.auth_env).
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, config

SCOPES = "repo workflow"  # create repos, push (including GitHub Actions files), read and write issues
UA = f"ProjectCenter/{__version__}"

_lock = threading.RLock()
_user_cache: dict = {"user": None, "at": 0.0}
_flow: dict = {}         # the sign-in in progress (device_code, user_code, verification_uri, interval, expires)


class GitHubError(Exception):
    def __init__(self, code: int, msg: str, wait: float = 0.0):
        super().__init__(msg)
        self.code = code
        self.wait = wait


# ------------------------------------------------------------------ saved sign-in
def token_file() -> str:
    return config.path("github_token")


def load_token() -> str:
    try:
        with open(token_file(), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def save_token(tok: str) -> None:
    f = token_file()
    os.makedirs(os.path.dirname(f), exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)     # owner-only on macOS/Linux
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(tok)
    with _lock:
        _user_cache.update(user=None, at=0.0)


def sign_out() -> None:
    try:
        os.remove(token_file())
    except OSError:
        pass
    with _lock:
        _user_cache.update(user=None, at=0.0)
        _flow.clear()


# ------------------------------------------------------------------ HTTP
def _request(url: str, method: str = "GET", body=None, headers: dict | None = None, form: bool = False,
             timeout: int = 20):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, method=method, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        text = ""
        try:
            msg = json.loads(e.read() or b"{}")
            text = msg.get("message", "")
            errs = "; ".join(str(x.get("message") or x.get("code") or "") for x in msg.get("errors", [])
                             if isinstance(x, dict))
            text = f"{text} ({errs})" if errs else text
        except Exception:
            pass
        wait = 0.0
        try:
            if e.headers.get("Retry-After"):
                wait = float(e.headers["Retry-After"])
            elif e.headers.get("X-RateLimit-Remaining") == "0" and e.headers.get("X-RateLimit-Reset"):
                wait = max(0.0, float(e.headers["X-RateLimit-Reset"]) - time.time())
        except (TypeError, ValueError):
            pass
        if e.code == 401:
            with _lock:
                _user_cache.update(user=None, at=0.0)
        raise GitHubError(e.code, f"GitHub said {e.code}: {text or e.reason}", wait)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GitHubError(0, f"Couldn't reach GitHub ({type(e).__name__}). Check your internet connection.")


def api(method: str, path: str, body=None, timeout: int = 20):
    tok = load_token()
    if not tok:
        raise GitHubError(401, "You're not signed in to GitHub.")
    url = config.load_settings()["github_api"].rstrip("/") + path
    return _request(url, method, body, timeout=timeout, headers={
        "Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"})


# ------------------------------------------------------------------ sign in (device flow)
def start_sign_in() -> dict:
    cid = config.client_id()
    if not cid:
        raise GitHubError(0, "Sign in with GitHub isn't set up in this copy yet. See 'Set up Sign in "
                             "with GitHub' in README.md.")
    web = config.load_settings()["github_web"].rstrip("/")
    d = _request(f"{web}/login/device/code", "POST", {"client_id": cid, "scope": SCOPES}, form=True)
    if "device_code" not in d:
        raise GitHubError(0, d.get("error_description") or "GitHub didn't start the sign-in. Is Device Flow "
                                                           "turned on for the OAuth app?")
    with _lock:
        _flow.clear()
        _flow.update(device_code=d["device_code"], user_code=d["user_code"],
                     verification_uri=d.get("verification_uri", f"{web}/login/device"),
                     interval=max(5, int(d.get("interval", 5))), expires=time.time() + int(d.get("expires_in", 900)),
                     next_poll=0.0)
    return {"user_code": d["user_code"], "verification_uri": _flow["verification_uri"],
            "expires_in": int(d.get("expires_in", 900))}


def poll_sign_in() -> dict:
    """Ask GitHub once whether the code was entered. Safe to call often: it waits as long as GitHub asks between checks."""
    with _lock:
        f = dict(_flow)
    if not f:
        return {"state": "none"}
    if time.time() > f["expires"]:
        with _lock:
            _flow.clear()
        return {"state": "expired"}
    if time.time() < f["next_poll"]:
        return {"state": "pending"}
    web = config.load_settings()["github_web"].rstrip("/")
    d = _request(f"{web}/login/oauth/access_token", "POST",
                 {"client_id": config.client_id(), "device_code": f["device_code"],
                  "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, form=True)
    err = d.get("error")
    with _lock:
        if err == "slow_down":
            _flow["interval"] = int(d.get("interval", f["interval"] + 5))
        _flow["next_poll"] = time.time() + _flow.get("interval", 5)
    if d.get("access_token"):
        save_token(d["access_token"])
        with _lock:
            _flow.clear()
        return {"state": "done", "user": user(force=True)}
    if err in ("authorization_pending", "slow_down"):
        return {"state": "pending"}
    with _lock:
        _flow.clear()
    if err == "access_denied":
        return {"state": "denied"}
    if err == "expired_token":
        return {"state": "expired"}
    return {"state": "error", "msg": d.get("error_description") or err or "Sign-in failed."}


def user(force: bool = False) -> dict | None:
    """The signed-in GitHub account, cached for 10 minutes. None if not signed in or the sign-in was revoked."""
    with _lock:
        if not force and _user_cache["user"] and time.time() - _user_cache["at"] < 600:
            return _user_cache["user"]
    if not load_token():
        return None
    try:
        d = api("GET", "/user")
    except GitHubError as e:
        if e.code == 401:
            return None
        with _lock:
            return _user_cache["user"]       # offline, so keep showing who was signed in
    u = {"login": d.get("login"), "id": d.get("id"), "name": d.get("name") or d.get("login"),
         "avatar": d.get("avatar_url", ""), "url": d.get("html_url", "")}
    with _lock:
        _user_cache.update(user=u, at=time.time())
    return u


# ------------------------------------------------------------------ repos and issues
def list_repos(max_pages: int = 10) -> list:
    out = []
    for page in range(1, max_pages + 1):
        batch = api("GET", f"/user/repos?per_page=100&page={page}&sort=pushed&affiliation=owner,collaborator")
        for r in batch:
            out.append({"full": r["full_name"], "private": r.get("private", False), "url": r.get("html_url"),
                        "pushed": r.get("pushed_at"), "desc": (r.get("description") or "")[:200],
                        "default_branch": r.get("default_branch", "main"), "archived": r.get("archived", False),
                        "open_issues": r.get("open_issues_count", 0)})
        if len(batch) < 100:
            break
    return out


def create_repo(name: str, private: bool, description: str = "") -> dict:
    return api("POST", "/user/repos", {"name": name, "private": private, "description": description[:300],
                                       "has_issues": True, "auto_init": False})


MARK = "\n\n<sub>Added from Project Center.</sub>"


def sync_tasks(repo: str, tasks: list, closed: list, project_name: str) -> tuple[list, str]:
    """Two-way sync between a project's task list and its open GitHub issues.
    Unsynced tasks become issues, edits and ticks go up, issue changes come down, new issues come in."""
    made = pulled = shut = updated = 0
    for n in list(closed):
        try:
            api("PATCH", f"/repos/{repo}/issues/{n}", {"state": "closed", "state_reason": "not_planned"})
            shut += 1
        except GitHubError as e:
            if e.code not in (404, 410):
                raise
        closed.remove(n)
    for t in tasks:
        n = t.get("issue")
        if n:
            try:
                if t.get("dirty"):
                    api("PATCH", f"/repos/{repo}/issues/{n}",
                        {"title": t["text"][:250], "state": "closed" if t.get("done") else "open"})
                    t["dirty"] = False
                    updated += 1
                else:
                    i = api("GET", f"/repos/{repo}/issues/{n}")
                    if i.get("title") != t["text"] or (i.get("state") == "closed") != bool(t.get("done")):
                        t["text"], t["done"] = i.get("title", t["text"]), i.get("state") == "closed"
                        updated += 1
            except GitHubError as e:
                if e.code in (404, 410):
                    t.pop("issue", None)
                else:
                    raise
        elif not t.get("done"):
            i = api("POST", f"/repos/{repo}/issues", {"title": t["text"][:250], "body": f"Project: {project_name}" + MARK})
            t["issue"], t["dirty"] = i["number"], False
            made += 1
    have = {t.get("issue") for t in tasks if t.get("issue")}
    for page in range(1, 4):
        batch = api("GET", f"/repos/{repo}/issues?state=open&per_page=100&page={page}")
        for i in batch:
            if "pull_request" in i or i["number"] in have:
                continue
            tasks.append({"id": os.urandom(4).hex(), "text": i["title"], "done": False, "issue": i["number"]})
            pulled += 1
        if len(batch) < 100:
            break
    return tasks, f"Synced with GitHub issues: {made} created, {pulled} pulled in, {updated} updated, {shut} closed."
