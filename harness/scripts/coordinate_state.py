#!/usr/bin/env python3
"""coordinate_state: every plan with work in the last 24 hours, and every open agent session. Read-only.

    coordinate_state.py [--hours 24]
    coordinate_state.py --wait [--since <epoch>]   ends when a tab stops or asks; run it in the background
    coordinate_state.py --mac                      who uses the processor of this computer now, and what stands still

Why: the fleet snapshot reads the main checkouts, but sessions run their plans in linked worktrees. On
2026-12-26 it missed the plan of an open pull request, and the coordinator needed five minutes to find it.
A stopped tab sends nothing: three plans waited six hours for an answer, so --wait reports it.
A tab can also ask and work on: the same day two such questions stayed unseen, so --wait reports those too.
The owner can also answer with a click on the Today view of Run Board: --wait reports that at once.
It also ends when something slows the work: battery, a full disk, a job that waits or gets near its limit.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import coordinate_alarm as alarm
from orca_path import orca_path
from owner_word import PICKS, answers, blocks, epoch, picks, records, runs

ALIVE = Path.home() / ".gearbox-state" / "dispatch" / "coordinator-alive"     # its age says if a coordinator runs (hooks/plan-question-clock.py)
SNAPSHOT = Path.home() / ".gearbox-state" / "fleet" / "snapshot.json"
FINISHED = {"plan_finish", "plan_retired"}
# Written by clean-up jobs and locks: they change the log of a plan that nobody works on.
HOUSEKEEPING = FINISHED | {"sweep_lock_removed", "worktree_cleanup", "plan_worktree_teardown", "plan_uv_cleanup",
                           "plan_land_cleanup", "plan_finish_parked", "lock_acquired", "lock_released", "plan_clock_notice"}
# Seconds in one state before a tab counts as stopped. "idle": nothing runs. "shell": it waits for its own
# background job, and a job that hangs or was left behind can hide a question.
STOPPED_AFTER = {"idle": 120, "shell": 3600}
ASKED_AFTER = 120  # seconds for the owner to answer in the tab itself
TAIL = 4_000_000  # bytes: the end of a transcript is enough for what a tab does now
NEEDS = re.compile(r"Needs you:\W*(\w.*)")
CLOSED = re.compile(r"nothing(?! (?:new|more|else)\b)", re.IGNORECASE)  # "nothing new" leaves a question open
# A typed answer with no code: the whole text must be one of these, so a condition or an exception ("yes, but not B") closes nothing.
PLAIN = re.compile(r"\W*(?:yes|no|ok|okay|done|go|do it|approved?|agreed?|skip|sim|não|(?:option )?(?:\d|[a-d]))"
                   r"(?:[ ,.]+(?:please|thanks|merge|do it|go|go ahead|your picks?))*\W*", re.IGNORECASE)
PASTED = re.compile(r"</?pasted_content[^>]*>")             # a pasted or dictated answer is the owner's text inside these tags
PASTED_PICK = re.compile(r"(?:(?:yes|ok|okay|go with|take|pick|do)\b[ ,:]*)?[A-Z]\d(?:(?:[ ,;+&]|\band\b)+[A-Z]\d)*[ .!]*", re.I)
NOTICES = ("LAND_NOTICE.txt", "HALT_NOTICE.txt")
LETTER = re.compile(r"\b([A-Za-z])\d\b|\b[Dd]ecisions? ([A-Z]\d?\b(?:(?:,? and |,? or |, | plus | ?[&/+] ?)[A-Z]\d?\b)*)")  # the decisions that a text names
OPTION = re.compile(r"(?m)^(?:\W*\d+\.)?\W*([A-Z])\d\b")  # an option line of a question, also "1. **A1: ..."


def letters(text):
    return {x.upper() for one, listed in LETTER.findall(text) for x in [*one, *re.findall(r"[A-Z](?=\d?\b)", listed)]}


def asked_for(line, said):
    """The decisions that a request waits on. A list after "decisions" can hold words that letters() cannot read
    ("A, then B and C"), so there each single capital counts too."""
    named, shown = letters(line), set(OPTION.findall(said))
    if named and re.search(r"\bdecisions\b", line, re.I):
        named |= set(re.findall(r"\b[A-Z]\b", line))
    return named or shown


def codes_alone(words):
    return bool(PASTED_PICK.fullmatch(PASTED.sub("", words).strip()))


def about_more(words, letter=None):
    """For a card: True when this text of the owner says nothing sure about it, so it stays and is counted. That is a text
    that names decisions and not this one, or that is more than codes and names several or asks something."""
    named = letters(words)
    if not named:
        return False
    other = letter is not None and letter not in named
    return other or not codes_alone(words) and (len(named) > 1 or "?" in words)


def may_answer(words, before):
    """False for a pasted text that is more than a short pick, such as "Explain A1 and B1?": it closes nothing. A pasted text
    can ask something, or hold the words of others. The answer to a question box (`before` is JSON) is not a paste."""
    return before.startswith('[{"') or not PASTED.search(words) or bool(PASTED_PICK.fullmatch(PASTED.sub("", words).strip()))


def git(root, *args):
    run = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60)
    return run.stdout if run.returncode == 0 else ""


def dot_git_above(root):
    """True when `root` or a folder above it, no higher than the home folder, holds a .git."""
    here, home = os.path.realpath(root), os.path.realpath(os.path.expanduser("~"))
    while not os.path.lexists(os.path.join(here, ".git")):
        if here in (home, os.path.dirname(here)):
            return False
        here = os.path.dirname(here)
    return True


def listing(root, unreadable, *args):
    """git() for checkouts(): a repository that git cannot read goes into `unreadable`; no repository is no fault."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}     # they point git at another repository
    try:
        run = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, errors="replace",
                             timeout=60, env={**env, "LC_ALL": "C"})     # the two answers below are matched as text
    except (OSError, subprocess.SubprocessError) as err:
        unreadable.append(f"{root}: {err}")
        return ""
    if run.returncode == 0:
        return run.stdout
    said = run.stderr.strip()
    # A damaged .git also reads as "not a git repository", so that answer is quiet only without one.
    plain = "not a git repository (or any" in said and not dot_git_above(root)
    gone = "cannot change to" in said and "No such file or directory" in said
    if not (plain or gone):
        unreadable.append(f"{root}: {' '.join(said.split())[:300] or f'git ended with {run.returncode}'}")
    return ""


def checkouts(roots, unreadable=None):
    """Every worktree of every repository that one of `roots` belongs to; `unreadable` gets those git cannot read."""
    unreadable = [] if unreadable is None else unreadable
    with ThreadPoolExecutor(8) as pool:
        common = pool.map(lambda r: listing(r, unreadable, "rev-parse", "--path-format=absolute", "--git-common-dir").strip(), roots)
        one_per_repo = {c: r for r, c in zip(roots, common) if c}
        listed = list(pool.map(lambda r: listing(r, unreadable, "worktree", "list", "--porcelain"), one_per_repo.values()))
    found = {line[len("worktree "):] for text in listed for line in text.split("\n") if line.startswith("worktree ")}
    return sorted(found | set(roots))


def events(log):
    """[(epoch, record)] of one run log; a damaged line is skipped."""
    out = []
    for raw in log.read_bytes().split(b"\n"):
        try:
            rec = json.loads(raw.decode("utf-8"))
            out.append((datetime.fromisoformat(rec["ts"].replace("Z", "+00:00")).timestamp(), rec))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def housekeeping(rec):
    return rec.get("event") in HOUSEKEEPING or rec.get("kind") in HOUSEKEEPING      # a decision has the notice in "kind"


def work(evs, since):
    """The events of real work since `since`, or [] when the plan is finished or only a clean-up touched it."""
    last_finish = max((i for i, (_, r) in enumerate(evs) if r.get("event") in FINISHED), default=-1)
    return [(t, r) for t, r in evs[last_finish + 1:] if t >= since and not housekeeping(r)]


def plans_with_work(roots, since):
    """({plan: (plan folder, events)}, [unreadable logs]); of several copies of a plan, the newest log
    with work or a finish counts: a late clock notice in the main folder hid a finished copy."""
    copies, found, unreadable = {}, {}, []
    for root in roots:
        for log in Path(root).glob("_plans/*/run.ndjson"):
            try:
                changed = log.stat().st_mtime
            except OSError:
                unreadable.append(str(log))
                continue
            if changed >= since:
                copies.setdefault(log.parent.name, []).append((changed, log))
    for name, logs in copies.items():
        for _, log in sorted(logs, reverse=True):
            try:
                evs = events(log)
            except OSError:
                unreadable.append(str(log))
                break
            if any(r.get("event") in FINISHED or not housekeeping(r) for _, r in evs):
                if evs := work(evs, since):
                    found[name] = (log.parent, evs)
                break
    return found, unreadable


def orca_worktrees():
    try:
        run = subprocess.run([orca_path(), "worktree", "ps", "--json"], capture_output=True, text=True, timeout=60,
                             check=True)
        return json.loads(run.stdout)["result"]["worktrees"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def claude_sessions(home=None, own=None):
    """The open sessions from Claude Code's own records, in the form of orca_worktrees(): the list for a computer without Orca."""
    trees = []
    for rec in tabs(home, own):
        if not runs(rec):
            continue
        said = ""
        for path in (home or Path.home()).glob(f".claude/projects/*/{rec['sessionId']}.jsonl"):
            for line in records(tail(path), (b'"assistant"',)):
                said = "\n".join(b.get("text") or "" for b in blocks(line, "text")).strip() or said
        trees.append({"path": rec.get("cwd"), "agents": [{"conversationName": rec.get("name"), "state": rec["status"], "lastAssistantMessage": said}]})
    return trees


def brief(rec):
    keep = ("session_ids", "session", "article", "to", "gate", "outcome", "kind", "reason", "pr_url", "park_reason")
    return " ".join([str(rec.get("event"))] + [f"{k}={str(rec[k])[:160]}" for k in keep if rec.get(k)])


def show_plan(name, folder, evs):
    print(f"\nPLAN {name}\n  folder: {folder}")
    for notice in NOTICES:
        path = folder / notice
        if path.is_file():
            stamp = time.strftime("%m-%d %H:%M", time.localtime(path.stat().st_mtime))
            print(f"  {notice} ({stamp}): {' '.join(path.read_text(encoding='utf-8', errors='replace').split())[:400]}")
    for t, rec in evs[-6:]:
        print(f"  {time.strftime('%m-%d %H:%M', time.localtime(t))} {brief(rec)}")


def show_sessions(trees):
    print("\nOPEN SESSIONS (the name is the address for a message)")
    for tree in trees:
        for a in tree.get("agents") or []:
            said = " ".join(str(a.get("lastAssistantMessage") or "no message to read").split())
            print(f"- {a.get('conversationName')} | {a.get('state')} | {tree.get('path')}\n"
                  f"    prompt: {str(a.get('prompt') or '')[:80]!r}\n    last message (end): {said[-1500:]}")


def tabs(home=None, own=None):
    """The record of each interactive session but `own`; its process can have ended, so check `runs` too."""
    home, own = home or Path.home(), own or os.environ.get("CLAUDE_CODE_SESSION_ID")
    found = {}
    for path in [*home.glob(".claude/sessions/*.json"),
                 *home.glob("Library/Application Support/orca/claude-profiles/*/home/sessions/*.json")]:
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
            if str(rec.get("entrypoint") or "").startswith("sdk"):
                continue  # a headless run (`claude -p`) calls itself interactive too, and nobody can answer it
            if rec["kind"] == "interactive" and rec["sessionId"] != own and rec["statusUpdatedAt"] and rec["status"]:
                found[path.name, rec["sessionId"]] = rec
        except (OSError, ValueError, KeyError, TypeError):
            continue  # a file in the middle of a write is read again in the next pass
    return list(found.values())


def stopped(since, now, home=None, own=None):
    """[(name, state, epoch)] of each open tab that became "stopped" after `since` and not later than `now`."""
    out = {}
    for rec in tabs(home, own):
        changed, limit = rec["statusUpdatedAt"] / 1000, STOPPED_AFTER.get(rec["status"])
        if limit is not None and since < changed + limit <= now and runs(rec):
            out[rec["sessionId"]] = (rec.get("name"), rec["status"], changed)
    return sorted(out.values(), key=lambda row: row[2])


class Kept:
    """The lines of growing files that hold one of `needles`. Each look reads only what is new: whole files, 400 MB of
    them, went through memory every 6 s when no coordinator was open."""

    def __init__(self, *needles, wanted=re.compile(b"")):
        self.needles, self.wanted, self.known = needles, wanted, {}

    def lines(self, path):
        (at, kept), last = self.known.get(path, (0, [])), b""
        if path.stat().st_size < at:                # another file now
            at, kept = 0, []
        with path.open("rb") as f:
            f.seek(at)
            for raw in f:
                if not raw.endswith(b"\n"):         # its end can still come: read it again next time
                    last = raw
                    break
                at += len(raw)
                if any(n in raw for n in self.needles) and self.wanted.search(raw):
                    kept.append(raw)
        self.known[path] = at, kept
        return b"".join([*kept, last])


def asks():
    """A reader of every question to the owner and every answer. The end of the file is not enough for these: on 2026-12-29
    a tab at work wrote more than TAIL in 40 minutes, and its open question left the Today page."""
    return Kept(b"Needs you:", b"AskUserQuestion", b'"human"', b'"answers"', b'"is_error":true', b'"is_error": true',
                wanted=re.compile(rb'"type": ?"(?:assistant|user)"|"kind": ?"human"'))


ASKS = asks()


def tail(path):
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - TAIL))
        return f.read()


def question(data):
    """(epoch, text) of the newest question to the owner that is still open in this transcript, or None.

    A question box closes on its answer. A typed answer closes a text question only when it clearly answers all of it:
    codes alone that name each decision asked since the question opened, or, with at most one decision, a PLAIN answer.
    In doubt it stays: a question that stays does no harm, one that goes unanswered does."""
    asked, waits = None, set()
    refused = {b.get("tool_use_id") for r in records(data, (b'"is_error":true', b'"is_error": true')) for b in blocks(r, "tool_result")}      # by a hook, or closed by the owner
    for rec in records(data, (b"Needs you:", b"AskUserQuestion")):
        if rec.get("type") != "assistant" or rec.get("isSidechain"):
            continue
        boxes = [b for b in blocks(rec, "tool_use") if b.get("name") == "AskUserQuestion" and b.get("id") not in refused]
        said = "\n".join(b.get("text") or "" for b in blocks(rec, "text"))
        lines = NEEDS.findall(said)
        if boxes:
            asked = epoch(rec.get("timestamp")), "question box: " + json.dumps(boxes[0].get("input"), ensure_ascii=False)
        elif lines and CLOSED.match(lines[-1]):
            asked, waits = None, set()
        elif lines and not lines[-1].casefold().startswith("nothing"):
            asked = epoch(rec.get("timestamp")), lines[-1]
            waits |= asked_for(lines[-1], said)                  # all requests: a reminder can name fewer
    if not asked:
        return None
    box = asked[1].startswith("question box")
    named = set()
    for at, _, _, words, before in answers(data):
        if at < asked[0] or not may_answer(words, before):
            continue
        if box or len(waits) <= 1 and PLAIN.fullmatch(PASTED.sub("", words).strip()):
            return None
        if codes_alone(words):
            named |= letters(words)
            if waits <= named:
                return None
    return asked


def questions(home=None, own=None):
    """[(name, state, epoch, text)] of each open tab with a question that waits for the owner, oldest first."""
    out = {}
    for rec in tabs(home, own):
        for path in (home or Path.home()).glob(f".claude/projects/*/{rec['sessionId']}.jsonl"):
            asked = question(ASKS.lines(path))
            if asked and runs(rec):
                out[rec["sessionId"]] = (rec.get("name"), rec["status"], *asked)
    return sorted(out.values(), key=lambda row: row[2])


def question_line(row):
    name, state, asked, text = row
    return (f"ASKS THE OWNER: {name} | {state}, asked {time.strftime('%m-%d %H:%M', time.localtime(asked))} | {text[:300]}")


def show_pick(p):
    print(f"PICKED ON THE PAGE: {p.get('key')} {p.get('option')} | question: {p.get('title')} | "
          f"asked by: {p.get('tab') or p.get('source')} | {'the tab has it' if p.get('delivered') else 'no tab has it yet'}"
          + (f" | the owner's note: {p['note']}" if p.get("note") else "") + f"\n  proof: owner_word.py \"pick {p.get('id')}\"")


def alive():
    ALIVE.parent.mkdir(parents=True, exist_ok=True)
    ALIVE.touch()


def wait(since):
    while True:
        alive()
        now = time.time()
        rows = stopped(since, now)
        # An idle tab with a question is in `rows`, so it does not wake the coordinator twice. A tab that works on names
        # its question again in each report: the same words count once an hour (2026-12-28: one question woke it four times).
        asks = {"asks-" + hashlib.sha256(f"{q[0]}|{q[3]}".encode()).hexdigest()[:16]: q
                for q in questions() if q[1] != "idle" and q[2] + ASKED_AFTER <= now}
        clicks = [p for p in picks(PICKS) if since < p["ts"] <= now and not p.get("delivered")]      # else the tab has it already
        slow = {k: f"SLOW: {v}" for k, v in alarm.alarms(now, {t["sessionId"]: t.get("name") for t in tabs()}).items()}
        fresh = alarm.news({**slow, **{k: question_line(q) for k, q in asks.items()}}, now)
        news = [line for key, line in fresh.items() if key in slow or since < asks[key][2] + ASKED_AFTER]
        if rows or clicks or news:
            for p in clicks:
                show_pick(p)
            for line in news:
                print(line)
            for name, state, changed in rows:
                print(f"STOPPED: {name} | {state} since {time.strftime('%m-%d %H:%M', time.localtime(changed))}")
            print(f"Next wait: coordinate_state.py --wait --since {now:.3f}")
            return 0
        time.sleep(30)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=24.0, help="how far back work counts (default 24)")
    ap.add_argument("--wait", action="store_true", help="end when an open tab stops or asks the owner, and name it")
    ap.add_argument("--since", type=float, help="with --wait: the time that the last wait printed (default: now)")
    ap.add_argument("--mac", action="store_true", help="print who uses the processor now, and every alarm")
    args = ap.parse_args(argv)
    if args.mac:
        open_tabs = [t for t in tabs(own="none") if runs(t)]
        alarm.show({str(t.get("pid")): t.get("name") for t in open_tabs})
        for text in alarm.alarms(time.time(), {t["sessionId"]: t.get("name") for t in open_tabs}).values():
            print(f"SLOW: {text}")
        return 0
    if args.wait:
        return wait(time.time() if args.since is None else args.since)
    try:
        snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        listed = snapshot["plans"]
    except (OSError, ValueError, KeyError) as err:
        print(f"cannot read {SNAPSHOT}: {err}. Run ~/.claude/scripts/fleet/fleet snapshot.", file=sys.stderr)
        return 1
    trees, orca = orca_worktrees(), True
    if trees is None:
        trees, orca = claude_sessions(), False
    roots = {p["plan_dir"].split("/_plans/")[0] for p in listed} | {t["path"] for t in trees if t.get("path")}
    repos = []
    found, unreadable = plans_with_work(checkouts(sorted(roots), repos), time.time() - args.hours * 3600)
    other = [p for p in listed if p.get("lifecycle") == "active" and p["plan"] not in found]
    oldest = max(other, key=lambda p: p.get("run_state_age_days") or 0, default=None)
    print(f"{len(found)} plans with work in the last {args.hours:g} hours. {len(other)} other active plans"
          + (f"; the oldest is {oldest['plan']} ({oldest.get('run_state_age_days')} days)." if oldest else ".")
          + f" Snapshot: {snapshot.get('generated_at')}.")
    for name, (folder, evs) in sorted(found.items(), key=lambda kv: -kv[1][1][-1][0]):
        show_plan(name, folder, evs)
    for path in [*sorted(repos), *unreadable]:
        print(f"UNREADABLE: {path}")
    show_sessions(trees)
    if not orca:
        print("Orca gives no list here, so these are the Claude Code sessions of this computer. ListAgents shows the same names.")
    print("\nCLICKS OF THE OWNER in the last 24 hours, newest last")
    for p in picks(PICKS):
        if p["ts"] > time.time() - 86400:
            show_pick(p)
    print("\nQUESTIONS THAT WAIT FOR THE OWNER, in all open tabs")
    for q in questions():
        print(question_line(q))
    return 0


if __name__ == "__main__":
    sys.exit(main())
