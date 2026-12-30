"""The yes answers that the merge of a plan will need, asked at the start (`merge_yes` in `run.py start-check`).

It only asks earlier. Each question comes from what the plan declares, by the matchers that stop the automatic
merge. When the merge stops, `early_answer` shows the owner's saved words, and only when they were asked about every
thing that stops it. It gives no yes and removes no stop: the orchestrator reads the words and decides, as before.
A test file that the plan did not declare is never in the questions, so it still stops the merge.
"""
import contextlib
import hashlib
import json
import re
from pathlib import Path

import acceptance_closeout_gate as acg
import auto_land_guards as alg
import auto_land_test_guard as tg
import auto_policy as ap
import checkpoint_answer as ca
import manifest_io as mio
import plan_worktree as pwt
import safe_json as sj
import worktree as wt

RESTRICTED, GATES, TESTS = "auto-land-restricted-path", "auto-land-gate-change", "auto-land-test-guard"
CRITERION = "acceptance-closeout"
REGISTRY = ".claude/eval-gates.json"
PREFIX = "merge-"                   # `--answer merge-<id>`; no session id starts so
AFTER_MERGE = re.compile(r"\bafter (?:the |its )?(?:merge|deploy|landing|release)|\bonce (?:merged|deployed)", re.I)
OPENING = 40                        # a criterion about a later time says so in its first words
UNTESTED = ("NEVER CHECKED", "INSUFFICIENT DATA")


def questions(plan_dir, manifest):
    """[{kind, names, what}], one for each thing that the plan declares and that can stop its automatic merge."""
    declared = sorted(alg._declared_plan_paths(plan_dir))  # noqa: SLF001 -- the merge's own reader
    settings = [p for p in declared if tg._is_test_config_file(p)]  # noqa: SLF001 -- the merge's own matcher
    tests = [p for p in declared if p not in settings and tg._is_test_file(p)]  # noqa: SLF001
    found = [
        (RESTRICTED, ap.find_restricted_or_secret_paths(declared, plan_dir) or [],
         "The plan changes these protected files. Normally a person reads the change before the merge."),
        (GATES, [REGISTRY] if REGISTRY in declared else [],
         "The plan changes the list of checks, so it may change the checks of its own merge. Normally a person reads "
         "the change before the merge."),
        (TESTS, settings, "The plan changes these test settings, so it may change which tests run."),
        (TESTS, tests, "The plan changes or deletes these test files. The merge stops when it cannot prove that a "
                       "changed test still checks the same. A yes also covers a test that was removed or made weaker "
                       "in these files."),
    ]
    for s in manifest["sessions"]:
        f = Path(plan_dir) / s.get("prompt_file", f"sessions/{s['id']}.prompt.md")
        if s.get("acceptance_review") and f.is_file():
            found += _later_criteria(s["id"], f.read_text(encoding="utf-8"))
    return [{"kind": kind, "names": names, "what": what} for kind, names, what in found if names]


def _later_criteria(sid, prompt):
    """The criteria that nobody can prove before the merge and that do not carry the "After-landing" label."""
    with contextlib.suppress(acg.Fail):     # the session's own gate reports an unreadable list
        for n, labelled in acg.criteria(prompt).items():
            text = acg.criterion_text(prompt, n)
            if not labelled and AFTER_MERGE.search(re.sub(r"[*_`]", "", text)[:OPENING]):
                yield CRITERION, [str(n)], f"Criterion {n} of {sid} can be proved only after the merge: {text}"


def answer_id(asked):
    return PREFIX + hashlib.sha256(json.dumps(asked, sort_keys=True).encode()).hexdigest()[:8]


def check(plan_dir, manifest):
    """The `merge_yes` part of start-check; {} when the merge needs no yes that is known now."""
    asked = questions(plan_dir, manifest)
    return {"answer_id": answer_id(asked), "questions": asked} if asked else {}


def _files(plan_dir):
    """The saved words and their record. Under .git, as the waivers are: every session can write in the plan folder."""
    root = wt.repo_root(Path(plan_dir).resolve())
    if root is None:
        raise SystemExit("refusing to record the answer: the plan is in no Git repository. Nothing was written.")
    d = pwt.plan_state_dir(root, pwt.plan_slug(plan_dir))
    return d / "merge.early.md", d / "merge.early.json"   # the reserved name: start_check._reserved


def save(plan_dir, manifest, given_id, answer_file):
    """Keep the owner's words with the exact questions. Raises SystemExit (nothing written) to refuse."""
    asked = questions(plan_dir, manifest)
    if not asked or given_id != answer_id(asked):
        raise SystemExit(f"refusing to record the answer: {given_id} is not the present list of merge questions. The "
                         "plan changed since they were asked: run start-check again. Nothing was written.")
    raw = ca._read_answer(answer_file).encode("utf-8")  # noqa: SLF001 -- strict UTF-8, so the same bytes
    words, record = _files(plan_dir)
    words.parent.mkdir(parents=True, exist_ok=True)
    words.write_bytes(raw)          # single-writer: one owner answer; a half-written pair fails the digest
    record.write_text(json.dumps({"at": ca.rsi._now(), "asked": asked,  # single-writer: as above
                                  "words_sha256": hashlib.sha256(raw).hexdigest()}) + "\n")
    return str(words)


def _saved(plan_dir):
    """(the words file, the questions it answers), or None: no proof, so the owner is asked."""
    try:
        words, record = _files(plan_dir)
        rec = sj.load_dict(record.read_bytes()) or {}
        same = rec.get("words_sha256") == hashlib.sha256(words.read_bytes()).hexdigest()
        return (str(words), sj.get_list(rec, "asked") or []) if same else None
    except (Exception, SystemExit):  # noqa: BLE001 -- fail closed
        return None


def names(asked, kind):
    """What the owner was asked about for one kind of stop."""
    return {n for q in asked if q.get("kind") == kind for n in q["names"]}


def early_answer(plan_dir, still_stops):
    """`{"early_answer": path}` when the merge would not stop without the questions that the owner was asked.
    `still_stops(asked)` runs every merge guard again and leaves out only those."""
    saved = _saved(plan_dir)
    return {"early_answer": saved[0]} if saved and saved[1] and not still_stops(saved[1]) else {}


def said(found):
    return (f"\nThe owner was asked about all of this before the start. Read the answer in {found['early_answer']}: "
            "only a clear yes to each point counts, else ask now.") if found else ""


def early_words(plan_dir):
    """(the words file, the criteria that it may answer), or None. A criterion counts only while its text is the one
    that the owner was asked about and the report's own verdict says that nobody tested it."""
    saved = _saved(plan_dir)
    if not saved:
        return None
    now = questions(plan_dir, mio.load_manifest(plan_dir))
    known = names([q for q in saved[1] if q in now], CRITERION)
    report = Path(plan_dir) / "_evidence" / "acceptance-review.md"
    try:
        verdicts = acg.verdict_words(acg.text_of(acg.read(report), report))
    except acg.Fail:
        verdicts = {}
    return saved[0], sorted(n for n, word in verdicts.items() if str(n) in known and word in UNTESTED)


def refuse_other_use(plan_dir, words_file, criterion):
    """A waiver from a saved early answer: only this plan's own file, and only for a criterion that it may answer."""
    import start_check  # noqa: PLC0415 -- it imports this module
    if start_check._reserved(words_file):  # noqa: SLF001 -- the one rule for the name
        own = early_words(plan_dir)
        if not own or not Path(words_file).samefile(own[0]) or criterion not in own[1]:
            raise acg.Fail(f"{words_file} is a saved early answer, and the owner was not asked about criterion {criterion} "
                           "as it is now, or somebody tested it since. Ask the owner now.")


def criteria_said(plan_dir):
    """What a failed acceptance check says about the saved words."""
    words, found = early_words(plan_dir) or ("", [])
    return "".join(f" The owner was asked about criterion {n} before the start. If the answer in {words} is a clear "
                   f"yes to it, use that file as <F> for criterion {n}." for n in found)
