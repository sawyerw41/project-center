# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Sawyer Wright
"""Put your GitHub OAuth app's Client ID into projectcenter/config.py, so "Sign in with GitHub" works.

Run it with "Set GitHub Client ID.bat", or:  python tools/set_client_id.py [client-id]
The Client ID isn't a secret (GitHub shows it to everyone who signs in), so it's meant to be committed.
"""
import os
import re
import sys

CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "projectcenter", "config.py")
LINE = re.compile(r'^GITHUB_CLIENT_ID = ".*"$', re.M)


def check(cid: str) -> str:
    """Returns a problem to show, or "" if the ID looks right."""
    if not cid:
        return "Nothing was pasted."
    if re.fullmatch(r"[0-9a-f]{40}", cid):
        return ("That looks like the client SECRET (40 letters and numbers), not the Client ID. "
                "Device flow doesn't need a secret, so don't save it anywhere. Copy the Client ID instead.")
    if not re.fullmatch(r"[A-Za-z0-9.]{10,40}", cid):
        return "That doesn't look like a GitHub Client ID. It's a short code like Ov23liABCDEF12345678."
    return ""


def save(cid: str, path: str = CONFIG) -> None:
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if not LINE.search(text):
        raise SystemExit("Couldn't find the GITHUB_CLIENT_ID line in projectcenter/config.py.")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(LINE.sub(f'GITHUB_CLIENT_ID = "{cid}"', text, count=1))


def main(argv) -> int:
    cid = (argv[0] if argv else input("Paste the Client ID and press Enter: ")).strip().strip('"')
    problem = check(cid)
    if problem:
        print(problem)
        return 1
    save(cid)
    print(f"Saved. Sign in with GitHub now uses Client ID {cid}.")
    print("Restart Project Center if it's running.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
