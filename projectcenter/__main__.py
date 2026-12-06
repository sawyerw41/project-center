# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""Start Project Center:  python -m projectcenter  [--demo] [--port 8765] [--no-browser]"""
from __future__ import annotations

import argparse
import sys

from . import __version__, gitops


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="project-center", description="See every project on your computer, and how it "
                                                                     "lines up with GitHub, in one place.")
    ap.add_argument("--demo", action="store_true", help="try it with made-up projects and a pretend GitHub")
    ap.add_argument("--port", type=int, default=8765, help="port to listen on (default 8765)")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    ap.add_argument("--version", action="version", version=f"Project Center {__version__}")
    a = ap.parse_args(argv)
    if not gitops.available():
        print("Warning: git isn't installed, so only folder info will show. Get it from https://git-scm.com")
        if a.demo:
            print("Demo mode needs git.")
            return 1
    from . import server
    if a.demo:
        from . import demo
        print("Building the demo workspace...")
        demo.build()
        try:
            server.serve(a.port, not a.no_browser)
        finally:
            demo.cleanup()
    else:
        server.serve(a.port, not a.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
