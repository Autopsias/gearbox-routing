#!/usr/bin/env python3
"""How much of each source file did this session really show the agent?

Why: a tool result over about 30,000 characters loses its middle with one short marker, so an agent
reports "0 unread" for files it never saw (2026-12-11: 11 files of one repo, bot.py 3 of 45 lines).

    read_coverage.py FILE_OR_FOLDER... [--session ID] [--until ISO_TIME]

Prints shown/total lines per file, the worst first, and exits 1 when a file is under 95%.
Counts only text that reached the model: direct user text, tool results, and attachments in the session log. Reading a
summary or a script that generates a file does not count. Skips dot files (.env too) and dot folders.
A notebook counts by the lines of its cells, so the script that generates it can have shown them.
"""
import argparse
from datetime import datetime, timezone
from fractions import Fraction
import glob
import html
import json
import os
import re
import sys
from pathlib import Path

MIN_LINE = 13  # shorter lines ("else:", "return None") occur everywhere and prove nothing
ENOUGH = 0.95
TRUNC_RE = re.compile(
    r"\[Showing characters \d+ to \d+\. Call web_fetch_exa"
    r"|<truncated \d+ of \d+ bytes"
    r"|^\.\.\. \(\d+ lines truncated\)$",
    re.M,
)
# Agent-annotated YouTube frame markers (getting-the-source.md step 3) are written by edit_file
# after source.md is read; unannotated `(not read yet)` markers stay counted.
ANNOTATED_FRAME_RE = re.compile(
    r"^> FRAME \[\d+:\d\d(?::\d\d)?\] frames/t\d{5}\.jpg \| on screen: (?!\(not read yet\)$).+"
)
AGY_BRAIN_RE = re.compile(r"/brain/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ISO_TS_RE = re.compile(
    r"^(?P<y>\d{4})(?P<ds>-?)(?P<mo>\d{2})(?P=ds)(?P<d>\d{2})"
    r"[Tt ]"
    r"(?P<h>\d{2})(?:(?P<ts>:?)(?P<mi>\d{2})(?:(?P=ts)(?P<s>\d{2})(?:[.,](?P<frac>\d{1,18}))?)?)?"
    r"(?:(?P<z>[Zz])|(?P<sign>[+-])(?P<zh>\d{2})(?:(?P<zs>:?)(?P<zm>\d{2})(?:(?P=zs)(?P<zsec>\d{2})(?:[.,](?P<zfrac>\d{1,18}))?)?)?)\Z",
    re.ASCII,
)


def norm(text):
    """Undo what a REPL or JSON result does to a line, the same way on both sides."""
    text = html.unescape(text)
    text = re.sub(r"\\+[nt]", " ", text)
    return re.sub(r"\s+", " ", re.sub(r"\\+", "", text))


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, (list, dict)):
        for child in (node if isinstance(node, list) else node.values()):
            yield from strings(child)


def _frac_seconds(digits):
    return Fraction(int(digits), 10 ** len(digits)) if digits else Fraction(0)


def _parse_utc(value):
    if not isinstance(value, str):
        return None
    m = ISO_TS_RE.match(value)
    if not m:
        return None
    try:
        base = datetime(
            int(m.group("y")), int(m.group("mo")), int(m.group("d")),
            int(m.group("h")), int(m.group("mi") or 0), int(m.group("s") or 0),
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None
    delta = base - EPOCH
    instant = Fraction(delta.days * 86400 + delta.seconds) + _frac_seconds(m.group("frac"))
    if m.group("z"):
        return instant
    zh, zm, zsec = int(m.group("zh")), int(m.group("zm") or 0), int(m.group("zsec") or 0)
    if zh >= 24 or zm >= 60 or zsec >= 60:
        return None
    offset = Fraction(zh * 3600 + zm * 60 + zsec) + _frac_seconds(m.group("zfrac"))
    return instant - offset if m.group("sign") == "+" else instant + offset


def _codex_item_texts(item):
    if not isinstance(item, dict):
        return []
    kind = item.get("type")
    if kind in ("function_call_output", "custom_tool_call_output"):
        output = item.get("output")
        if isinstance(output, list):
            return [b["text"] for b in output if isinstance(b, dict) and isinstance(b.get("text"), str)]
        return list(strings(output))
    if kind == "message" and item.get("role") == "user":
        content = item.get("content")
        if isinstance(content, list):
            return [
                b["text"]
                for b in content
                if isinstance(b, dict) and b.get("type") == "input_text" and isinstance(b.get("text"), str)
            ]
    return []


def shown(log, until=""):
    """The text of every direct user input, tool result, and attachment before `until` (toolUseResult holds uncut text: not used)."""
    out = []
    until_dt = _parse_utc(until) if until else None
    if until and until_dt is None:
        return ""
    for raw in Path(log).read_bytes().split(b"\n"):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue  # an empty or damaged line, or the last line while the session still writes it
        if not isinstance(rec, dict):
            continue
        if until:
            raw_ts = rec.get("timestamp") or rec.get("created_at") or ""
            rec_dt = _parse_utc(raw_ts)
            if rec_dt is None or rec_dt > until_dt:
                continue
        if rec.get("type") == "user":
            out.extend(strings((rec.get("message") or {}).get("content")))
        elif rec.get("type") == "attachment":
            out.extend(strings(rec.get("attachment")))
        elif rec.get("type") == "response_item":
            out.extend(_codex_item_texts(rec.get("payload")))
        elif rec.get("type") in ("USER_INPUT", "GENERIC", "SYSTEM_MESSAGE"):
            out.extend(strings(rec.get("content")))
    return norm("\n".join(out))


def files(paths):
    for p in map(Path, paths):
        found = sorted(f for f in p.rglob("*") if f.is_file()) if p.is_dir() else [p]
        for f in found:
            rel = f.relative_to(p).parts if p.is_dir() else (f.name,)
            if not any(part.startswith(".") for part in rel):
                yield f


def text_of(path):
    """The file's text; for a notebook the source of its cells (the JSON quotes every line)."""
    raw = path.read_bytes()
    if path.suffix == ".ipynb":
        try:
            return "\n".join("".join(c["source"]) for c in json.loads(raw)["cells"])
        except (ValueError, KeyError, TypeError):
            pass  # not a notebook after all: compare the raw lines
    return raw.decode("utf-8")


def coverage(path, seen):
    """(lines shown, lines, truncated) or None for a file that is not text."""
    try:
        text = text_of(path)
    except UnicodeDecodeError:
        return None
    truncated = bool(TRUNC_RE.search(text))
    lines = [
        ln
        for raw in text.split("\n")
        if not ANNOTATED_FRAME_RE.match(raw.strip())
        for ln in (norm(raw).strip(),)
        if len(ln) >= MIN_LINE
    ]
    return sum(ln in seen for ln in lines), len(lines), truncated


def infer_agy_session(paths):
    """Infer an Antigravity session UUID when inputs sit under .../brain/<uuid>/..."""
    found = set()
    for raw in paths:
        m = AGY_BRAIN_RE.search(str(Path(raw).resolve()).replace("\\", "/"))
        if m:
            found.add(m.group(1))
    return next(iter(found)) if len(found) == 1 else ""


def find_log(session):
    if Path(session).name != session:
        sys.exit("read_coverage: expected a session ID")
    raw_session = session
    session = glob.escape(session)
    homes = [os.environ.get("CLAUDE_CONFIG_DIR") or "", str(Path.home() / ".claude")]
    for home in filter(None, homes):
        hits = glob.glob(os.path.join(glob.escape(home), "projects", "*", session + ".jsonl"))
        if hits:
            return hits[0]
    codex = os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
    hits = glob.glob(os.path.join(glob.escape(codex), "sessions", "*", "*", "*", "rollout-*-" + session + ".jsonl"))
    if len(hits) == 1:
        return hits[0]
    if hits:
        sys.exit("read_coverage: ambiguous Codex session ID")
    agy_homes = [os.environ.get("ANTIGRAVITY_HOME") or "", str(Path.home() / ".gemini" / "antigravity-cli")]
    for root in filter(None, agy_homes):
        cand = Path(root) / "brain" / raw_session / ".system_generated" / "logs" / "transcript_full.jsonl"
        if cand.is_file():
            return str(cand)
    orca_agy = os.environ.get("ORCA_AGY_SESSIONS_DIR") or str(
        Path.home() / "Library" / "Application Support" / "orca" / "agy-sessions"
    )
    hits = glob.glob(
        os.path.join(glob.escape(orca_agy), "*", "brain", session, ".system_generated", "logs", "transcript_full.jsonl")
    )
    if len(hits) == 1:
        return hits[0]
    if hits:
        sys.exit("read_coverage: ambiguous Antigravity session ID")
    sys.exit("read_coverage: no log for session %r; give --session" % raw_session)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("paths", nargs="+")
    p.add_argument("--session", default=os.environ.get("CODEX_THREAD_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    p.add_argument("--until", default="", help="ignore what was shown after this UTC time")
    a = p.parse_args(argv)
    missing = [x for x in a.paths if not Path(x).exists()]
    session = a.session or infer_agy_session(a.paths)
    if missing or not session:
        sys.exit("read_coverage: " + ("not found: " + ", ".join(missing) if missing else "give --session"))
    if a.until and _parse_utc(a.until) is None:
        sys.exit("read_coverage: invalid --until timestamp %r" % a.until)
    seen = shown(find_log(session), a.until)
    rows, binary = [], []
    for f in files(a.paths):
        got = coverage(f, seen)
        if got is None:
            binary.append(str(f))
        elif got[1]:
            rows.append((got[0] / got[1], got, str(f)))
    if not rows and not binary:
        sys.exit("read_coverage: no file with text in " + ", ".join(a.paths))
    bad = [r for r in rows if r[0] < ENOUGH or r[1][2]]
    for share, (n, total, truncated), name in sorted(rows, key=lambda r: (not r[1][2], r[0])):
        label = "TRUNC" if truncated else ("UNREAD" if share < ENOUGH else "read")
        print("%-6s %4d/%-4d %s" % (label, n, total, name))
    for name in binary:
        print("%-6s %9s %s" % ("look", "not text", name))
    print("%d of %d text files read; %d not text (open them with Read)" % (len(rows) - len(bad), len(rows), len(binary)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
