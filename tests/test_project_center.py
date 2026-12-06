# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""Run with:  python -m unittest discover tests   (or pytest).  Needs git; makes everything in temp folders."""
import http.client
import json
import os
import shutil
import tempfile
import threading
import time
import unittest

from projectcenter import config, core, gitops
from projectcenter import github as real_github


class GitHelpers(unittest.TestCase):
    def test_parse_github(self):
        for url in ("https://github.com/octo/hello.git", "git@github.com:octo/hello.git",
                    "https://user:tok@github.com/octo/hello", "ssh://git@github.com/octo/hello.git"):
            self.assertEqual(gitops.parse_github(url), "octo/hello")
        self.assertIsNone(gitops.parse_github("https://gitlab.com/octo/hello.git"))

    def test_secret_names(self):
        hit = lambda p: bool(gitops.SECRET_NAME.search(p)) and not gitops.SECRET_NAME_OK.search(p)
        for p in (".env", "config/.env.local", "api_keys.json", "server.pem", "my_token.txt", "credentials.json"):
            self.assertTrue(hit(p), p)
        for p in (".env.example", "keyboard.py", "monkeys.txt", "README.md", "src/tokenizer.py", "turkey.json"):
            self.assertFalse(hit(p), p)

    def test_secret_text(self):
        self.assertTrue(gitops.SECRET_TEXT.search("token = 'ghp_" + "a" * 36 + "'"))
        self.assertTrue(gitops.SECRET_TEXT.search("-----BEGIN RSA " + "PRIVATE KEY-----"))
        self.assertFalse(gitops.SECRET_TEXT.search("api_key = os.environ['KEY']"))


@unittest.skipUnless(gitops.available(), "git is not installed")
class SafetyCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.proj, "data"))
        for rel, text in {"main.py": "print(1)\n", "keys.txt": "x\n", ".env": "A=1\n", "data/big.csv": "1,2\n",
                          "settings.py": "KEY = 'sk-ant-" + "b" * 30 + "'\n"}.items():
            with open(os.path.join(self.proj, rel), "w") as fh:
                fh.write(text)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_preview_flags_secrets_without_touching_the_folder(self):
        pv = gitops.preview(self.proj, os.path.join(self.tmp, "work"))
        self.assertTrue(pv["ok"])
        self.assertTrue(pv["blocked"])
        flagged = {s[0] for s in pv["secrets"]}
        self.assertEqual(flagged, {"keys.txt", "settings.py"})
        self.assertNotIn(".env", pv["files"])              # the default .gitignore keeps it out
        self.assertNotIn("data/big.csv", pv["files"])
        self.assertFalse(os.path.exists(os.path.join(self.proj, ".git")))
        self.assertFalse(os.path.exists(os.path.join(self.proj, ".gitignore")))
        self.assertEqual(os.listdir(os.path.join(self.tmp, "work")), [])    # temp check repo cleaned up

    def test_ignoring_flagged_files_unblocks(self):
        gitops.add_ignores(self.proj, ["keys.txt", "settings.py"])
        pv = gitops.preview(self.proj, os.path.join(self.tmp, "work"))
        self.assertFalse(pv["blocked"])
        self.assertEqual(sorted(pv["files"]), [".gitignore", "main.py"])

    def test_add_ignores_rejects_odd_paths(self):
        self.assertEqual(gitops.add_ignores(self.proj, ["../outside", "a\nb"]), 0)


@unittest.skipUnless(gitops.available(), "git is not installed")
class DemoEndToEnd(unittest.TestCase):
    """Drives every button against the demo workspace (real git, pretend GitHub)."""

    @classmethod
    def setUpClass(cls):
        cls.env = dict(os.environ)
        from projectcenter import demo
        cls.demo = demo
        demo._install()                  # another test class may have put the real GitHub back
        demo.build()
        core.act({"op": "signin_start"})
        time.sleep(3.1)
        assert core.act({"op": "signin_poll"})["state"] == "done"
        time.sleep(0.5)
        core.refresh_repos(wait=True, force=True)
        cls.ids = {p["name"]: p["id"] for p in core.view()["projects"]}

    @classmethod
    def tearDownClass(cls):
        cls.demo.cleanup()
        os.environ.clear()
        os.environ.update(cls.env)
        core.gh = real_github
        core.reset_cache()

    def flags(self, name):
        return {f[0] for p in core.view()["projects"] if p["name"] == name for f in p["flags"]}

    def test_1_initial_states(self):
        self.assertEqual(self.flags("recipe-box"), {"changes"})
        self.assertEqual(self.flags("pixel-platformer"), {"unpushed"})
        self.assertEqual(self.flags("portfolio-site"), {"behind"})
        self.assertEqual(self.flags("budget-cli"), {"nogit"})
        self.assertEqual(self.flags("3d-prints"), set())
        v = core.view()
        self.assertTrue(next(p for p in v["projects"] if p["name"] == "chat-bot")["stale"])
        self.assertEqual({r["full"] for r in v["only_github"]}, {"demo-user/dotfiles", "demo-user/advent-of-code"})

    def test_2_publish_is_blocked_then_works(self):
        pid = self.ids["budget-cli"]
        r = core.act({"op": "publish", "id": pid, "name": "budget-cli", "private": True})
        self.assertFalse(r["ok"])
        self.assertEqual(r["preview"]["secrets"][0][0], "config/api_keys.json")
        core.act({"op": "ignore", "id": pid, "paths": ["config/api_keys.json"]})
        r = core.act({"op": "publish", "id": pid, "name": "budget-cli", "private": False})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.flags("budget-cli"), set())
        rc, out, _ = gitops.run(core.find(pid)["path"], "ls-files")
        self.assertNotIn("config/api_keys.json", out)

    def test_3_publish_rejects_bad_names_and_duplicates(self):
        pid = self.ids["3d-prints"]
        self.assertFalse(core.act({"op": "publish", "id": pid, "name": "bad name!"})["ok"])
        r = core.act({"op": "publish", "id": pid, "name": "dotfiles"})
        self.assertFalse(r["ok"])
        self.assertIn("already have a repo", r["msg"])

    def test_4_commit_push_and_pull(self):
        r = core.act({"op": "commit_push", "id": self.ids["recipe-box"], "message": "Add the scaler"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.flags("recipe-box"), set())
        self.assertTrue(core.act({"op": "commit_push", "id": self.ids["pixel-platformer"]})["ok"])
        self.assertEqual(self.flags("pixel-platformer"), set())
        self.assertTrue(core.act({"op": "pull", "id": self.ids["portfolio-site"]})["ok"])
        self.assertEqual(self.flags("portfolio-site"), set())

    def test_5_tasks_sync_with_issues(self):
        pid = self.ids["recipe-box"]
        core.act({"op": "task_add", "id": pid, "text": "Add photos"})
        r = core.act({"op": "sync_issues", "id": pid})
        self.assertTrue(r["ok"], r)
        tasks = core.find(pid)["tasks"]
        self.assertTrue(all(t.get("issue") for t in tasks if not t["done"]))
        pid = self.ids["weather-dashboard"]
        t = core.find(pid)["tasks"][0]
        core.act({"op": "task_toggle", "id": pid, "task": t["id"]})
        core.act({"op": "sync_issues", "id": pid})
        self.assertEqual(self.demo._issues["demo-user/weather-dashboard"][t["issue"]]["state"], "closed")

    def test_6_clone(self):
        r = core.act({"op": "clone", "repo": "demo-user/advent-of-code"})
        self.assertTrue(r["ok"], r)
        self.assertNotIn("demo-user/advent-of-code", {x["full"] for x in core.view()["only_github"]})
        self.assertFalse(core.act({"op": "clone", "repo": "../../etc"})["ok"])

    def test_7_updates_are_validated(self):
        pid = self.ids["chat-bot"]
        core.act({"op": "update", "id": pid, "fields": {"priority": 9, "status": "archived", "needs_repo": False}})
        p = core.find(pid)
        self.assertEqual((p["priority"], p["status"], p["needs_repo"]), (5, "archived", False))
        self.assertFalse(core.act({"op": "update", "id": pid, "fields": {"status": "deleted"}})["ok"])
        self.assertFalse(core.act({"op": "update", "id": pid, "fields": {"repo": "not a repo"}})["ok"])
        self.assertFalse(core.act({"op": "update", "id": "nope", "fields": {}})["ok"])
        self.assertFalse(core.act({"op": "settings", "roots": ["/definitely/not/here"]})["ok"])


@unittest.skipUnless(gitops.available(), "git is not installed")
class ServerGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        os.environ["PROJECT_CENTER_HOME"] = cls.tmp
        core.gh = real_github
        core.reset_cache()
        from http.server import ThreadingHTTPServer
        from projectcenter import server
        cls.server = server
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        os.environ.pop("PROJECT_CENTER_HOME", None)

    def req(self, method, path, host=None, token=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        if token:
            h["X-PC-Token"] = token
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        return r.status, r.read()

    def test_page_and_state(self):
        st, page = self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(self.server.TOKEN.encode(), page)
        st, body = self.req("GET", "/api/state")
        d = json.loads(body)
        self.assertTrue(d["ok"])
        self.assertTrue(d["needs_setup"])

    def test_other_hosts_are_refused(self):
        self.assertEqual(self.req("GET", "/api/state", host="evil.example")[0], 403)

    def test_actions_need_the_page_token(self):
        st, body = self.req("POST", "/api/action", body={"op": "signout"})
        self.assertEqual(st, 403)
        st, body = self.req("POST", "/api/action", token=self.server.TOKEN, body={"op": "rescan"})
        self.assertTrue(json.loads(body)["ok"])


class TokenStorage(unittest.TestCase):
    def test_token_file_is_private(self):
        tmp = tempfile.mkdtemp()
        os.environ["PROJECT_CENTER_HOME"] = tmp
        try:
            real_github.save_token("gho_test")
            self.assertEqual(real_github.load_token(), "gho_test")
            if os.name != "nt":
                self.assertEqual(os.stat(real_github.token_file()).st_mode & 0o777, 0o600)
            real_github.sign_out()
            self.assertEqual(real_github.load_token(), "")
        finally:
            os.environ.pop("PROJECT_CENTER_HOME", None)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
