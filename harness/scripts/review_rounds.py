#!/usr/bin/env python3
"""Reviewer runs per session and gate, read from the findings ledgers.

Usage: review_rounds.py [--since YYYY-MM-DD] [--root DIR ...]

A "run" is one record of kind "reviewer" in a ledger: the gate writes one each
time a reviewer runs. A ledger with no reviewer record (the Claude gate) counts
its surface records instead. A surface re-judged with no reviewer (a carried finding)
is not a run. Size is the first run's file count, and the line count of those
files as they stand in the plan's repo (an approximation of changed lines; a
session whose files are gone is counted as "not measured").
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent / "skills" / "plan-execute" / "scripts"))  # append: 269 modules must not shadow this folder's
import safe_json as sj  # noqa: E402

V = "_verify" + "_state"
ROOTS = ("~/.claude",)
RUNS_FOR_BIG = 3


def _lines(repo: Path, files) -> int | None:
    total, seen = 0, 0
    for f in files:
        try:
            total += len((repo / f).read_bytes().splitlines())
            seen += 1
        except OSError:
            continue
    return total if seen else None


def rows(roots, since: dt.date | None):
    done, out = set(), []
    for root in roots:
        base = Path(root).expanduser()
        for ledger in sorted(base.glob(f"_plans/*/{V}/*.findings.ndjson")):
            plan = ledger.parent.parent.name
            if (plan, ledger.name) in done:
                continue
            done.add((plan, ledger.name))
            if since and dt.date.fromtimestamp(ledger.stat().st_mtime) < since:
                continue
            surf, runs = [], 0
            # errors="replace" keeps a row with a bad byte inside a string, as before.
            recs, skipped = sj.load_rows(ledger.read_text(errors="replace"))
            for r in recs:
                kind = sj.get_str(r, "kind")
                if kind is None and "kind" in r:        # a list or number where the word goes
                    skipped += 1
                    continue
                if kind == "surface":
                    surf.append(r)
                runs += kind == "reviewer" and not r.get("degraded_from")
            if not surf:
                if skipped:                              # keep the dropped rows in the count
                    out.append({"plan": plan, "session": ledger.name.partition(".")[0],
                                "gate": ledger.name[: -len(".findings.ndjson")].partition(".")[2],
                                "runs": 0, "skipped": skipped, "files": 0, "lines": None})
                continue
            # The Claude gate writes no reviewer record: count its surfaces instead.
            runs = runs or len(surf)
            first = min(surf, key=lambda r: sj.get_int(r, "attempt", 0))
            files = list(sj.get_dict(first, "hashes", {}))
            sid, _, gate = ledger.name[: -len(".findings.ndjson")].partition(".")
            out.append({"plan": plan, "session": sid, "gate": gate,
                        "runs": runs, "skipped": skipped,
                        "files": len(files), "lines": _lines(base, files)})
    return out


def suggest_limit(data):
    """Smallest first-run size where more than half of the sizes at or above it needed 3+ runs."""
    sized = [(r["lines"], r["runs"]) for r in data if r["lines"] is not None]
    if len(sized) < 10:
        return None
    for s in sorted({n for n, _ in sized}):
        grp = [runs for n, runs in sized if n >= s]
        if sum(1 for x in grp if x >= RUNS_FOR_BIG) * 2 > len(grp):
            return s
    return None


def report(data) -> str:
    lines = [f"{'plan':44} {'sess':5} {'gate':28} runs files lines"]
    for r in sorted(data, key=lambda r: (r["plan"], r["session"], r["gate"])):
        lines.append(f"{r['plan'][:44]:44} {r['session']:5} {r['gate'][:28]:28} "
                     f"{r['runs']:4} {r['files']:5} {r['lines'] if r['lines'] is not None else '-':>5}")
    ran = [r for r in data if r["runs"]]  # a row with no run only carries its dropped-row count
    unmeasured = sum(1 for r in ran if r["lines"] is None)
    lines.append(f"malformed ledger rows ignored: {sum(r['skipped'] for r in data)}")
    lines.append(f"ledgers: {len(ran)}; not measured (no line count): {unmeasured}; "
                 f"with 3+ runs: {sum(1 for r in ran if r['runs'] >= RUNS_FOR_BIG)}")
    lim = suggest_limit(data)
    lines.append(f"limit by the rule (smallest size where over half needed 3+ runs): "
                 f"{lim if lim is not None else 'none (no such size, or fewer than 10 measured)'}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", type=dt.date.fromisoformat)
    ap.add_argument("--root", action="append")
    a = ap.parse_args(argv)
    print(report(rows(a.root or ROOTS, a.since)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
