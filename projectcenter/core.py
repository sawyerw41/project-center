# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""The app itself: the project list (your notes, what's on disk and what's on GitHub) and what every button does."""
from __future__ import annotations

import concurrent.futures as cf
import os
import re
import subprocess
import sys
import threading
import time
import uuid

from . import config, gitops
from . import github as _github

STATUSES = ("active", "paused", "shipped", "archived")
REPO_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
FULL_NAME = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")

gh = _github                     # demo.py swaps in a pretend GitHub here

_lock = threading.RLock()
_state = {"scan": None, "scanning": False, "repos": None, "repos_at": 0.0, "repos_busy": False, "repos_err": ""}
_busy: dict = {}                 # project id: the action it is running right now


# ------------------------------------------------------------------ helpers
def key(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "project"


# ------------------------------------------------------------------ your notes (projects.json)
def load_store() -> dict:
    d = config.read_json(config.path("projects.json"), None)
    if not isinstance(d, dict) or not isinstance(d.get("projects"), dict):
        d = {"projects": {}}
    return d


_store: dict | None = None


def store() -> dict:
    global _store
    with _lock:
        if _store is None:
            _store = load_store()
        return _store


def save_store() -> None:
    with _lock:
        config.write_json(config.path("projects.json"), store())


def reset_cache() -> None:
    """Forget everything held in memory. Used by demo mode and the tests."""
    global _store
    with _lock:
        _store = None
        _state.update(scan=None, scanning=False, repos=None, repos_at=0.0, repos_busy=False, repos_err="")
        _busy.clear()


def new_project(name: str, path: str) -> dict:
    return {"name": name, "path": path, "priority": 0, "category": "", "status": "active", "needs_repo": None,
            "next": "", "notes": "", "tasks": [], "closed_issues": [], "repo": "", "added": now_iso()}


def adopt(found: list) -> None:
    """Add any new folders the scan found. Projects already in the list keep everything you typed."""
    with _lock:
        projects = store()["projects"]
        known = {key(p["path"]) for p in projects.values() if p.get("path")}
        changed = False
        for f in found:
            if key(f["path"]) in known:
                continue
            pid = base = slug(f["name"])
            i = 2
            while pid in projects:
                pid, i = f"{base}-{i}", i + 1
            projects[pid] = new_project(f["name"], f["path"])
            changed = True
        if changed:
            save_store()


def find(pid: str) -> dict:
    p = store()["projects"].get(str(pid))
    if not p:
        raise ValueError("That project isn't in the list any more. Refresh the page.")
    return p


# ------------------------------------------------------------------ scanning
def rescan(wait: bool = False) -> None:
    with _lock:
        if _state["scanning"]:
            return
        _state["scanning"] = True

    def work():
        try:
            s = config.load_settings()
            roots = [config.expand(r) for r in s["roots"]]
            found = gitops.discover(roots, s["skip"])
            adopt(found)
            paths = {key(p["path"]): p["path"] for p in store()["projects"].values() if p.get("path")}
            with cf.ThreadPoolExecutor(8) as ex:
                res = list(ex.map(gitops.scan_folder, paths.values()))
            data = {"at": time.time(), "folders": {key(r["path"]): r for r in res}}
            config.write_json(config.path("scan.json"), data)      # replaced each time, so it never grows
            with _lock:
                _state["scan"] = data
        finally:
            with _lock:
                _state["scanning"] = False
    if wait:
        work()
    else:
        threading.Thread(target=work, daemon=True).start()


def rescan_one(path: str) -> None:
    r = gitops.scan_folder(path)
    with _lock:
        sc = _state["scan"] or {"at": time.time(), "folders": {}}
        sc["folders"][key(path)] = r
        _state["scan"] = sc


def refresh_repos(wait: bool = False, force: bool = False) -> None:
    with _lock:
        if _state["repos_busy"] or (not force and time.time() - _state["repos_at"] < 300):
            return
        _state["repos_busy"] = True

    def work():
        try:
            if not gh.load_token():
                with _lock:
                    _state.update(repos=None, repos_err="")
                return
            repos = gh.list_repos()
            with _lock:
                _state.update(repos=repos, repos_at=time.time(), repos_err="")
        except gh.GitHubError as e:
            with _lock:
                _state.update(repos_err=str(e), repos_at=time.time())
        finally:
            with _lock:
                _state["repos_busy"] = False
    if wait:
        work()
    else:
        threading.Thread(target=work, daemon=True).start()


# ------------------------------------------------------------------ what the page shows
def project_view(pid: str, p: dict, folder: dict | None, repos: dict | None, stale_days: int) -> dict:
    f = folder or {}
    repo = p.get("repo") or f.get("github") or ""
    wants_repo = p.get("needs_repo") is not False
    flags = []
    if p.get("path") and folder is not None and not f.get("exists"):
        flags.append(["missing", "Folder not found"])
    elif folder is not None:
        if f.get("git_error"):
            flags.append(["error", "Git error"])
        n = f.get("changed", 0) + f.get("untracked", 0)
        if n:
            flags.append(["changes", f"{n} uncommitted"])
        if f.get("ahead"):
            flags.append(["unpushed", f"{f['ahead']} not pushed"])
        if f.get("behind"):
            flags.append(["behind", f"{f['behind']} behind GitHub"])
        if wants_repo and not f.get("git"):
            flags.append(["nogit", "Not on GitHub"])
        elif wants_repo and f.get("git") and not f.get("github"):
            flags.append(["nogit", "No GitHub remote"])
        if repo and repos is not None and repo.lower() not in repos:
            flags.append(["gone", "Repo not found on GitHub"])
    touched = f.get("touched") or 0
    stale = bool(touched) and p.get("status") == "active" and time.time() - touched > stale_days * 86400
    info = (repos or {}).get(repo.lower()) if repo else None
    return {
        "id": pid, "name": p["name"], "path": p.get("path", ""), "priority": p.get("priority", 0),
        "category": p.get("category", ""), "status": p.get("status", "active"), "needs_repo": p.get("needs_repo"),
        "next": p.get("next", ""), "notes": p.get("notes", ""), "tasks": p.get("tasks", []),
        "repo": repo, "repo_url": info["url"] if info else (f"https://github.com/{repo}" if repo else ""),
        "private": info["private"] if info else None,
        "git": f.get("git", False), "branch": f.get("branch", ""), "touched": touched,
        "last_commit": f.get("last_commit"), "last_msg": f.get("last_msg", ""),
        "flags": flags, "attention": any(k in ("missing", "error", "changes", "unpushed", "behind", "nogit", "gone")
                                         for k, _ in flags) and p.get("status") != "archived",
        "stale": stale, "busy": _busy.get(pid, ""), "scanned": folder is not None,
    }


def view() -> dict:
    s = config.load_settings()
    with _lock:
        scan = _state["scan"]
        repos_list = _state["repos"]
        repos_err = _state["repos_err"]
        scanning, repos_busy = _state["scanning"], _state["repos_busy"]
        projects = dict(store()["projects"])
    folders = (scan or {}).get("folders", {})
    repos = {r["full"].lower(): r for r in repos_list} if repos_list is not None else None
    out = [project_view(pid, p, folders.get(key(p["path"])) if p.get("path") and scan else None, repos,
                        int(s["stale_days"]))
           for pid, p in projects.items()]
    linked = {v["repo"].lower() for v in out if v["repo"]}
    only_github = [r for r in (repos_list or []) if r["full"].lower() not in linked and not r["archived"]]
    u = gh.user() if gh.load_token() else None
    return {
        "ok": True, "projects": out, "only_github": only_github[:200],
        "settings": {"roots": s["roots"], "skip": s["skip"], "clone_into": s["clone_into"],
                     "categories": s["categories"], "stale_days": s["stale_days"]},
        "suggested_roots": config.suggested_roots(), "user": u, "signed_in": bool(u),
        "sign_in_ready": bool(config.client_id()) or getattr(gh, "DEMO", False),
        "git": gitops.available(), "scanning": scanning, "scanned_at": (scan or {}).get("at"),
        "repos_busy": repos_busy, "repos_err": repos_err, "demo": getattr(gh, "DEMO", False),
        "needs_setup": not s["roots"],
    }


# ------------------------------------------------------------------ buttons
def act(body: dict) -> dict:
    try:
        return _act(body)
    except (gitops.GitError, gh.GitHubError, ValueError, TypeError) as e:
        return {"ok": False, "msg": str(e)}


def _act(body: dict) -> dict:
    op = str(body.get("op") or "")
    if op == "settings":
        return set_settings(body)
    if op == "rescan":
        rescan()
        refresh_repos(force=True)
        return {"ok": True, "msg": "Checking every folder and GitHub again."}
    if op == "signin_start":
        return {"ok": True, **gh.start_sign_in()}
    if op == "signin_poll":
        r = gh.poll_sign_in()
        if r.get("state") == "done":
            refresh_repos(force=True)
        return {"ok": True, **r}
    if op == "signout":
        gh.sign_out()
        with _lock:
            _state.update(repos=None, repos_at=0.0, repos_err="")
        return {"ok": True, "msg": "Signed out of GitHub on this computer."}
    if op == "clone":
        return clone(str(body.get("repo") or ""))

    pid = str(body.get("id") or "")
    p = find(pid)
    if op == "update":
        return update(p, body.get("fields") or {})
    if op.startswith("task_"):
        return task_op(p, op, body)
    with _lock:
        if _busy.get(pid):
            return {"ok": False, "msg": f"Still busy: {_busy[pid]}. Give it a moment."}
        _busy[pid] = op
    try:
        return project_op(pid, p, op, body)
    except (gitops.GitError, gh.GitHubError, ValueError) as e:
        return {"ok": False, "msg": str(e)}
    finally:
        with _lock:
            _busy.pop(pid, None)


def set_settings(body: dict) -> dict:
    ch = {}
    if "roots" in body:
        roots, bad = [], []
        for r in body["roots"] or []:
            r = str(r).strip().strip('"')
            if not r:
                continue
            (roots if os.path.isdir(config.expand(r)) else bad).append(r)
        if bad:
            return {"ok": False, "msg": "These folders don't exist: " + ", ".join(bad)}
        ch["roots"] = roots[:20]
    if "skip" in body:
        ch["skip"] = [str(x).strip()[:80] for x in body["skip"] or [] if str(x).strip()][:100]
    if "clone_into" in body:
        c = str(body["clone_into"] or "").strip()
        if c and not os.path.isdir(config.expand(c)):
            return {"ok": False, "msg": "The clone folder doesn't exist."}
        ch["clone_into"] = c
    if "categories" in body:
        ch["categories"] = [str(x).strip()[:40] for x in body["categories"] or [] if str(x).strip()][:30]
    if "stale_days" in body:
        ch["stale_days"] = max(1, min(3650, int(body["stale_days"])))
    config.save_settings(ch)
    if "roots" in ch or "skip" in ch:
        rescan()
    return {"ok": True, "msg": "Saved."}


def update(p: dict, fields: dict) -> dict:
    with _lock:
        if "priority" in fields:
            p["priority"] = max(0, min(5, int(fields["priority"] or 0)))
        if "category" in fields:
            p["category"] = str(fields["category"] or "")[:40]
        if "status" in fields:
            if fields["status"] not in STATUSES:
                raise ValueError("Unknown status.")
            p["status"] = fields["status"]
        if "needs_repo" in fields:
            v = fields["needs_repo"]
            p["needs_repo"] = None if v is None else bool(v)
        for k, limit in (("next", 500), ("notes", 4000), ("name", 80)):
            if k in fields:
                v = str(fields[k] or "").strip()[:limit]
                if k == "name" and not v:
                    raise ValueError("A project needs a name.")
                p[k] = v
        if "repo" in fields:
            r = str(fields["repo"] or "").strip()
            if r and not FULL_NAME.match(r):
                raise ValueError("Link a repo as owner/name, like octocat/hello-world.")
            p["repo"] = r
        save_store()
    return {"ok": True}


def task_op(p: dict, op: str, body: dict) -> dict:
    with _lock:
        tasks = p.setdefault("tasks", [])
        if op == "task_add":
            text = str(body.get("text") or "").strip()[:250]
            if not text:
                raise ValueError("Type the task first.")
            tasks.append({"id": uuid.uuid4().hex[:8], "text": text, "done": False})
        else:
            t = next((t for t in tasks if t["id"] == body.get("task")), None)
            if not t:
                raise ValueError("That task is gone. Refresh the page.")
            if op == "task_toggle":
                t["done"] = not t.get("done")
                t["dirty"] = bool(t.get("issue"))
            elif op == "task_edit":
                text = str(body.get("text") or "").strip()[:250]
                if not text:
                    raise ValueError("A task can't be empty.")
                t["text"], t["dirty"] = text, bool(t.get("issue"))
            elif op == "task_delete":
                tasks.remove(t)
                if t.get("issue"):
                    p.setdefault("closed_issues", []).append(t["issue"])
            else:
                raise ValueError("Unknown task action.")
        save_store()
    return {"ok": True}


def work_dir() -> str:
    return config.path("tmp")


def project_op(pid: str, p: dict, op: str, body: dict) -> dict:
    if op == "sync_issues":
        repo = p.get("repo") or (folder_info(p) or {}).get("github")
        if not repo:
            raise ValueError("Publish this project or link a GitHub repo first.")
        tasks, msg = gh.sync_tasks(repo, [dict(t) for t in p.get("tasks", [])], list(p.get("closed_issues", [])),
                                   p["name"])
        with _lock:
            p["tasks"], p["closed_issues"], p["synced"] = tasks, [], now_iso()
            save_store()
        return {"ok": True, "msg": msg}

    path = p.get("path")
    if not path or not os.path.isdir(path):
        raise ValueError("This project's folder isn't on this computer.")
    if op == "open_folder":
        open_folder(path)
        return {"ok": True}
    if op == "preview":
        return gitops.preview(path, work_dir())
    if op == "ignore":
        n = gitops.add_ignores(path, [x for x in body.get("paths") or [] if isinstance(x, str)][:200])
        rescan_one(path)
        return {"ok": True, "msg": f"Added {n} line(s) to .gitignore.", "preview": gitops.preview(path, work_dir())}

    tok = gh.load_token()
    if op == "fetch":
        if not gitops.is_repo(path):
            raise ValueError("This folder isn't a git repo yet. Use Publish instead.")
        gitops.fetch(path, tok)
        rescan_one(path)
        return {"ok": True, "msg": "Up to date with GitHub."}
    if op == "commit_push":
        if not gitops.is_repo(path):
            raise ValueError("This folder isn't a git repo yet. Use Publish instead.")
        pv = gitops.preview(path, work_dir())
        if not pv.get("ok"):
            raise ValueError(pv.get("msg", "The safety check failed."))
        if pv["blocked"]:
            return {"ok": False, "msg": "Stopped: some files look like secrets or are too big for GitHub.", "preview": pv}
        gitops.ensure_gitignore(path)
        gitops.ensure_identity(path, gh.user())
        msg = str(body.get("message") or "").strip()[:500] or "Update"
        n = gitops.commit_all(path, msg)
        done = f"Committed {n} file(s)" if n else "No new changes to commit"
        rc, out, _ = gitops.run(path, "config", "--get", "remote.origin.url")
        if rc != 0 or not out.strip():
            rescan_one(path)
            return {"ok": True, "msg": done + ". There's no GitHub repo yet, so nothing was pushed."}
        if not tok:
            raise ValueError(done + ", but you're not signed in to GitHub, so it wasn't pushed.")
        gitops.push(path, tok)
        rescan_one(path)
        return {"ok": True, "msg": done + (" and pushed to GitHub." if n else ". Pushed your earlier commits to GitHub.")}
    if op == "pull":
        if not gitops.is_repo(path):
            raise ValueError("This folder isn't a git repo yet.")
        gitops.pull(path, tok)
        rescan_one(path)
        return {"ok": True, "msg": "Pulled the latest from GitHub."}
    if op == "publish":
        return publish(p, path, body, tok)
    raise ValueError("Unknown action.")


def folder_info(p: dict) -> dict | None:
    with _lock:
        sc = _state["scan"]
    return (sc or {}).get("folders", {}).get(key(p["path"])) if p.get("path") else None


def publish(p: dict, path: str, body: dict, tok: str) -> dict:
    """Make a GitHub repo for a folder and push it, after the same safety check as Commit & push."""
    user = gh.user(force=True)
    if not user or not tok:
        raise ValueError("Sign in to GitHub first.")
    name = str(body.get("name") or "").strip()
    if not REPO_NAME.match(name) or name in (".", ".."):
        raise ValueError("Repo names can only use letters, numbers, dots, dashes and underscores.")
    is_git = gitops.is_repo(path)
    if is_git:
        rc, out, _ = gitops.run(path, "config", "--get", "remote.origin.url")
        if rc == 0 and out.strip():
            raise ValueError(f"This folder already pushes to {out.strip()}.")
    pv = gitops.preview(path, work_dir())
    if not pv.get("ok"):
        raise ValueError(pv.get("msg", "The safety check failed."))
    if pv["blocked"]:
        return {"ok": False, "msg": "Stopped: some files look like secrets or are too big for GitHub.", "preview": pv}
    has_commits = is_git and gitops.run(path, "rev-parse", "--verify", "HEAD")[0] == 0
    if not pv["count"] and not has_commits:
        raise ValueError("Nothing to publish: every file is ignored, or the folder is empty.")
    gitops.ensure_gitignore(path)
    if not is_git:
        gitops.init(path)
    gitops.ensure_identity(path, user)
    gitops.commit_all(path, "First commit")
    private = bool(body.get("private", True))
    full = f"{user['login']}/{name}"
    try:
        gh.create_repo(name, private, str(body.get("description") or p.get("next") or ""))
    except gh.GitHubError as e:
        if e.code == 422:
            raise ValueError(f"You already have a repo called {full}. Pick another name, or link that repo instead.")
        raise
    web = config.load_settings()["github_web"].rstrip("/")
    gitops.run(path, "remote", "add", "origin", f"{web}/{full}.git")
    gitops.push(path, tok)
    with _lock:
        p["repo"] = full
        p["needs_repo"] = True
        save_store()
        if _state["repos"] is not None and full.lower() not in {r["full"].lower() for r in _state["repos"]}:
            _state["repos"].insert(0, {"full": full, "private": private, "url": f"{web}/{full}", "pushed": None,
                                       "desc": "", "default_branch": "main", "archived": False, "open_issues": 0})
    rescan_one(path)
    refresh_repos(force=True)
    return {"ok": True, "msg": f"Published to GitHub as a {'private' if private else 'public'} repo.",
            "url": f"{web}/{full}"}


def clone(full: str) -> dict:
    if not FULL_NAME.match(full):
        raise ValueError("That isn't a GitHub repo name.")
    s = config.load_settings()
    raw = s["clone_into"] or (s["roots"][0] if s["roots"] else "")
    dest_root = config.expand(raw) if raw else ""
    if not dest_root or not os.path.isdir(dest_root):
        return {"ok": False, "msg": "Choose a projects folder in Settings first."}
    dest = os.path.join(dest_root, full.split("/")[1])
    if os.path.exists(dest):
        return {"ok": False, "msg": f"A folder named {os.path.basename(dest)} is already there."}
    try:
        gitops.clone(full, dest, gh.load_token(), s["github_web"])
    except gitops.GitError as e:
        return {"ok": False, "msg": str(e)}
    adopt([{"path": dest, "name": os.path.basename(dest)}])
    with _lock:
        for p in store()["projects"].values():
            if key(p.get("path", "")) == key(dest):
                p["repo"], p["needs_repo"] = full, True
        save_store()
    rescan_one(dest)
    return {"ok": True, "msg": f"Cloned into {dest}."}


def open_folder(path: str) -> None:
    if getattr(gh, "DEMO", False):
        return
    if os.name == "nt":
        os.startfile(path)                                   # opens File Explorer on the project's own folder
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
