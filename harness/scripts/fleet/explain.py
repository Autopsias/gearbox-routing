"""Plain briefings for the rows that wait on the operator.

The plan tool's alert text is written for the person debugging the tool ("LAND PARKED —
§4.0 resolves the default branch ONCE ..."). The operator asked a different question on
2026-09-18: what happened, what is the decision, how do I make it, and WHERE. So every
known situation gets the briefing format here: what happened, what was checked, at most
three options with their consequence, one recommendation, and the text to paste into a
Claude Code session — which is where this operator acts.

Situations key on STRUCTURED state (the land park kind, the plan's next action), never
on the alert's prose. An unknown situation returns None and the page says so plainly
instead of dressing raw tool text up as advice.
"""

import json
from pathlib import Path

from alert_key import alert_key, alert_key_filename
from diagnose_ledger import DIAGNOSES_DIR, now_utc, parse_ts

LAND = "the final merge into the main branch (the plan tool calls it the land)"
# Reused verbatim by alerts.py (OVER-04): the one plain sentence for a
# "investigate blocked work" alert, on or off a problem card.
BLOCKED_HAPPENED = ("A session of this plan is blocked, or was left running and never "
                    "finished. The plan cannot continue by itself, and nothing retries it.")
PART_BLOCKED = ("One part of this plan is blocked. Another part started and did not end yet, and the plan "
                "moved in the last hours, so an agent is probably at work on it.")

# park_kind -> (short name, what happened)
PARKS = {
    "default-unresolved": (
        "Finished plan, final merge stuck",
        "Every session of this plan is done. Its last step, " + LAND + ", stopped. When the "
        "plan started it wrote down the name of the main branch, and that name no longer "
        "exists in this repo (a remote was renamed or removed). The tool will not guess a new one."),
    "record-plan-failed": (
        "Finished plan, final merge stuck",
        "Every session of this plan is done. During " + LAND + ", the step that commits the "
        "plan's own records failed, so the merge never reached you for approval. The usual "
        "cause is a repo that ignores its _plans folder."),
    "final-record-failed": (
        "Work is on main, bookkeeping stuck",
        "The merge SUCCEEDED: the tool confirmed this plan's work is on the main branch. Only "
        "its last bookkeeping commit failed afterwards, so the tool still lists the plan as "
        "landing."),
    "gate-empty-surface": (
        "Finished plan, nothing left to merge",
        "Every session of this plan is done. When the tool prepared " + LAND + ", it found the "
        "merge would add no files at all: everything the plan made is already on the main "
        "branch. The tool stops there, because a merge that ships nothing is unusual."),
}


def _names(plans):
    return ", ".join(p["plan"] for p in plans)


def _landed_fact(plans):
    """-> (sentence, all_on_main: True | False | None)."""
    counts = [p.get("commits_not_on_default") for p in plans]
    if all(c == 0 for c in counts):
        return "I checked: the work is already on the main branch. No commit is missing.", True
    if any(c for c in counts):
        missing = ", ".join("%s (%d commits)" % (p["plan"], p["commits_not_on_default"])
                            for p in plans if p.get("commits_not_on_default"))
        return "I checked: work is NOT yet on the main branch for %s." % missing, False
    named = [p.get("commits_naming_plan_on_default") for p in plans]
    if all(named):
        return ("The plan branch is already deleted, and %s commits that name the plan are on "
                "the main branch. That is what a finished merge looks like, but I could not "
                "compare commit by commit." % " / ".join(str(n) for n in named)), None
    return ("I could not check whether the work is on the main branch: the plan branch is "
            "gone, or the repo could not be read."), None


def _land_brief(kind, plans, repo_path):
    name, happened = PARKS[kind]
    fact, on_main = _landed_fact(plans)
    if kind == "final-record-failed" and on_main is None:
        fact, on_main = "The tool itself confirmed the merge is on the main branch.", True
    close = ("Close the plan", "Write a CLOSEOUT.md in the plan folder that says the work is on "
             "main. The row leaves this page. No code changes.")
    merge = ("Finish the merge by hand", "Merge the plan branch into main, then close the plan. "
             "Needed only when work is missing from main.")
    wait = ("Defer it", "Hide the row for some days with your reason. Nothing else changes.")
    if on_main:
        options, pick = [close, wait], "Close the plan. The work is safe on main; only the tool's record is stuck."
        ask = ("confirm the work of each plan is on the main branch, then close each plan with "
               "a CLOSEOUT.md that says so. Do not merge or push anything.")
    elif on_main is False:
        options, pick = [merge, close, wait], "Finish the merge by hand. Closing now would strand unmerged work."
        ask = ("show me which commits are missing from the main branch and why, then propose "
               "the merge. Do not merge or push before I approve.")
    else:
        options, pick = [close, merge, wait], "Have Claude check first. Close the plan only when the work is confirmed on main."
        ask = ("find out whether each plan's work is on the main branch. Report before you "
               "change anything. If it is all there, close each plan with a CLOSEOUT.md.")
    return {"kind": "land", "on_main": on_main,
            "name": name, "happened": happened, "checked": fact, "options": options,
            "recommend": pick,
            "prompt": "In %s: the plan(s) %s finished, but the final merge is stuck (%s). Please %s"
                      % (repo_path, _names(plans), kind, ask)}


OLD_DAYS, FRESH_DAYS = 30, 2
AT_WORK_DAYS = 0.25                    # 6 hours; after that, a part that did not end counts as stopped


def parts(rows, plans):
    """Split one alert group so that one briefing never advises a plan idle for months and a
    plan that started today in the same breath. Only the blocked-work group spans ages."""
    if not all("investigate blocked work" in a["text"] for a in rows):
        return [rows]

    def band(a):
        age = (plans.get((a.get("repo"), a.get("plan"))) or {}).get("run_state_age_days")
        return "unknown" if age is None else "old" if age > OLD_DAYS else "fresh" if age < FRESH_DAYS else "mid"
    out = {}
    for a in rows:
        out.setdefault(band(a), []).append(a)
    return list(out.values())


def _at_work(plan):
    """A part is blocked, and another part runs: the plan did not stop."""
    age = plan.get("run_state_age_days")
    return bool(plan.get("lifecycle") == "active" and plan.get("blocked_sessions") and age is not None
                and age < AT_WORK_DAYS and (plan.get("sessions_by_status") or {}).get("DOING"))


def _blocked_brief(plans, repo_path):
    idle = [p.get("run_state_age_days") for p in plans if p.get("run_state_age_days") is not None]
    old = bool(idle) and min(idle) > OLD_DAYS
    states = "; ".join("%s: %s" % (p["plan"], ", ".join(
        "%d %s" % (len(v), k) for k, v in (p.get("sessions_by_status") or {}).items())) for p in plans)
    checked = "Session counts — %s." % states
    if idle:
        checked += " Last activity: %d to %d days ago." % (min(idle), max(idle))
    options = [("Close the plan", "Right when newer work replaced it. Write a SUPERSEDED.md that "
                                  "says what replaced it. The row leaves this page."),
               ("Unblock and resume", "Have Claude find why the session stopped, fix it, and run "
                                      "the plan again. Right when you still want this work."),
               ("Defer it", "Hide the row for some days with your reason.")]
    fresh = bool(idle) and max(idle) < FRESH_DAYS
    pick = ("Probably close it: nothing moved for over 30 days, so check first whether newer work "
            "replaced it." if old else "Have Claude find out why it stopped, then decide.")
    if fresh:
        pick = ("Probably nothing to do: the plan moved within the last %d days, so a session may "
                "be at work on it right now. Defer it a day; act only if it shows again."
                % FRESH_DAYS)
    at_work = all(_at_work(p) for p in plans)
    return {"kind": "blocked", "name": "One part of a plan is blocked" if at_work else "Plan stopped on a blocked session",
            "happened": PART_BLOCKED if at_work else BLOCKED_HAPPENED,
            "checked": checked, "options": options, "recommend": pick,
            "prompt": "In %s: the plan(s) %s stopped on a blocked or unfinished session. Please find "
                      "out why each one stopped and whether newer work replaced it. Report with a "
                      "recommendation per plan (close it, or unblock and resume) before you change "
                      "anything." % (repo_path, _names(plans))}


def brief(rows, plans, repo_paths):
    """One alert group -> a briefing dict, or None when the situation is not known here.

    rows: the group's alerts. plans: {(repo, plan): plan row}. repo_paths: {repo: path}."""
    own = [plans[k] for k in ((a.get("repo"), a.get("plan")) for a in rows) if k in plans]
    if not own or len(own) != len(rows):
        return None
    repos = sorted({p["repo"] for p in own})
    where = " and ".join(repo_paths.get(r, r) for r in repos)
    kinds = {(p.get("land") or {}).get("park_kind") for p in own}
    if len(kinds) == 1 and next(iter(kinds)) in PARKS and all(
            (p.get("land") or {}).get("state") == "parked" for p in own):
        return _land_brief(next(iter(kinds)), own, where)
    if all(p.get("next_action") == "blocked" or p.get("blocked_sessions") for p in own) \
            and all("investigate blocked work" in a["text"] for a in rows):
        return _blocked_brief(own, where)
    return None


# --- fleet diagnose's proposal, read back as data --------------------------

def read_diagnosis(alert, diagnoses_dir=None, now=None):
    """The stored `fleet diagnose` record for `alert`, or None.

    None for: no file, unreadable JSON, not an object, a diagnosis missing one of
    its required fields, a file whose OWN stored alert_key does not match the key
    computed here, or a stored alert whose raw text differs from this alert's.
    alert_key_filename() is 16 hex chars of a hash, so two different alerts can
    share a filename; the key inside the file rules out a hash clash, and the
    stored TEXT rules out a sibling alert that the key itself cannot tell apart
    (see the comment on that check). Never re-implements alert_key or
    alert_key_filename — both come from alert_key.py.

    Everything returned here is DATA from another repository (see diagnose.py's
    docstring); the caller escapes it before it reaches a page.
    """
    key = alert_key(alert)
    path = Path(diagnoses_dir or DIAGNOSES_DIR) / alert_key_filename(key)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("alert_key") != key:
        return None
    # A MATCHING KEY DOES NOT PROVE THIS RECORD ANSWERS THIS ALERT. The key ignores
    # digits in the text, deliberately — a count that grows must not reset the
    # alert's age or buy a second diagnosis — so "slot s1 is stuck" and "slot s2 is
    # stuck" share one key and one file. Proved with a control: slot
    # s2's row rendered slot s1's diagnosis, naming s1's own lock file. The stored
    # alert's RAW text is what tells the two apart.
    #
    # The cost is chosen, not overlooked: when only a count moved ("3 sessions
    # waiting" -> "5 sessions waiting") this hides a diagnosis that is still broadly
    # right, and the recency guard will not buy a fresh one for REDIAGNOSE_AFTER_DAYS.
    # Showing nothing is a safe error. Naming the wrong slot is not.
    stored = record.get("alert")
    if not isinstance(stored, dict) or stored.get("text") != alert.get("text"):
        return None
    diagnosis = record.get("diagnosis")
    if not isinstance(diagnosis, dict):
        return None
    cause, evidence, fix = (diagnosis.get("likely_cause"), diagnosis.get("evidence"),
                            diagnosis.get("proposed_fix"))
    if (not isinstance(cause, str) or not cause.strip()
            or not isinstance(evidence, list) or not evidence
            or not isinstance(fix, list) or not fix):
        return None
    # A record written before diagnose_prompt.parse_diagnosis rejected invalid
    # Unicode is still on disk, and it breaks the PAGE, not this reader. An
    # unreadable record already returns None here; text the page cannot encode
    # is unreadable in the same sense.
    try:
        "".join([cause] + [str(v) for v in evidence] + [str(v) for v in fix]).encode("utf-8")
    except UnicodeEncodeError:
        return None
    diagnosed_at = parse_ts(record.get("diagnosed_at"))
    if diagnosed_at is None:
        return None
    # A diagnosis is FOR one occurrence of this alert_key. When the alert cleared
    # and reappeared, snapshot.py stamps a new, later first_seen (it cannot carry
    # one forward across a gap) — so an older stored first_seen than the alert's
    # CURRENT one means this diagnosis answers a problem that already went away.
    stored_seen = parse_ts(stored.get("first_seen"))
    current_seen = parse_ts(alert.get("first_seen"))
    folded = bool(stored_seen and current_seen and stored_seen < current_seen)
    return {
        "likely_cause": cause,
        "evidence": [str(v) for v in evidence],
        "proposed_fix": [str(v) for v in fix],
        "model": str(record.get("model") or "unknown"),
        "age_days": max(0, ((now or now_utc()) - diagnosed_at).days),
        "folded": folded,
    }
