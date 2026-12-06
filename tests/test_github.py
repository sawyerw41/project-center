# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""Tests for github.py, run against a small fake GitHub served on 127.0.0.1.

The real HTTP code runs here (sign in, repos, issues, errors and rate limits), but nothing reaches github.com.
"""
import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from projectcenter import config
from projectcenter import github as gh


class FakeGitHub:
    """Remembers what was asked and answers like GitHub does."""

    def __init__(self):
        self.token_replies = []          # replies to /login/oauth/access_token, used in order
        self.repos = {"octo/hello": {"private": False}}
        self.issues = {}                 # number -> {"title", "state"}
        self.fail_next = None            # (status, body, headers) for the next API call
        self.requests = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    @property
    def fake(self) -> FakeGitHub:
        return self.server.fake

    def reply(self, code, body, headers=None):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"):
            return {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        return json.loads(raw or b"{}")

    def route(self, method):
        u = urlparse(self.path)
        body = self.body() if method in ("POST", "PATCH") else None
        self.fake.requests.append((method, u.path, body, self.headers.get("Authorization")))
        if u.path == "/login/device/code":
            if body.get("client_id") != "test-client":
                return self.reply(200, {"error": "incorrect_client_credentials",
                                        "error_description": "The client_id is not valid."})
            return self.reply(200, {"device_code": "dev123", "user_code": "ABCD-1234", "interval": 5,
                                    "verification_uri": "https://github.com/login/device", "expires_in": 900})
        if u.path == "/login/oauth/access_token":
            return self.reply(200, self.fake.token_replies.pop(0))
        if self.headers.get("Authorization") != "Bearer good-token":
            return self.reply(401, {"message": "Bad credentials"})
        if self.fake.fail_next:
            code, b, h = self.fake.fail_next
            self.fake.fail_next = None
            return self.reply(code, b, h)
        if u.path == "/user":
            return self.reply(200, {"login": "octo", "id": 7, "name": None, "avatar_url": "https://a/x",
                                    "html_url": "https://github.com/octo"})
        if u.path == "/user/repos" and method == "GET":
            page = int(parse_qs(u.query).get("page", ["1"])[0])
            if page == 1:
                return self.reply(200, [{"full_name": f"octo/r{i}", "private": True} for i in range(100)])
            return self.reply(200, [{"full_name": n, **v} for n, v in self.fake.repos.items()])
        if u.path == "/user/repos" and method == "POST":
            full = "octo/" + body["name"]
            if full in self.fake.repos:
                return self.reply(422, {"message": "Repository creation failed.",
                                        "errors": [{"message": "name already exists on this account"}]})
            self.fake.repos[full] = {"private": body["private"]}
            return self.reply(201, {"full_name": full})
        parts = u.path.strip("/").split("/")
        if parts[:3] == ["repos", "octo", "hello"] and parts[3:4] == ["issues"]:
            if len(parts) == 4 and method == "GET":
                items = [{"number": n, "title": i["title"], "state": i["state"]}
                         for n, i in self.fake.issues.items() if i["state"] == "open"]
                return self.reply(200, items + [{"number": 99, "title": "A pull request", "pull_request": {}}])
            if len(parts) == 4 and method == "POST":
                n = max(self.fake.issues, default=0) + 1
                self.fake.issues[n] = {"title": body["title"], "state": "open"}
                return self.reply(201, {"number": n})
            n = int(parts[4])
            if n not in self.fake.issues:
                return self.reply(404, {"message": "Not Found"})
            if method == "PATCH":
                self.fake.issues[n].update({k: v for k, v in body.items() if k in ("title", "state")})
            return self.reply(200, {"number": n, **self.fake.issues[n]})
        return self.reply(404, {"message": "Not Found"})

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_PATCH(self):
        self.route("PATCH")


class GitHubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        self.fake = self.httpd.fake = FakeGitHub()
        self.tmp = tempfile.mkdtemp()
        self.old_env = dict(os.environ)
        os.environ["PROJECT_CENTER_HOME"] = self.tmp
        os.environ["PROJECT_CENTER_CLIENT_ID"] = "test-client"
        config.save_settings({"github_api": self.base, "github_web": self.base})
        gh.sign_out()

    def tearDown(self):
        gh.sign_out()
        os.environ.clear()
        os.environ.update(self.old_env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sign_in(self):
        gh.save_token("good-token")

    # ---- signing in
    def test_sign_in_flow(self):
        start = gh.start_sign_in()
        self.assertEqual(start["user_code"], "ABCD-1234")
        self.fake.token_replies = [{"error": "authorization_pending"}, {"error": "slow_down", "interval": 10},
                                   {"access_token": "good-token"}]
        self.assertEqual(gh.poll_sign_in()["state"], "pending")
        self.assertEqual(gh.poll_sign_in()["state"], "pending")      # too soon: GitHub isn't asked again
        self.assertEqual(len(self.fake.token_replies), 2)
        gh._flow["next_poll"] = 0
        self.assertEqual(gh.poll_sign_in()["state"], "pending")      # slow_down
        self.assertEqual(gh._flow["interval"], 10)
        gh._flow["next_poll"] = 0
        done = gh.poll_sign_in()
        self.assertEqual(done["state"], "done")
        self.assertEqual(done["user"]["login"], "octo")
        self.assertEqual(done["user"]["name"], "octo")                # no display name falls back to the login
        self.assertEqual(gh.load_token(), "good-token")
        self.assertEqual(gh.poll_sign_in()["state"], "none")

    def test_sign_in_answers(self):
        for reply, state in (({"error": "access_denied"}, "denied"), ({"error": "expired_token"}, "expired"),
                             ({"error": "unsupported_grant_type", "error_description": "Nope"}, "error")):
            gh.start_sign_in()
            self.fake.token_replies = [reply]
            self.assertEqual(gh.poll_sign_in()["state"], state)

    def test_sign_in_code_expires(self):
        gh.start_sign_in()
        gh._flow["expires"] = 0
        self.assertEqual(gh.poll_sign_in()["state"], "expired")

    def test_sign_in_needs_a_client_id(self):
        os.environ["PROJECT_CENTER_CLIENT_ID"] = ""
        with mock.patch.object(config, "GITHUB_CLIENT_ID", ""), self.assertRaises(gh.GitHubError) as e:
            gh.start_sign_in()
        self.assertIn("isn't set up", str(e.exception))
        os.environ["PROJECT_CENTER_CLIENT_ID"] = "wrong"
        with self.assertRaises(gh.GitHubError) as e:
            gh.start_sign_in()
        self.assertIn("not valid", str(e.exception))

    # ---- the signed-in account
    def test_user_is_cached_and_cleared_on_bad_token(self):
        self.assertIsNone(gh.user())                                  # not signed in
        self.sign_in()
        self.assertEqual(gh.user()["login"], "octo")
        n = len(self.fake.requests)
        gh.user()
        self.assertEqual(len(self.fake.requests), n)                  # served from the cache
        gh.save_token("revoked-token")
        self.assertIsNone(gh.user(force=True))

    def test_user_stays_shown_when_offline(self):
        self.sign_in()
        gh.user()
        config.save_settings({"github_api": "http://127.0.0.1:9"})   # nothing listens there
        self.assertEqual(gh.user(force=True)["login"], "octo")

    def test_api_needs_sign_in(self):
        with self.assertRaises(gh.GitHubError) as e:
            gh.api("GET", "/user")
        self.assertEqual(e.exception.code, 401)

    # ---- errors
    def test_rate_limit_wait_is_read(self):
        self.sign_in()
        self.fake.fail_next = (403, {"message": "API rate limit exceeded"}, {"Retry-After": "42"})
        with self.assertRaises(gh.GitHubError) as e:
            gh.api("GET", "/user")
        self.assertEqual((e.exception.code, e.exception.wait), (403, 42.0))
        self.fake.fail_next = (403, {"message": "limit"}, {"X-RateLimit-Remaining": "0",
                                                          "X-RateLimit-Reset": "9999999999"})
        with self.assertRaises(gh.GitHubError) as e:
            gh.api("GET", "/user")
        self.assertGreater(e.exception.wait, 1000)

    def test_unreadable_error_body(self):
        self.sign_in()
        self.fake.fail_next = (500, "not json at all", {"Retry-After": "soon"})
        with self.assertRaises(gh.GitHubError) as e:
            gh.api("GET", "/user")
        self.assertEqual(e.exception.code, 500)

    def test_cannot_reach_github(self):
        self.sign_in()
        config.save_settings({"github_api": "http://127.0.0.1:9"})
        with self.assertRaises(gh.GitHubError) as e:
            gh.api("GET", "/user")
        self.assertIn("Couldn't reach GitHub", str(e.exception))

    # ---- repos
    def test_list_repos_reads_every_page(self):
        self.sign_in()
        repos = gh.list_repos()
        self.assertEqual(len(repos), 101)
        self.assertEqual(repos[-1]["full"], "octo/hello")

    def test_create_repo(self):
        self.sign_in()
        gh.create_repo("new-one", private=True, description="x" * 500)
        self.assertEqual(len(self.fake.requests[-1][2]["description"]), 300)
        with self.assertRaises(gh.GitHubError) as e:
            gh.create_repo("hello", private=False)
        self.assertEqual(e.exception.code, 422)
        self.assertIn("already exists", str(e.exception))

    # ---- tasks and issues
    def test_sync_tasks_both_ways(self):
        self.sign_in()
        self.fake.issues = {1: {"title": "Old title", "state": "open"}, 2: {"title": "Made on GitHub", "state": "open"},
                            3: {"title": "Deleted here", "state": "open"}, 4: {"title": "Edited here", "state": "open"}}
        tasks = [
            {"id": "a", "text": "Brand new", "done": False},
            {"id": "b", "text": "Done before syncing", "done": True},
            {"id": "c", "text": "Stale title", "done": False, "issue": 1},
            {"id": "d", "text": "Edited here, now done", "done": True, "issue": 4, "dirty": True},
            {"id": "e", "text": "Issue was deleted", "done": False, "issue": 50},
        ]
        tasks, msg = gh.sync_tasks("octo/hello", tasks, [3, 77], "Hello")
        by = {t["id"]: t for t in tasks}
        self.assertEqual(by["a"]["issue"], 5)                                    # new task became an issue
        self.assertNotIn("issue", by["b"])                                       # finished tasks aren't uploaded
        self.assertEqual(by["c"]["text"], "Old title")                           # GitHub's title came down
        self.assertEqual(self.fake.issues[4], {"title": "Edited here, now done", "state": "closed"})
        self.assertNotIn("issue", by["e"])                                       # deleted issue is unlinked
        self.assertEqual(self.fake.issues[3]["state"], "closed")                 # deleted task closed its issue
        self.assertIn("Made on GitHub", [t["text"] for t in tasks])              # new issue came in
        self.assertNotIn("A pull request", [t["text"] for t in tasks])           # pull requests are skipped
        self.assertIn("1 created", msg)

    def test_sync_tasks_passes_on_real_errors(self):
        self.sign_in()
        self.fake.fail_next = (500, {"message": "boom"}, {})
        with self.assertRaises(gh.GitHubError):
            gh.sync_tasks("octo/hello", [], [3], "Hello")
        self.fake.issues = {1: {"title": "x", "state": "open"}}
        self.fake.fail_next = (500, {"message": "boom"}, {})
        with self.assertRaises(gh.GitHubError):
            gh.sync_tasks("octo/hello", [{"id": "a", "text": "x", "done": False, "issue": 1}], [], "Hello")


if __name__ == "__main__":
    unittest.main()
