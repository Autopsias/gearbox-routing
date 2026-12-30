#!/usr/bin/env python3
"""Live split: compare two settings on real plan sessions (owner decision).

`begin` (route_at_dispatch._resolve) asks `assign` once per escalation generation. An eligible
session gets one of two arms from a fixed hash of split + project + plan + session, so a re-run
or a redispatch keeps its arm. The arm is frozen like a class default and the ledger records it
as `live_split: {id, arm}`: every later rework and climb stays under the arm it started with.

A session is eligible only when it would have run the control cell anyway: its class default IS
the control, it has verify gates (no gate, no evidence), no peer_triggers (a risky session keeps
its floor), escalation on, and no canary tag. Anything unreadable -> no split, class default.

Config: ../references/live-splits.json. PLAN_BUILDER_BUILD_CANARY=off turns it off (the test
suites set it for every routing trial).

    live_split.py report [--ledger FILE]     the two arms side by side
"""
import argparse
import datetime as dt
import functools
import hashlib
import json
import math
import os
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import safe_json as sj

CONFIG = Path(__file__).resolve().parents[1] / "references" / "live-splits.json"
BAD = ("blocked", "exhausted")
STOP_MIN_PER_ARM = 30
STOP_Z = 2.33  # one-sided 1%: this is a safety stop, never the verdict


def _splits(config):
    data = sj.load_dict(Path(config).read_bytes())
    if data is None:
        raise ValueError(f"{config} is not a JSON object")
    return data["splits"]


def _split_for(provider, task_class, today, config):
    for s in _splits(config):
        if (s["active"] and s["provider"] == provider and s["task_class"] == task_class
                and s["starts"] <= today < s["ends"]):
            return s
    return None


def _eligible(session):
    return (bool((session.get("verify") or {}).get("gates")) and not session.get("peer_triggers")
            and session.get("escalation") is not False and not session.get("routing_experiment"))


def pick_arm(split, project, plan, session_id):
    key = "\0".join((split["id"], project, plan, session_id)).encode("utf-8")
    return sorted(split["arms"])[hashlib.sha256(key).digest()[0] % 2]


def cohorts(path, split_id):
    """{(project, plan, session): rows in time order} for one split."""
    out = defaultdict(list)
    for row in sj.load_rows(Path(path).read_bytes())[0]:
        if sj.get_dict(row, "live_split", {}).get("id") == split_id:
            out[row.get("project"), row.get("plan"), row.get("session")].append(row)
    for rows in out.values():
        rows.sort(key=lambda r: r["ts"])
    return out


def unsafe_arm(groups):
    """The arm whose sessions END blocked clearly more often than the other's, or None."""
    n, bad = defaultdict(int), defaultdict(int)
    for rows in groups.values():
        arm = rows[0]["live_split"]["arm"]
        n[arm] += 1
        bad[arm] += rows[-1]["result"] in BAD
    if len(n) != 2 or min(n.values()) < STOP_MIN_PER_ARM:
        return None
    worse, better = sorted(n, key=lambda a: bad[a] / n[a], reverse=True)
    pool = (bad[worse] + bad[better]) / (n[worse] + n[better])
    se = math.sqrt(pool * (1 - pool) * (1 / n[worse] + 1 / n[better]))
    return worse if se and (bad[worse] / n[worse] - bad[better] / n[better]) / se >= STOP_Z else None


@functools.cache  # one `begin` may ask for several sessions
def _stopped(split_id, path):
    return Path(path).exists() and unsafe_arm(cohorts(path, split_id)) is not None


def assign(session, default, provider, project, plan, ledger, today=None, config=CONFIG):
    """``{model, reasoning, live_split}`` for a session in a running split, else None."""
    if os.environ.get("PLAN_BUILDER_BUILD_CANARY", "").strip().lower() == "off":
        return None
    try:
        split = _split_for(provider, default["task_class"], today or dt.date.today().isoformat(), config)
        if not split or not _eligible(session):
            return None
        control = split["arms"][split["control"]]
        if (default["model"], default["reasoning"]) != (control["model"], control["reasoning"]):
            return None
        if _stopped(split["id"], str(ledger)):
            print(f"live-split: {split['id']} stopped itself (one arm ends blocked more often); "
                  "class default", file=sys.stderr)
            return None
    except Exception as e:  # noqa: BLE001 — a trial is optional; `begin` is not
        print(f"live-split: not applied to {session.get('id')} ({type(e).__name__}: {e}); class default",
              file=sys.stderr)
        return None
    arm = pick_arm(split, project, plan, session["id"])
    return {**split["arms"][arm], "live_split": {"id": split["id"], "arm": arm}}


def summary(groups):
    """Per arm: counts and means; plus the difference in first-time passes, clustered by plan."""
    arms, by_plan = defaultdict(list), defaultdict(list)
    for (project, plan, _), rows in groups.items():
        arm = rows[0]["live_split"]["arm"]
        first = float(rows[0]["result"] == "passed")
        cost = [c for r in rows if (c := (r.get("usage") or {}).get("cost_usd")) is not None]
        arms[arm].append({"first": first, "blocked": rows[-1]["result"] in BAD, "seconds": rows[0].get("duration_s"),
                          "reworks": max(int(r.get("rework_count") or 0) for r in rows),
                          "cost": sum(cost) if cost else None})
        by_plan[project, plan].append((arm, first))
    out = {}
    for arm, v in sorted(arms.items()):
        priced = [x["cost"] for x in v if x["cost"] is not None]
        timed = [x["seconds"] / 60 for x in v if x["seconds"]]
        out[arm] = {"sessions": len(v), "passed_first_time": sum(x["first"] for x in v) / len(v),
                    "ended_blocked": sum(x["blocked"] for x in v) / len(v),
                    "mean_reworks": sum(x["reworks"] for x in v) / len(v),
                    "mean_cost_usd": sum(priced) / len(priced) if priced else None, "priced": len(priced),
                    # time from dispatch to the first answer: the typical one, so one long wait does not decide
                    "first_answer_min": statistics.geometric_mean(timed) if timed else None, "timed": len(timed)}
    if len(out) == 2 and len(by_plan) > 1:
        a, b = sorted(out)
        mean = {k: out[k]["passed_first_time"] for k in (a, b)}
        sign = {a: 1 / out[a]["sessions"], b: -1 / out[b]["sessions"]}
        pulls = [sum(sign[arm] * (y - mean[arm]) for arm, y in v) for v in by_plan.values()]
        g = len(pulls)
        half = 1.96 * math.sqrt(g / (g - 1) * sum(p * p for p in pulls))
        d = mean[a] - mean[b]
        out["difference"] = {"arms": f"{a} minus {b}", "passed_first_time": d,
                             "low95": d - half, "high95": d + half, "plans": g}
    return out


def main(argv=None):
    import outcomes  # noqa: PLC0415 — outcomes imports the dispatch side

    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("command", choices=["report"])
    ap.add_argument("--ledger", default=None)
    a = ap.parse_args(argv)
    path = a.ledger or outcomes.ledger_path()
    for s in _splits(CONFIG):
        groups = cohorts(path, s["id"])
        print(json.dumps({"id": s["id"], "active": s["active"], "decide_on": s["ends"],
                          "unsafe_arm": unsafe_arm(groups), **summary(groups)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
