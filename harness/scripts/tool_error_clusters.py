#!/usr/bin/env python3
"""List failed tool calls that repeat across Transcripts (one Transcript = a
top-level <id>.jsonl plus every .jsonl below its <id>/subagents/, workflow
agents included).

usage: tool_error_clusters.py [--days 7] [--min-sessions 3] [--root DIR] [--project SLUG] [--json]

A failed call is a tool_result block with is_error true. Texts are grouped by
the full normalised text (mod_signals.norm, width=None). Denials that
mod_signals already routes (STOP_KINDS) are left out. Claude Code's own refusals
(sleep-wait-blocked, edit-before-read) are named groups of source 'refusal'. A hook
refusal is grouped by the rule that refused (source 'hook-deny').
Own parser on purpose: model-eval's mine_sessions.py only counts is_error
per session, it keeps no text to group on.
"""
import argparse
import collections
import glob
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# source tree (scripts/ -> repo root) and deployed tree (~/.claude) share this layout
_MODS = Path(__file__).resolve().parent.parent / "skills" / "mods" / "scripts"
sys.path.insert(0, str(_MODS))
from mod_signals import STOP_KINDS, norm, text_of  # noqa: E402

# "[command hook 12]: " or "[<inline shell>]: " says which hook ran; the reason follows it
HOOK_DENY_RE = re.compile(r"\s*(?:Permission denied for \S+: )?PreToolUse:\S+ hook error:?\s*(?:\[.*?\]: )?(.*)", re.S)
MIN_FOR_FORMAT_CHECK = 50
UNWRAPPED_RE = re.compile(r"is not wrapped")  # the pytest -n hook refusal
RECOVER_WITHIN = 3  # Bash calls after a refusal in which the agent must run govrun or a pytest
# Claude Code's own refusals; each is one named group, however its command or path varies.
REFUSALS = (("sleep-wait-blocked", re.compile(r"Blocked: sleep \d")),
            ("edit-before-read", re.compile(r"File has not been read yet")))
READ_TOOLS = ("Read", "Glob", "Grep")
FRICTION = ("retried", "refused_again", "read_before_retry")
SOURCE_RANK = {"hook-deny": 0, "refusal": 1, "tool-failure": 2}


def refusal_name(raw):
    return next((n for n, rx in REFUSALS if rx.search(raw[:300])), None)


def deny_rule(raw):
    """(id, text) of the rule behind a hook refusal, else (None, None). The text of a refusal also quotes the
    refused command, so the full text would give one group per command. Only the id of a command-rule comes from a
    fixed list; the text is free text, so it stays in the local report and never becomes a group's `name`."""
    m = HOOK_DENY_RE.match(raw)
    if not m:
        return None, None
    named = re.match(r"command-rule ([\w-]+)", m.group(1))
    if named:
        return named.group(1), named.group(1)
    return None, norm(re.split(r" — |\.\s|\n|; ", m.group(1), maxsplit=1)[0], width=100)


def label(project):
    return re.sub(r"-+claude-worktrees-.*$", "", project)


def track_bash(seq, b):
    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash":
        seq.append(("use", b.get("id"), str((b.get("input") or {}).get("command", ""))))


def track_deny(seq, stats, b, raw):
    if "PreToolUse:" in raw[:120] and UNWRAPPED_RE.search(raw[:400]):  # also "Permission denied for Bash: PreToolUse:..."
        stats["pytest_refusals"] += 1
        seq.append(("deny", b.get("tool_use_id")))


def count_stuck(seq):
    """seq: ordered ('use', id, command) and ('deny', id) events of one file. Stuck = a refused call with no
    govrun or pytest command, itself not refused, in the next RECOVER_WITHIN Bash calls."""
    denied = {e[1] for e in seq if e[0] == "deny"}
    uses = [e for e in seq if e[0] == "use"]
    stuck = 0
    for e in seq:
        if e[0] != "deny":
            continue
        pos = next((i for i, u in enumerate(uses) if u[1] == e[1]), None)
        nxt = uses[pos + 1:pos + 1 + RECOVER_WITHIN] if pos is not None else []
        if not any(u[1] not in denied and ("govrun" in u[2] or "pytest" in u[2]) for u in nxt):
            stuck += 1
    return stuck


def track_events(ev, ri, b, key=None, proj=None, scored=False):
    """ev: ordered ('use', record_index, id, name) and ('res', record_index, tool_use_id, is_error, key, proj, scored)."""
    if not isinstance(b, dict):
        return
    if b.get("type") == "tool_use":
        ev.append(("use", ri, b.get("id"), b.get("name")))
    elif b.get("type") == "tool_result":
        ev.append(("res", ri, b.get("tool_use_id"), bool(b.get("is_error")), key, proj, scored))


def score_friction(ev):
    """Yield (key, proj, retried, refused_again, read_before_retry) per scored failure. Looks at the next
    RECOVER_WITHIN tool_use blocks in LATER records only (same-batch siblings are not retries)."""
    uses = [e for e in ev if e[0] == "use"]
    name_of = {u[2]: u[3] for u in uses}
    errored = {e[2] for e in ev if e[0] == "res" and e[3]}
    seen = set()
    for e in ev:
        if e[0] != "res" or not e[6] or e[2] in seen:
            continue
        seen.add(e[2])
        name = name_of.get(e[2])
        nxt = [u for u in uses if u[1] > e[1]][:RECOVER_WITHIN]
        retry = next((i for i, u in enumerate(nxt) if name is not None and u[3] == name), None)
        if retry is None:
            yield e[4], e[5], 0, 0, 0
            continue
        yield (e[4], e[5], 1, int(nxt[retry][2] in errored),
               int(any(u[3] in READ_TOOLS for u in nxt[:retry])))


def add_friction(groups, ev):
    for key, proj, r, ra, rb in score_friction(ev):
        for bucket in (groups[key], groups[key]["per_project"][proj]):
            bucket["retried"] += r
            bucket["refused_again"] += ra
            bucket["read_before_retry"] += rb


def top_refused(groups, n=3, project=None):
    def scoped(g):
        return g["per_project"].get(project) if project else g
    ranked = sorted(((k, s) for k, g in groups.items() if (s := scoped(g)) and s["refused_again"]),
                    key=lambda ks: (-ks[1]["refused_again"], -len(ks[1]["transcripts"])))
    return [{"name": groups[k]["name"] or groups[k]["source"], "refused_again": s["refused_again"]} for k, s in ranked[:n]]


def parse_ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def result_text(content):
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and isinstance(b.get("text"), str))
    return text_of(content)


def transcript_files(root):
    """(project, transcript_id, path) for every top-level and subagent file."""
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")):
        proj = os.path.basename(os.path.dirname(path))
        yield proj, os.path.basename(path)[:-6], path
    # ** also finds subagents/workflows/<workflow>/agent-*.jsonl
    for path in glob.glob(os.path.join(root, "*", "*", "subagents", "**", "*.jsonl"), recursive=True):
        proj, tid = Path(path).relative_to(root).parts[:2]
        yield proj, tid, path


def scan(root, days, now=None):
    cut = (now or time.time()) - days * 86400
    groups = {}
    stats = collections.Counter()
    transcripts_seen = set()
    for proj, tid, path in transcript_files(root):
        if proj.startswith("-private-") or os.path.getmtime(path) < cut:
            continue
        stats["files_read"] += 1
        seq = []
        ev = []
        with open(path, errors="ignore") as fh:
            for n, line in enumerate(fh, 1):
                try:
                    d = json.loads(line)
                    ts = parse_ts(d.get("timestamp"))
                    blocks = (d.get("message") or {}).get("content")
                except (ValueError, AttributeError):
                    stats["lines_skipped"] += 1
                    continue
                if ts is None or ts < cut or not isinstance(blocks, list):
                    continue
                stats["records_in_window"] += 1
                ri = stats["records_in_window"]
                transcripts_seen.add((proj, tid))
                for b in blocks:
                    track_bash(seq, b)
                    if not (isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error")):
                        track_events(ev, ri, b)
                    if not (isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error")):
                        continue
                    raw = result_text(b.get("content"))
                    if any(needle in raw[:400] for needle, _ in STOP_KINDS):
                        track_events(ev, ri, b)  # unscored, but a retry that was denied counts as refused again
                        continue
                    stats["failed_calls"] += 1
                    track_deny(seq, stats, b, raw)
                    refusal, (rule_id, rule) = refusal_name(raw), deny_rule(raw)
                    name = refusal or rule_id
                    source = "refusal" if refusal else "hook-deny" if rule else "tool-failure"
                    key = f"{source}:{refusal or rule}" if refusal or rule else norm(raw, width=None)
                    g = groups.setdefault(key, {
                        "count": 0, "retried": 0, "refused_again": 0, "read_before_retry": 0, "transcripts": set(), "per_project": {}, "examples": [],
                        "name": name, "rule": refusal or rule,
                        "source": source})
                    g["count"] += 1
                    g["transcripts"].add((proj, tid))
                    pp = g["per_project"].setdefault(
                        label(proj), {"count": 0, "retried": 0, "refused_again": 0, "read_before_retry": 0, "transcripts": set(), "examples": []})
                    pp["count"] += 1
                    track_events(ev, ri, b, key, label(proj), True)
                    pp["transcripts"].add(tid)
                    ex = {"transcript": tid, "file": path, "line": n, "timestamp": d.get("timestamp"),
                          "tool_use_id": b.get("tool_use_id"), "excerpt": raw[:200]}
                    for bucket in (g["examples"], pp["examples"]):
                        if len(bucket) < 3:
                            bucket.append(ex)
        stats["pytest_stuck"] += count_stuck(seq)
        add_friction(groups, ev)
    stats["transcripts_in_window"] = len(transcripts_seen)
    return groups, stats


def report(groups, stats, min_sessions, project, sort="default"):
    rows: list[dict[str, Any]] = []
    for g in groups.values():
        if project:  # count only the asked project, so other projects never lift a group over the bar
            if project not in g["per_project"]:
                continue
            v = g["per_project"][project]
            g = {"source": g["source"], "name": g["name"], "rule": g["rule"], "count": v["count"], "transcripts": v["transcripts"],
                 **{k: v[k] for k in FRICTION},
                 "per_project": {project: v}, "examples": v["examples"]}
        rows.append({
            "source": g["source"], "name": g["name"], "rule": g["rule"], "count": g["count"], "transcripts": len(g["transcripts"]),
            **{k: g[k] for k in FRICTION},
            "projects": sorted(g["per_project"]),
            "per_project": {p: {"count": v["count"], "transcripts": len(v["transcripts"]), **{k: v[k] for k in FRICTION}}
                            for p, v in sorted(g["per_project"].items())},
            "examples": g["examples"]})
    rows.sort(key=lambda r: ((-r["refused_again"], -r["retried"]) if sort == "friction" else ())
              + (SOURCE_RANK[r["source"]], -r["transcripts"], -r["count"]))
    return [r for r in rows if r["transcripts"] >= min_sessions], sum(1 for r in rows if r["transcripts"] == 1)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--min-sessions", type=int, default=3)
    p.add_argument("--root", default="~/.claude/projects")
    p.add_argument("--project", help="folder slug; worktree folders of it count")
    p.add_argument("--sort", choices=("default", "friction"), default="default")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    root = os.path.expanduser(a.root)
    if not os.path.isdir(root):
        print(f"error: root not found: {root}", file=sys.stderr)
        return 2
    groups, st = scan(root, a.days)
    if not st["files_read"]:
        print(f"error: no readable transcript files under {root} in the last {a.days} days", file=sys.stderr)
        return 2
    if st["transcripts_in_window"] >= MIN_FOR_FORMAT_CHECK and not st["failed_calls"]:
        print(f"error: no failed calls found in {st['transcripts_in_window']} Transcripts: "
              "transcript format may have changed", file=sys.stderr)
        return 3
    rows, singles = report(groups, st, a.min_sessions, a.project, a.sort)
    counters = dict(st)
    scoped = [g["per_project"][a.project] if a.project else g for g in groups.values()
              if not a.project or a.project in g["per_project"]]
    counters["refused_again_total"] = sum(g["refused_again"] for g in scoped)
    counters["read_before_retry_total"] = sum(g["read_before_retry"] for g in scoped)
    counters["top_refused_again"] = top_refused(groups, project=a.project)  # all groups, before the --min-sessions filter
    if a.json:
        print(json.dumps({"window_days": a.days, "min_sessions": a.min_sessions, "counters": counters,
                          "groups_with_one_transcript": singles, "groups": rows}, indent=1))
        return 0
    print(f"window: last {a.days} days | files read {st['files_read']} | lines skipped {st['lines_skipped']} | "
          f"records in window {st['records_in_window']} | Transcripts {st['transcripts_in_window']} | "
          f"failed calls {st['failed_calls']} | pytest -n refusals {st['pytest_refusals']}, stuck {st['pytest_stuck']} | "
          f"refused again {counters['refused_again_total']}, read before retry {counters['read_before_retry_total']}")
    print(f"{len(rows)} groups in >= {a.min_sessions} Transcripts; {singles} groups have only 1 Transcript\n")
    for r in rows:
        print(f"[{r['source']}{':' + r['rule'] if r['rule'] else ''}] {r['count']} calls in {r['transcripts']} Transcripts "
              f"(retried {r['retried']}, refused_again {r['refused_again']}, read_before_retry {r['read_before_retry']})")
        for pr, v in r["per_project"].items():
            print(f"    {pr}: {v['count']} calls, {v['transcripts']} Transcripts")
        for e in r["examples"]:
            print(f"  - {e['transcript']} {os.path.basename(e['file'])}:{e['line']} {e['timestamp']} "
                  f"{e['tool_use_id']}\n      {e['excerpt']!r}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
