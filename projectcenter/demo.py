# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""Demo mode: a made-up workspace and a pretend GitHub, so you can try (or present) every button safely.

`project-center --demo` builds seven sample projects in a throwaway folder, each in a different state
(clean, uncommitted work, unpushed commits, behind GitHub, never published, stale, no repo needed),
plus two repos that are only "on GitHub". "GitHub" is a set of local bare repos, so Publish, Commit & push,
Fetch and Clone really run git, but nothing leaves the computer. Everything is deleted when the app stops.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time

from . import config, core, gitops

DEMO = True
GitHubError = None        # set below to github.GitHubError, so `except gh.GitHubError` works in demo mode too
LOGIN = "demo-user"

_root = ""
_token = ""
_issues: dict = {}        # "owner/repo" -> {number: {"title", "state"}}
_signin = {"started": 0.0}


def _git(path, *args, env=None):
    rc, out, err = gitops.run(path, *args, env=env)
    if rc != 0:
        raise RuntimeError(f"demo setup: git {' '.join(map(str, args))} failed: {err}")
    return out


def _write(folder, rel, text, days_ago=0.0):
    fp = os.path.join(folder, rel)
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with open(fp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    t = time.time() - days_ago * 86400
    os.utime(fp, (t, t))


def _commit(folder, msg, days_ago=0.0):
    when = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days_ago * 86400))
    _git(folder, "add", "-A")
    _git(folder, "commit", "-q", "-m", msg, env={"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})


def _bare(name):
    b = os.path.join(_root, "github", LOGIN, f"{name}.git")
    os.makedirs(os.path.dirname(b), exist_ok=True)
    _git(None, "init", "-q", "--bare", "-b", "main", b)
    return b


def _readme(title, line):
    return f"# {title}\n\n{line}\n"


def build() -> str:
    """Create the sample workspace. Returns the folder the projects live in."""
    global _root
    _root = tempfile.mkdtemp(prefix="project-center-demo-")
    home = os.path.join(_root, "app")
    work = os.path.join(_root, "projects")
    os.makedirs(work)
    os.environ["PROJECT_CENTER_HOME"] = home
    # A private git config for the demo: commits get a demo identity, and github.com is quietly
    # redirected to the local bare repos, so push/fetch/clone work without the internet.
    gcfg = os.path.join(_root, "gitconfig")
    gh_dir = os.path.join(_root, "github").replace("\\", "/")
    with open(gcfg, "w", encoding="utf-8") as fh:
        fh.write(f'[user]\n\tname = Demo User\n\temail = demo@example.com\n'
                 f'[init]\n\tdefaultBranch = main\n'
                 f'[url "{gh_dir}/"]\n\tinsteadOf = https://github.com/\n')
    os.environ["GIT_CONFIG_GLOBAL"] = gcfg
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"

    def repo(name, files, msg, days_ago, push=True):
        d = os.path.join(work, name)
        os.makedirs(d)
        gitops.init(d)
        for rel, text in files.items():
            _write(d, rel, text, days_ago)
        gitops.ensure_gitignore(d)
        t = time.time() - days_ago * 86400
        os.utime(os.path.join(d, ".gitignore"), (t, t))
        _commit(d, msg, days_ago)
        if push:
            _bare(name)
            _git(d, "remote", "add", "origin", f"https://github.com/{LOGIN}/{name}.git")
            _git(d, "push", "-q", "-u", "origin", "main")
        return d

    # 1. all good
    repo("weather-dashboard", {"README.md": _readme("Weather Dashboard", "A tiny dashboard for the 5-day forecast."),
                               "app.py": "print('sunny')\n"}, "Show the 5-day forecast", 2)
    # 2. uncommitted work
    d = repo("recipe-box", {"README.md": _readme("Recipe Box", "Save recipes and scale them for any serving size."),
                            "recipes.py": "RECIPES = []\n"}, "First version", 6)
    _write(d, "recipes.py", "RECIPES = ['pancakes']\n")
    _write(d, "scale.py", "def scale(r, n):\n    return r\n")
    # 3. commits that never got pushed
    d = repo("pixel-platformer", {"README.md": _readme("Pixel Platformer", "A small 2D platformer."),
                                  "game.js": "// jump\n"}, "Player can jump", 9)
    for i, m in enumerate(["Add coins", "Add a second level", "Fix falling through floors"]):
        _write(d, "game.js", f"// jump\n// {m}\n")
        _commit(d, m, 3 - i)
    # 4. GitHub has commits this computer doesn't
    d = repo("portfolio-site", {"README.md": _readme("Portfolio Site", "My personal site."),
                                "index.html": "<h1>Hi</h1>\n"}, "Launch the site", 20)
    other = os.path.join(_root, "elsewhere")
    _git(None, "clone", "-q", f"https://github.com/{LOGIN}/portfolio-site.git", other)
    for m in ["Add a projects page", "Fix the phone layout"]:
        _write(other, "index.html", f"<h1>Hi</h1>\n<!-- {m} -->\n")
        _commit(other, m, 1)
    _git(other, "push", "-q")
    shutil.rmtree(other, ignore_errors=True)
    _git(d, "fetch", "-q")
    # 5. never published, with a file that looks like a secret so the safety check has something to stop
    d = os.path.join(work, "budget-cli")
    for rel, text in {"README.md": _readme("Budget CLI", "Track spending from the terminal."),
                      "budget.py": "import json\n", "config/api_keys.json": '{"bank": "not-a-real-key"}\n'}.items():
        _write(d, rel, text, 1)
    # 6. stale
    repo("chat-bot", {"README.md": _readme("Chat Bot", "A class project from last year."),
                      "bot.py": "print('hello')\n"}, "Final submission", 120)
    # 7. no repo needed
    d = os.path.join(work, "3d-prints")
    _write(d, "phone-stand.stl", "solid demo\nendsolid demo\n", 4)
    # Two repos that are only on "GitHub"
    for name in ("dotfiles", "advent-of-code"):
        b = _bare(name)
        tmp = os.path.join(_root, "seed-" + name)
        _git(None, "clone", "-q", b, tmp)
        _write(tmp, "README.md", _readme(name, "Lives on GitHub only."))
        _commit(tmp, "First commit", 30)
        _git(tmp, "push", "-q", "origin", "HEAD:main")
        shutil.rmtree(tmp, ignore_errors=True)
    _issues[f"{LOGIN}/weather-dashboard"] = {1: {"title": "Add a dark mode", "state": "open"},
                                              2: {"title": "Show wind speed", "state": "open"}}

    config.save_settings({"roots": [work], "categories": config.DEFAULT_SETTINGS["categories"]})
    core.reset_cache()
    core.rescan(wait=True)
    notes = {
        "weather-dashboard": dict(priority=4, category="Apps", next="Add hourly view", repo=f"{LOGIN}/weather-dashboard",
                                  needs_repo=True, tasks=[{"id": "t1", "text": "Add a dark mode", "done": False, "issue": 1},
                                                          {"id": "t2", "text": "Show wind speed", "done": False, "issue": 2}]),
        "recipe-box": dict(priority=5, category="Apps", next="Finish the serving-size scaler",
                           tasks=[{"id": "t3", "text": "Scale ingredient amounts", "done": False},
                                  {"id": "t4", "text": "Save recipes to a file", "done": True}]),
        "pixel-platformer": dict(priority=3, category="Games", next="Push the new levels"),
        "portfolio-site": dict(priority=2, category="Websites", status="shipped", next="Pull the phone-layout fix"),
        "budget-cli": dict(priority=3, category="Tools", next="Publish it to GitHub"),
        "chat-bot": dict(priority=1, category="School", next="Decide whether to archive"),
        "3d-prints": dict(priority=2, category="Experiments", needs_repo=False, next="Print the phone stand"),
    }
    for p in core.store()["projects"].values():
        p.update(notes.get(p["name"], {}))
    core.save_store()
    return work


def cleanup() -> None:
    if _root:
        shutil.rmtree(_root, ignore_errors=True)


# ------------------------------------------------------------------ the pretend GitHub (same functions as github.py)
def load_token() -> str:
    return _token


def sign_out() -> None:
    global _token
    _token = ""


def start_sign_in() -> dict:
    _signin["started"] = time.time()
    return {"user_code": "DEMO-2026", "verification_uri": "https://github.com/login/device", "expires_in": 900}


def poll_sign_in() -> dict:
    global _token
    if not _signin["started"]:
        return {"state": "none"}
    if time.time() - _signin["started"] < 3:          # pretend the user is typing the code
        return {"state": "pending"}
    _signin["started"] = 0.0
    _token = "demo-token"
    return {"state": "done", "user": user()}


def user(force: bool = False) -> dict | None:
    if not _token:
        return None
    return {"login": LOGIN, "id": 1, "name": "Demo User", "avatar": "", "url": f"https://github.com/{LOGIN}"}


def list_repos(max_pages: int = 10) -> list:
    base = os.path.join(_root, "github", LOGIN)
    out = []
    for n in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        name = n[:-4]
        out.append({"full": f"{LOGIN}/{name}", "private": name != "portfolio-site",
                    "url": f"https://github.com/{LOGIN}/{name}", "pushed": None, "desc": "", "default_branch": "main",
                    "archived": False, "open_issues": 0})
    return out


def create_repo(name: str, private: bool, description: str = "") -> dict:
    if os.path.exists(os.path.join(_root, "github", LOGIN, f"{name}.git")):
        raise GitHubError(422, "GitHub said 422: name already exists on this account")
    _bare(name)
    return {"full_name": f"{LOGIN}/{name}"}


def sync_tasks(repo: str, tasks: list, closed: list, project_name: str):
    iss = _issues.setdefault(repo, {})
    made = pulled = 0
    for n in closed:
        if n in iss:
            iss[n]["state"] = "closed"
    for t in tasks:
        n = t.get("issue")
        if n and n in iss:
            iss[n].update(title=t["text"], state="closed" if t.get("done") else "open")
            t["dirty"] = False
        elif not t.get("done"):
            n = max(iss, default=0) + 1
            iss[n] = {"title": t["text"], "state": "open"}
            t["issue"], t["dirty"] = n, False
            made += 1
    have = {t.get("issue") for t in tasks}
    for n, i in iss.items():
        if i["state"] == "open" and n not in have:
            tasks.append({"id": os.urandom(4).hex(), "text": i["title"], "done": False, "issue": n})
            pulled += 1
    return tasks, f"Synced with GitHub issues: {made} created, {pulled} pulled in."


def _install():
    from . import github
    global GitHubError
    GitHubError = github.GitHubError
    import sys
    core.gh = sys.modules[__name__]


_install()
