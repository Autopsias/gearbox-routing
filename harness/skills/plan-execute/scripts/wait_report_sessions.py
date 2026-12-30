#!/usr/bin/env python3
"""Read the record of the session that ran a plan: what it did, and what ended each silence. Read-only.

Used by wait_report.py. Claude Code writes the session id on each plan log row (`orchestrator`).
Antigravity gives a plan script no id, so its record is found by the plan name in a run.py command.
"""
import json
import os
import re
from pathlib import Path

import safe_json as sj
import transcript_find as tf

SILENT_S = 600          # a shorter pause is the model at work
WAKE_ROWS = 12          # rows after a silence that can hold the message that ended it
WORK = "the session reads, thinks or writes"
OWNER, OTHER, JOB = "waits for a message of the owner", "waits for another session", "waits for a job in the background: "
_STEP, _LOOP = re.compile(r"\brun\.py\b"), re.compile(r"\b(sleep|until)\b")
_DRIVES = re.compile(r"\brun\.py\b.{0,80}?\b(begin|apply|verify-begin|verify-run|land)\b")
_TOOL_ID = re.compile(r"<tool-use-id>([^<]+)</tool-use-id>")
_TAG = re.compile(r"\s*<([\w-]+)")
_WATCH = ("Monitor", "Poll", "Yield", "TaskOutput")
_AGY_TASK = re.compile(r"task id: (\S+)\s+Task Description: (.*)", re.S)
_AGY_SENDER = re.compile(r"sender=(\S+)")


def when(value):
    """Epoch seconds, or None for a time that is absent or not readable."""
    at = sj.parse_iso_aware(value)
    return at.timestamp() if at else None


def _text(row):
    body = row.get("content") or (sj.get_dict(row, "message") or {}).get("content") or ""
    if isinstance(body, list):
        body = " ".join(str(b.get("text") or "") for b in body if isinstance(b, dict))
    return str(body)


def _job(name, given):
    """(what a tool call does in the words of the report, its own words)."""
    command = str(given.get("command") or given.get("code") or "")
    if name == "AskUserQuestion":
        kind = "question to the owner"
    elif name in ("Agent", "Task", "Workflow"):
        kind = "an agent"
    elif name in _WATCH or _LOOP.search(command):
        kind = "a wait loop"
    else:
        kind = "a plan step (run.py)" if _STEP.search(command) else "another command"
    return kind, str(given.get("description") or command)


def _waker(row, jobs):
    """(who or what this row says ended a silence, its own words), or None when it does not say."""
    if row.get("subtype") == "scheduled_task_fire":
        return "waits for a timer", ""
    text, origin = _text(row), row.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else origin
    queued = row.get("type") == "queue-operation" and row.get("operation") == "enqueue"
    if not text or not (queued or row.get("type") == "user"):
        return None
    if kind == "peer" or "cross-session-message" in text[:200] or "orchestration message" in text[:200]:
        return OTHER, text
    tag = _TAG.match(text)
    tag = tag.group(1) if tag else ""
    if tag in ("task-notification", "event", "agent-message"):
        if tag == "task-notification" and "<task-id>" not in text:
            return None                    # a notice about a hook, printed next to the real cause
        ref = _TOOL_ID.search(text)
        job, words = jobs.get(ref.group(1) if ref else "", ("an agent" if tag == "agent-message" else "not named", ""))
        return JOB + job, words
    if kind == "human" or (queued and not tag) or tag in ("bash-input", "command-message"):
        return OWNER, text
    return None


def _pauses(points):
    """Name each pause between two rows: a short one is the model at work, a silence has the cause that ended it."""
    out = []
    for i in range(1, len(points)):
        a, b = points[i - 1][0], points[i][0]
        why = (WORK, "")
        if b - a > SILENT_S:
            why = next((w for _, w in points[i:i + WAKE_ROWS] if w), None)
        if why:
            out.append((why[0], a, b, why[1]))
    return out


def claude_spans(path):
    """[(label, start, end, own words)] of one Claude Code transcript: tools, model work and silences."""
    out, points, open_calls, jobs = [], [], {}, {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            row = sj.load_dict(line) if '"timestamp"' in line else None
            at = when(row.get("timestamp")) if row else None
            if at is None:
                continue
            body = (sj.get_dict(row, "message") or {}).get("content")
            for b in body if isinstance(body, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    jobs[b.get("id")] = _job(b.get("name"), sj.get_dict(b, "input") or {})
                    open_calls[b.get("id")] = at
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in open_calls:
                    kind, words = jobs[b["tool_use_id"]]
                    out.append((kind if kind.startswith("question") else f"the session runs {kind}",
                                open_calls.pop(b["tool_use_id"]), at, words))
            points.append((at, _waker(row, jobs)))
    return out + _pauses(points)


def agy_spans(path):
    """The same as `claude_spans`, for one Antigravity record."""
    points, jobs = [], {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            row = sj.load_dict(line) or {}
            at, text, why = when(row.get("created_at")), str(row.get("content") or ""), None
            if at is None:
                continue
            if row.get("status") == "RUNNING" and (m := _AGY_TASK.search(text)):
                jobs[m.group(1)] = _job("run_command", {"command": m.group(2)})
            elif row.get("type") == "SYSTEM_MESSAGE" and (m := _AGY_SENDER.search(text)):
                known = ("not named", "") if "/task-" in m.group(1) else ("an agent", "")
                kind, words = jobs.get(m.group(1), known)
                why = JOB + kind, words
            elif row.get("type") == "USER_INPUT":
                why = (OTHER if "orchestration message" in text else OWNER), text.split("</USER_REQUEST>")[0].replace("<USER_REQUEST>", "")
            points.append((at, why))
    return _pauses(points)


def _drives(line, plan_name):
    """True when this Antigravity row runs a step of the plan (a prompt that only names it does not count)."""
    if plan_name not in line or "run.py" not in line:
        return False
    calls = sj.get_list(sj.load_dict(line) or {}, "tool_calls") or []
    return any(plan_name in c and _DRIVES.search(c) for c in map(json.dumps, calls))


def find_agy(plan_name, since):
    """Records of the Antigravity sessions that ran the plan, last written after `since`."""
    home = Path(os.environ.get("ANTIGRAVITY_HOME") or Path.home() / ".gemini" / "antigravity-cli")
    found = []
    for path in home.glob("brain/*/.system_generated/logs/transcript.jsonl"):
        try:
            if path.stat().st_mtime < since:
                continue
            with open(path, encoding="utf-8", errors="replace") as fh:
                if any(_drives(line, plan_name) for line in fh):
                    found.append(path)
        except OSError:
            continue
    return found


def find_claude(rows):
    """(transcripts of the sessions on the plan log rows, how many have none here)."""
    ids = {r["orchestrator"] for r in rows if sj.get_str(r, "orchestrator")}
    found = {p.stem: p for p in tf.projects_root().glob("*/*.jsonl") if p.stem in ids} if ids else {}
    return list(found.values()), len(ids - set(found))
