"""Open a plan in the Orca workspace that owns the conversation."""
import argparse
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from urllib.parse import urldefrag


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"))
import safe_json as sj  # noqa: E402


def orca(*args):
    default = "orca-dev" if os.getenv("ORCA_DEV_REPO_ROOT") else "orca-ide" if sys.platform == "linux" else "orca"
    cli = os.getenv("ORCA_CLI_COMMAND") or default
    raw = subprocess.check_output([cli, *args, "--json"], text=True, timeout=30)
    reply = sj.load_dict(raw)
    if not reply or reply.get("ok") is not True or not isinstance(reply.get("result"), dict):
        raise RuntimeError((reply or {}).get("error") or "Invalid Orca response")
    return reply["result"]


def open_plan(page, worktree, focus):
    url = page.absolute().as_uri()
    handle = os.getenv("ORCA_TERMINAL_HANDLE")
    if handle and not worktree:
        target = orca("terminal", "show", "--terminal", handle)["terminal"]["worktreeId"]
    else:
        target = orca("worktree", "show", "--worktree", worktree or "current")["worktree"]["id"]
    if not target:
        raise RuntimeError("Orca did not identify a workspace")
    scope = ("--worktree", "id:" + target)
    flags = ("--focus",) if focus else ()

    def matches():
        tabs = orca("tab", "list", *scope)["tabs"]
        if any(t["worktreeId"] != target for t in tabs):
            raise RuntimeError("Orca returned a tab from another workspace")
        return [t for t in tabs if urldefrag(t["url"] or "").url == url]

    existing = matches()
    if existing:
        tab_id = existing[0]["browserPageId"]
        orca("tab", "switch", *scope, "--page", tab_id, *flags)
    else:
        tab_id = orca("tab", "create", *scope, "--url", url, *flags)["browserPageId"]
    for attempt in range(6):
        if attempt:
            time.sleep(0.3)
        for tab in matches():
            if tab["browserPageId"] == tab_id and tab["loaded"] and not tab.get("loadError"):
                return tab
    raise RuntimeError("Could not verify the plan tab in the selected workspace")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("page", type=Path)
    parser.add_argument("--worktree", help="Explicit Orca workspace selector")
    parser.add_argument("--focus", action="store_true", help="Show the plan tab in the selected workspace")
    args = parser.parse_args()
    if not args.page.is_file():
        parser.error(f"Missing plan: {args.page}")
    try:
        tab = open_plan(args.page, args.worktree, args.focus)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Orca could not confirm the plan: {exc}")
    print(f"{tab['title']} | {tab['worktreeId']} | {tab['url']}")
    print(f"Plan directory: {shlex.quote(str(args.page.absolute().parent))}")


if __name__ == "__main__":
    main()
