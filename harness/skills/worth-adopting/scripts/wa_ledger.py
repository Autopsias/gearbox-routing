#!/usr/bin/env python3
"""Read and write the worth-adopting ledger, one file per row, without printing it whole.

The ledger is the folder docs/worth-adopting/ledger/: each row is one file
<date>-<slug>.md holding one table line, and each owner override is one file under
ledger/overrides/. Why: one shared LEDGER.md conflicted on every parallel run (2026-12-10:
pull request 553 needed 3 extra rebases and about 38 minutes of merge waits).

Why the short output: a ledger row is 1 to 5 KB, and ad-hoc reads overflowed the tool output five times
(2026-11-13 three, 2026-11-17 two). A cell cut at 500 characters then became a wrong fact
in a report. Every list command here prints short lines; `row` prints one row in full.

    wa_ledger.py find <regex>            rows that match, one short line each
    wa_ledger.py row <text> [--field F]  ONE row in full (F: date source author url verdicts
                                      largest report decision result)
    wa_ledger.py open [--today D]        rows still open, or with a due date that has passed
    wa_ledger.py overrides [--all]       owner overrides not marked absorbed
    wa_ledger.py retro-due [--list]      says when a retro is due; --list prints the rows dated after the last retro
    wa_ledger.py add-row < row.txt       write a new row file
    wa_ledger.py add-override "<line>"   write a new override file
    wa_ledger.py absorb <text> "<why>"   mark the ONE open override that matches as absorbed today
    wa_ledger.py note <text> '<note>' [--field decision] [--force]
    wa_ledger.py note <text> - [--field decision] [--force] <<'EOF'
                                      add a note to the Result (or Decision) cell of one row;
                                      '-' reads the note from stdin (avoids shell backtick/glob
                                      expansion); a cell that says only "open" is replaced; refuses
                                      duplicate same-day or post-close Checked notes unless --force
                                      is passed

`--ledger DIR` names the folder; the default is docs/worth-adopting/ledger under the
current directory. Rows sort by file name, so by date.
"""
import argparse
import datetime
import os
import re
import sys

FIELDS = ["date", "source", "author", "url", "verdicts", "largest", "report", "decision", "result"]
ROW = re.compile(r"^\| \d{4}-\d{2}-\d{2} \|")
OVERRIDE = re.compile(r"^- \d{4}-\d{2}-\d{2} ")
OVERRIDES = "overrides"
LINE_CAP = 600      # one list line
TOTAL_CAP = 12000   # one list command
DONE = re.compile(r"\b(closed|met|none needed|no measurement defined|declined)\b", re.I)
CHECKED_NOTE = re.compile(r"^Checked (\d{4}-\d{2}-\d{2})\b", re.I)
# a verdicts cell names a verdict: 3 of 112 rows held "0 / 2 / 0 / 20" or a repo name (retro 2026-12-09)
VERDICT_WORD = re.compile(r"ADOPT|TRIAL|PARK|DROP|carried|nothing here|counts over")


def cells(line):
    """Split one row. Only the Verdicts cell may hold ' | ', so cut 4 from each side."""
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") else body
    left = body.split(" | ", 4)
    if len(left) < 5:
        raise ValueError("row has fewer than 9 cells: " + line[:80])
    right = left[4].rsplit(" | ", 4)
    if len(right) < 5:
        raise ValueError("row has fewer than 9 cells: " + line[:80])
    return dict(zip(FIELDS, [c.strip() for c in left[:4] + right]))


def short(text, cap=LINE_CAP):
    return text if len(text) <= cap else text[: cap - 12] + " …(+%d)" % (len(text) - cap + 12)


def emit(lines):
    """Print list output under one total cap, and say what was left out."""
    used = 0
    for i, line in enumerate(lines):
        line = short(line)
        if used + len(line) > TOTAL_CAP:
            print("… %d more lines not shown; narrow the search" % (len(lines) - i))
            return
        print(line)
        used += len(line) + 1


def load(path):
    with open(path, encoding="utf-8") as f:
        return f.read().split("\n")


def entries(folder, sub=""):
    """(path, line) for each one-line file in the folder, sorted by name."""
    d = os.path.join(folder, sub)
    if not os.path.isdir(d):
        return []
    names = sorted(n for n in os.listdir(d) if n.endswith(".md") and n != "README.md")
    return [(os.path.join(d, n), "\n".join(load(os.path.join(d, n))).strip()) for n in names]


def rows(folder):
    found = entries(folder)
    bad = [p for p, ln in found if not ROW.match(ln) or "\n" in ln]
    if bad:  # a hand-merged conflict or a second line: refuse rather than read past it
        raise SystemExit("ledger: not one table row: %s" % ", ".join(bad))
    return found


def override_lines(folder):
    return [(p, ln) for p, ln in entries(folder, OVERRIDES) if OVERRIDE.match(ln)]


def save(path, line):
    with open(path, "w", encoding="utf-8") as f:
        f.write(line.rstrip() + "\n")


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60].rstrip("-") or "row"


def new_path(folder, base):
    """A free <base>.md in the folder; a taken name gets -2, -3."""
    os.makedirs(folder, exist_ok=True)
    path, n = os.path.join(folder, base + ".md"), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(folder, "%s-%d.md" % (base, n))
    return path


def row_base(c):
    """The report's own name when it carries this row's date, else <date>-<slug of the source>."""
    found = REPORT_PATH.search(c["report"])
    name = os.path.basename(found.group(1))[:-3] if found else ""
    return name if name.startswith(c["date"] + "-") else "%s-%s" % (c["date"], slug(c["source"]))


def match_one(pairs, text):
    """The ONE (key, line) pair that the text names; pairs come from rows()."""
    hits = [(i, ln) for i, ln in pairs if ln.startswith("| %s |" % text)]  # a date names its own row first
    if len(hits) != 1:
        hits = [(i, ln) for i, ln in pairs if text.lower() in " | ".join(ln.split(" | ")[:4]).lower()]
    if len(hits) != 1:
        emit(["%d rows match '%s' in date, source, author or url:" % (len(hits), text)]
             + ["  " + " | ".join(ln.split(" | ")[:2])[2:] for _, ln in hits])
        raise SystemExit(2)
    return hits[0]


def cmd_find(a, pairs):
    rx = re.compile(a.regex, re.I)
    out = []
    for _, line in pairs:
        if rx.search(line):
            c = cells(line)
            out.append("%s | %s | %s | decision: %s" % (c["date"], short(c["source"], 80),
                                                       short(c["verdicts"], 300), short(c["decision"], 100)))
    emit(out or ["no row matches"])


def cmd_row(a, pairs):
    _, line = match_one(pairs, a.text)
    c = cells(line)
    for name in ([a.field] if a.field else FIELDS):
        print("%s: %s" % (name, c[name]))  # in full on purpose: one row, asked for by name


EVENT = re.compile(r"(?P<open>^open\b|\bstill open\b)|(?P<due>\bdue (\d{4}-\d{2}-\d{2}))|(?P<done>%s)" % DONE.pattern, re.I)


def result_is_closed(text):
    last = None
    for last in EVENT.finditer(text):
        pass
    return bool(last and last.group("done"))


def is_open(c, today):
    """The LAST status word in a cell decides: a cell grows by notes, so old words stay in it."""
    for name in ("decision", "result"):
        last = None
        for last in EVENT.finditer(c[name]):
            pass
        if last is None or last.group("done"):
            continue
        if last.group("open"):
            return "%s open" % name
        if name == "result" and last.group(3) <= today:
            return "due %s passed" % last.group(3)
    return None


def cmd_open(a, pairs):
    today = a.today or datetime.date.today().isoformat()
    out = []
    for _, line in pairs:
        c = cells(line)
        why = is_open(c, today)
        if why:
            out.append("%s | %s | %s | result ends: …%s" % (c["date"], short(c["source"], 70), why, c["result"][-300:]))
    emit(out or ["no open row"])


def cmd_overrides(a, pairs):
    out = [ln for _, ln in override_lines(a.ledger) if a.all or "absorbed" not in ln]
    emit(out or ["no override"])


def cmd_retro_due(a, pairs):
    rs = [(os.path.basename(p), cells(ln)) for p, ln in pairs]
    # shortcut: files keep no time of day, so warn on non-retro rows sharing the retro's own date
    last = max([c["date"] for _, c in rs if c["source"].lower().startswith("retro")] or [""])
    after = [c for _, c in rs if c["date"] > last]
    same_day = [name for name, c in rs if last and c["date"] == last and not c["source"].lower().startswith("retro")]
    since = len(after)
    live = sum(1 for _, ln in override_lines(a.ledger) if "absorbed" not in ln)
    print("rows after the last retro: %d (bar 8) · overrides not absorbed: %d (bar 3)" % (since, live))
    if same_day:
        print("same-day rows on %s (check order vs retro): %s" % (last, ", ".join(same_day)))
    if getattr(a, "list", False):  # the retro works on these rows only; find cannot anchor on a date
        emit(["%s | %s | %s | decision: %s" % (c["date"], short(c["source"], 80), short(c["verdicts"], 300),
                                               short(c["decision"], 100))
              for c in after])
    if since >= 8 or live >= 3:
        print("Enough outcomes for a retro: `/worth-adopting retro`.")


BIG_PICTURE = ("## Above the target", "## At full size", "## Drop challenge", "## Principles")
# backticks optional: 2026-11-20, 0 of 3 example-project rows and 12 of 74 gearbox rows had none, so the check never ran
REPORT_PATH = re.compile(r"`?(docs/worth-adopting/[^`\s|]+\.md)`?")


def check_big_picture(row, ledger_path):
    """Refuse a row whose report skips the look past the target: six owner corrections to 2026-11-18."""
    found = REPORT_PATH.search(row["report"])
    if row["source"].lower().startswith("retro") or not found:
        return  # shortcut: a report outside docs/worth-adopting/ is not checked; none exists today
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(ledger_path))))  # <root>/docs/worth-adopting/ledger
    report = os.path.join(root, found.group(1))
    if not os.path.isfile(report):
        raise SystemExit("ledger: write the report %s before its row" % found.group(1))
    text = load(report)
    for head in BIG_PICTURE:
        if head not in text:
            raise SystemExit("ledger: %s has no '%s' section" % (found.group(1), head))
        body = text[text.index(head) + 1:]
        body = body[:next((i for i, ln in enumerate(body) if ln.startswith("## ")), len(body))]
        if not any(ln.startswith("- ") and not ln.startswith(("- <", "- **<")) for ln in body):
            raise SystemExit("ledger: '%s' in %s is empty or still the template; write a find, "
                             "or '- none: <the reason>'" % (head, found.group(1)))
        for ln in body:  # 2026-12-27: an idea was dropped on a test of a smaller question; the owner took it back
            if re.search(r"same question: no\b.*\b(DROP|PARK)", ln):
                raise SystemExit("ledger: '%s' drops an idea that was not tested itself; test it, or give TRIAL: %s"
                                 % (head, ln[:120]))
    check_read_coverage(row, text, found.group(1))


COVERAGE = "## Read coverage"
NONE_UNREAD = ("0", "none", "-")


def check_read_coverage(row, text, name):
    """Refuse verdicts on a source read only in part: the 2026-12-05 run judged 12 repos from their main files."""
    if COVERAGE not in text:
        raise SystemExit("ledger: %s has no '%s' table; list each repo or part with files read and unread" % (name, COVERAGE))
    body = text[text.index(COVERAGE) + 1:]
    body = body[:next((i for i, ln in enumerate(body) if ln.startswith("## ")), len(body))]
    rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in body
            if ln.strip().startswith("|") and not set(ln.strip()) <= set("|-: ")]
    rows = [r for r in rows[1:] if r and not r[0].startswith("<")]  # rows[0] is the header
    if not rows:
        raise SystemExit("ledger: '%s' in %s is empty or still the template" % (COVERAGE, name))
    unread = [r[0] for r in rows if len(r) < 3 or r[2].lower() not in NONE_UNREAD]
    if unread and "provisional" not in row["verdicts"].lower():
        raise SystemExit("ledger: %s left files unread in %s; read them, or mark the verdicts 'provisional'"
                         % (name, ", ".join(unread)))


def cmd_add_row(a, pairs, path):
    new = [ln for ln in sys.stdin.read().split("\n") if ln.strip()]
    if len(new) != 1 or not ROW.match(new[0]):
        raise SystemExit("ledger: give exactly one line that starts with '| YYYY-MM-DD |'")
    c = cells(new[0])  # also refuses a row with the wrong number of cells
    if not VERDICT_WORD.search(c["verdicts"]):
        raise SystemExit("ledger: the verdicts cell names no verdict (ADOPT/TRIAL/PARK/DROP n, or carried); got: %s"
                         % short(c["verdicts"], 80))
    key = (c["date"], c["source"], c["author"], c["url"])
    if any((e["date"], e["source"], e["author"], e["url"]) == key for e in (cells(ln) for _, ln in pairs)):
        raise SystemExit("ledger: duplicate row for %s | %s" % (c["date"], short(c["source"], 60)))
    check_big_picture(c, path)
    target = new_path(path, row_base(c))
    save(target, new[0])
    print("row added: %s" % target)


def cmd_absorb(a, pairs, path):
    hits = [(i, ln) for i, ln in override_lines(a.ledger) if "absorbed" not in ln and a.text.lower() in ln.lower()]
    if len(hits) != 1:
        emit(["%d open overrides match '%s':" % (len(hits), a.text)] + ["  " + ln[:LINE_CAP] for _, ln in hits])
        raise SystemExit(2)
    i, ln = hits[0]
    save(i, "%s · absorbed %s (%s)" % (ln.rstrip(), a.today or datetime.date.today().isoformat(), a.why.strip()))
    print("override marked absorbed: %s" % ln[:80])


def cmd_add_override(a, pairs, path):
    if not OVERRIDE.match(a.line) or "the owner said:" not in a.line:
        raise SystemExit("ledger: format is '- <date> · <source> · the run said: <…> · the owner said: \"<…>\"'")
    parts = a.line.split(" · ")
    target = new_path(os.path.join(path, OVERRIDES), "%s-%s" % (a.line[2:12], slug(parts[1] if len(parts) > 1 else "")))
    save(target, a.line)
    print("override added: %s" % target)


def cmd_note(a, pairs, path):
    raw = sys.stdin.read() if a.note == "-" else a.note
    note = re.sub(r"\s*\r?\n\s*", " ", raw).strip()
    if not note:
        raise SystemExit("ledger: empty note")
    i, line = match_one(pairs, a.text)
    cells(line)
    head, decision, result = line.rstrip()[:-1].rstrip().rsplit(" | ", 2)
    cell = {"decision": decision, "result": result}
    old = cell[a.field].strip()
    if a.field == "result" and not getattr(a, "force", False):
        m = CHECKED_NOTE.match(note)
        if m:
            date = m.group(1)
            if re.search(r"\bChecked %s\b" % re.escape(date), old, re.I):
                print("ledger: %s row already has a Checked %s note (pass --force to append)" % (line[2:12], date),
                      file=sys.stderr)
                raise SystemExit(2)
            if result_is_closed(old):
                print("ledger: %s row result is already closed (pass --force to append)" % line[2:12],
                      file=sys.stderr)
                raise SystemExit(2)
    cell[a.field] = note if old.lower() == "open" else old + " · " + note
    save(i, " | ".join([head, cell["decision"], cell["result"]]) + " |")
    print("note added to the %s cell of the %s row" % (a.field, line[2:12]))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ledger", default="docs/worth-adopting/ledger")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("find").add_argument("regex")
    s = sub.add_parser("row")
    s.add_argument("text")
    s.add_argument("--field", choices=FIELDS)
    sub.add_parser("open").add_argument("--today")
    sub.add_parser("overrides").add_argument("--all", action="store_true")
    sub.add_parser("retro-due").add_argument("--list", action="store_true")
    sub.add_parser("add-row")
    sub.add_parser("add-override").add_argument("line")
    s = sub.add_parser("absorb")
    s.add_argument("text")
    s.add_argument("why")
    s.add_argument("--today")
    s = sub.add_parser("note")
    s.add_argument("text")
    s.add_argument("note")
    s.add_argument("--field", choices=["decision", "result"], default="result")
    s.add_argument("--force", action="store_true")
    a = p.parse_args(argv)
    if a.cmd not in ("add-row", "add-override") and not os.path.isdir(a.ledger):
        raise SystemExit("ledger: no folder %s" % a.ledger)
    pairs = rows(a.ledger)
    read_only = {"find": cmd_find, "row": cmd_row, "open": cmd_open, "overrides": cmd_overrides,
                 "retro-due": cmd_retro_due}
    if a.cmd in read_only:
        read_only[a.cmd](a, pairs)
    else:
        {"add-row": cmd_add_row, "add-override": cmd_add_override, "absorb": cmd_absorb,
         "note": cmd_note}[a.cmd](a, pairs, a.ledger)


if __name__ == "__main__":
    main()
