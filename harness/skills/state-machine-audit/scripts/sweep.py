#!/usr/bin/env python3
"""Sweep a repo for signs of implicit state machines. Read-only, stdlib only.

Prints counts, never a verdict: each section is a lead to read, not a finding.
Usage:  python3 sweep.py [PATH ...] [--include-tests] [--top N]
        python3 sweep.py --self-test
Files come from `git ls-files` (so ignored and untracked trees are skipped).
"""

from __future__ import annotations

import argparse
import collections
import re
import subprocess
import sys
from pathlib import Path

CODE_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rb", ".java", ".kt", ".rs", ".cs", ".php", ".sql"}
SHELL_EXT = {".sh", ".bash", ".zsh"}
SKIP_PARTS = {"node_modules", "vendor", "opensrc", ".venv", "dist", "build", "third_party"}
STATE_NAME = r"(?:status|state|phase|stage|outcome|result|lifecycle)"

# a state-like name, then a comparison/assignment, then a quoted lowercase word
WORD_SITE = re.compile(
    STATE_NAME + r"""\w*['"\]\)]*\s*(?:===?|!==?|=|:|\bin\b|\bnot in\b)\s*[\(\[\{]?\s*['"]([a-z][a-z0-9_]{1,30})['"]""",
    re.IGNORECASE,
)
TYPE_DEF = re.compile(
    r"^\s*(?:export\s+)?(?:class|enum|type)\s+(\w*(?:State|Status|Phase|Stage|Outcome|Lifecycle)\w*)", re.MULTILINE
)
DENY_LIST = re.compile(STATE_NAME + r"""\w*\s+(?:not\s+)?in\s+[\{\(\[]\s*['"][a-z_]+['"]\s*,""", re.IGNORECASE)
NULL_AS_STATE = re.compile(r"""\b(\w+_at)\b\s*(?:IS\s+(?:NOT\s+)?NULL|is\s+(?:not\s+)?None|[!=]==?\s*null)""", re.IGNORECASE)
EXIT_CODE = re.compile(r"\bexit\s+(\d{1,3})\b")
INCIDENT = re.compile(r"(?:#|//|--|\*).*\b(stuck|forever|never retried|piled up|masquerad\w*|orphan\w*|zombie|stale)\b", re.IGNORECASE)

SYNONYMS = [
    {"done", "complete", "completed", "finished", "success", "succeeded", "ok"},
    {"failed", "failure", "error", "errored"},
    {"pending", "queued", "waiting"},
    {"running", "processing", "in_progress", "started", "indexing"},
    {"timeout", "timed_out"},
    {"cancelled", "canceled", "aborted"},
    {"skipped", "disabled", "noop"},
]


def tracked_files(roots: list[str]) -> list[Path]:
    got = subprocess.run(["git", "ls-files", "--", *roots], capture_output=True, text=True)
    if got.returncode == 0 and got.stdout.strip():
        return [Path(p) for p in got.stdout.splitlines() if p]
    # not a git repo (or nothing tracked): walk the given paths instead
    return [p for r in roots for p in Path(r).rglob("*") if p.is_file() and ".git" not in p.parts]


def wanted(path: Path, include_tests: bool) -> bool:
    if SKIP_PARTS & set(path.parts):
        return False
    if not include_tests and any(p in ("tests", "test", "__tests__", "spec") for p in path.parts):
        return False
    return path.suffix in CODE_EXT | SHELL_EXT


def scan(text: str) -> dict:
    return {
        "words": WORD_SITE.findall(text),
        "types": TYPE_DEF.findall(text),
        "deny": len(DENY_LIST.findall(text)),
        "null": NULL_AS_STATE.findall(text),
        "exits": sorted(set(EXIT_CODE.findall(text)), key=int),
        "incidents": [m.group(0).strip()[:140] for m in INCIDENT.finditer(text)],
    }


def synonym_hits(word_counts: collections.Counter) -> list[tuple[str, ...]]:
    hits = []
    for group in SYNONYMS:
        present = sorted(w for w in group if word_counts[w])
        if len(present) >= 2:
            hits.append(tuple(f"{w}×{word_counts[w]}" for w in present))
    return hits


def collect(files: list[Path]) -> dict:
    """Read each file once and gather every signal."""
    d: dict = {
        "words": collections.Counter(), "word_files": collections.defaultdict(set),
        "sites": collections.Counter(), "types": [], "deny": collections.Counter(),
        "nulls": collections.Counter(), "shells": [], "incidents": [],
    }
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        r, name = scan(text), str(f)
        for w in (w.lower() for w in r["words"]):
            d["words"][w] += 1
            d["word_files"][w].add(name)
        d["sites"][name] += len(r["words"])
        d["types"] += [(t, name) for t in r["types"]]
        d["deny"][name] += r["deny"]
        d["nulls"].update(r["null"])
        if f.suffix in SHELL_EXT and len(r["exits"]) >= 4:
            d["shells"].append((len(text.splitlines()), name, r["exits"]))
        d["incidents"] += [(name, line) for line in r["incidents"]]
    return d


def section(title: str, rows: list[str]) -> None:
    print(f"\n== {title} ==")
    for row in rows or ["none found"]:
        print("  " + row)


def report(d: dict, top: int) -> None:
    words, word_files = d["words"], d["word_files"]
    section("1. status words (word, sites, files) — many words for one concept is the lead",
            [f"{w:<22} {n:>4} sites  {len(word_files[w]):>3} files" for w, n in words.most_common(top)])
    section("2. words that may mean the same thing", ["  ".join(h) for h in synonym_hits(words)])
    section("3. files with the most status-word sites — hand-set state lives here",
            [f"{n:>4}  {f}" for f, n in d["sites"].most_common(top) if n >= 3])
    dup = sorted(t for t, c in collections.Counter(t for t, _ in d["types"]).items() if c > 1)
    section("4. state types that already exist — the pattern to copy, and duplicates to check",
            [f"{t:<30} {f}" for t, f in sorted(d["types"])[: top * 2]]
            + (["same name defined more than once: " + ", ".join(dup)] if dup else []))
    section("5. checks that list the bad words (a deny-list passes every new word)",
            [f"{n:>4}  {f}" for f, n in d["deny"].most_common(top) if n])
    section("6. a timestamp or NULL used as the state",
            [f"{n:<28} {c:>4} sites" for n, c in d["nulls"].most_common(top)])
    section("7. shell scripts with 4+ exit codes — the exit code is the state",
            [f"{lines:>5} lines  exits {','.join(ex):<22} {f}" for lines, f, ex in sorted(d["shells"], reverse=True)[:top]])
    section("8. comments that record a fault (stuck, forever, piled up ...) — the evidence trail",
            [f"{f}: {line}" for f, line in d["incidents"][: top * 2]])


def self_test() -> None:
    sample = (
        'job.status = "complete"\nif job.status == "completed": pass\n'
        'if inner_status in {"aborted", "failed"}: pass\n'
        "class TaskOutcome(str, Enum): pass\n"
        "WHERE e.expired_at IS NULL\n# 281 episodes sat here forever\nexit 0\nexit 75\n"
    )
    r = scan(sample)
    assert r["words"] == ["complete", "completed", "aborted"], r["words"]
    assert r["types"] == ["TaskOutcome"], r["types"]
    assert r["deny"] == 1 and r["null"] == ["expired_at"] and r["exits"] == ["0", "75"], r
    assert len(r["incidents"]) == 1, r["incidents"]
    assert synonym_hits(collections.Counter(r["words"])) == [("complete×1", "completed×1")]
    print("self-test ok")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", default=["."])
    ap.add_argument("--include-tests", action="store_true")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        self_test()
        return 0
    files = [f for f in tracked_files(args.paths) if wanted(f, args.include_tests)]
    if not files:
        print("no tracked source files under: " + " ".join(args.paths), file=sys.stderr)
        return 1
    print(f"scanned {len(files)} tracked files")
    report(collect(files), args.top)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
