#!/usr/bin/env python3
"""How much of each source file did this session really show the agent?

Why: a tool result over about 30,000 characters loses its middle with one short marker, so an agent
reports "0 unread" for files it never saw (2026-12-11: 11 files of one repo, bot.py 3 of 45 lines).

    read_coverage.py FILE_OR_FOLDER... [--session ID] [--until ISO_TIME]

Prints shown/total lines per file, the worst first, and exits 1 when a file is under 95%.
Counts only text that reached the model: tool results and attachments in the session log. Reading a
summary or a script that generates a file does not count. Skips dot files (.env too) and dot folders.
A notebook counts by the lines of its cells, so the script that generates it can have shown them.
"""
import argparse
import glob
import html
import json
import os
import re
import sys
from pathlib import Path

MIN_LINE = 13  # shorter lines ("else:", "return None") occur everywhere and prove nothing
ENOUGH = 0.95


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


def shown(log, until=""):
    """The text of every tool result and attachment before `until` (toolUseResult holds uncut text: not used)."""
    out = []
    for raw in Path(log).read_bytes().split(b"\n"):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue  # an empty or damaged line, or the last line while the session still writes it
        if not isinstance(rec, dict) or (until and str(rec.get("timestamp", "")) > until):
            continue
        if rec.get("type") == "user":
            out.extend(strings((rec.get("message") or {}).get("content")))
        elif rec.get("type") == "attachment":
            out.extend(strings(rec.get("attachment")))
        elif rec.get("type") == "response_item":
            item = rec.get("payload")
            if isinstance(item, dict) and item.get("type") in ("function_call_output", "custom_tool_call_output"):
                output = item.get("output")
                if isinstance(output, list):
                    out.extend(b["text"] for b in output if isinstance(b, dict) and isinstance(b.get("text"), str))
                else:
                    out.extend(strings(output))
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
    """(lines shown, lines) or None for a file that is not text."""
    try:
        text = text_of(path)
    except UnicodeDecodeError:
        return None
    lines = [ln for ln in (norm(raw).strip() for raw in text.split("\n")) if len(ln) >= MIN_LINE]
    return sum(ln in seen for ln in lines), len(lines)


def find_log(session):
    if Path(session).name != session:
        sys.exit("read_coverage: expected a session ID")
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
    sys.exit("read_coverage: no log for session %r; give --session" % session)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("paths", nargs="+")
    p.add_argument("--session", default=os.environ.get("CODEX_THREAD_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    p.add_argument("--until", default="", help="ignore what was shown after this UTC time")
    a = p.parse_args(argv)
    missing = [x for x in a.paths if not Path(x).exists()]
    if missing or not a.session:
        sys.exit("read_coverage: " + ("not found: " + ", ".join(missing) if missing else "give --session"))
    seen = shown(find_log(a.session), a.until)
    rows, binary = [], []
    for f in files(a.paths):
        got = coverage(f, seen)
        if got is None:
            binary.append(str(f))
        elif got[1]:
            rows.append((got[0] / got[1], got, str(f)))
    if not rows and not binary:
        sys.exit("read_coverage: no file with text in " + ", ".join(a.paths))
    low = [r for r in rows if r[0] < ENOUGH]
    for share, (n, total), name in sorted(rows):
        print("%-6s %4d/%-4d %s" % ("UNREAD" if share < ENOUGH else "read", n, total, name))
    for name in binary:
        print("%-6s %9s %s" % ("look", "not text", name))
    print("%d of %d text files read; %d not text (open them with Read)" % (len(rows) - len(low), len(rows), len(binary)))
    return 1 if low else 0


if __name__ == "__main__":
    sys.exit(main())
