#!/usr/bin/env python3
"""Fact-sheet gate: no output may state a date, number or decision body the owner did not approve.

    fact_sheet_check.py FACT_SHEET.md OUTPUT...

The fact sheet is the list the owner approved next to the storyline: every
date, number, decision body and step the outputs will state. The ledger
says what a source holds; the fact sheet says what the owner agreed to
say. A source can hold a plan milestone that is not a requirement (seen
2026-12-13: an end-of-January date and an extra approval step reached
every level and the video).

Findings (exit 1):
  NUMBER  a number that the fact sheet does not hold (same rule as ledger_check)
  MONTH   a month name (EN, PT, ES) that the fact sheet does not hold
  BODY    a decision body that the fact sheet does not name

Review lines (no finding): every sentence that names a body listed on the
fact sheet's `rare:` line, so the builder reads each place where a rare
route appears. Optional fact sheet lines:
  bodies: Steering committee, Works council   (more body names to watch)
  rare: ExCom, Board                         (bodies that only rare cases reach)
Standard library only.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ledger_check import load, numbers  # noqa: E402

MONTHS = {
    1: "january janeiro enero", 2: "february fevereiro febrero", 3: "march março marzo",
    4: "april abril", 5: "may maio mayo", 6: "june junho junio", 7: "july julho julio",
    8: "august agosto", 9: "september setembro septiembre", 10: "october outubro octubre",
    11: "november novembro noviembre", 12: "december dezembro diciembre",
}
ABBR = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
BODIES = ["ExCom", "Board", "CEO", "Steering committee", "Steering group", "Shareholders",
          "General Assembly", "Conselho", "Consejo"]


def months(text: str) -> set[int]:
    found = set()
    low = text.casefold()
    for n, names in MONTHS.items():
        for name in names.split():
            if name == "may" or name == "mar":
                continue  # shortcut: English words, counted only beside a digit below; "May to June" is missed
            if re.search(rf"\b{name}\b", low):
                found.add(n)
    for n, ab in enumerate(ABBR, 1):  # "31 Jan", "May 2027", "Oct–Dec"
        if re.search(rf"(\d\s*{ab}\w*\b|\b{ab}\w*\.?\s*[\d–-])", low):
            found.add(n)
    return found


def bodies(text: str, names: list[str]) -> set[str]:
    return {b for b in names if re.search(rf"\b{re.escape(b)}\b", text, re.I if b.islower() else 0)}


def sheet_list(text: str, key: str) -> list[str]:
    m = re.search(rf"(?im)^[\s*-]*{key}\s*:\s*(.+)$", text)
    return [x.strip() for x in m.group(1).split(",") if x.strip()] if m else []


def check(sheet_text: str, out_text: str, label: str) -> tuple[list[str], list[str]]:
    names = BODIES + [b for b in sheet_list(sheet_text, "bodies") if b not in BODIES]
    rare = sheet_list(sheet_text, "rare")
    finds = [f"NUMBER  {label}: {n} is not on the fact sheet"
             for n in sorted(numbers(out_text) - numbers(sheet_text), key=lambda s: (len(s), s))]
    finds += [f"MONTH   {label}: {MONTHS[m].split()[0]} is not on the fact sheet"
              for m in sorted(months(out_text) - months(sheet_text))]
    finds += [f"BODY    {label}: {b} is not on the fact sheet"
              for b in sorted(bodies(out_text, names) - bodies(sheet_text, names))]
    review = []
    for sent in re.split(r"(?<=[.!?])\s+|\n+", out_text):
        hit = bodies(sent, rare)
        if hit:
            review.append(f"REVIEW  {label}: [{', '.join(sorted(hit))}] {sent.strip()[:160]}")
    return finds, review


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] in {"-h", "--help"}:
        print(__doc__)
        return 2
    sheet = load(Path(argv[0]))
    findings = 0
    for p in map(Path, argv[1:]):
        if not p.exists():
            print(f"MISSING {p}")
            findings += 1
            continue
        finds, review = check(sheet, load(p), str(p))
        for line in finds + review:
            print(line)
        findings += len(finds)
    print(f"{findings} finding(s) across {len(argv) - 1} output(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
