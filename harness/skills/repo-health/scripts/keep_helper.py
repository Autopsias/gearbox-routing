"""What refuses every merge of the weekly job now, and the run of merge_when_green.py while nothing does."""
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import keep_call
import keep_log
import keep_record

HELPER = Path(__file__).resolve().parents[3] / "scripts" / "merge_when_green.py"
HELPER_GRACE = 5 * 60
LIST_EVERY, LIST_AGE = 5, 25        # seconds: between two reads of the permission on GitHub, and the oldest good one
_sleep = time.sleep


def stops(key, revert_of=None, own=None):
    """Why no merge may happen now in the repo of `key`. `revert_of`: the (repo, pr) whose exact revert this is,
    `own`: the merge that is on its way. A record that cannot be read raises."""
    states = keep_record.latest(keep_log.read())
    held = keep_record.blocks(states)
    if revert_of and "stop" not in states.get(revert_of, {}):       # the owner ended it, or main is green again
        return [f"the stop of {revert_of[0]} {revert_of[1]}, the reason for this revert, is not active"]
    found = [f"{m[0]} {m[1]}: {block.why}" for m, block in held.items()
             if m != revert_of and (m != own or "stop" in states[m]) and (block.everywhere or m[0] == key[0])]
    return (["the owner's STOP file exists"] if stop_file() else []) + found


def stop_file():
    try:
        os.lstat(keep_log.DIR / "STOP")
    except FileNotFoundError:
        return False
    return True


def _stop_now(case):
    try:
        return bool(stops(case.key, case.revert_of, own=case.key))
    except (OSError, ValueError, KeyError, TypeError):
        return True


def _watch_list(case, good, over):
    """Beside the loop of call_helper(): a slow answer of GitHub must not hold up its look at the STOP file."""
    while not over.wait(LIST_EVERY):
        asked = time.monotonic()
        if not case.still_listed():
            return over.set()
        good[0] = asked


def call_helper(case, deadline):
    """Run merge_when_green.py and end it when a stop appears. Its exit code decides nothing: 1, 4 and 5 can each
    hide an accepted merge."""
    if _stop_now(case):
        return
    argv = [sys.executable, str(HELPER), case.url, "--expect-head", case.head, "--expect-base",
            case.entry["default_branch"], "--expect-base-sha", case.tip, "--deadline-epoch", str(deadline)]
    # a kill of this process must still reach the `finally` below: the helper must not go on with no one to stop it
    before = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    child = subprocess.Popen(argv, cwd="/", env=keep_call.env(), stdin=subprocess.DEVNULL, start_new_session=True)
    good, over = [time.monotonic()], threading.Event()
    try:
        threading.Thread(target=_watch_list, args=(case, good, over), daemon=True).start()
        while (child.poll() is None and not _stop_now(case) and time.time() < deadline + HELPER_GRACE
               and not over.is_set() and time.monotonic() - good[0] < LIST_AGE):
            _sleep(1)
    finally:
        over.set()
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            child.wait()
        signal.signal(signal.SIGTERM, before)


def result_on_github(case):
    """(result, merge commit). No answer is "open": it refuses every next merge in the repo until settle."""
    for pause in (5, 10, 20, 0):    # GitHub can show an accepted merge late
        try:
            now = case.read_pr()
            if now["merged"] is True and now["merge_commit_sha"]:       # main can be judged only at this commit
                return "merged", now["merge_commit_sha"]
            if now["merged"] is False and now["state"] == "closed":
                return "not merged", None
        except (ValueError, KeyError, TypeError) as error:
            print(f"GitHub did not say what became of the pull request: {error}", file=sys.stderr)
        _sleep(pause)
    return "open", None
