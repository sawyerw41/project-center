# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""Where Project Center keeps its own files, and the user's settings.

Everything lives in one small folder per user (never inside a project):
  Windows:  %APPDATA%\\ProjectCenter
  macOS:    ~/Library/Application Support/ProjectCenter
  Linux:    $XDG_CONFIG_HOME/project-center  (default ~/.config/project-center)
Override with the PROJECT_CENTER_HOME environment variable (tests and demo mode do this).

Files: settings.json (folders to scan), projects.json (your notes, priorities and tasks),
scan.json (last scan, rewritten each time) and github_token (sign-in, readable only by you).
None of them grow without bound: scan.json is replaced, not appended to, and there are no log files.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading

# The public "client ID" of the GitHub OAuth app used for "Sign in with GitHub" (device flow).
# It isn't a secret, because GitHub shows it to everyone who signs in. Register your own app and put its ID here,
# or set PROJECT_CENTER_CLIENT_ID. See README.md, "Set up Sign in with GitHub".
GITHUB_CLIENT_ID = "Ov23liZPXJVZiGLIDLiu"

DEFAULT_SETTINGS = {
    "roots": [],                   # folders whose sub-folders are projects; chosen on first run
    "skip": ["node_modules"],      # sub-folder names never treated as projects
    "clone_into": "",              # where "Clone" puts a GitHub repo; defaults to the first root
    "stale_days": 30,              # untouched this long = "stale"
    "categories": ["Apps", "Tools", "Websites", "Games", "School", "Experiments"],
    "github_api": "https://api.github.com",
    "github_web": "https://github.com",
}

_lock = threading.RLock()


def app_home() -> str:
    env = os.environ.get("PROJECT_CENTER_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
        return os.path.join(base, "ProjectCenter")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/ProjectCenter")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "project-center")


def path(name: str) -> str:
    return os.path.join(app_home(), name)


def client_id() -> str:
    return (os.environ.get("PROJECT_CENTER_CLIENT_ID") or load_settings().get("client_id") or GITHUB_CLIENT_ID).strip()


def read_json(file: str, default):
    try:
        with open(file, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(file: str, obj) -> None:
    """Write through a temp file and rename, so a crash never leaves half a file behind."""
    os.makedirs(os.path.dirname(file), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(file))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=1, ensure_ascii=False)
        os.replace(tmp, file)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def load_settings() -> dict:
    with _lock:
        s = dict(DEFAULT_SETTINGS)
        s.update(read_json(path("settings.json"), {}))
        return s


def save_settings(changes: dict) -> dict:
    with _lock:
        s = read_json(path("settings.json"), {})
        s.update(changes)
        write_json(path("settings.json"), s)
        return load_settings()


def expand(p: str) -> str:
    return os.path.abspath(os.path.expandvars(os.path.expanduser(p)))


def suggested_roots() -> list:
    """Common places people keep code, that exist on this computer."""
    home = os.path.expanduser("~")
    names = ["projects", "Projects", "code", "Code", "dev", "src", "repos", "git", "GitHub",
             os.path.join("Documents", "GitHub"), os.path.join("Documents", "Projects"), "source/repos"]
    out, seen = [], set()
    for n in names:
        p = os.path.join(home, n)
        k = os.path.normcase(os.path.realpath(p))
        if os.path.isdir(p) and k not in seen:
            seen.add(k)
            out.append(p)
    return out
