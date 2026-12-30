#!/usr/bin/env python3
"""How long sessions wait for tests that they start on this Mac, per repository. Read-only.

    local_tests.py [--days 14]

Reads the Claude session records under ~/.claude/projects: each Bash call that starts a test runner, from the call to its
result (a background call: to its end notice). `aws` counts the runs that govrun sent to AWS. Not included: Codex and
Antigravity sessions, plan checks (skills/plan-execute/scripts/gate_durations.py), and the test runs of benchmarks.
Baseline 2026-12-11 to 12-25: 172 runs over 5 minutes used 33.6 of 64.5 hours; 2 of them went to AWS.
"""
import argparse
import collections
import json
import os
import re
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path.home() / ".claude" / "projects"
LONG_S = 300
RUNNER = re.compile(r"(?:^|[\s/;&|(])(?:pytest(?:-m)?|vitest|jest|playwright test|ci-check|run_uat\.py"
                    r"|(?:npm|pnpm|yarn|bun)(?: run)? test\S*|make (?:-\S+ )*(?:test|check|verify)\S*)(?=[\s;)&|]|$)")
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?.*?\n\1\b", re.S)
QUIET = re.compile(r"^\s*(?:git (?:grep|log|show|diff)|grep|command grep|rg|cat|sed|ls|gh|ps|pgrep|pkill|which|echo|find) ")
BENCH = re.compile(r"h2h-cwd|scratch-20|private-var-folders")


def is_test(command: str) -> bool:
    """True when a line of the command starts a test runner; a file name in a search or in a here-document does not count."""
    lines = HEREDOC.sub("", command).split("\n")
    return any(RUNNER.search(part) and not QUIET.match(part) for line in lines for part in re.split(r"&&|;", line))


def repo_of(cwd: str) -> str:
    for p in (r"orca/workspaces/([^/]+)", r"/(?:code|projects|src)/([^/]+)", r"/Users/[^/]+/([^/]+)"):
        if m := re.search(p, cwd or ""):
            return m[1]
    return "other"


def _seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def runs_in(path: str, since: float = 0.0) -> list[tuple[str, float, bool]]:
    """(repository, seconds, went to AWS) of each test run in one session record."""
    out: list[tuple[str, float, bool]] = []
    open_calls: dict[str, tuple[str, float]] = {}
    with open(path, "rb") as f:
        for raw in f:
            if b'"tool_use"' not in raw and not open_calls:
                continue
            try:
                line = raw.decode("utf-8")
                rec = json.loads(line)
                now = _seconds(rec["timestamp"])
            except (ValueError, KeyError, TypeError, AttributeError):  # a damaged line is skipped, never repaired
                continue
            for uid in re.findall(r"<tool-use-id>(\w+)</tool-use-id>", line):
                if uid in open_calls:
                    repo, start = open_calls.pop(uid)
                    out.append((repo, now - start, "overflow to AWS" in line))
            content = (rec.get("message") or {}).get("content")
            for x in content if isinstance(content, list) else []:
                if x.get("type") == "tool_use" and x.get("name") == "Bash" and now >= since and is_test(str((x.get("input") or {}).get("command"))):
                    open_calls[x["id"]] = (repo_of(rec.get("cwd") or ""), now)
                elif x.get("type") == "tool_result" and x.get("tool_use_id") in open_calls:
                    text = json.dumps(x.get("content"))
                    if "running in background" not in text:
                        repo, start = open_calls.pop(x["tool_use_id"])
                        out.append((repo, now - start, "overflow to AWS" in text))
    return out


def records(since: float) -> list[str]:
    """Session records changed since then: the folders of ROOT and their subagent folders, no deeper walk of the disk."""
    found = []
    for top in os.scandir(ROOT):
        if top.is_dir() and not BENCH.search(top.name):
            for d, _, files in os.walk(top.path):
                found += [p for f in files if f.endswith(".jsonl") and os.stat(p := os.path.join(d, f)).st_mtime >= since]
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--days", type=float, default=14, help="how many days back (default 14)")
    since = time.time() - ap.parse_args().days * 86400
    by_repo: dict[str, list[tuple[float, bool]]] = collections.defaultdict(list)
    with ProcessPoolExecutor(6) as pool:
        for runs in pool.map(runs_in, records(since), [since] * 10**6, chunksize=16):
            for repo, seconds, aws in runs:
                by_repo[repo].append((seconds, aws))
    print(f"{'repository':20} {'runs':>6} {'hours':>6} {'over 5 min':>11} {'their hours':>12} {'aws':>5}")
    rows = sorted(by_repo.items(), key=lambda kv: -sum(s for s, _ in kv[1]))
    for repo, runs in [*rows, ("all", [r for _, v in rows for r in v])]:
        long_runs = [s for s, _ in runs if s > LONG_S]
        print(f"{repo[:20]:20} {len(runs):6} {sum(s for s, _ in runs) / 3600:6.1f} {len(long_runs):11} {sum(long_runs) / 3600:12.1f}"
              f" {sum(a for _, a in runs):5}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
