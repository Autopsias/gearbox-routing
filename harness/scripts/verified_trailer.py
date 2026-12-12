#!/usr/bin/env python3
"""verified_trailer.py - stamp a commit with how it was verified, and list the unverified ones.

  verified_trailer.py --classes tests,review          print `Verified: tests, review`
  verified_trailer.py --transcript PATH|auto          classify the session transcript first
  ... --filter                                        read a message on stdin, print it with the line
  verified_trailer.py --list-none --since 2026-11-01  commits stamped `Verified: none`

The value comes from the transcript classifier in commit_verification_count.py (locked), never
from what the session says about itself. No readable transcript means `none`.
The line goes in through `git interpret-trailers`, so it joins the final trailer block.
A repo that takes no trailer (the public export: harness/SYNCED-FROM exists) is refused, exit 3.
shortcut: `auto` picks the newest transcript of this cwd's project, upgrade if two sessions share a cwd.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import commit_verification_count as cvc  # noqa: E402

ORDER = ("tests", "run", "review")


def trailer_line(classes):
    got = [c for c in ORDER if c in classes]
    return "Verified: " + (", ".join(got) if got else "none")


def stamp(message, classes):
    """Message with the Verified line added to its final trailer block."""
    r = subprocess.run(["git", "interpret-trailers", "--trailer", trailer_line(classes)],
                       input=message, capture_output=True, text=True, check=True)
    return r.stdout


def transcript_classes(path):
    """The class the NEXT commit would get: events since the last edit, as the counter sees them."""
    st = {"events": [], "seen_edit": False, "last_edit": None, "pending": {}, "seen_ids": set()}
    out = {"commits": [], "scripted": []}
    try:
        with open(path, "rb") as fh:
            for line in fh:
                if b"tool_use" in line or b"tool_result" in line or b"command-name" in line:
                    try:
                        cvc._on_line(json.loads(line), st, out)
                    except ValueError:
                        continue
    except OSError:
        return []
    c = cvc._commit_class("git commit", st["events"], st["seen_edit"])
    return [c] if c in ORDER else []


def auto_transcript():
    # Claude Code names the folder by turning every non-alphanumeric character of the cwd into "-"
    proj = Path.home() / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
    files = sorted(proj.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    return str(files[-1]) if files else None


def refused_here():
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip()
    return bool(top) and (Path(top) / "harness/SYNCED-FROM").exists()


def list_none(since):
    base = ["git", "log", "--since", since]
    shas = {}
    r = subprocess.run(base + ["--format=%H %(trailers:key=Verified,valueonly,separator=%x2C)"],
                       capture_output=True, text=True, check=True)
    for ln in r.stdout.splitlines():
        sha, _, val = ln.partition(" ")
        if val.strip() == "none":
            shas[sha] = 1
    # a squash commit keeps branch messages in its body, where the trailer parser does not look
    r = subprocess.run(base + ["--grep=^Verified: none$", "--format=%H"], capture_output=True, text=True, check=True)
    shas.update({s: 1 for s in r.stdout.split()})
    for sha in shas:
        print(subprocess.run(["git", "log", "-1", "--format=%h %cs %s", sha], capture_output=True, text=True).stdout.strip())
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--classes", default="")
    ap.add_argument("--transcript")
    ap.add_argument("--filter", action="store_true")
    ap.add_argument("--list-none", action="store_true")
    ap.add_argument("--since", default="30 days ago")
    a = ap.parse_args(argv)
    if a.list_none:
        return list_none(a.since)
    msg = sys.stdin.read() if a.filter else None
    if refused_here():
        sys.stderr.write("verified_trailer: this repo takes no trailer (public export); not stamped\n")
        if msg is not None:
            sys.stdout.write(msg)
        return 3
    classes = [c for c in a.classes.split(",") if c]
    if a.transcript:
        path = auto_transcript() if a.transcript == "auto" else a.transcript
        classes = transcript_classes(path) if path else []
    if msg is None:
        print(trailer_line(classes))
    else:
        sys.stdout.write(stamp(msg, classes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
