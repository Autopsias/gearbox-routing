"""keep.py revert: takes back exactly one merge of the weekly job, and proves that by comparing the two patches.

It ends as "merged", "ended" (nothing to take back any more), "wait" (the owner's STOP file, or a merge without an
answer yet) or "question". Every other fault is one of TRIES tries; after the last one the owner gets the question.
"""
import subprocess
import tempfile
import time

import keep_call
import keep_helper
import keep_judge
import keep_log
import keep_look
import keep_merge as km
import keep_owner
import keep_proof as kp
from keep_proof import Refused
from keep_record import blocks, is_open, latest, state_of, tell

TRIES = 3                           # of one revert in one run: main can move, and a network can fail
PAUSE = 60                          # seconds between two of them: GitHub can show a push late
_sleep = time.sleep


def end_when_green(key):
    """End the block of this merge when all its causes are green on the tip of main. Is it ended?"""
    block = blocks(latest(keep_log.read())).get(key)
    entry = block and block.causes and kp.find_entry(key[0])
    found = entry and keep_judge.green_tip(entry, block.causes)
    if not found:
        return False
    try:
        _there(entry, f"keep/revert-{key[1]}")
    except Merged as done:              # by hand, or in a run that was cut: main needs its result first
        if _adopt(key, done.args[0]):
            return False
    except Question:                    # it was closed: nothing of it is on main
        pass
    # what blocks can have grown while main was read
    return tell(
        "stop_end", key, lambda states: key in (now := blocks(states)) and now[key].causes == block.causes,
        commit=found[0], runs=found[1], reason=f"green again on {found[0][:8]}: {', '.join(block.causes)}")


# --- the exact inverse ---

def patch(work, old, new):
    """The change as text, without the names of blobs and the line numbers: only what goes and what comes."""
    lines = kp._diff(work, old, new, "--binary", "--full-index").split(b"\n")
    return [b"index " + line.split(b" ")[-1] if line.startswith(b"index ") and line.count(b" ") == 2
            else b"@@" if line.startswith(b"@@ ") else line
            for line in lines if not (line.startswith(b"index ") and line.count(b" ") == 1)]


def inverse_tree(work, commit, onto):
    """The files of `onto` without the change of `commit`; None on a conflict."""
    done = subprocess.run(["git", "-C", str(work), "merge-tree", "--write-tree", "--no-messages",
                           f"--merge-base={commit}", onto, f"{commit}^1"], cwd="/", env=keep_call.env(), text=True,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=600)   # timeout-ok: a try that failed
    if done.returncode not in (0, 1):
        raise Refused(f"git merge-tree failed: {done.stderr.strip()[-300:]}")
    return done.stdout.strip() if done.returncode == 0 else None


def is_inverse(work, commit, start, head):
    """Does start..head hold the inverse of this merge, the same lines at the same places, and nothing else?"""
    tree = kp._text(["git", "-C", str(work), "rev-parse", "--verify", f"{head}^{{tree}}"]).strip()
    return tree == inverse_tree(work, commit, start) and patch(work, start, head) == patch(work, commit, f"{commit}^1")


# --- the way back ---

class Question(Exception):
    """Only the owner can go on."""


class Merged(Exception):
    """The pull request that takes the merge back, as GitHub shows it, is on main already."""


def _adopt(key, pull):
    """Record that this pull request took the merge back. Was its merge not known here, so that main has no result?"""
    by = key[0], pull["number"]
    tell("revert", key, lambda states: states[key].get("revert", {}).get("result") != "merged", by=by[1], result="merged")

    def unknown(states):
        state = states.get(by, {})      # the job can have tried it before, and a person merged it later
        return state.get("merge_result", {}).get("result") == "not merged" or not {"merge_intent", "merge_result"} & set(state)

    return tell("merge_result", by, unknown, head=pull["head"]["sha"], result="merged", merge=pull["merge_commit_sha"])


def revert(token, repo, number):
    with keep_log.running(token):
        key, why = (repo, number), "no try was made"
        try:
            entry = kp.find_entry(repo)
            key = (entry["name"], number)
        except Refused as error:        # the repo left the list
            entry, why = None, str(error)
        state = state_of(key)
        if state.get("main_result", {}).get("result") != "red_ours" or "stop" not in state:
            raise Refused("only a recorded merge that broke main, with an active stop, is taken back")
        while True:
            state = state_of(key)
            row = state.get("revert", {})
            if row.get("result") in ("merged", "question"):
                keep_owner.ask(latest(keep_log.read()), key)
                return row["result"]
            if "stop" not in state:
                return "ended"
            if keep_helper.stop_file() or is_open(state_of((key[0], row.get("by")))):
                return "wait"
            tries = [r for r in keep_log.read() if r["kind"] == "revert" and (r["repo"], r["pr"]) == key
                     and (r["result"], r.get("run")) == ("try", token[:8])]
            if not entry or len(tries) >= TRIES:
                tell("revert", key, by=row.get("by"), result="question",
                     why=f"{len(tries)} tries failed, the last: {why}" if entry else why)
                continue
            if tries:
                _sleep(PAUSE)
            tell("revert", key, by=row.get("by"), result="try", run=token[:8])
            why = _try(token, entry, key, state)


def _try(token, entry, key, state):
    """One try. Its result is in the record; the answer says why it was not the last one."""
    number = state.get("revert", {}).get("by")
    try:
        if end_when_green(key):
            return ""
        with tempfile.TemporaryDirectory(prefix="keep-revert-", ignore_cleanup_errors=True) as folder:
            number, head = prepare(token, entry, key, state["merge_result"]["merge"], folder)
        # `by` comes before the merge: a cut must not hide which merge takes this one back
        tell("revert", key, by=number, result="opened")
        said = km.merge(token, f"https://github.com/{entry['github']}/pull/{number}", conditions=km.REVERT,
                        revert_of=key, head=head)
        if said == "merged":
            tell("revert", key, by=number, result="merged")
        return f"the merge of pull request {number} ended as {said!r}"
    except Merged as done:
        _adopt(key, done.args[0])
    except Question as error:
        tell("revert", key, by=number, result="question", why=str(error))
    except (*keep_look.BAD, subprocess.TimeoutExpired) as error:
        return f"{type(error).__name__}: {error}"[:300]
    return ""


def _there(entry, branch):
    """The one open pull request of this branch as GitHub shows it now, or None when there never was one."""
    owner = entry["github"].split("/")[0]
    rows = km.api_all(f"repos/{entry['github']}/pulls?state=all&head={km.quote(f'{owner}:{branch}', safe='')}&per_page=100")
    for row in rows:
        if row["merged_at"]:
            raise Merged(row)
    if len(rows) > 1 or rows and rows[0]["state"] != "open":
        raise Question(f"its pull request {rows[0]['number']} was closed")
    return rows[0] if rows else None


def prepare(token, entry, key, commit, folder):
    """(pull request, head) that is proved to be the exact inverse of the merge. Uses the one that is there."""
    branch, title = f"keep/revert-{key[1]}", f"Revert pull request {key[1]}"
    pull = _there(entry, branch)
    work, before, start, last = kp.fetch(entry, key[1], folder)
    git, address = ["git", "-C", str(work)], f"https://github.com/{entry['github']}.git"
    get = [*git, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", address]
    tip = km.api(f"repos/{entry['github']}/git/ref/heads/{entry['default_branch']}")["object"]["sha"]
    kp._run([*get, commit, tip])
    if patch(work, before, commit) != patch(work, start, last):
        raise Question("its merge commit does not hold exactly the change of the pull request")
    tree = inverse_tree(work, commit, tip)
    if tree is None:
        raise Question("a later change conflicts with the inverse")
    there = kp._text([*git, "ls-remote", address, f"refs/heads/{branch}"]).split()
    if pull and there[:1] != [pull["head"]["sha"]]:
        raise Refused(f"GitHub does not show the last commit of {branch} yet")
    if there:
        head = there[0]
        kp._run([*get, head])
    else:
        me = km.api("user")
        head = kp._text([*git, "-c", f"user.name={me['login']}",
                         "-c", f"user.email={me['id']}+{me['login']}@users.noreply.github.com", "commit-tree", tree,
                         "-p", tip, "-m", title, "-m", f"This takes back commit {commit}: main broke with it."]).strip()
    if head == tip or not is_inverse(work, commit, kp._merge_base(work, tip, head), head):
        raise Question(f"the change on {branch} is not the exact inverse of the merge")
    if pull and any(r["kind"] == "opened" and (r["repo"], r["head"]) == (key[0], head) for r in keep_log.read()):
        return pull["number"], head
    kp._run([*git, "update-ref", f"refs/heads/{branch}", head])
    kp._run([*git, "remote", "set-url", "origin", address])
    row = kp.open_repair(token, entry["name"], branch, work, title,
                         f"The weekly keep job takes back pull request {key[1]} (commit {commit}): main broke with it.")
    return row["pr"], head
