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
            found[number] = re.sub(r"[*_`]", "", item[2]).lstrip().lower().startswith("after-landing")
        elif UNPARSED.match(ln):
            raise Fail(f"unparsed line that can be a criterion: {ln.strip()}; write each criterion as `<n>. `")
    if not found:
        raise Fail("criteria list not found")
    return found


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


def done_problems(report, wanted):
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
    if not closeouts:
        problems.append("no CLOSEOUT line in the final block")
    elif closeouts != ["DONE"]:
        problems.append(f"CLOSEOUT line(s) {','.join(closeouts)}: one CLOSEOUT: DONE is required")
    for number in sorted(wanted.keys() | verdicts.keys()):
        word = verdicts.get(number)
        if number not in wanted:
            problems.append(f"verdict for unknown criterion {number}")
        elif word is None:
            problems.append(f"no verdict line for criterion {number}")
        elif word != "ACHIEVED" and not (wanted[number] and word in AFTER_LANDING_OK):
            problems.append(f"criterion {number} is {word} under DONE")
    return [f"{p}; {REMEDY}" for p in problems]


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


def judge(prompt, report):
    """Apply the DONE rules; `prompt` and `report` are (bytes or None, path)."""
    wanted = criteria(text_of(*prompt))
    say(f"criteria parsed: {','.join(map(str, wanted))}; after-landing: "
        f"{','.join(str(n) for n, after in wanted.items() if after) or 'none'}")
    problems = done_problems(text_of(*report), wanted)
    if problems:
        raise Fail(*problems)
    say(f"checked DONE: {len(wanted)} criteria")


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


def check_land(recorded):
    """The candidate tree's copies only: they are what the land pushes. record-plan never commits closeouts."""
    session = acceptance_session(recorded / "manifest.json")
    paths = {"report": recorded / "_evidence" / "acceptance-review.md",
             "prompt": recorded / "sessions" / f"{session}.prompt.md"}
    data = read_inputs(paths)
    try:
        if data["report"] is None:
            raise Fail(f"report not recorded in the candidate: {paths['report']}")
        judge((data["prompt"], paths["prompt"]), (data["report"], paths["report"]))
    except Fail as failure:
        raise Fail(*(f"acceptance session {session}: {p}" for p in failure.args)) from None


def check(plan_dir, session):
    if not plan_dir or not session:
        raise Fail("plan dir and session are required (PLAN_EXECUTE_PLAN_DIR / PLAN_EXECUTE_SESSION)")
    if session == "land":
        return check_land(Path("_plans") / Path(os.path.abspath(plan_dir)).name)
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
