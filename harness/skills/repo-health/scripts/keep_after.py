"""keep.py settle and stop-end: what happens after a merge of the weekly job.

settle gives each merge one main_result and goes on where a cut run stopped: the record says what is done, GitHub
says what is true. keep_judge.py says whose a red main is, keep_record.py what blocks, keep_revert.py takes back.

Rows of these files, each with repo and pr of the merge:
  merge_result  for a merge that the last run left open
  main_result   result: green | no_run_expected | red_ours | red_other | unknown, commit, workflows, why
  stop          why, workflows: the ones that must be green again (none: only stop-end ends it)
  revert        by: the pull request that takes the merge back, result: try | opened | merged | question, why, run
  stop_end      reason, commit: the tip of main that is green again, runs: the commits of the green runs; or commit
                null when a person ended it
"""
import os
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

import keep_helper
import keep_judge
import keep_log
import keep_look
import keep_merge as km
import keep_owner
import keep_proof as kp
import keep_repos
from common import loads
from keep_judge import seconds
from keep_proof import Refused
from keep_record import blocks, is_open, latest, reverted_by, state_of, tell
from keep_revert import end_when_green, revert

LATE, LATE_KILLED = 15 * 60, 2 * 60     # after this no merge call can still arrive: of a cut run, of a run that ended it
AROUND_DAYS = 14                    # how far back settle looks for a merge that went around the script
TRIES = 3                           # to read the closed pull requests of one repo
_now, _sleep = time.time, time.sleep


# --- settle ---

def _states():
    return latest(keep_log.read())


def settle(token):
    """0: nothing blocks a merge. 1: something does, or could not be read; one check is booked for tomorrow."""
    with keep_log.running(token) as lock:
        end, judged, faults, count = datetime.fromisoformat(lock["end"]).timestamp(), set(), [], -1
        while count != len(keep_log.read()):    # a revert is a merge too: go on until a pass writes nothing
            count, faults = len(keep_log.read()), []
            for key in unfinished(_states()):
                _guard(faults, key, settle_one, token, key, end, judged)
        _guard(faults, "merges around the script", look_around)     # each fault in it writes a stop
        states = _states()
        for key in states:
            _guard(faults, key, keep_owner.ask, states, key)
        blocked = [*(f"{key[0]} {key[1]}: {block.why}" for key, block in blocks(states).items()), *faults]
        if blocked:
            print("not settled:", *blocked, sep="\n  ")
            keep_owner.book(blocked)
        elif not keep_helper.stop_file():
            print("settled: nothing blocks the next merge")
            return 0
        if keep_helper.stop_file():
            print("the owner's STOP file blocks every merge, until the owner removes it")
        return 1


def unfinished(states):
    """Each merge that blocks, and a revert whose unknown result only keeps the stop of another one."""
    held = blocks(states)
    return [key for key, state in states.items() if key in held or reverted_by(states, key)[0] in held
            and state.get("main_result", {}).get("result") == "unknown"]


def _guard(faults, name, call, *args):
    """A fault of one merge must not hide the others. It is reported, and its merge stays unfinished."""
    try:
        return call(*args)
    except (*keep_look.BAD, subprocess.TimeoutExpired) as error:
        faults.append(f"{name}: {type(error).__name__}: {error}"[:500])


def settle_one(token, key, end, judged):
    state, back = state_of(key), reverted_by(_states(), key)[0]
    if is_open(state):
        with keep_log.one_merge():          # no merge of this run is on its way
            if close_merge(kp.find_entry(key[0]), key, state) != "merged":
                return
        state = state_of(key)
    _stop_for(key)
    # a repo that left the list, or a main that cannot be read now, still gets its result below
    if _guard([], key, end_when_green, key):
        return
    if "merge_result" in state and state.get("main_result", {}).get("result", "unknown") == "unknown":
        if key in judged:
            return
        judged.add(key)
        read_main(key, state, end)
    _stop_for(key)
    state = state_of(key)
    if not back and "stop" in state and state.get("main_result", {}).get("result") == "red_ours":
        print(f"revert: {revert(token, *key)}")


def _stop_for(key):
    """The stop comes before any other work on a merge that broke main, and only once: an ended one stays ended."""
    def broke(states):
        state = states[key]
        return (state.get("main_result", {}).get("result") == "red_ours" and not {"stop", "stop_end"} & set(state)
                and not reverted_by(states, key)[0])

    block = blocks(_states()).get(key)
    if block and broke(_states()):
        tell("stop", key, broke, workflows=block.causes, why=f"the merge of {key[0]} {key[1]} broke main")


def close_merge(entry, key, state):
    """What became of a merge without a result. Only an answer of GitHub writes one."""
    last, limit = (state["merge_result"], LATE_KILLED) if "merge_result" in state else (state["merge_intent"], LATE)
    while True:
        asked = _now()
        pr = km.api(f"repos/{entry['github']}/pulls/{key[1]}")
        late = asked - seconds(last["at"]) > limit
        if pr["merged"] is True and pr["merge_commit_sha"]:
            result, commit = "merged", pr["merge_commit_sha"]
        elif pr["merged"] is False and (pr["state"] == "closed" or late):
            result, commit = "not merged", None
        elif pr["merged"] not in (True, False) or late:
            raise Refused("GitHub does not say if it is merged, or as which commit")
        else:
            _sleep(keep_judge.POLL)
            continue
        tell("merge_result", key, head=pr["head"]["sha"], result=result, merge=commit)
        return result


def read_main(key, state, end):
    """Write one main_result. The same unknown again writes nothing."""
    commit, old = state["merge_result"]["merge"], state.get("main_result", {})
    try:
        with tempfile.TemporaryDirectory(prefix="keep-after-", ignore_cleanup_errors=True) as folder:
            found = keep_judge.judge(_merge(key, state, commit, folder), end)
    except (*keep_look.BAD, subprocess.TimeoutExpired) as error:
        if old:                             # its causes are better known than now
            raise
        found = {keep_judge.ANY: ("unknown", f"it cannot be judged: {error}"[:300])}
    fields = {"result": keep_judge.one_result(found), "commit": commit,
              "workflows": {path: result for path, (result, _) in found.items()},
              "why": {path: why for path, (_, why) in found.items()}}
    if any(old.get(k) != v for k, v in fields.items()):
        # the owner may have ended it while its runs were read
        tell("main_result", key, lambda states: "stop_end" not in states[key], **fields)


def _merge(key, state, commit, folder):
    entry = kp.find_entry(key[0])
    pr = km.api(f"repos/{entry['github']}/pulls/{key[1]}")
    if pr["merged"] is not True or pr["merge_commit_sha"] != commit:
        raise Refused("GitHub names another merge commit than the record")
    return keep_judge.Merge(entry, commit, pr["merged_at"], state.get("merge_intent", {}).get("failed"), folder)


def stop_end(reason, repo=None, number=None):
    """For the owner: ends what blocks. An open merge stays while GitHub can be asked, and so does the STOP file."""
    listed = {entry["name"] for entry in keep_repos.load()["repos"]}

    def can_end(states):
        return [key for key, block in blocks(states).items() if not block.open or key[0] not in listed]

    found = can_end(_states())
    chosen = [key for key in found if repo is None or key == (repo, number)]
    if not reason.strip() or len(chosen) != 1:
        raise Refused("name one block and a reason; active: " + (", ".join(f"{r} {n}" for r, n in found) or "none"))
    if not tell("stop_end", chosen[0], lambda states: chosen[0] in can_end(states), commit=None, reason=reason.strip(),
                open=is_open(state_of(chosen[0]))):
        raise Refused("it ended at this moment")


# --- a merge that went around the script ---

def live_times(rows):
    """[(start, end)] of each run. A run without its end counts for the whole life of its lock."""
    ends = {r["run"]: seconds(r["at"]) for r in rows if r["kind"] == "run_end"}
    return [(seconds(r["at"]), ends.get(r["run"], seconds(r["at"]) + keep_log.LIFE.total_seconds()))
            for r in rows if r["kind"] == "run_start"]


def look_around():
    rows = keep_log.read()
    states, oldest = latest(rows), _now() - AROUND_DAYS * 86400
    live = [span for span in live_times(rows) if span[1] > oldest]
    ours = {(r["repo"], r["pr"], r["head"]) for r in rows if r["kind"] == "merge_intent"
            and states[r["repo"], r["pr"]].get("merge_result", {}).get("result") != "not merged"}
    stopped, faults = {(r["repo"], r["pr"]) for r in rows if r["kind"] == "stop"}, []
    for entry in keep_repos.load()["repos"]:
        if not entry["github"] or entry["mode"] != "merge":
            continue
        # number 0 is no pull request: this stop says that the answer is not known, and the next good one ends it
        key, count = (entry["name"], 0), len(faults)
        _guard(faults, entry["name"], _around, entry, live, ours, stopped)
        held = "stop" in states.get(key, {})
        if len(faults) > count and not held:
            tell("stop", key, workflows=[], why=f"merges around the script in {key[0]} could not be read")
        elif len(faults) == count and held:
            tell("stop_end", key, commit=None, reason="the merges could be read again")


def _around(entry, live, ours, stopped):
    for pr in _closed(entry, min(start for start, _ in live)):
        key = (entry["name"], pr["number"])
        if (not pr["merged_at"] or key in stopped or (*key, pr["head"]["sha"]) in ours
                or not any(start <= seconds(pr["merged_at"]) <= end for start, end in live)):
            continue
        if pr["user"]["login"] == "dependabot[bot]":
            why = _helper_row(entry["github"], pr["number"])
            if not why:
                print(f"by hand, for the report: {key[0]} {key[1]} of Dependabot was merged during a run")
                continue
        elif kp.BRANCH.fullmatch(pr["head"]["ref"]) and (pr["head"]["repo"] or {}).get("full_name", entry["github"]) \
                .lower() == entry["github"].lower():
            why = "a pull request of the job"
        else:
            continue
        tell("stop", key, workflows=[], merge=pr["merge_commit_sha"],
             why=f"{key[0]} {key[1]} was merged around the script during a run: {why}")
        stopped.add(key)


def _closed(entry, since):
    """Every closed pull request that changed since then: a merge is a change. One bad answer is no answer."""
    for left in reversed(range(TRIES)):
        try:
            return _closed_once(entry, since)
        except keep_look.BAD:
            if not left:
                raise
            _sleep(1)


def _closed_once(entry, since):
    found, page = [], 1
    while True:
        rows = km.api(f"repos/{entry['github']}/pulls?state=closed&base={km.quote(entry['default_branch'], safe='')}"
                      f"&sort=updated&direction=desc&per_page=100&page={page}")
        found += rows
        if len(rows) < 100 or seconds(rows[-1]["updated_at"]) < since:
            return found
        page += 1


def _helper_row(github, number):
    """Why the helper's own log says that it merged this one; "" when it has no such row."""
    log = Path(os.environ.get("MERGE_WHEN_GREEN_LOG") or os.path.expanduser("~/.gearbox-state/merge-when-green.jsonl"))
    try:
        rows = [loads(line) for line in log.read_text(encoding="utf-8").split("\n") if line.strip()]
        found = any(r["repo"].lower() == github.lower() and r["pr"] == number and r["decision"].startswith("MERGE")
                    for r in rows)
    except FileNotFoundError:
        return ""
    except keep_look.BAD as error:
        return f"the log of the merge helper cannot be read ({error})"
    return "the merge helper has a row for it" if found else ""
