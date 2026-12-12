"""Update the routing framework in existing Gearbox installations."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CONSENT = "--i-understand-this-mutates-live-home"
CLIENTS = {".claude": "claude", ".claude-glm": "claude", ".codex": "codex",
           ".gemini/config": "antigravity"}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def refresh():
    if git("branch", "--show-current") != "master" or git("status", "--porcelain"):
        sys.exit("Update requires a clean master checkout. Use --offline to install from this copy.")
    git("fetch", "origin", "master")
    target = git("rev-parse", "origin/master")
    if target != git("rev-parse", "HEAD"):
        git("merge-base", "--is-ancestor", "HEAD", target)
        git("merge", "--ff-only", target)
        os.execv(sys.executable, [sys.executable, *sys.argv, "--offline"])


def installed():
    home = Path.home().resolve()
    for name, platform in CLIENTS.items():
        dest = home / name
        ledger = dest / "claude/.gearbox-install-ledger"
        if not ledger.is_file():
            continue
        policy = dest / "claude/model-routing.yaml"
        if ledger.resolve() != ledger or policy.resolve() != policy:
            sys.exit(f"Refusing a linked installation at {dest}")
        entries = [line.split("\t") for line in ledger.read_text().splitlines()]
        if not any(row[:2] in (["created", "claude/model-routing.yaml"],
                               ["backup", "claude/model-routing.yaml"]) for row in entries):
            sys.exit(f"No policy record in {ledger}")
        providers = re.findall(r"^active_provider:[ \t]+([\w-]+)[ \t]*(?:#.*)?$", policy.read_text(), re.M)
        if len(providers) != 1:
            sys.exit(f"Expected one active provider in {policy}")
        print(f"{dest} ({platform}, {providers[0]})", flush=True)
        yield ["bash", ROOT / "install.sh", "--target-home", dest, "--platform", platform,
               "--profile", policy, "--provider", providers[0], CONSENT]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="update the listed installations")
    parser.add_argument(CONSENT, dest="consent", action="store_true")
    parser.add_argument("--offline", action="store_true", help="use this checkout without fetching")
    args = parser.parse_args()
    if args.apply and not args.consent:
        parser.error(f"--apply requires {CONSENT}")
    jobs = list(installed())
    if not jobs:
        print("No installed Gearbox routing profiles found.")
    elif args.apply:
        if not args.offline:
            refresh()
        for job in jobs:
            subprocess.run(job, check=True, cwd=ROOT)
    else:
        print(f"Preview only. To update, add --apply {CONSENT}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
