# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""Everything that touches git on this computer: scanning folders, the pre-publish safety check, commit and push."""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import tempfile
import time

IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0

# Folders never walked when looking for the newest file (they are huge and never "your work").
SKIP_WALK = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".cache", ".next",
             ".pytest_cache", "target", ".gradle", ".idea", ".vs", "bin", "obj", "models", "data", "logs"}

DEFAULT_GITIGNORE = """# Written by Project Center to keep secrets, data and caches off GitHub.
# Delete a line if something below really should be on GitHub.

# secrets
.env
.env.*
!.env.example
!.env.sample
*.key
*.pem
*.p12
*.pfx
id_rsa*
*token*.txt
*secret*
*webhook*.txt
credentials*.json
service-account*.json

# data, logs, databases
data/
logs/
*.log
*.db
*.sqlite
*.sqlite3

# python / node / build output
__pycache__/
*.pyc
.venv/
venv/
node_modules/
dist/
build/
.cache/

# models, archives, big media
models/
*.gguf
*.safetensors
*.onnx
*.pt
*.ckpt
*.zip
*.7z
*.tgz
*.mp4
*.mov
*.mkv
*.wav

# editor and OS leftovers
*.bak
.DS_Store
Thumbs.db
"""

# A file whose *name* says it holds a secret.
SECRET_NAME = re.compile(
    r"(^|/)(\.env(\.[^/]*)?|[^/]*\.(pem|key|p12|pfx|kdbx)|id_rsa[^/]*"
    r"|[^/]*(secret|token|credential|password|webhook|(?<![a-z])(api[_-]?)?keys?(?![a-z])|cookies?\.)[^/]*"
    r"|service-account[^/]*\.json)$", re.I)
# ...unless it is clearly a template or code (the text of code files is still scanned below).
SECRET_NAME_OK = re.compile(r"(\.example|\.sample|\.template|\.md|\.py|\.js|\.ts|\.jsx|\.tsx|\.html|\.css"
                            r"|\.bat|\.cmd|\.ps1|\.sh)$", re.I)
# Text that looks like a real key from a well-known service.
SECRET_TEXT = re.compile(
    r"(ghp_[A-Za-z0-9]{30,}|gho_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}"
    r"|sk-ant-[A-Za-z0-9_\-]{20,}|sk-(proj-)?[A-Za-z0-9]{32,}"
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{35}"
    r"|xox[abposr]-[A-Za-z0-9\-]{10,}|hooks\.slack\.com/services/[\w/]+"
    r"|discord(app)?\.com/api/webhooks/\d{15,}/[\w\-]{40,}"
    r"|sk_live_[0-9A-Za-z]{20,}|rk_live_[0-9A-Za-z]{20,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
TEXT_EXT = {".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".txt", ".md", ".html", ".css", ".yml", ".yaml", ".toml",
            ".ini", ".cfg", ".conf", ".env", ".bat", ".cmd", ".ps1", ".sh", ".xml", ".csv", ".properties", ""}
WARN_MB, BLOCK_MB = 50, 95       # GitHub refuses files over 100 MB


class GitError(Exception):
    pass


def available() -> bool:
    return shutil.which("git") is not None


def run(path: str | None, *args, timeout: int = 30, env: dict | None = None, stdin: str | None = None):
    """Run one git command. Returns (exit code, stdout, stderr). Never prompts for a password."""
    e = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", LC_ALL="C")
    e.update(env or {})
    cmd = ["git"] + (["-C", path] if path else []) + [str(a) for a in args]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=e, input=stdin, creationflags=NO_WINDOW)
        return p.returncode, p.stdout, p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "git took too long"
    except OSError as ex:
        return 127, "", f"git could not start ({ex})"


def auth_env(token: str) -> dict:
    """Give the GitHub token to a single git command through the environment.
    It never goes into a remote URL or .git/config, so it can't leak into a repo."""
    if not token:
        return {}
    b = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {b}"}


def parse_github(url: str) -> str | None:
    """'owner/repo' from any GitHub remote URL, else None."""
    m = re.match(r"^(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+)/(.+?)(?:\.git)?/?$",
                 (url or "").strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


def is_repo(path: str) -> bool:
    return os.path.exists(os.path.join(path, ".git"))


# ------------------------------------------------------------------ scanning
def discover(roots: list, skip: list) -> list:
    """Every direct sub-folder of each root is a project. Hidden folders and ones starting with _ are skipped."""
    skip_l = {s.lower() for s in skip}
    out, seen = [], set()
    for root in roots:
        try:
            entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in entries:
            if not e.is_dir(follow_symlinks=False) or e.name.startswith((".", "_")) or e.name.lower() in skip_l:
                continue
            k = os.path.normcase(os.path.abspath(e.path))
            if k not in seen:
                seen.add(k)
                out.append({"path": os.path.abspath(e.path), "name": e.name, "root": root})
    return out


def newest_mtime(path: str, cap: int = 3000, seconds: float = 2.0) -> float:
    """When anything in the folder last changed. Stops after `cap` entries or `seconds` so big folders stay fast."""
    best, n, t0, stack = 0.0, 0, time.time(), [path]
    while stack and n < cap and time.time() - t0 < seconds:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    n += 1
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name not in SKIP_WALK:
                                stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            best = max(best, e.stat().st_mtime)
                    except OSError:
                        pass
        except OSError:
            pass
    return best


def scan_folder(path: str) -> dict:
    info = {"path": path, "exists": os.path.isdir(path), "git": False}
    if not info["exists"]:
        return info
    info["touched"] = newest_mtime(path)
    if not is_repo(path) or not available():
        return info
    info["git"] = True
    rc, out, err = run(path, "status", "--porcelain=v2", "--branch", timeout=25)
    if rc != 0:
        info["git_error"] = (err or "git status failed")[:200]
        return info
    changed = untracked = 0
    for line in out.splitlines():
        if line.startswith("# branch.head "):
            info["branch"] = line[14:].strip()
        elif line.startswith("# branch.upstream "):
            info["upstream"] = line[18:].strip()
        elif line.startswith("# branch.ab "):
            m = re.match(r"# branch\.ab \+(\d+) -(\d+)", line)
            if m:
                info["ahead"], info["behind"] = int(m.group(1)), int(m.group(2))
        elif line.startswith("? "):
            untracked += 1
        elif line[:2] in ("1 ", "2 ", "u "):
            changed += 1
    info["changed"], info["untracked"] = changed, untracked
    rc, out, _ = run(path, "log", "-1", "--format=%ct%x09%s")
    if rc == 0 and out.strip():
        ts, _, subj = out.strip().partition("\t")
        info["last_commit"], info["last_msg"] = int(ts), subj[:140]
        info["touched"] = max(info["touched"], float(ts))
    else:
        info["no_commits"] = True
    if "upstream" not in info and not info.get("no_commits"):
        # No upstream: count commits that aren't on any remote branch, so "never pushed" work still shows.
        rc, out, _ = run(path, "rev-list", "--count", "HEAD", "--not", "--remotes")
        if rc == 0 and out.strip().isdigit():
            info["ahead"] = int(out.strip())
    rc, out, _ = run(path, "config", "--get", "remote.origin.url")
    url = out.strip() if rc == 0 else ""
    if url:
        info["remote"] = re.sub(r"https://[^@/]+@", "https://", url)    # never show credentials from a URL
        info["github"] = parse_github(url)
    return info


# ------------------------------------------------------------------ the safety check before anything leaves
def preview(path: str, work_dir: str) -> dict:
    """A dry run of `git add -A`: which files would go to GitHub, with likely secrets and huge files flagged.
    A folder that isn't a git repo yet is checked through a throwaway repo in work_dir, deleted afterwards."""
    if not os.path.isdir(path):
        return {"ok": False, "msg": "Folder not found."}
    if not available():
        return {"ok": False, "msg": "Git isn't installed on this computer. Get it from git-scm.com, then restart."}
    has_ignore = os.path.exists(os.path.join(path, ".gitignore"))
    os.makedirs(work_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="check-", dir=work_dir)
    try:
        extra = []
        if not has_ignore:          # check as if our default .gitignore were already there
            excl = os.path.join(tmp, "ignore")
            with open(excl, "w", encoding="utf-8") as fh:
                fh.write(DEFAULT_GITIGNORE)
            extra = ["-c", f"core.excludesFile={excl}"]
        if is_repo(path):
            rc, out, err = run(path, *extra, "add", "-A", "--dry-run", timeout=90)
        else:
            g = os.path.join(tmp, "repo")
            run(None, "init", "-q", g)
            rc, out, err = run(None, f"--git-dir={os.path.join(g, '.git')}", f"--work-tree={path}", *extra,
                               "add", "-A", "--dry-run", timeout=90)
        if rc != 0:
            return {"ok": False, "msg": (err or "git could not list the files")[:300]}
        files = []
        for line in out.splitlines():
            m = re.match(r"^add '(.*)'$", line.strip())
            if m:
                files.append(m.group(1))
        return {"ok": True, **check_files(path, files), "gitignore_new": not has_ignore}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_files(path: str, files: list) -> dict:
    total, secrets, big, huge, scanned = 0, [], [], [], 0
    for rel in files:
        fp = os.path.join(path, rel)
        try:
            size = os.path.getsize(fp)
        except OSError:
            continue
        total += size
        if size > BLOCK_MB * 1e6:
            huge.append([rel, round(size / 1e6, 1)])
        elif size > WARN_MB * 1e6:
            big.append([rel, round(size / 1e6, 1)])
        low = rel.lower().replace("\\", "/")
        if SECRET_NAME.search(low) and not SECRET_NAME_OK.search(low):
            secrets.append([rel, "the file name looks like it holds a secret"])
            continue
        ext = os.path.splitext(low)[1]
        if ext in TEXT_EXT and size < 400_000 and scanned < 40_000_000:
            scanned += size
            try:
                with open(fp, encoding="utf-8", errors="ignore") as fh:
                    m = SECRET_TEXT.search(fh.read())
                if m:
                    secrets.append([rel, "contains what looks like a key (" + m.group(0)[:6] + "...)"])
            except OSError:
                pass
    return {"files": files[:500], "count": len(files), "bytes": total, "secrets": secrets, "big": big,
            "huge": huge, "blocked": bool(secrets or huge)}


def ensure_gitignore(path: str) -> bool:
    gi = os.path.join(path, ".gitignore")
    if os.path.exists(gi):
        return False
    with open(gi, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(DEFAULT_GITIGNORE)
    return True


def add_ignores(path: str, rels: list) -> int:
    """Add files to .gitignore (and stop tracking them if they were already committed)."""
    ensure_gitignore(path)
    gi = os.path.join(path, ".gitignore")
    with open(gi, encoding="utf-8") as fh:
        have = {x.strip() for x in fh.read().splitlines()}
    new = []
    for r in rels:
        line = "/" + str(r).replace("\\", "/").lstrip("/")
        if line not in have and ".." not in line and "\n" not in line and "\r" not in line:
            new.append(line)
    if new:
        with open(gi, "a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n# flagged by Project Center\n" + "\n".join(new) + "\n")
        if is_repo(path):
            run(path, "rm", "--cached", "-q", "--ignore-unmatch", "--", *[n.lstrip("/") for n in new])
    return len(new)


def ensure_identity(path: str, user: dict | None) -> None:
    """Commits need a name and email. Use GitHub's private no-reply address if git has none set."""
    rc, out, _ = run(path, "config", "user.email")
    if rc == 0 and out.strip():
        return
    if not user:
        raise GitError("Git has no name or email set, and you're not signed in to GitHub to fill them in.")
    run(path, "config", "user.name", user.get("name") or user["login"])
    run(path, "config", "user.email", f"{user['id']}+{user['login']}@users.noreply.github.com")


def init(path: str) -> None:
    rc, _, _ = run(path, "init", "-q", "-b", "main")
    if rc != 0:                       # git older than 2.28
        run(path, "init", "-q")
        run(path, "symbolic-ref", "HEAD", "refs/heads/main")


def commit_all(path: str, message: str) -> int:
    """Stage and commit everything that isn't ignored. Returns how many files went in (0 = nothing new)."""
    rc, _, err = run(path, "add", "-A", timeout=180)
    if rc != 0:
        raise GitError("git add failed: " + err[:300])
    rc, out, _ = run(path, "diff", "--cached", "--name-only")
    n = len(out.split())
    if not n:
        if run(path, "rev-parse", "--verify", "HEAD")[0] != 0:
            raise GitError("Nothing to commit: every file is ignored, or the folder is empty.")
        return 0
    rc, _, err = run(path, "commit", "-q", "-m", message, timeout=120)
    if rc != 0:
        raise GitError("git commit failed: " + err[:300])
    return n


def push(path: str, token: str) -> None:
    has_upstream = run(path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")[0] == 0
    args = ["push"] if has_upstream else ["push", "-u", "origin", "HEAD"]
    rc, _, err = run(path, *args, timeout=300, env=auth_env(token))
    if rc != 0:
        hint = (" GitHub has commits this computer doesn't. Press Fetch, pull them in, then push again."
                if "rejected" in err else "")
        last = err.splitlines()[-1][:300] if err else "unknown error"
        raise GitError(f"git push failed: {last}.{hint}")


def fetch(path: str, token: str) -> None:
    rc, _, err = run(path, "fetch", "--prune", "origin", timeout=180, env=auth_env(token))
    if rc != 0:
        raise GitError("git fetch failed: " + err[-300:])


def pull(path: str, token: str) -> None:
    """Bring in GitHub's newer commits, but only when that can't create a merge or touch uncommitted work."""
    rc, out, _ = run(path, "status", "--porcelain")
    if rc == 0 and out.strip():
        raise GitError("Commit or set aside your uncommitted changes first, so pulling can't mix them up.")
    rc, _, err = run(path, "pull", "--ff-only", "-q", timeout=300, env=auth_env(token))
    if rc != 0:
        raise GitError("Couldn't pull without a merge, because this computer and GitHub both have new commits. "
                       "Sort it out in your usual git tool. (" + err[-200:] + ")")


def clone(full_name: str, dest: str, token: str, web: str = "https://github.com") -> None:
    rc, _, err = run(None, "clone", "-q", f"{web.rstrip('/')}/{full_name}.git", dest, timeout=600, env=auth_env(token))
    if rc != 0:
        raise GitError("git clone failed: " + err[-300:])
