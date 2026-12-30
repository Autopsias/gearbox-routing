#!/usr/bin/env python3
"""Refuse a DONE acceptance closeout over a failing criterion (gate `acceptance-closeout`).

Reads <plan-dir>/_closeouts/<session>.json, _evidence/acceptance-review.md and
sessions/<session>.prompt.md. Under session "land" it reads only the recorded copies in
<cwd>/_plans/<plan-dir name>/ (manifest.json, report, prompt) and no closeout. Prints `reason: ...` lines, then GATE_RESULT=pass|fail.
Writes nothing. It reads lines: it cannot prove the commands behind a verdict ran.
"""

import argparse
import hashlib
import io
import os
import re
import sys
from pathlib import Path

import safe_json as sj

REMEDY = ("remedy: set the closeout result and the CLOSEOUT line to PARTIAL; "
          "change a verdict only with new command output")
VERDICT = re.compile(r"C(\d+): (ACHIEVED|GAP|NOT ACHIEVED|NEVER CHECKED|INSUFFICIENT DATA(?: \(n=\d+\))?)"
                     r"(?: [—-] evidence: .+)?")
CLOSEOUT = re.compile(r"CLOSEOUT: (DONE|PARTIAL|BLOCKED)")
RESULTS = ("DONE", "PARTIAL", "BLOCKED")
LAND_REMEDY = ("remedy: change a verdict only with new command output, or record the owner's acceptance with "
               "`run.py land-waive <plan-dir> --criterion <N> --words-file <F>`")
MATCH_REMEDY = ("remedy: make the CLOSEOUT line match the closeout result; "
                "change a verdict only with new command output")
WAIVERS = "acceptance-waivers.json"     # in _evidence/, so record-plan commits it beside the report
AFTER_LANDING = re.compile(r"after[- ]landing\b", re.I)     # 10 of 84 plans wrote it with a space
AFTER_LANDING_OK = ("ACHIEVED", "NEVER CHECKED", "INSUFFICIENT DATA")
# The headings plan-builder writes after the session body. No other line ends the criteria section.
SECTION_END = re.compile(r"## (Verification gates|Implementation notes|If you hit|If you fail|"
                         r"Post-session actions|Closeout)")
# Another number or label style, or a top-level bullet that is not a hardening note.
UNPARSED = re.compile(r"(?:[\s>#*_`(\[|+-]|\[[ xX]\])*"
                      r"(?:\d+\s*(?:[.):\]|—–]|- )|(?:[a-z]|[ivx]+)[.)]\s|(?:AC|C|Criterion)[ -]?\d|<li)"
                      r"| {0,2}[-*+•]\s(?!\[HARDENED)", re.I)


class Fail(Exception):
    pass


def say(text):
    print("reason: " + " ".join(text.splitlines()))


def criteria(prompt):
    """{id: is_after_landing} from the numbered list under the "Acceptance criteria" heading.

    The section runs to a SECTION_END heading or the end of file. Every line in it that can hold a
    criterion is parsed or fails the gate. Limit: a criterion written as plain prose is not seen.
    """
    lines = prompt.split("\n")
    start = next((i for i, ln in enumerate(lines)
                  if re.sub(r"[*_#`]", "", ln).strip().rstrip(":").strip().lower() == "acceptance criteria"),
                 None)
    found = {}
    for ln in lines[len(lines) if start is None else start + 1:]:
        if SECTION_END.match(ln):
            break
        item = re.match(r"\s*(\d+)\.(\s.*|$)", ln)
        if item:
            number = int(item[1])
            if number != len(found) + 1:
                raise Fail(f"criteria must be numbered 1, 2, 3 in order: {number} after {len(found)} criteria")
            found[number] = bool(AFTER_LANDING.match(re.sub(r"[*_`]", "", item[2]).lstrip()))
        elif UNPARSED.match(ln):
            raise Fail(f"unparsed line that can be a criterion: {ln.strip()}; write each criterion as `<n>. `")
    if not found:
        raise Fail("criteria list not found")
    return found


def criterion_text(prompt, number):
    """Criterion `number`'s lines in the prompt."""
    body, on = [], False
    lines = iter(prompt.split("\n"))
    for ln in lines:
        if re.sub(r"[*_#`]", "", ln).strip().rstrip(":").strip().lower() == "acceptance criteria":
            break
    for ln in lines:
        if SECTION_END.match(ln):
            break
        if item := re.match(r"\s*(\d+)\.(\s|$)", ln):
            on = int(item[1]) == number
        if on and ln.strip():
            body.append(ln.strip())
    return "\n".join(body)


def criterion_sha(prompt, number):
    """SHA-256 of criterion `number`'s lines in the prompt; a waiver holds for this text only."""
    return hashlib.sha256(criterion_text(prompt, number).encode()).hexdigest()


def normalize(line):
    line = re.sub(r"^[-*] ", "", line.strip())
    return re.sub(r"\*\*|__|`", "", line).strip()


def final_block(report):
    """The trailing run of blank, CLOSEOUT and C<n> lines, normalized."""
    block = []
    for raw in reversed(report.split("\n")):
        if not raw.strip():          # raw, so a closing code fence ends the block
            continue
        line = normalize(raw)
        if not re.match(r"CLOSEOUT|C\d+", line):
            break
        block.append(line)
    return block[::-1]


def done_problems(report, wanted, waived=None):
    """`waived` is None at session verify; at land it is {criterion: verdict word the owner accepted}."""
    closeouts, verdicts, problems = [], {}, []
    for line in final_block(report):
        if m := CLOSEOUT.fullmatch(line):
            closeouts.append(m[1])
        elif m := VERDICT.fullmatch(line):
            number = int(m[1])
            if number in verdicts:
                problems.append(f"duplicate verdict for criterion {number}")
            verdicts[number] = m[2].split(" (")[0]
        else:
            problems.append(f"near-miss verdict line: {line}; expected C<n>: <WORD>[ — evidence: <text>]")
    used = {n for n, w in (waived or {}).items() if n in wanted and verdicts.get(n) == w != "ACHIEVED"}
    if not closeouts:
        problems.append("no CLOSEOUT line in the final block")
    elif closeouts != ["DONE"] and not (used and closeouts == ["PARTIAL"]):
        problems.append(f"CLOSEOUT line(s) {','.join(closeouts)}: one CLOSEOUT: DONE is required")
    for number in sorted(wanted.keys() | verdicts.keys()):
        word = verdicts.get(number)
        if number not in wanted:
            problems.append(f"verdict for unknown criterion {number}")
        elif word is None:
            problems.append(f"no verdict line for criterion {number}")
        elif word != "ACHIEVED" and number not in used and not (wanted[number] and word in AFTER_LANDING_OK):
            stale = (waived or {}).get(number)
            problems.append(f"criterion {number} is {word}" + (" under DONE" if closeouts == ["DONE"] else "")
                            + (f"; its waiver accepted {stale}: record a new one" if stale else ""))
    remedy = LAND_REMEDY if waived is not None else REMEDY if closeouts in ([], ["DONE"]) else MATCH_REMEDY
    return [f"{p}; {remedy}" for p in problems]


def verdict_words(report):
    """{criterion: verdict word} from the report's final block."""
    return {int(m[1]): m[2].split(" (")[0] for line in final_block(report) if (m := VERDICT.fullmatch(line))}


def read(path):
    try:
        return path.read_bytes()
    except OSError:
        return None


def text_of(data, path):
    if data is None:
        raise Fail(f"missing or unreadable file: {path}")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Fail(f"not UTF-8: {path}") from None


def read_inputs(paths):
    data = {name: read(path) for name, path in paths.items()}
    say("inputs " + " ".join(f"{n}_sha256={hashlib.sha256(d).hexdigest() if d is not None else 'missing'}"
                             for n, d in data.items()))
    return data


def waivers(path):
    """{criterion: waiver} from `path`, the latest one per criterion; {} when there is no file."""
    path = Path(path)
    if not path.exists():
        return {}
    rows = sj.get_list(sj.load_dict(text_of(read(path), path)), "waivers")
    if rows is None or not all(sj.get_int(r, "criterion") and sj.get_str(r, "verdict")
                               and (sj.get_str(r, "words") or "").strip() for r in rows):
        raise Fail(f"unreadable waiver record: {path}")
    return {r["criterion"]: r for r in rows}


def waiver_store(ctx):
    """Where ``land-waive`` keeps its own copy: beside ``land.json`` under ``.git``, never in a plan folder."""
    import land_state as lst  # noqa: PLC0415 - only a land reads waivers
    return lst.state_path(ctx["root"], ctx["slug"]).with_name(WAIVERS)


def by_land_waive(rows, outer):
    """(the rows that `run.py land-waive` recorded, a problem line per other row). Every session writes in
    ``_evidence/``, so a row there is the owner's only when the store holds the same row."""
    if not rows:
        return {}, []
    import land_state as lst  # noqa: PLC0415 - only a land reads waivers
    ctx = lst.context(outer) if outer is not None else None
    stored = waivers(waiver_store(ctx)) if ctx else {}
    good = {n: row for n, row in rows.items() if row == stored.get(n)}
    return good, [f"waiver for criterion {n} ignored: `run.py land-waive` did not record it; record the owner's "
                  "words again" for n in sorted(rows.keys() - good.keys())]


def judge(prompt, report, waived=None):
    """Apply the DONE rules; `prompt` and `report` are (bytes or None, path)."""
    asked = text_of(*prompt)
    wanted = criteria(asked)
    accepted = {n: w["verdict"] if w.get("criterion_sha256") == criterion_sha(asked, n) else "another criterion text"
                for n, w in (waived or {}).items()}
    say(f"criteria parsed: {','.join(map(str, wanted))}; after-landing: "
        f"{','.join(str(n) for n, after in wanted.items() if after) or 'none'}")
    text = text_of(*report)
    problems = done_problems(text, wanted, None if waived is None else accepted)
    if problems:
        raise Fail(*problems)
    words = verdict_words(text)
    by_waiver = {n: w["words"] for n, w in (waived or {}).items()
                 if n in wanted and words[n] == accepted[n] != "ACHIEVED"}
    if not by_waiver:
        say(f"checked DONE: {len(wanted)} criteria")
        return
    say(f"ACHIEVED: {','.join(str(n) for n in wanted if words[n] == 'ACHIEVED') or 'none'}")
    for n, owner in by_waiver.items():
        say(f"pass by waiver, NOT ACHIEVED as written: C{n} {words[n]}; owner: {owner}")


def valid_id(session):
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9][\w.-]*", session):
        raise Fail(f"invalid session id: {session}")
    return session


def acceptance_session(path):
    sessions = sj.get_list(sj.load_dict(text_of(read(path), path)), "sessions")
    if sessions is None or any(sj.as_dict(s) is None for s in sessions):
        raise Fail(f"manifest is not readable: {path}")
    found = [s.get("id") for s in sessions if s.get("acceptance_review")]
    if len(found) != 1:
        raise Fail(f"land needs exactly one acceptance_review session in {path}, "
                   f"found: {', '.join(map(str, found)) or 'none'}")
    return valid_id(found[0])


def check_land(recorded, outer=None):
    """The candidate tree's copies only: they are what the land pushes. record-plan never commits closeouts."""
    session = acceptance_session(recorded / "manifest.json")
    paths = {"report": recorded / "_evidence" / "acceptance-review.md",
             "prompt": recorded / "sessions" / f"{session}.prompt.md"}
    data = read_inputs(paths)
    ignored = []
    try:
        if data["report"] is None:
            msg = f"report not recorded in the candidate: {paths['report']}"
            if outer is not None and (outer / "_evidence" / "acceptance-review.md").is_file():
                msg += (f" (outer copy exists at {outer / '_evidence' / 'acceptance-review.md'}; "
                        f"copy it to {paths['report']} and commit before re-running land)")
            raise Fail(msg)
        accepted, ignored = by_land_waive(waivers(recorded / "_evidence" / WAIVERS), outer)
        judge((data["prompt"], paths["prompt"]), (data["report"], paths["report"]), accepted)
    except Fail as failure:
        raise Fail(*(f"acceptance session {session}: {p}" for p in (*failure.args, *ignored))) from None


def check(plan_dir, session):
    if not plan_dir or not session:
        raise Fail("plan dir and session are required (PLAN_EXECUTE_PLAN_DIR / PLAN_EXECUTE_SESSION)")
    if session == "land":
        plan_path = Path(os.path.abspath(plan_dir))
        return check_land(Path("_plans") / plan_path.name, outer=plan_path)
    valid_id(session)
    plan = Path(plan_dir)
    paths = {"report": plan / "_evidence" / "acceptance-review.md",
             "closeout": plan / "_closeouts" / f"{session}.json",
             "prompt": plan / "sessions" / f"{session}.prompt.md"}
    data = read_inputs(paths)
    result = sj.get_str(sj.load_dict(text_of(data["closeout"], paths["closeout"])), "result")
    if result not in RESULTS:
        raise Fail(f"closeout has no result in {'|'.join(RESULTS)}: {paths['closeout']}")
    if result != "DONE":
        say(f"not checked: closeout result {result}")
        return
    judge((data["prompt"], paths["prompt"]), (data["report"], paths["report"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan-dir", default=os.environ.get("PLAN_EXECUTE_PLAN_DIR"),
                    help="--plan-dir: the plan folder (default: PLAN_EXECUTE_PLAN_DIR)")
    ap.add_argument("--session", default=os.environ.get("PLAN_EXECUTE_SESSION"),
                    help="--session: the session id, or land (default: PLAN_EXECUTE_SESSION)")
    args = ap.parse_args(argv)
    try:
        check(args.plan_dir, args.session)
    except Fail as failure:
        for problem in failure.args:
            say(problem)
        print("GATE_RESULT=fail")
        return 1
    print("GATE_RESULT=pass")
    return 0


if __name__ == "__main__":
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")   # gate env may carry no locale
    sys.exit(main())
