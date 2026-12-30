"""`keep.py measure --since <date>`: did the weekly job pay off? Reads the record, the follow-ups and GitHub; writes nothing.

A number is whole or it is "not checked": one failed or partial read behind it is enough, and what was found is still named.
The date limits what comes from the record (merges, and merges taken back). What GitHub shows is as it is now.
"""
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import keep_log
import keep_look
import keep_owner
import keep_repos
from common import loads
from keep_look import NOT_CHECKED, OFF, OK, STATES, ReadError
from keep_record import is_open, latest

RED_DAYS, GREEN_DAYS = 7, 14
SECONDS = 600                       # look needs about 75 s of its 170 on a loaded Mac; this reads more
FAULTS = (ReadError, *keep_look.BAD, subprocess.TimeoutExpired)
# The states of 2026-12-27, 18:51 UTC, from the live output of `keep.py look` in _evidence/s02.md of the plan
# one-weekly-job-keeps-every-repo-in-good-state-2026-12-27: (off, not checked). All others were ok.
# The states are in keep-private.json, "states_before".
BEFORE_DAY = "2026-12-27"
# The lines that keep_look.red_line and keep_look.look_updates write.
RED_LINE = re.compile(r": red since (at least )?(\d{4}-\d\d-\d\d), last run \w+ on [0-9a-f]{8}$")
UPDATE_LINE = re.compile(r"#\d+ (\d+) days, (.*)")
# How `followup.py close` is told his answer: skills/followups/SKILL.md and this job.
ANSWER = re.compile(r"[Tt]he operator chose\b|[Tt]he operator: |Owner answer\b")


@dataclass
class Number:
    title: str
    found: list = field(default_factory=list)
    unread: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def text(self):
        if self.unread:
            return NOT_CHECKED + (f" (found so far: {len(self.found)})" if self.found else "")
        return str(len(self.found))

    def lines(self):
        return [f"{self.title}: {self.text()}", *(f"    {line}" for line in self.found + self.notes),
                *(f"    not checked: {line}" for line in self.unread)]


def _guard(number, name, read, *args):
    """A fault makes the number not checked; the other repos are still read."""
    try:
        return read(*args)
    except FAULTS as error:
        number.unread.append(f"{name}: {type(error).__name__}: {keep_look.clean(error)}")


# --- the owner's questions ---

def _slug(text):
    return text.casefold().replace(" ", "-")


def questions():
    """[(key, day it was booked)] of each follow-up that waits for the owner or has his answer."""
    return [(_slug(i["key"]), i["created"][:10]) for i in loads(keep_owner.followup("list", "--all", "--json"))
            if i.get("key") and (i["status"] == "needs-you" or i["status"] == "done" and ANSWER.search(i["result"]))]


def _names(entry, repo):
    return {_slug(entry["name"]), _slug(repo.split("/")[-1])}


def main_asked(asked, names, since):
    """Was the owner asked about this red main? A question from before it was red is about another fault."""
    return any(day >= since and (key == f"keep-{name}-main" or re.fullmatch(
        rf"keep-question-{re.escape(name)}-\d+-(red|revert)", key)) for key, day in asked for name in names)


# --- GitHub ---

def _where(entry):
    if entry["github"]:
        return entry["github"], entry["default_branch"]
    exports = keep_repos.private()["exports"]
    if entry["name"] not in exports:
        raise ReadError("no GitHub remote and no public export")
    return exports[entry["name"]]


def judge_flow(reader, entry, head, flow, asked):
    """(list of Number that takes the line, line), or None when this workflow says nothing about the branch."""
    repo, branch = _where(entry)
    judged = keep_look.judge_workflow(reader, repo, branch, head, flow)
    if not judged or judged[0] == OK:
        return judged and ("", "")
    line, red, days = judged[1], None, 0
    if judged[0] == OFF:
        red = RED_LINE.search(line)
        if not red:
            raise ReadError(f"no date in: {line}")
        days = (datetime.now(timezone.utc).date() - datetime.fromisoformat(red[2]).date()).days
        if days < RED_DAYS and not red[1]:
            return "notes", f"{line} (not longer than {RED_DAYS} days)"
    # A green run in the last days proves that it was not red for longer, whatever the head says now.
    stamp = (datetime.now(timezone.utc) - timedelta(days=RED_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs = reader.all(f"repos/{repo}/actions/workflows/{flow['id']}/runs?branch={quote(branch, safe='')}&per_page=100"
                      f"&exclude_pull_requests=true&created={quote('>=' + stamp)}", "workflow_runs")
    if any(run["conclusion"] == "success" for run in keep_look.own(runs)):
        return "", ""
    if not red or days < RED_DAYS:
        return "unread", line
    if main_asked(asked, _names(entry, repo), red[2]):
        return "notes", f"{line} (the owner was asked)"
    return "found", line


def read_main(reader, entry, asked, number):
    repo, branch = _where(entry)
    head = reader.get(f"repos/{repo}/commits/{quote(branch, safe='')}")["sha"]
    lines, judged = {"found": [], "notes": [], "unread": []}, 0
    for flow in reader.all(f"repos/{repo}/actions/workflows?per_page=100", "workflows"):
        faults = len(number.unread)
        got = _guard(number, f"{entry['name']}: {keep_look.clean(flow['name'])}", judge_flow, reader, entry, head, flow, asked)
        judged += bool(got) or len(number.unread) > faults
        if got and got[0]:
            lines[got[0]].append(got[1])
    if not judged:
        raise ReadError("no workflow with a run to judge")
    for name, found in lines.items():       # one line for each repo: the number counts main branches
        if found:
            getattr(number, name).append(f"{entry['name']}: {'; '.join(found)}")


def read_updates(entry, state, number):
    if state["state"] == NOT_CHECKED:
        raise ReadError("; ".join(state["lines"]))
    for line in state["lines"][1:]:         # the first one is the count
        found = UPDATE_LINE.match(line)
        if not found:
            raise ReadError(f"no age in: {line}")
        if int(found[1]) < GREEN_DAYS:      # whole days: 14 is "older than 14 days" from its first hour on
            continue
        for word, target in (("checks pass,", number.found), ("checks not checked", number.unread),
                             ("checks not finished", number.notes)):
            if found[2].startswith(word):
                target.append(f"{entry['name']}: {line}")


def read_alerts(reader, entry, asked, number):
    """Only Dependabot names the version that repairs an alert, so the other two services do not count here."""
    repo = _where(entry)[0]
    keys = {key for key, _ in asked}
    for row in reader.all(f"repos/{repo}/dependabot/alerts?state=open&per_page=100"):
        level, ids, name = keep_look._alert("dependabot", row)
        repair = row["security_vulnerability"]["first_patched_version"]
        if level not in ("critical", "high") or not repair:
            continue
        line = keep_look.clean(f"{entry['name']}: {level}: {name}, alert {row['number']}, repaired in {repair['identifier']}")
        # the bare number is no key: a pull request can have the same one
        wanted = {f"keep-{n}-{_slug(i)}" for n in _names(entry, repo) for i in (*ids, f"alert-{row['number']}") if i}
        if wanted & keys:
            number.notes.append(f"{line} (the owner was asked)")
        else:
            number.found.append(line)


# --- the record ---

def read_record(since, back, merged):
    rows = keep_log.read()
    start = datetime(since.year, since.month, since.day, tzinfo=timezone.utc)

    def new(row):
        return bool(row) and datetime.fromisoformat(row["at"]) >= start

    if not any(r["kind"] == "run_start" and new(r) for r in rows):
        raise ReadError(f"the record has no run since {since}")
    states = latest(rows)
    undoing = {(r["repo"], r["by"]) for r in rows if r["kind"] == "revert" and r.get("by")}
    for key, state in states.items():
        name, result = f"{key[0]} {key[1]}", state.get("merge_result", {})
        if is_open(state):
            (back if key in undoing else merged).unread.append(f"{name}: a merge without an answer")
        elif key not in undoing and result.get("result") == "merged" and new(result):
            merged.found.append(name)
        row = state.get("revert")
        if not row:
            continue
        undo = states.get((key[0], row.get("by")), {}).get("merge_result", {})
        if "merged" not in (row["result"], undo.get("result")):
            back.notes.append(f"{name}: broke main and is not taken back ({row['result']})")
        elif new(row) or new(undo):
            back.found.append(f"{name}: taken back by {row.get('by')}")


# --- the report ---

def count(off, unread):
    """The number of states that are off, or "not checked" with what is known."""
    if not unread:
        return str(len(off))
    return f"{NOT_CHECKED} (off: {', '.join(off) or 'none known'}; not known: {', '.join(unread)})"


def now_states(states):
    return [[key for key in STATES if states[key]["state"] == word] for word in (OFF, NOT_CHECKED)]


def measure(listing, since, reader=None):
    if since > datetime.now(timezone.utc).date():
        raise ValueError(f"{since} is in the future")
    reader = reader or keep_look.Reader(seconds=SECONDS)
    red = Number(f"Main red for more than {RED_DAYS} days without an owner question")
    title = f"Green update requests older than {GREEN_DAYS} days in repos"
    old, apart = Number(f"{title} with mode merge"), Number(f"{title} without mode merge, counted apart")
    back, merged = Number(f"Repairs taken back since {since}"), Number(f"Merged repairs since {since}, for information")
    alerts = Number("Open critical and high alerts with a known repair, without an owner question")
    try:
        read_record(since, back, merged)
    except FAULTS as error:
        for number in (back, merged):
            number.unread.append(f"the record: {keep_look.clean(error)}")
    asked = []
    try:
        asked = questions()
    except FAULTS as error:
        for number in (red, alerts):
            number.unread.append(f"the owner questions: {keep_look.clean(error)}")
    report, table, was = keep_look.look(listing, reader), [], keep_repos.private()["states_before"]
    for entry, repo in zip(listing["repos"], report["repos"], strict=True):
        name, states = entry["name"], repo["states"]
        if states["main"]["state"] != OK:
            _guard(red, name, read_main, reader, entry, asked, red)
        number = old if entry["mode"] == "merge" else apart
        _guard(number, name, read_updates, entry, states["updates"], number)
        mine = Number("")
        _guard(mine, name, read_alerts, reader, entry, asked, mine)
        for part in ("found", "notes", "unread"):
            getattr(alerts, part).extend(getattr(mine, part))
        open_alerts = Number("", mine.found + mine.notes, mine.unread)
        before = count(*was[name]) if name in was else f"{NOT_CHECKED} (no record of that day)"
        table += [f"{name}", f"    states off on {BEFORE_DAY}: {before}", f"    states off now: {count(*now_states(states))}",
                  f"    open critical and high alerts with a known repair: {open_alerts.text()}"]
    lines = [f"Measured since {since}, read at {report['read_at']}"]
    for number in (red, old, apart, back, merged, alerts):
        lines += ["", *number.lines()]
    return "\n".join([*lines, "", "Each repo", *table])


def run(args):
    print(measure(keep_repos.load(), args.since))
    return 0
