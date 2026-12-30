"""The rows about merges as one state for each merge, and the only place that says what blocks a merge now.

keep_helper.py asks before each merge, keep_after.py when it settles, keep_revert.py when it takes a merge back.
"""
from dataclasses import dataclass, field

import keep_log

SETTLED = ("green", "no_run_expected", "red_other")
KINDS = {"merge_intent": ("merge_result", "main_result", "stop_end"), "merge_result": (), "main_result": (),
         "stop": ("stop_end",), "stop_end": ("stop",), "revert": ()}     # each kind, and the kinds that it replaces


@dataclass
class Block:
    why: str
    everywhere: bool = False        # it refuses every merge in every repo, not in its own repo only
    # the workflows whose green runs end it. Empty: only stop-end does. None: a result comes first
    causes: list | None = field(default_factory=list)
    open: bool = False              # nobody knows yet if it was merged: no person can end that here


def latest(rows):
    """{(repo, pr): {kind: its last row}}; each row gets its place `n`. A row that a later one replaced is gone."""
    found = {}
    for n, row in enumerate(rows):
        if row["kind"] in KINDS:
            state = found.setdefault((row["repo"], row["pr"]), {})
            for old in KINDS[row["kind"]]:
                state.pop(old, None)
            state[row["kind"]] = {**row, "n": n}
    return found


def is_open(state):
    """A merge without an answer. "merged" is one only with its commit: nothing can be judged without it."""
    result = state.get("merge_result", {})
    if state.get("stop_end", {}).get("open"):       # its repo left the list, and the owner ended it
        return False
    return ("merge_intent" in state or bool(result)) and "main_result" not in state and not (
        result.get("result") == "not merged" or result.get("result") == "merged" and result.get("merge"))


def reverted_by(states, key):
    """(key, state) of the merge that this pull request takes back, or (None, {})."""
    return next(((k, s) for k, s in states.items() if k[0] == key[0] and s.get("revert", {}).get("by") == key[1]),
                (None, {}))


def _bad(state):
    return [path for path, result in state.get("main_result", {}).get("workflows", {}).items()
            if result not in ("green", "no_run_expected")]


def _stop(states, key):
    """A stop holds until the revert has its result, and a revert that is red or unknown adds its own causes."""
    state = states[key]
    causes = list(state["stop"].get("workflows") or [])
    back = states.get((key[0], state.get("revert", {}).get("by")), {})
    if {"merge_intent", "merge_result"} & set(back) and back.get("merge_result", {}).get("result") != "not merged":
        causes = None if "main_result" not in back else causes and list(dict.fromkeys(causes + _bad(back)))
    return Block(f"a stop is active, from {key[0]} {key[1]}: {state['stop'].get('why')}", True, causes)


def _block(states, key):
    state = states[key]
    if "stop" in state:
        return _stop(states, key)
    merged, main = state.get("merge_result", {}).get("result"), state.get("main_result", {})
    if is_open(state):
        return Block(f"a merge without a result ({merged or 'none yet'})", causes=None, open=True)
    if "stop_end" in state or merged == "not merged" or main.get("result") in SETTLED or not (merged or main):
        return None
    if not main:
        return Block("a merge without a result on main", causes=None)
    first = reverted_by(states, key)[1]
    if "stop" in first or first.get("stop_end", {}).get("n", -1) > main["n"]:
        return None                 # the stop of the merge that it takes back holds, or held, this result too
    causes = [path for path, result in main.get("workflows", {}).items() if result not in SETTLED]
    return Block(f"main is {main['result']} after {key[0]} {key[1]}", main["result"] == "red_ours", causes)


def blocks(states):
    """{(repo, pr): Block} of all that refuses a merge now. The owner's STOP file is not in it."""
    found = {key: _block(states, key) for key in states}
    return {key: block for key, block in found.items() if block}


def tell(kind, key, given=lambda states: True, **fields):
    """Write one row, but only when `given` holds for the record as it is under its lock. Was it written?"""
    with keep_log.write_lock():
        if not given(latest(keep_log.read())):
            return False
        keep_log._write(kind, {"repo": key[0], "pr": key[1], **fields})
    print(f"{key[0]} {key[1]}: {kind} {fields.get('result') or fields.get('why') or fields.get('reason') or ''}",
          flush=True)
    return True


def state_of(key):
    return latest(keep_log.read()).get(key, {})
