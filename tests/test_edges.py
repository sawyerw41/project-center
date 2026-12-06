# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""Error paths and edge cases: what each part does when something is missing, wrong or in the way."""
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from projectcenter import __main__ as cli
from projectcenter import config, core, gitops
from projectcenter import github as real_github

HAS_GIT = gitops.available()


def write(path, text="x\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class TempHome(unittest.TestCase):
    """Each test gets its own app folder and a clean git identity, and puts the environment back afterwards."""

    def setUp(self):
        self.env = dict(os.environ)
        self.tmp = tempfile.mkdtemp()
        os.environ["PROJECT_CENTER_HOME"] = os.path.join(self.tmp, "app")
        gcfg = os.path.join(self.tmp, "gitconfig")
        write(gcfg, "[user]\n\tname = Test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n")
        os.environ["GIT_CONFIG_GLOBAL"] = gcfg
        os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
        core.gh = real_github
        core.reset_cache()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        core.reset_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def repo(self, name, files=None, bare_remote=False):
        d = os.path.join(self.tmp, name)
        gitops.init(d) if os.path.isdir(d) else (os.makedirs(d), gitops.init(d))
        for rel, text in (files or {"a.txt": "a\n"}).items():
            write(os.path.join(d, rel), text)
        gitops.commit_all(d, "first")
        if bare_remote:
            b = os.path.join(self.tmp, name + ".git")
            gitops.run(None, "init", "-q", "--bare", b)
            gitops.run(d, "remote", "add", "origin", b)
            gitops.run(d, "push", "-q", "-u", "origin", "HEAD")
        return d


# ------------------------------------------------------------------ config.py
class ConfigTests(TempHome):
    def test_app_home_per_system(self):
        os.environ.pop("PROJECT_CENTER_HOME")
        with mock.patch.object(config.os, "name", "nt"), mock.patch.dict(os.environ, {"APPDATA": "/appdata"}):
            self.assertEqual(config.app_home(), os.path.join("/appdata", "ProjectCenter"))
        with mock.patch.object(config.os, "name", "posix"), mock.patch.object(config.sys, "platform", "darwin"):
            self.assertTrue(config.app_home().endswith("Application Support/ProjectCenter"))
        with mock.patch.object(config.os, "name", "posix"), mock.patch.object(config.sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/xdg"}):
            self.assertEqual(config.app_home(), os.path.join("/xdg", "project-center"))

    def test_failed_write_leaves_no_temp_file(self):
        target = config.path("x.json")
        with mock.patch.object(config.json, "dump", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                config.write_json(target, {"a": 1})
        self.assertEqual(os.listdir(os.path.dirname(target)), [])

    def test_bad_json_falls_back(self):
        write(config.path("settings.json"), "{not json")
        self.assertEqual(config.load_settings()["roots"], [])

    def test_suggested_roots(self):
        os.makedirs(os.path.join(self.tmp, "home", "projects"))
        os.makedirs(os.path.join(self.tmp, "home", "code"))
        with mock.patch.dict(os.environ, {"HOME": os.path.join(self.tmp, "home"),
                                          "USERPROFILE": os.path.join(self.tmp, "home")}):
            names = sorted(os.path.basename(p) for p in config.suggested_roots())
        self.assertIn("projects", [n.lower() for n in names])
        self.assertIn("code", [n.lower() for n in names])


# ------------------------------------------------------------------ gitops.py
@unittest.skipUnless(HAS_GIT, "git is not installed")
class GitEdges(TempHome):
    def test_run_reports_timeouts_and_missing_git(self):
        with mock.patch.object(gitops.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 1)):
            self.assertEqual(gitops.run(None, "status")[0], 124)
        with mock.patch.object(gitops.subprocess, "run", side_effect=OSError("no git")):
            self.assertEqual(gitops.run(None, "status")[0], 127)

    def test_discover_skips_hidden_underscore_listed_and_repeats(self):
        root = os.path.join(self.tmp, "root")
        for n in ("app", ".hidden", "_scratch", "node_modules"):
            os.makedirs(os.path.join(root, n))
        write(os.path.join(root, "file.txt"))
        found = gitops.discover([root, root, os.path.join(self.tmp, "missing")], ["node_modules"])
        self.assertEqual([f["name"] for f in found], ["app"])

    def test_newest_mtime_stops_early(self):
        d = os.path.join(self.tmp, "many")
        for i in range(30):
            write(os.path.join(d, f"f{i}.txt"))
        os.makedirs(os.path.join(d, "node_modules"))
        self.assertGreater(gitops.newest_mtime(d, cap=5), 0)
        self.assertEqual(gitops.newest_mtime(os.path.join(self.tmp, "missing")), 0)

    def test_scan_folder_states(self):
        self.assertFalse(gitops.scan_folder(os.path.join(self.tmp, "missing"))["exists"])
        plain = os.path.join(self.tmp, "plain")
        write(os.path.join(plain, "a.txt"))
        self.assertFalse(gitops.scan_folder(plain)["git"])
        broken = os.path.join(self.tmp, "broken")
        write(os.path.join(broken, ".git"), "gitdir: /nowhere\n")
        self.assertIn("git_error", gitops.scan_folder(broken))
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        gitops.init(empty)
        self.assertTrue(gitops.scan_folder(empty)["no_commits"])
        local = self.repo("local")                       # commits, but no remote at all
        info = gitops.scan_folder(local)
        self.assertEqual(info["ahead"], 1)
        self.assertNotIn("remote", info)

    def test_preview_without_git_or_folder(self):
        self.assertFalse(gitops.preview(os.path.join(self.tmp, "missing"), self.tmp)["ok"])
        with mock.patch.object(gitops, "available", return_value=False):
            self.assertIn("isn't installed", gitops.preview(self.tmp, self.tmp)["msg"])
        with mock.patch.object(gitops, "run", return_value=(1, "", "boom")):
            self.assertEqual(gitops.preview(self.tmp, os.path.join(self.tmp, "w"))["msg"], "boom")

    def test_big_and_huge_files(self):
        d = os.path.join(self.tmp, "media")
        sizes = {"big.bin": 60e6, "huge.bin": 120e6}       # pretend sizes, so no big files are really made
        for name in sizes:
            write(os.path.join(d, name))
        real = os.path.getsize
        with mock.patch.object(gitops.os.path, "getsize",
                               side_effect=lambda p: sizes.get(os.path.basename(p)) or real(p)):
            r = gitops.check_files(d, ["big.bin", "huge.bin", "gone.txt"])
        self.assertEqual([b[0] for b in r["big"]], ["big.bin"])
        self.assertEqual([h[0] for h in r["huge"]], ["huge.bin"])
        self.assertTrue(r["blocked"])

    def test_identity_and_empty_commits(self):
        d = os.path.join(self.tmp, "id")
        os.makedirs(d)
        gitops.init(d)
        os.environ["GIT_CONFIG_GLOBAL"] = os.path.join(self.tmp, "none")
        with self.assertRaises(gitops.GitError):
            gitops.ensure_identity(d, None)
        gitops.ensure_identity(d, {"login": "octo", "id": 7, "name": "Octo"})
        self.assertEqual(gitops.run(d, "config", "user.email")[1].strip(), "7+octo@users.noreply.github.com")
        gitops.ensure_identity(d, None)                   # already set: nothing to do
        with self.assertRaises(gitops.GitError):
            gitops.commit_all(d, "nothing here")
        write(os.path.join(d, "a.txt"))
        self.assertEqual(gitops.commit_all(d, "one"), 1)
        self.assertEqual(gitops.commit_all(d, "again"), 0)

    def test_commit_failures_are_reported(self):
        d = self.repo("fails")
        with mock.patch.object(gitops, "run", return_value=(1, "", "add broke")):
            with self.assertRaises(gitops.GitError):
                gitops.commit_all(d, "x")
        real = gitops.run

        def fake(path, *args, **kw):
            return (1, "", "commit broke") if args[:1] == ("commit",) else real(path, *args, **kw)
        write(os.path.join(d, "b.txt"))
        with mock.patch.object(gitops, "run", side_effect=fake):
            with self.assertRaises(gitops.GitError):
                gitops.commit_all(d, "x")

    def test_init_falls_back_on_old_git(self):
        d = os.path.join(self.tmp, "old")
        os.makedirs(d)
        real = gitops.run
        with mock.patch.object(gitops, "run", side_effect=lambda p, *a, **k: (1, "", "") if "-b" in a else real(p, *a, **k)):
            gitops.init(d)
        self.assertEqual(gitops.run(d, "symbolic-ref", "HEAD")[1].strip(), "refs/heads/main")

    def test_push_pull_fetch_clone_failures(self):
        a = self.repo("a", bare_remote=True)
        bare = os.path.join(self.tmp, "a.git")
        b = os.path.join(self.tmp, "b")
        gitops.run(None, "clone", "-q", bare, b)
        write(os.path.join(b, "from-b.txt"))
        gitops.commit_all(b, "b")
        gitops.push(b, "")
        write(os.path.join(a, "from-a.txt"))
        gitops.commit_all(a, "a")
        with self.assertRaises(gitops.GitError) as e:
            gitops.push(a, "")
        self.assertIn("Press Fetch", str(e.exception))
        gitops.fetch(a, "")
        with self.assertRaises(gitops.GitError) as e:
            gitops.pull(a, "")                           # both sides have new commits
        self.assertIn("without a merge", str(e.exception))
        write(os.path.join(a, "dirty.txt"))
        with self.assertRaises(gitops.GitError) as e:
            gitops.pull(a, "")
        self.assertIn("uncommitted", str(e.exception))
        gitops.run(a, "remote", "set-url", "origin", os.path.join(self.tmp, "nowhere.git"))
        with self.assertRaises(gitops.GitError):
            gitops.fetch(a, "")
        with self.assertRaises(gitops.GitError):
            gitops.push(a, "")
        with self.assertRaises(gitops.GitError):
            gitops.clone("octo/none", os.path.join(self.tmp, "c"), "", web=self.tmp)

    def test_add_ignores_untracks_committed_files(self):
        d = self.repo("tracked", {"a.txt": "a\n", "secret.txt": "s\n"})
        gitops.add_ignores(d, ["secret.txt"])
        self.assertNotIn("secret.txt", gitops.run(d, "ls-files", "--cached")[1].split())
        self.assertEqual(gitops.add_ignores(d, ["secret.txt"]), 0)     # already there


# ------------------------------------------------------------------ core.py
@unittest.skipUnless(HAS_GIT, "git is not installed")
class CoreEdges(TempHome):
    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, "projects")
        for n in ("alpha", "beta"):
            write(os.path.join(self.root, n, "main.py"), "print(1)\n")
        config.save_settings({"roots": [self.root]})
        core.rescan(wait=True)
        self.ids = {p["name"]: pid for pid, p in core.store()["projects"].items()}

    def test_same_folder_name_gets_its_own_id(self):
        other = os.path.join(self.tmp, "other", "alpha")
        write(os.path.join(other, "x.txt"))
        core.adopt([{"path": other, "name": "alpha"}])
        self.assertIn("alpha-2", core.store()["projects"])
        core.adopt([{"path": other, "name": "alpha"}])       # already known: no new entry
        self.assertNotIn("alpha-3", core.store()["projects"])

    def test_store_survives_a_damaged_file(self):
        write(config.path("projects.json"), '{"projects": []}')
        core.reset_cache()
        self.assertEqual(core.store(), {"projects": {}})

    def test_settings_validation(self):
        self.assertTrue(core.act({"op": "settings", "roots": [self.root, " ", '"%s"' % self.root], "skip": ["a", " "],
                                  "categories": ["Apps", ""], "stale_days": 99999, "clone_into": ""})["ok"])
        s = config.load_settings()
        self.assertEqual((s["skip"], s["categories"], s["stale_days"]), (["a"], ["Apps"], 3650))
        self.assertFalse(core.act({"op": "settings", "clone_into": "/not/here"})["ok"])
        self.assertTrue(core.act({"op": "settings", "clone_into": self.root})["ok"])
        self.assertFalse(core.act({"op": "settings", "stale_days": "soon"})["ok"])

    def test_project_fields(self):
        pid = self.ids["alpha"]
        core.act({"op": "update", "id": pid, "fields": {"name": " Alpha ", "category": "Apps", "next": "n",
                                                          "notes": "x", "needs_repo": None, "repo": ""}})
        p = core.find(pid)
        self.assertEqual((p["name"], p["category"], p["needs_repo"]), ("Alpha", "Apps", None))
        self.assertFalse(core.act({"op": "update", "id": pid, "fields": {"name": "  "}})["ok"])
        self.assertTrue(core.act({"op": "update", "id": pid, "fields": {"repo": "octo/alpha"}})["ok"])

    def test_tasks(self):
        pid = self.ids["alpha"]
        self.assertFalse(core.act({"op": "task_add", "id": pid, "text": " "})["ok"])
        core.act({"op": "task_add", "id": pid, "text": "one"})
        t = core.find(pid)["tasks"][0]
        t["issue"] = 4
        self.assertTrue(core.act({"op": "task_edit", "id": pid, "task": t["id"], "text": "uno"})["ok"])
        self.assertTrue(core.find(pid)["tasks"][0]["dirty"])
        self.assertFalse(core.act({"op": "task_edit", "id": pid, "task": t["id"], "text": ""})["ok"])
        self.assertFalse(core.act({"op": "task_fly", "id": pid, "task": t["id"]})["ok"])
        self.assertFalse(core.act({"op": "task_toggle", "id": pid, "task": "nope"})["ok"])
        core.act({"op": "task_delete", "id": pid, "task": t["id"]})
        self.assertEqual(core.find(pid)["closed_issues"], [4])

    def test_busy_unknown_and_missing_folder(self):
        pid = self.ids["alpha"]
        core._busy[pid] = "publish"
        self.assertIn("Still busy", core.act({"op": "fetch", "id": pid})["msg"])
        core._busy.clear()
        self.assertEqual(core.act({"op": "fly", "id": pid})["msg"], "Unknown action.")
        core.find(pid)["path"] = os.path.join(self.tmp, "moved")
        self.assertFalse(core.act({"op": "fetch", "id": pid})["ok"])
        core.rescan(wait=True)
        flags = next(p for p in core.view()["projects"] if p["id"] == pid)["flags"]
        self.assertEqual(flags[0][0], "missing")

    def test_actions_that_need_a_repo_or_sign_in(self):
        pid = self.ids["alpha"]
        for op in ("fetch", "commit_push", "pull", "sync_issues"):
            self.assertFalse(core.act({"op": op, "id": pid})["ok"], op)
        self.assertIn("Sign in", core.act({"op": "publish", "id": pid, "name": "alpha"})["msg"])

    def test_commit_without_remote_or_sign_in(self):
        pid = self.ids["beta"]
        path = core.find(pid)["path"]
        gitops.init(path)
        r = core.act({"op": "commit_push", "id": pid, "message": "first"})
        self.assertTrue(r["ok"])
        self.assertIn("no GitHub repo yet", r["msg"])
        gitops.run(path, "remote", "add", "origin", os.path.join(self.tmp, "remote.git"))
        write(os.path.join(path, "more.py"))
        r = core.act({"op": "commit_push", "id": pid})
        self.assertIn("not signed in", r["msg"])
        write(os.path.join(path, "api_keys.json"), "{}")
        self.assertIn("Stopped", core.act({"op": "commit_push", "id": pid})["msg"])
        with mock.patch.object(gitops, "preview", return_value={"ok": False, "msg": "check broke"}):
            self.assertEqual(core.act({"op": "commit_push", "id": pid})["msg"], "check broke")

    def test_publish_guards(self):
        pid = self.ids["alpha"]
        path = core.find(pid)["path"]
        fake_user = {"login": "octo", "id": 7, "name": "Octo"}
        no_network = real_github.GitHubError(0, "the tests never reach GitHub")
        with mock.patch.object(real_github, "user", return_value=fake_user), \
                mock.patch.object(real_github, "load_token", return_value="tok"), \
                mock.patch.object(real_github, "create_repo", side_effect=no_network):
            self.assertIn("letters, numbers", core.act({"op": "publish", "id": pid, "name": "a b"})["msg"])
            write(os.path.join(path, "api_keys.json"), "{}")
            self.assertIn("Stopped", core.act({"op": "publish", "id": pid, "name": "alpha"})["msg"])
            os.remove(os.path.join(path, "api_keys.json"))
            with mock.patch.object(gitops, "preview", return_value={"ok": False, "msg": "check broke"}):
                self.assertEqual(core.act({"op": "publish", "id": pid, "name": "alpha"})["msg"], "check broke")
            with mock.patch.object(gitops, "preview", return_value={"ok": True, "blocked": False, "count": 0}):
                self.assertIn("Nothing to publish", core.act({"op": "publish", "id": pid, "name": "alpha"})["msg"])
            with mock.patch.object(real_github, "create_repo", side_effect=real_github.GitHubError(500, "GitHub said 500")):
                self.assertEqual(core.act({"op": "publish", "id": pid, "name": "alpha"})["msg"], "GitHub said 500")
            gitops.run(path, "remote", "add", "origin", "https://github.com/octo/alpha.git")
            self.assertIn("already pushes", core.act({"op": "publish", "id": pid, "name": "alpha"})["msg"])

    def test_clone_guards(self):
        self.assertFalse(core.act({"op": "clone", "repo": "octo/alpha"})["ok"])       # folder already there
        config.save_settings({"roots": [], "clone_into": ""})
        self.assertIn("Settings", core.act({"op": "clone", "repo": "octo/new"})["msg"])

    def test_repo_list_errors_and_sign_out(self):
        with mock.patch.object(real_github, "load_token", return_value="tok"), \
                mock.patch.object(real_github, "list_repos", side_effect=real_github.GitHubError(0, "offline")):
            core.refresh_repos(wait=True, force=True)
        self.assertEqual(core._state["repos_err"], "offline")
        core.refresh_repos()                                   # checked a moment ago: skipped
        core.refresh_repos(wait=True, force=True)              # not signed in: no list
        self.assertIsNone(core._state["repos"])
        self.assertTrue(core.act({"op": "signout"})["ok"])

    def test_signin_actions(self):
        with mock.patch.object(real_github, "start_sign_in", return_value={"user_code": "X"}):
            self.assertEqual(core.act({"op": "signin_start"})["user_code"], "X")
        with mock.patch.object(real_github, "poll_sign_in", return_value={"state": "done"}), \
                mock.patch.object(core, "refresh_repos") as refresh:
            self.assertEqual(core.act({"op": "signin_poll"})["state"], "done")
            refresh.assert_called_once()

    def test_rescan_runs_once_at_a_time(self):
        core._state["scanning"] = True
        core.rescan(wait=True)                                 # returns straight away
        core._state["scanning"] = False
        self.assertTrue(core.act({"op": "rescan"})["ok"])
        for _ in range(50):
            if not core._state["scanning"]:
                break
            time.sleep(0.1)

    def test_open_folder(self):
        with mock.patch.object(core.subprocess, "Popen") as popen, mock.patch.object(core.sys, "platform", "linux"), \
                mock.patch.object(core.os, "name", "posix"):
            core.act({"op": "open_folder", "id": self.ids["alpha"]})
            self.assertEqual(popen.call_args[0][0][0], "xdg-open")
        with mock.patch.object(core.subprocess, "Popen") as popen, mock.patch.object(core.sys, "platform", "darwin"), \
                mock.patch.object(core.os, "name", "posix"):
            core.open_folder(self.tmp)
            self.assertEqual(popen.call_args[0][0][0], "open")
        with mock.patch.object(core.os, "name", "nt"), mock.patch.object(core.os, "startfile", create=True) as sf:
            core.open_folder(self.tmp)
            sf.assert_called_once_with(self.tmp)


# ------------------------------------------------------------------ server.py and the command line
class ServerAndCli(TempHome):
    def test_serve_opens_browser_and_stops_cleanly(self):
        from projectcenter import server
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        try:
            with mock.patch.object(server.LocalServer, "serve_forever", side_effect=KeyboardInterrupt), \
                    mock.patch.object(server.webbrowser, "open") as opened, \
                    mock.patch.object(server.threading, "Timer",
                                      side_effect=lambda t, f: mock.Mock(start=f)), \
                    redirect_stdout(io.StringIO()) as out:
                server.serve(port, open_browser=True)
        finally:
            busy.close()
        self.assertIn("Project Center is running at", out.getvalue())
        self.assertNotIn(f":{port}/", opened.call_args[0][0])          # the taken port was skipped

    def test_cli(self):
        from projectcenter import server
        with mock.patch.object(server, "serve") as serve:
            self.assertEqual(cli.main(["--port", "9999", "--no-browser"]), 0)
            serve.assert_called_once_with(9999, False)
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
            cli.main(["--version"])
        with mock.patch.object(gitops, "available", return_value=False), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--demo"]), 1)
            with mock.patch.object(server, "serve"):
                self.assertEqual(cli.main([]), 0)

    @unittest.skipUnless(HAS_GIT, "git is not installed")
    def test_cli_demo_builds_and_cleans_up(self):
        from projectcenter import demo, server
        with mock.patch.object(server, "serve") as serve, mock.patch.object(demo, "build") as build, \
                mock.patch.object(demo, "cleanup") as cleanup, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--demo", "--no-browser"]), 0)
        build.assert_called_once()
        serve.assert_called_once()
        cleanup.assert_called_once()
        core.gh = real_github


class ServerResponses(TempHome):
    def setUp(self):
        super().setUp()
        from http.server import ThreadingHTTPServer
        from projectcenter import server
        self.server = server
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def req(self, method, path, body=None, token=True):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}"}
        if token:
            h["X-PC-Token"] = self.server.TOKEN
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        return r.status, r.read()

    def test_unknown_paths(self):
        self.assertEqual(self.req("GET", "/nope")[0], 404)
        self.assertEqual(self.req("POST", "/nope", b"{}")[0], 404)

    def test_problems_show_as_messages(self):
        with mock.patch.object(core, "view", side_effect=RuntimeError("scan broke")):
            body = json.loads(self.req("GET", "/api/state")[1])
        self.assertEqual(body, {"ok": False, "msg": "RuntimeError: scan broke"})
        body = json.loads(self.req("POST", "/api/action", b"{not json")[1])
        self.assertFalse(body["ok"])
        self.assertFalse(json.loads(self.req("POST", "/api/action", b"[1, 2]")[1])["ok"])

    def test_missing_page_file(self):
        with mock.patch.object(self.server, "PAGE", os.path.join(self.tmp, "gone.html")):
            self.assertIn(b"missing", self.req("GET", "/")[1])


if __name__ == "__main__":
    unittest.main()
