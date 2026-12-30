#!/usr/bin/env python3
"""Say where the elapsed time of a plan went, and why a plan session started again. Read-only.

    python3 wait_report.py <plan_dir>...

It reads run.ndjson first. For the time that the log does not explain, it reads the record of each Claude
Code or Antigravity session that ran the plan (wait_report_sessions.py). Time that neither of them
explains is "not known", never zero and never a guess. A Codex session is not read.
"""
import argparse
import collections
import json
import re
import sys
from pathlib import Path

import safe_json as sj
from wait_report_sessions import OWNER, SILENT_S, WORK, agy_spans, claude_spans, find_agy, find_claude, when

NOT_KNOWN = "not known"
LONGEST = 10            # waits that the report names one by one
_REVIEW = re.compile(r"review-(low|medium|high)|adversarial")   # a gate_run row carries only the gate id
LOST = "build lost: the agent returned no result"
HALT = "the plan is stopped (halt), nothing else known"


def _ids(row):
    return sj.get_list(row, "session_ids") or [row.get(k) for k in ("session", "session_id") if row.get(k)]


def _union(spans):
    out = []
    for a, b in sorted(s for s in spans if s[1] > s[0]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _minus(spans, taken):
    """`spans` without `taken`; both sorted and without overlap."""
    out, taken = [], list(taken)
    for a, b in spans:
        for x, y in taken:
            if y <= a or x >= b:
                continue
            if x > a:
                out.append([a, x])
            a = max(a, y)
        if a < b:
            out.append([a, b])
    return out


def _sum(spans):
    return sum(b - a for a, b in spans)


def start_reason(rows, sid):
    """Why `sid` starts again, from the rows since its last start. The newest cause wins."""
    why = NOT_KNOWN
    for r in rows:
        if sid not in _ids(r):
            continue
        event = r.get("event")
        if event == "dispatch_started":
            why = NOT_KNOWN
        elif event == "verify_rework":
            why = "fix round after " + ("an AI review" if _REVIEW.search(str(r.get("gate"))) else "a test or check")
        elif event == "worktree_commit_rework":
            why = "commit check failed"
        elif event == "auto_triage_requeued":
            why = "the triage put it back"
        elif event == "redispatch":
            why = "started again after a stop"
        elif event == "dispatch_route" and r.get("route") == "workflow-no-result":
            why = "the agent returned no result"
        elif event == "batch_completed" and r.get("result") in ("PARTIAL", "BLOCKED"):
            why = f"the closeout said {r['result']}"
    return why


def _gate_spans(row, at):
    """The wait for a slot and the run of one gate row."""
    if row.get("event") == "gate_completed":
        return [("AI review", at - (row.get("duration_ms") or 0) / 1000, at)]
    if row.get("event") != "gate_run":
        return []
    start, queued = at - (row.get("seconds") or 0), row.get("queued_seconds") or 0
    tests = "tests at land" if str(row.get("phase")).startswith("land") else "tests in plan sessions"
    kind = "AI review" if _REVIEW.search(str(row.get("gate"))) else tests
    return [("waits for a free test slot", start, start + queued), (kind, start + queued, at)]


def log_spans(rows):
    """[(label, start, end)] that the plan log itself explains, and the repeated starts [(sid, why)]."""
    out, again, building, seen, asked, halt = [], [], {}, set(), {}, None
    for i, r in enumerate(rows):
        at, event = when(r.get("ts")), r.get("event")
        if at is None:
            continue
        out += _gate_spans(r, at)
        if event == "owner_request":
            asked[r.get("request_id")] = at
        elif event == "owner_reply" and r.get("request_id") in asked:
            out.append(("question to the owner", asked.pop(r["request_id"]), at))
        elif event == "halt_set" and halt is None:
            halt = at
        elif event == "halt_cleared" and halt is not None:
            out.append((HALT, halt, at))
            halt = None
        for sid in _ids(r):
            lost = event == "dispatch_route" and r.get("route") == "workflow-no-result"
            if event == "dispatch_started":
                why = start_reason(rows[:i], sid) if sid in seen else None
                if why:
                    again.append((sid, why))
                building[sid] = (at, f"build again: {why}" if why else "build, first try")
                seen.add(sid)
            elif sid in building and (lost or event in ("batch_completed", "receipt_recorded")):
                start, label = building.pop(sid)
                out.append((LOST if lost else label, start, at))
    return out, again


def _take(left, spans, total):
    """Give each moment of `left` to one label. Work wins over a wait, also when a second session of the plan
    waits at that moment, and the wait for the owner comes last: that number is never too high. A build that
    returned a result wins over a lost one: `begin` stamps a whole batch, also the sessions that then wait for a place."""
    by = collections.defaultdict(list)
    for label, a, b, *_ in spans:
        by[label].append([a, b])
    for label in sorted(by, key=lambda k: (k == OWNER, k.startswith("waits for a"), k == WORK, k.startswith("build"), k == LOST, k)):
        rest = _minus(left, _union(by[label]))
        total[label] += _sum(left) - _sum(rest)
        left = rest
    return left


def measure(plan_dir, claude=None):
    """The numbers of one plan, or None when no plan session started."""
    rows, bad = sj.load_rows((Path(plan_dir) / "run.ndjson").read_bytes())
    rows = sorted((r for r in rows if when(r.get("ts"))), key=lambda r: when(r["ts"]))
    starts = [when(r["ts"]) for r in rows if r.get("event") == "dispatch_started"]
    if not starts:
        return None
    ends = [when(r["ts"]) for r in rows if r.get("event") == "plan_finish"]
    window = [[starts[0], ends[-1] if ends else when(rows[-1]["ts"])]]
    spans, again = log_spans(rows)
    total = collections.Counter()
    left = _take(window, [s for s in spans if s[0] != HALT], total)
    claude, missing = find_claude(rows) if claude is None else (claude, 0)
    agy = find_agy(Path(plan_dir).resolve().name, starts[0])
    told = [s for p in claude for s in claude_spans(p)] + [s for p in agy for s in agy_spans(p)]
    waits = [(_sum(left) - _sum(_minus(left, [[a, b]])), label, words) for label, a, b, words in told
             if label != WORK and b - a > SILENT_S]
    left = _take(_take(left, told, total), [s for s in spans if s[0] == HALT], total)
    total[NOT_KNOWN] += _sum(left)
    return {"wall": _sum(window), "total": total, "again": again, "waits": waits, "finished": bool(ends),
            "sessions": len(claude) + len(agy), "missing": missing, "bad_rows": bad}


def text(found):
    """The report of [(plan name, measure)]."""
    total = sum((m["total"] for _, m in found), collections.Counter())
    wall = sum(m["wall"] for _, m in found) or 1
    out = [f"{len(found)} plans, {wall / 3600:.1f} h elapsed, a reason for {100 * (1 - total[NOT_KNOWN] / wall):.0f}% of it"]
    out += [f"  {s / 3600:7.1f} h {100 * s / wall:3.0f}%  {k}" for k, s in total.most_common() if s >= 60]
    again = collections.Counter(why for _, m in found for _, why in m["again"])
    out.append(f"{sum(again.values())} repeated starts of plan sessions")
    out += [f"  {n:4}  {why}" for why, n in again.most_common()]
    out.append("Longest waits")
    waits = sorted(((s, name, label, " ".join(words.split())[:90]) for name, m in found for s, label, words in m["waits"]), reverse=True)
    out += [f"  {s / 3600:7.1f} h  {name}: {label} | {words}" for s, name, label, words in waits[:LONGEST] if s >= SILENT_S]
    for name, m in found:
        notes = [f"a reason for {100 * (1 - m['total'][NOT_KNOWN] / (m['wall'] or 1)):.0f}%"]
        notes += ["not finished"] * (not m["finished"]) + ["no session record"] * (not m["sessions"])
        notes += [f"{m['missing']} session records missing"] * bool(m["missing"])
        notes += [f"{m['bad_rows']} log rows not readable"] * bool(m["bad_rows"])
        out.append(f"{name}: {m['wall'] / 3600:.1f} h, " + ", ".join(notes))
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plans", type=Path, nargs="+", help="plan folders, each with a run.ndjson")
    found = []
    for plan in parser.parse_args(argv).plans:
        try:
            m = measure(plan)
        except (OSError, json.JSONDecodeError) as err:
            print(f"{plan}: not measured ({type(err).__name__})", file=sys.stderr)
            continue
        if m is None:
            print(f"{plan}: no plan session started", file=sys.stderr)
        else:
            found.append((plan.resolve().name, m))
    if not found:
        return 1
    print(text(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
