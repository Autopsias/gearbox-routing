#!/usr/bin/env python3
"""Rebuild a plan into a temp dir beside it and compare the session files byte for byte.

Each build writes its own folder name into every prompt header, so the compare replaces the
temp folder name with the live one first; everything else must match exactly. The temp dir
sits in the plan's own _plans/ folder (a build under /tmp cannot find the project's
.claude/eval-gates.json) and is removed on every exit.

Exit 0: identical. Exit 1: differs (each difference printed). Exit 2: the rebuild failed.
Usage: check_roundtrip.py <plan-dir>
"""
import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def compare(live: Path, rebuilt: Path) -> list[str]:
    """Differences between live/sessions and rebuilt/sessions, folder name normalised."""
    a = {p.name for p in (live / "sessions").iterdir() if p.is_file()}
    b = {p.name for p in (rebuilt / "sessions").iterdir() if p.is_file()}
    diffs = [f"only in {'live' if n in a else 'rebuild'}: {n}" for n in sorted(a ^ b)]
    old, new = rebuilt.name.encode(), live.name.encode()
    for n in sorted(a & b):
        if (live / "sessions" / n).read_bytes() != (rebuilt / "sessions" / n).read_bytes().replace(old, new):
            diffs.append(f"differs: {n}")
    return diffs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("plan_dir")
    live = Path(ap.parse_args(argv).plan_dir).resolve()
    tmp = live.parent / f"zz-rt-{live.name}-{int(time.time() * 1000)}"
    try:
        r = subprocess.run([sys.executable, str(HERE / "build_plan.py"), str(live / "spec.json"), str(tmp)],
                           capture_output=True, text=True)
        if r.returncode:
            sys.stderr.write(r.stdout[-2000:] + r.stderr[-2000:])
            print("ROUNDTRIP: build failed")
            return 2
        diffs = compare(live, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for d in diffs:
        print(d)
    print(f"ROUNDTRIP: {'differs' if diffs else 'identical'}")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
