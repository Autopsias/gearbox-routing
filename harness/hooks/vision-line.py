#!/usr/bin/env python3
"""SessionStart: one VISION line for the project this session opens in.

A vision for each project does not come by itself: something has to ask for it. This
line reads local git only (scripts/fleet/collect_vision.py), never the fleet
snapshot, and speaks in the session the owner is in:

- no vision     -> say so and offer /spec-builder to write it;
- vision behind -> say so and offer /spec-builder to update it;
- current, or not the owner's project -> silent;
- a project the owner turned off (a line in ~/.gearbox-state/vision-off.txt) -> silent;
- an automated session -> silent. `claude -p` and SDK runs (plan workers) set
  CLAUDE_CODE_ENTRYPOINT to `sdk-cli` (probed: the line reached a
  `claude -p` run in example-project); no one there can answer, so only `cli` speaks.
  shortcut: an interactive session that no person watches (an Orca worker) is
  also `cli` and still gets the line; add a check if those reports fill with it.

The owner's projects: a repo in scripts/fleet/fleet.config.json, or one whose
origin belongs to the same GitHub account as ~/.claude's origin. A client repo
is never the owner's to give a vision. A worktree counts as its main repo.
Never exits non-zero; a check that cannot finish says so in one line.
"""

import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

FLEET = Path(__file__).resolve().parent.parent / "scripts" / "fleet"
sys.path.insert(0, str(FLEET))
BUDGET_S = int(os.environ.get("VISION_LINE_BUDGET_S") or 4)  # the settings entry gives the hook 5 s; tests raise it so load cannot trip it
OWNER = re.compile(r"github\.com[:/]([^/]+)/")


def git(args, cwd):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                       env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    return r.stdout.strip() if r.returncode == 0 else ""


def main_repo(cwd):
    """The main checkout of the repo `cwd` is in (a worktree's parent), or None."""
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd)
    return Path(common).parent if common else None


def is_owners(repo):
    config = FLEET / "fleet.config.json"
    fleet = json.loads(config.read_text()).get("repos", []) if config.exists() else []  # decode-ok: main() reports any failure in one line
    if any(Path(r.get("path", "")).expanduser() == repo for r in fleet):
        return True
    mine = OWNER.search(git(["remote", "get-url", "origin"], Path.home() / ".claude"))
    theirs = OWNER.search(git(["remote", "get-url", "origin"], repo))
    return bool(mine and theirs and mine.group(1).lower() == theirs.group(1).lower())


def line(cwd):
    repo = main_repo(cwd)
    if repo is None or not is_owners(repo):
        return None
    import collect_vision as cv
    st = cv.status(repo)
    # Never a command for him: the turn-end guard then asks the session to run it.
    off = (' Tell him that he can say "stop the vision reminder"; never hand him a command for it. '
           f"Only after he says so, run: {cv.off_command(repo)}")
    if st == ("none",):
        return (f"VISION: {repo.name} has no vision yet. Tell the owner in your first reply, and "
                f"offer /spec-builder to write it with him, one question at a time.{off}")
    if st:
        return (f"VISION: {cv.behind_text(repo.name, *st[1:])}. Tell the owner in your first "
                f"reply, and offer /spec-builder to update it (he takes or drops each change).{off}")
    return None


def main():
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "cli":
        return 0
    try:
        cwd = json.loads(sys.stdin.read() or "{}").get("cwd") or os.getcwd()
    except ValueError:
        cwd = os.getcwd()
    signal.signal(signal.SIGALRM, lambda *_: (print(
        f"VISION: the vision check took over {BUDGET_S} s and was skipped."), sys.exit(0)))
    signal.alarm(BUDGET_S)
    try:
        out = line(cwd)
    except Exception as e:  # noqa: BLE001 — say it failed, never block the session
        out = f"VISION: the vision check failed ({type(e).__name__}: {e})."
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
