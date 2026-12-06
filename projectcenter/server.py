# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""A small web server that only listens on this computer (127.0.0.1) and serves the one-page app."""
from __future__ import annotations

import json
import os
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, core

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html")
TOKEN = secrets.token_urlsafe(24)       # new on every launch, and only the page served here knows it


class Handler(BaseHTTPRequestHandler):
    server_version = f"ProjectCenter/{__version__}"

    def log_message(self, fmt, *args):          # no request log, so there's no log file to clean up
        pass

    def host_ok(self) -> bool:
        """Refuse requests addressed to any other host name (stops DNS-rebinding tricks from websites)."""
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' https://avatars.githubusercontent.com data:; "
                             "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                             "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.host_ok():
            return self.send(403, b'{"ok":false}')
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            try:
                with open(PAGE, encoding="utf-8") as fh:
                    page = fh.read().replace("__TOKEN__", TOKEN)
            except OSError:
                page = "<p>The page file is missing. Reinstall Project Center.</p>"
            return self.send(200, page.encode(), "text/html; charset=utf-8")
        if path == "/api/state":
            core.refresh_repos()                # at most every 5 minutes on its own
            try:
                out = core.view()
            except Exception as e:              # show the problem on the page rather than a blank screen
                out = {"ok": False, "msg": f"{type(e).__name__}: {e}"}
            return self.send(200, json.dumps(out).encode())
        self.send(404, b'{"ok":false,"msg":"Not found"}')

    def do_POST(self):
        if not self.host_ok() or self.headers.get("X-PC-Token") != TOKEN:
            return self.send(403, b'{"ok":false,"msg":"Reload the page."}')
        if self.path.split("?")[0] != "/api/action":
            return self.send(404, b'{"ok":false,"msg":"Not found"}')
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 65536)
            body = json.loads(self.rfile.read(n) or b"{}")
            out = core.act(body if isinstance(body, dict) else {})
        except Exception as e:
            out = {"ok": False, "msg": str(e) or type(e).__name__}
        self.send(200, json.dumps(out).encode())


class LocalServer(ThreadingHTTPServer):
    # Windows would let a second copy share the port and quietly take its traffic, so don't allow that there.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def serve(port: int = 8765, open_browser: bool = True) -> None:
    try:
        httpd = LocalServer(("127.0.0.1", port), Handler)
    except OSError:
        httpd = LocalServer(("127.0.0.1", 0), Handler)       # the port is taken, so use any free one
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    core.rescan()
    core.refresh_repos(force=True)
    print(f"Project Center is running at {url}  (press Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
