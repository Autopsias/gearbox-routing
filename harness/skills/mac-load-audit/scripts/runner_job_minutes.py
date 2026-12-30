#!/usr/bin/env python3
"""Job-minutes that self-hosted GitHub Actions runners spent on this Mac. Read-only.

It reads each runner's own job logs (`_diag/Worker_*`): one file per job, and the
job ran from the file's birth time to its last write.

    runner_job_minutes.py          # last 2 days
    runner_job_minutes.py 7        # last 7 days
"""
from __future__ import annotations

import collections
import json
import re
import sys
import time
from pathlib import Path


def runner_dirs(home: Path) -> list[Path]:
    """Folders that hold a registered runner: a `.runner` file beside a `_diag` folder."""
    found = list(home.glob("*/.runner")) + list(home.glob("*/*/.runner"))
    return sorted(p.parent for p in found if (p.parent / "_diag").is_dir())


def job_of(head: str) -> tuple[str, str]:
    """(workflow file, job name) from the start of a Worker log."""
    name = re.search(r'"jobDisplayName":\s*"([^"]*)"', head)
    wf = re.search(r"\.github/workflows/([\w.-]+\.ya?ml)", head)
    job = re.sub(r"\s*\(.*\)$", " (matrix)", name.group(1)) if name else "?"
    return (wf.group(1) if wf else "?", job)


def main() -> None:
    days = float(sys.argv[1]) if len(sys.argv) > 1 else 2.0
    now = time.time()
    per_repo: dict[str, float] = collections.defaultdict(float)
    jobs: dict[tuple[str, str, str], list[float]] = collections.defaultdict(lambda: [0.0, 0.0, 0.0])
    for folder in runner_dirs(Path.home()):
        try:
            repo = json.loads((folder / ".runner").read_text(encoding="utf-8-sig"))["gitHubUrl"].split("/")[-1]
        except (OSError, ValueError, KeyError):
            repo = folder.name
        for log in (folder / "_diag").glob("Worker_*"):
            st = log.stat()
            if now - st.st_mtime > days * 86400:
                continue
            with log.open(errors="replace") as fh:
                wf, job = job_of(fh.read(400_000))
            mins = (st.st_mtime - st.st_birthtime) / 60
            row = jobs[(repo, wf, job)]
            row[0] += 1
            row[1] += mins
            row[2] = max(row[2], mins)
            per_repo[repo] += mins
    total = sum(per_repo.values())
    if not total:
        print(f"No runner job ran on this Mac in the last {days:g} days.")
        return
    print(f"last {days:g} days: {total:.0f} job-minutes = {total / days / 24:.0f} minutes per hour")
    for repo, mins in sorted(per_repo.items(), key=lambda x: -x[1]):
        print(f"\n{repo}: {mins:.0f} min ({100 * mins / total:.0f}%)")
        rows = sorted(((v[1], k[1], k[2], int(v[0]), v[2]) for k, v in jobs.items() if k[0] == repo), reverse=True)
        for m, wf, job, n, longest in rows[:12]:
            print(f"  {m:6.0f} min {n:4d} jobs  avg {m / n:5.1f}  max {longest:5.1f}  {wf:26s} {job[:44]}")


if __name__ == "__main__":
    main()
