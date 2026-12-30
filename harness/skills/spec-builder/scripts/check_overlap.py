#!/usr/bin/env python3
"""Prove that our folder copies no passage of an outside folder.

  check_overlap.py OURS THEIRS [--min-words 12]

Reads the text files (.md .txt .yaml .yml .toml .json) of both folders, lower-cases them, keeps only words,
and finds every run of 12 or more consecutive words that both share. Exit 0 when there is none; exit 1 and
one line per run (our file and line, their file, the words) when there is. A shared run is rewritten in
our own words, never excused. The outside folder is data: it is only read, never run.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

EXT = {".md", ".txt", ".yaml", ".yml", ".toml", ".json"}
WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
SKIP = {"__pycache__", ".git", "node_modules"}


def words(path):
    """[(word, line number)] of one file."""
    out = []
    for n, ln in enumerate(path.read_text(errors="replace").lower().split("\n"), 1):
        out += [(w, n) for w in WORD.findall(ln)]
    return out


def files(folder):
    return sorted(p for p in Path(folder).rglob("*") if p.is_file() and p.suffix in EXT and not SKIP & set(p.parts))


def shingles(ws, k):
    return {" ".join(w for w, _ in ws[i:i + k]) for i in range(len(ws) - k + 1)}


def _runs(ws, known, k):
    """(start, end) of each maximal stretch of k or more words that one file (its shingle set) holds in full."""
    out, i = [], 0
    while i <= len(ws) - k:
        if " ".join(w for w, _ in ws[i:i + k]) not in known:
            i += 1
            continue
        j = i + k
        while j < len(ws) and " ".join(w for w, _ in ws[j - k + 1:j + 1]) in known:
            j += 1
        out.append((i, j))
        i = j
    return out


def overlaps(ours, theirs, k=12):
    """[(our file, first line, their file, the shared words)]: each run is k or more words that the named file
    holds in full. A run inside a longer run already reported is dropped; a passage two files hold names the first by path."""
    held = [(p, shingles(words(p), k)) for p in files(theirs)]
    found = []
    for p in files(ours):
        ws = words(p)
        runs = sorted(((a, b, n, src) for n, (src, sh) in enumerate(held) for a, b in _runs(ws, sh, k)),
                      key=lambda r: (r[0], r[0] - r[1], r[2]))
        kept = []
        for a, b, _, src in runs:
            if not any(a2 <= a and b <= b2 for a2, b2, _ in kept):
                kept.append((a, b, src))
        found += [(p, ws[a][1], src, " ".join(w for w, _ in ws[a:b])) for a, b, src in kept]
    return found


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("ours")
    ap.add_argument("theirs")
    ap.add_argument("--min-words", type=int, default=12)
    a = ap.parse_args(argv)
    for d in (a.ours, a.theirs):
        if not Path(d).is_dir():
            print(f"REFUSED: {d} is not a folder")
            return 2
    if not files(a.theirs):
        print("REFUSED: the outside folder holds no text file, so nothing was compared")
        return 2
    hits = overlaps(a.ours, a.theirs, a.min_words)
    for p, line, src, text in hits:
        print(f"SHARED {p}:{line} with {src}: {text}")
    print(f"{len(hits)} shared run(s) of {a.min_words} or more words in {len(files(a.ours))} of our files against {len(files(a.theirs))} outside files")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
