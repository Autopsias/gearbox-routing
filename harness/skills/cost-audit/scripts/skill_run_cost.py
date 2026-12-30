#!/usr/bin/env python3
"""Cost, minutes and actions of each skill run, from the Claude Code transcripts (read-only).

A run starts at a Skill call or a typed slash command. It ends at the next skill start in the
session or at the next message the owner typed, so it includes work that is not the skill's own.
A subagent's requests count for the run that was open in its parent session at that moment.

    python3 ~/.claude/skills/cost-audit/scripts/skill_run_cost.py [DAYS]     # default 14
"""
import bisect
import glob
import json
import os
import re
import statistics
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cache_effort_baseline as ceb  # noqa: E402

COMMAND = re.compile(r"<command-name>/?([\w:.-]+)</command-name>")
NOT_TYPED = ("<task-notification", "[SYSTEM NOTIFICATION", "<local-command", "<bash-")


def typed_text(d):
    """The text of a message the owner typed, or None for tool results, notices and subagents."""
    if d.get("isMeta") or d.get("isSidechain") or d.get("isCompactSummary"):
        return None
    if (d.get("origin") or {}).get("kind") not in (None, "human"):
        return None
    c = (d.get("message") or {}).get("content")
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return None
        c = " ".join(b.get("text", "") for b in c if isinstance(b, dict))
    if not isinstance(c, str) or not c.strip() or c.lstrip().startswith(NOT_TYPED):
        return None
    return c


def request_usd(m, chain):
    """List price of one request, or None when no price row fits its model."""
    if ceb.model_prices.rates(ceb.BASE, m.get("model")) is None:
        near = ceb.model_prices.newest_in_family(ceb.BASE, m.get("model"))
        if near is None:
            return None
        ceb.BASE[m["model"]] = ceb.BASE[near]
    return sum(ceb._req_costs(m["usage"], m["model"], chain)[:4])


def rows(path):
    """(record, time) of each user or assistant row with a time; (None, 0) for a row that is not JSON."""
    try:
        fh = open(path, "rb")
    except FileNotFoundError:  # another session deleted it during the scan
        return
    with fh:
        for raw in fh:
            if b'"assistant"' not in raw and b'"user"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                d = None  # the caller counts it
            t = ceb.ts(d.get("timestamp") or "") if d else 0
            if t is not None:
                yield d, t


def add_assistant(d, t, sub, events, reqs, tools):
    m = d.get("message") or {}
    for b in m.get("content") or []:
        if isinstance(b, dict) and b.get("type") == "tool_use":
            tools[b.get("id")] = t
            if b.get("name") == "Skill" and not sub:
                events.append((t, str((b.get("input") or {}).get("skill"))))
    if not m.get("usage") or m.get("model") == "<synthetic>":
        return
    chain = "sub" if sub or d.get("isSidechain") else "main"
    usd = request_usd(m, chain)
    if usd is not None:
        rid = d.get("requestId") or m.get("id")
        reqs[rid] = (reqs[rid][0] if rid in reqs else t, usd, chain, ceb.ctx(m["usage"]))


def scan(path):
    """(session id, starts and typed messages, {request: (time, usd, chain, context)}, {tool call: time}, unreadable rows)."""
    sub = "/subagents/" in path
    sid = os.path.basename(path.split("/subagents/")[0] if sub else path[: -len(".jsonl")])
    events, reqs, tools, bad = [], {}, {}, 0
    for d, t in rows(path):
        if d is None:
            bad += 1
        elif d.get("type") == "assistant":
            add_assistant(d, t, sub, events, reqs, tools)
        elif d.get("type") == "user" and not sub and (text := typed_text(d)) is not None:
            m = COMMAND.search(text)
            events.append((t, m.group(1) if m else ""))
    return sid, events, reqs, tools, bad


def open_run(times, slots, t):
    """The skill run that was open at time t, or None."""
    i = bisect.bisect_right(times, t) - 1
    return slots[i] if i >= 0 else None


def charge(slots, times, requests, calls):
    """Add each request and each tool call of one session to its open run."""
    for t, usd, chain, context in sorted(requests):
        run = open_run(times, slots, t)
        if run:
            run["usd"] += usd
            run["last"] = max(run["last"], t)
            if chain == "sub":
                run["sub"] += usd
            else:
                run["ctx"] = run["ctx"] or context
    for t in calls:
        run = open_run(times, slots, t)
        if run:
            run["acts"] += 1


def runs_of(scans, cutoff=0.0):
    """(runs, total usd, unreadable rows). Each request and tool call counts once, also when a fork copied it."""
    events, reqs, tools, seen, unreadable = defaultdict(list), defaultdict(list), defaultdict(list), set(), 0
    for sid, ev, rq, tl, bad in scans:
        unreadable += bad
        events[sid] += ev
        for key, value in rq.items():
            if key not in seen and value[0] >= cutoff:
                seen.add(key)
                reqs[sid].append(value)
        for key, t in tl.items():
            if key not in seen and t >= cutoff:
                seen.add(key)
                tools[sid].append(t)
    runs = []
    for sid, requests in reqs.items():
        ev = sorted(events[sid])
        slots = [{"skill": n, "start": t, "last": t, "usd": 0.0, "sub": 0.0, "acts": 0, "ctx": 0} if n else None
                 for t, n in ev]
        charge(slots, [e[0] for e in ev], requests, tools[sid])
        runs += [r for r in slots if r and r["usd"] > 0]
    return runs, sum(r[1] for v in reqs.values() for r in v), unreadable


def report(runs, total, days, top=30):
    by = defaultdict(list)
    for r in runs:
        by[r["skill"]].append(r)
    spent = sum(r["usd"] for r in runs)
    print(f"window={days}d  all sessions ${total:,.0f}  inside skill runs ${spent:,.0f} "
          f"({spent / total if total else 0:.0%})  runs={len(runs)}  (API list price, not an invoice)")
    print(f"{'skill':34}{'runs':>5}{'total$':>8}{'med$':>7}{'med min':>8}{'med acts':>9}{'start ctx':>10}{'agents%':>8}")
    med = statistics.median
    for name, v in sorted(by.items(), key=lambda kv: -sum(r["usd"] for r in kv[1]))[:top]:
        usd = sum(r["usd"] for r in v)
        print(f"{name[:33]:34}{len(v):5}{usd:8.0f}{med(r['usd'] for r in v):7.2f}"
              f"{med((r['last'] - r['start']) / 60 for r in v):8.1f}{med(r['acts'] for r in v):9.0f}"
              f"{med(r['ctx'] for r in v) / 1e3:9.0f}k{100 * sum(r['sub'] for r in v) / usd:8.0f}")
    if len(by) > top:
        print(f"  {len(by) - top} cheaper skill(s) not shown")


def main(days):
    cutoff = time.time() - days * 86400
    paths = []
    for p in glob.glob(ceb.ROOT + "/**/*.jsonl", recursive=True):
        try:
            if os.path.getmtime(p) >= cutoff:
                paths.append(p)
        except FileNotFoundError:
            continue
    with ProcessPoolExecutor(min(6, os.cpu_count() or 1)) as ex:
        runs, total, unreadable = runs_of(ex.map(scan, paths, chunksize=40), cutoff)
    report(runs, total, days)
    if unreadable:
        print(f"  SKIPPED: {unreadable} transcript row(s) that are not valid JSON")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 14)
