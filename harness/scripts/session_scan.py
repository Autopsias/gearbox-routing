#!/usr/bin/env python3
"""Show what one whole session did: its failed, slowest and largest tool calls, with those of its subagents.

usage: session_scan.py [SESSION_ID] [--top 15]     # default: this session

Why: after a compaction a session sees only its tail. In one week 40 /improve sessions wrote their own reader
for this, and the automatic run of 2026-12-29 read only the tail and missed two findings.
"""
import argparse
from collections import deque
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parents[1] / "skills" / "plan-execute" / "scripts"))
from shipping_adapter import redact  # noqa: E402
from tool_error_clusters import parse_ts, result_text  # noqa: E402

ROOT = Path.home() / ".claude" / "projects"
AGY_ROOT = Path.home() / ".gemini" / "antigravity-cli" / "brain"
_AGY_TS = re.compile(r"^(Created|Completed) At:\s*(\S+)", re.M)


def plain(value):
    """`key=value` text, not JSON: there a line break is `\\n` and a quote follows the key, and the redaction misses both."""
    if isinstance(value, dict):
        return " ".join(f"{k}={plain(v)}" for k, v in value.items())
    return " ".join(map(plain, value)) if isinstance(value, list) else str(value)


def clean(text, size):
    """The start of `text` without secrets; redact first, because a cut secret no longer looks like one."""
    return redact(text, max_len=max(len(text) * 2, 800))[:size].replace("\n", " ")


def _agy_row(record, pending):
    """Pair one Antigravity GENERIC step with its preceding PLANNER_RESPONSE tool call."""
    call_at, name, text = pending.popleft()
    raw_content = str(record.get("content") or "")
    err = str(record.get("error") or "")
    answer = f"{err}\n{raw_content}" if err and err not in raw_content else (raw_content or err)
    stamps = dict(_AGY_TS.findall(raw_content[:240]))
    begin = parse_ts(stamps.get("Created")) or parse_ts(record.get("created_at")) or call_at or 0
    end = parse_ts(stamps.get("Completed"))
    sec = end - begin if end and begin and end >= begin else 0
    exit_code = record.get("exit_code")
    failed = bool(err or record.get("status") == "ERROR" or (exit_code is not None and exit_code != 0))
    return (sec, begin, name, text, answer, failed, "main")


def _find_paths(session):
    if session:
        claude = sorted({p.resolve() for p in (*ROOT.glob(f"*/{session}*.jsonl"), *ROOT.glob(f"*/{session}*/subagents/**/*.jsonl"))})
        if claude:
            return claude
        return sorted({p.resolve() for p in AGY_ROOT.glob(f"{session}*/.system_generated/logs/transcript.jsonl")})
    agy = list(AGY_ROOT.glob("*/.system_generated/logs/transcript.jsonl"))
    if not agy:
        return []
    newest = max(agy, key=lambda p: p.stat().st_mtime)
    return [newest.resolve()]


def _claude_rows(record, path, started, done):
    """Yield finished Claude tool calls from one transcript record."""
    content = (record.get("message") or {}).get("content")
    if not isinstance(content, list):
        return
    at = parse_ts(record.get("timestamp"))
    agent = path.stem if "subagents" in path.parts else "main"
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "tool_use":
            started.setdefault(block.get("id"), (at, block.get("name"), plain(block.get("input"))))
        elif btype == "tool_result" and block.get("tool_use_id") in started and block["tool_use_id"] not in done:
            done.add(block["tool_use_id"])
            begin, name, text = started[block["tool_use_id"]]
            answer = result_text(block.get("content"))
            yield (at - begin if at and begin else 0, begin or 0, name, text, answer, bool(block.get("is_error")), agent)


def calls(paths, skipped):
    """One row for each finished tool call: seconds, start, tool, input, answer, failed, agent. Unreadable lines go to `skipped`."""
    done = set()  # a transcript repeats records
    for path in paths:
        started, agy_pending = {}, deque()
        with open(path, "rb") as lines:
            for raw in lines:
                try:
                    record = json.loads(raw)
                except ValueError:
                    skipped.append(path.name)
                    continue
                if not isinstance(record, dict):
                    continue
                rtype = record.get("type")
                if rtype == "PLANNER_RESPONSE":
                    at = parse_ts(record.get("created_at"))
                    agy_pending.extend((at, tc.get("name"), plain(tc.get("args") or {}))
                                       for tc in (record.get("tool_calls") or ()) if isinstance(tc, dict))
                elif rtype == "GENERIC" and agy_pending:
                    yield _agy_row(record, agy_pending)
                else:
                    yield from _claude_rows(record, path, started, done)


def main(argv=None):
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("session", nargs="?", default=os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    ap.add_argument("--top", type=int, default=15)
    a = ap.parse_args(argv)
    paths = _find_paths(a.session)
    if not paths:
        sys.exit(f"session_scan: no session {a.session!r} below {ROOT} or {AGY_ROOT}")
    skipped: list[str] = []
    rows = list(calls(paths, skipped))
    failed = [r for r in rows if r[5]]
    print(f"{len(paths)} files, {len(rows)} calls, {sum(r[0] for r in rows) / 60:.0f} minutes in calls, {len(failed)} failed, {len(skipped)} lines not readable")
    for title, some in (("FAILED", failed), ("SLOWEST", sorted(rows, key=lambda r: -r[0])[:a.top]), ("LARGEST ANSWER", sorted(rows, key=lambda r: -len(r[4]))[:a.top])):
        print(f"== {title}")
        for sec, _, name, text, answer, _, agent in some:
            print(f"{sec:.0f} s | {len(answer)} characters | {agent} | {name} | {clean(text, 160)}" + (f" | {clean(answer, 260)!r}" if title == "FAILED" else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
