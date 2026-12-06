# Project Center

See every project on your computer, and how each one lines up with GitHub, in one place.

![All projects, each with a line from this computer to GitHub showing what isn't in sync](docs/projects.png)

If you start a lot of projects, some of them end up with work that never reaches GitHub: changes nobody
committed, commits nobody pushed, or folders that were never published. Project Center scans your projects
folders, shows the gap for each one, and lets you close it with one button, after checking that no passwords
or keys are about to be uploaded.

- **The sync line.** Each project shows a line from *this computer* to *GitHub*, marked with uncommitted
  changes (amber), commits not pushed yet (violet), commits on GitHub you don't have (teal), or a dashed end
  when the project isn't on GitHub at all.
- **Commit & push, Pull, Publish, Clone.** Publish creates the repo in your account (private or public) and
  uploads the folder. "On GitHub, not on this computer" lists repos you don't have locally, ready to clone.
- **A safety check before every upload.** Every file is checked for things that look like secrets (`.env`
  files, key files, tokens from GitHub, OpenAI, Anthropic, AWS, Google, Slack, Stripe, Discord and private keys)
  and for files too big for GitHub. Anything flagged stops the upload until you move it into `.gitignore`,
  which takes one click. New repos get a sensible `.gitignore` automatically.
- **Your own notes on each project.** Priority 1 to 5, a type, a status (active, paused, shipped, archived),
  the next move, notes, and a task list that syncs both ways with the repo's GitHub issues.
- **Filters that answer real questions.** Needs attention, Not on GitHub, Gone quiet (untouched for 30 days),
  and a search box.
- **Dark by default.** A Light button in the header switches themes, and the choice is remembered.

![The safety check stopping a publish because a file looks like it holds a key](docs/safety-check.png)

## Try it

You need [Python 3.10 or newer](https://www.python.org/downloads/) and [git](https://git-scm.com/downloads).
There are no other dependencies.

```
git clone https://github.com/sawyerw41/project-center.git
cd project-center
python -m projectcenter --demo
```

On Windows you can double-click **Try the demo.bat** instead.

Demo mode builds seven made-up projects in a temporary folder, each in a different state, along with a
pretend GitHub account. Every button works and nothing leaves your computer. The demo is deleted when you stop it.

## Use it on your own projects

```
python -m projectcenter
```

Or double-click **Project Center.bat**, or install it as a command:

```
pip install .
project-center
```

It opens in your browser. On first run you choose the folders where you keep projects (each folder inside
them becomes a project) and sign in with GitHub. Press Ctrl+C in the window to stop it.

## Set up Sign in with GitHub

Sign in uses GitHub's [device flow](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps#device-flow):
the app shows a short code, you enter it on github.com, and you're signed in. You never paste a token.
It needs a GitHub OAuth app, registered once by whoever distributes the copy:

1. Go to **GitHub > Settings > Developer settings > OAuth Apps > New OAuth App**
   ([direct link](https://github.com/settings/applications/new)).
2. Fill in any name and homepage URL. For **Authorization callback URL** enter `http://127.0.0.1`.
   Device flow doesn't use it, but the form requires one.
3. Register the app, then tick **Enable Device Flow** and save.
4. Copy the **Client ID**, double-click **Set GitHub Client ID.bat** and paste it in. That saves it to
   `GITHUB_CLIENT_ID` in `projectcenter/config.py` (or run `python tools/set_client_id.py`).
   You can also set the `PROJECT_CENTER_CLIENT_ID` environment variable instead.

The client ID isn't a secret, because GitHub shows it to everyone who signs in, so it's safe to commit.
Don't create or commit a client *secret*, because device flow doesn't need one.

Project Center asks for the `repo` and `workflow` scopes. They let it create repos, push (including GitHub
Actions files in `.github/workflows`), and read and write issues, including in private repos. You can revoke access at any time under
**GitHub > Settings > Applications > Authorized OAuth Apps**.

## Where your data lives

Nothing is sent anywhere except GitHub. Project Center keeps its own small folder:

| System  | Folder                                    |
|---------|-------------------------------------------|
| Windows | `%APPDATA%\ProjectCenter`                 |
| macOS   | `~/Library/Application Support/ProjectCenter` |
| Linux   | `~/.config/project-center`                |

It holds `settings.json` (your folders), `projects.json` (priorities, notes and tasks), `scan.json` (the last
scan, replaced each time) and `github_token` (your sign-in, readable only by your user account). There are
no log files and nothing grows over time. The safety check's temporary files are deleted right after each check.

The token is handed to git one command at a time through environment variables. It is never written into a
repo's remote URL or `.git/config`, so it can't end up in a commit.

The app's web page is only reachable from this computer (`127.0.0.1`). It refuses requests sent under any other
host name, and every button needs a key that changes each time the app starts.

## How it's built

Plain Python standard library plus git. There's no framework and nothing to install.

```
projectcenter/
  __main__.py   command line: --demo, --port, --no-browser
  server.py     local web server (127.0.0.1 only)
  core.py       the project list and every button's action
  gitops.py     scanning, the safety check, commit/push/pull/clone
  github.py     device-flow sign in, repos and issues
  config.py     settings and where files are kept
  demo.py       made-up workspace and a pretend GitHub backed by local bare repos
  static/index.html   the whole interface, one file, no build step
tests/          python -m unittest discover tests
```

The tests drive every button against the demo workspace with real git, and test the GitHub code against a
small fake GitHub on 127.0.0.1, so they never need the internet. They cover 98% of the code, and GitHub
Actions runs them on Windows, macOS and Linux on every push and fails the run if coverage drops below 80%:

```
python -m pip install coverage
python -m coverage run --source=projectcenter -m unittest discover tests
python -m coverage report -m
```

## Ideas for later

- Auto-save: commit and push quiet projects on a timer.
- Publish all: put every unpublished project on GitHub in one go, respecting GitHub's rate limits.
- Archive to GitHub: free up disk space by keeping a finished project only on GitHub.

## License

Copyright (c) 2026 Sawyer Wright. Released under the MIT License, see [LICENSE](LICENSE).
