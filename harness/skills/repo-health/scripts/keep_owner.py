"""What the owner and the daily runner hear about a block: one question for each, one open check for tomorrow."""
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import keep_proof as kp
from common import loads
from keep_proof import Refused
from keep_record import blocks, reverted_by

FOLLOWUP = Path(__file__).resolve().parents[3] / "scripts" / "followup.py"
KEEP = "python3 ~/.claude/skills/repo-health/scripts/keep.py"


def followup(*args):
    done = subprocess.run([sys.executable, str(FOLLOWUP), *args], cwd="/", stdin=subprocess.DEVNULL, text=True,
                          capture_output=True, timeout=60)      # timeout-ok: settle reads any fault as not booked
    if done.returncode != 0:
        raise Refused(f"followup.py {args[0]}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout


def _items(key):
    return [i for i in loads(followup("list", "--all", "--json")) if i.get("key") == key]


def how_to_end(key):
    return f"`{KEEP} stop-end {key[0]} {key[1]} --reason <why>`"


def question(states, key):
    """(kind, text) of what only the owner can decide about this merge now, or None."""
    state, first = states[key], reverted_by(states, key)[0]
    main, back = state.get("main_result", {}), state.get("revert", {})
    if first and main.get("result") in ("red_ours", "red_other") and {first, key} & set(blocks(states)):
        first = first if first in blocks(states) else key
        return "red", (f"{key[0]}: main is still red after {key[1]} took a merge of the weekly job back "
                       f"({'; '.join(main.get('why', {}).values())[:400]}). The job stopped. Who repairs main? The block "
                       f"ends by itself when main is green, or with {how_to_end(first)}.")
    if "stop" in state and back.get("result") == "question":
        return "revert", (f"{key[0]}: pull request {key[1]} of the weekly job broke main and cannot be taken back by a "
                          f"script: {back.get('why')}. The job stopped. Who repairs main? The block ends by itself when "
                          f"main is green, or with {how_to_end(key)}.")
    if "stop" in state and not state["stop"].get("workflows") and key[1]:       # number 0: settle ends that one
        return "around", (f"{state['stop'].get('why')}. The job merges nothing in any repo until you looked at it and "
                          f"ran {how_to_end(key)}.")
    return None


def ask(states, key):
    """Put the question in the owner's list, once. A call that was cut is finished by the next one."""
    asked = question(states, key)
    if not asked:
        return
    name, text = f"keep-question-{key[0]}-{key[1]}-{asked[0]}", asked[1]
    items = _items(name)
    if not items:
        print(f"question for the owner: {text}", flush=True)
        try:
            home = kp._home(kp.find_entry(key[0]))
        except Refused:                     # the repo left the list
            home = str(FOLLOWUP.parents[1])
        followup("add", "--owner", "--title", f"Weekly keep job: {key[0]} {key[1]}", "--check", text,
                 "--due", datetime.now().strftime("%Y-%m-%d"), "--repo", home, "--key", name)
        items = _items(name)
    if items[-1]["status"] == "open":
        followup("close", items[-1]["id"], "--result", "The weekly keep job stopped.", "--needs-you", text)


def book(blocked):
    """At most one open check for the next day, with the words of today; the daily runner does it."""
    check = ("The weekly keep job may not merge now. Blocked: " + "; ".join(blocked) + f". Read main of each repo: `{KEEP} "
             "look`. Green: close this; the next settle ends each block that waits for main. Still red or not known: "
             f"ask the owner to repair main, or to end the block with `{KEEP} stop-end <repo> <pr> --reason <why>`.")
    followup("add", "--title", "Weekly keep job: is main green again?", "--key", "keep-settle",
             "--due", (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d"), "--repo", str(FOLLOWUP.parents[1]),
             "--waits-for", "the runs on main that GitHub makes until tomorrow", "--check", check)
    (item,) = [i for i in _items("keep-settle") if i["status"] == "open"]
    if item["check"] != check.strip():
        followup("edit", item["id"], "--check", check)
