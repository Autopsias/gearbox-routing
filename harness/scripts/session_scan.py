#!/usr/bin/env python3
"""Show what one whole session did: its failed, slowest and largest tool calls, with those of its subagents.

usage: session_scan.py [SESSION_ID] [--top 15]     # default: this session

Why: after a compaction a session sees only its tail. In one week 40 /improve sessions wrote their own reader
for this, and the automatic run of 2026-12-29 read only the tail and missed two findings.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parents[1] / "skills" / "plan-execute" / "scripts"))
from shipping_adapter import redact  # noqa: E402
from tool_error_clusters import parse_ts, result_text  # noqa: E402

ROOT = Path.home() / ".claude" / "projects"


def plain(value):
    """`key=value` text, not JSON: there a line break is `\\n` and a quote follows the key, and the redaction misses both."""
    if isinstance(value, dict):
        return " ".join(f"{k}={plain(v)}" for k, v in value.items())
    return " ".join(map(plain, value)) if isinstance(value, list) else str(value)


def clean(text, size):
    """The start of `text` without secrets; redact first, because a cut secret no longer looks like one."""
    return redact(text, max_len=max(len(text) * 2, 800))[:size].replace("\n", " ")


def calls(paths, skipped):
    """One row for each finished tool call: seconds, start, tool, input, answer, failed, agent. Unreadable lines go to `skipped`."""
    done = set()  # a transcript repeats records
    for path in paths:
        started = {}
        with open(path, "rb") as lines:
            for raw in lines:
                try:
                    record = json.loads(raw)
                except ValueError:
                    skipped.append(path.name)
                    continue
                content = (record.get("message") or {}).get("content") if isinstance(record, dict) else None
                for block in content if isinstance(content, list) else ():
                    if not isinstance(block, dict):
                        continue
                    at = parse_ts(record.get("timestamp"))
                    if block.get("type") == "tool_use":
                        started.setdefault(block.get("id"), (at, block.get("name"), plain(block.get("input"))))
                    elif block.get("type") == "tool_result" and block.get("tool_use_id") in started and block["tool_use_id"] not in done:
                        done.add(block["tool_use_id"])
                        begin, name, text = started[block["tool_use_id"]]
                        answer = result_text(block.get("content"))
                        yield (at - begin if at and begin else 0, begin or 0, name, text, answer, bool(block.get("is_error")),
                               path.stem if "subagents" in path.parts else "main")


def main(argv=None):
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("session", nargs="?", default=os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    ap.add_argument("--top", type=int, default=15)
    a = ap.parse_args(argv)
    paths = sorted({p.resolve() for p in (*ROOT.glob(f"*/{a.session}*.jsonl"), *ROOT.glob(f"*/{a.session}*/subagents/**/*.jsonl"))}) if a.session else []
    if not paths:
        sys.exit(f"session_scan: no session {a.session!r} below {ROOT}")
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
