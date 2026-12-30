#!/usr/bin/env python3
"""Remind the orchestrator to report elapsed cost while a dispatch runs long.

CLAUDE.md requires a cost report past 30 minutes on a single dispatched agent,
unprompted. As prose that is ~80% compliance; this makes it deterministic.

Mechanism, VERIFIED against the Claude Code 2.1.251 hook docs before this was
written: a `PreToolUse` hook may return `hookSpecificOutput.additionalContext`
and that text reaches the MODEL. Stderr on exit 0 does NOT — it goes to the
debug log only — so a stderr warning is no use
here. Exiting 0 with no output is an ordinary allow, so this hook stays silent
unless it has something to say and never needs to emit a decision of its own.

Wiring (all three events point at this one file):
  PreToolUse   -> agent-elapsed-nag.py pre   (Agent, Task, Workflow, SendMessage)
  SubagentStop -> agent-elapsed-nag.py stop
  Stop         -> agent-elapsed-nag.py stopbg (reconciles agents and background Bash tasks)

Background Bash (ETA-01): see _plans/owner-attention-fixes-2026-11-12/_evidence/s05/mechanism.md.
No hook event marks a background Bash task's end; the Stop payload's `background_tasks`
snapshot is the only signal, plus a 24 h expiry. State key: <session>.bash.json.

State per session is a list of open dispatches, [key, started, bucket]. An Agent call is
keyed "t:<tool_use_id>": PreToolUse has no agent_id yet, but SubagentStop names the agent's
transcript, and the .meta.json beside it holds the same id as toolUseId (captured on Claude
Code 2.1.346). So a stop removes its own dispatch only. The old pop-the-oldest
rule let any agent's stop clear a 34-minute dispatch after one minute.
A SendMessage to an agent id (a resume) is keyed by that id. A Workflow call is keyed
"wf:<tool_use_id>". The Stop snapshot drops what no longer runs.
No new hook event on purpose: Orca profiles keep their own copy of settings.json, and a
SubagentStart hook added never ran there.

State lives under ~/.gearbox-state/, OUTSIDE both versioned trees: a log inside the deploy target aborts the next
`gearbox deploy` as an unclassified path.

Self-check: hooks/test_agent_elapsed_nag.py
"""

import fcntl
import json
import mmap
import os
import re
import sys
import time

BUCKET_SECONDS = 1800  # 30 minutes, per the CLAUDE.md rule this enforces
STATE_ROOT = os.path.join(os.path.expanduser("~"), ".gearbox-state", "agent-nag")
DISPATCH_TOOLS = {"Agent", "Task", "Workflow", "SendMessage"}
AGENT_ID = re.compile(r"a[0-9a-f]{16}")  # a SendMessage to anything else is not a resume


def state_path(session_id):
    safe = "".join(c for c in str(session_id or "unknown") if c.isalnum() or c in "-_")
    root = os.environ.get("CLAUDE_AGENT_NAG_ROOT", STATE_ROOT)
    return os.path.join(root, f"{safe or 'unknown'}.json")


def first_time(session_id, kind):
    """True only the first time a session starts a background `kind` (agent or bash).

    The arm-a-timer text repeated on every start (6 times in one 2026-11-15 session, for
    jobs under 7 minutes) teaches the agent to skip it; once per session keeps the
    instruction. The past-30-minute reminders are separate and unchanged."""
    marker = state_path(session_id)[: -len(".json")] + f".armed-{kind}"
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    try:
        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


def _is_entry(e):
    return (isinstance(e, list) and len(e) == 3 and isinstance(e[0], str)
            and isinstance(e[1], (int, float)) and isinstance(e[2], int))


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return [e for e in d.get("starts") or [] if _is_entry(e)]
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return []


def save(path, starts):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"starts": starts}, fh)  # the settings.json fast path matches '"starts": []'
    os.replace(tmp, path)


# 2026-12-23: the old text always asked for a card, against the owner's no-card rule for --auto runs.
CUT = ("Under /plan-execute --auto or /plan-harden: one status line, take the recommended pick, "
       "send NO card. Otherwise offer the cut as a decision card.")


def reminder(minutes, count):
    others = f" ({count} dispatches open)" if count > 1 else ""
    return (
        f"[cost] The oldest open dispatch has been running {minutes} minutes{others}. "
        "CLAUDE.md requires an UNPROMPTED cost report past 30 minutes: say how long it "
        f"has run and what it is doing. {CUT} Do not wait "
        "to be asked. If it has already been reported at this mark, ignore this."
    )


def timer_hint(now=None):
    """The clock and a ready cron value: an agent that guessed the time armed 6 minutes, not 30."""
    now = time.time() if now is None else now
    at = time.localtime(now + BUCKET_SECONDS)
    clock = time.strftime("%H:%M", time.localtime(now))
    return f" Now is {clock}; 30 minutes from now is cron '{at.tm_min} {at.tm_hour} {at.tm_mday} {at.tm_mon} *'."


# 2026-12-29: 500 timers in the 25 sessions that used Yield in 7 days; 377 were deleted before they fired.
YIELD_FIRST = (
    "Do you wait in this turn with the Yield tool? Then set no timer: Yield returns within about "
    "15 minutes, so compare the elapsed time then. If you end the turn or have no Yield tool, "
)


def arm_timer():
    return (
        "[cost] Background dispatch started. " + YIELD_FIRST +
        "arm a wake-up now: CronCreate a one-shot check "
        "at the expected end (30 minutes at most) that reports elapsed time, what the agent is doing, and the cut "
        "if it has not closed out. Delete it (CronDelete) when the agent reports first."
    ) + timer_hint()


BG_MAX_AGE = 24 * 3600  # a killed or lost task is never nagged about after a resume


def bg_path(session_id):
    return state_path(session_id)[: -len(".json")] + ".bash.json"


def bg_load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def bg_save(path, bg):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(bg, fh)
    os.replace(tmp, path)


def bg_arm_timer():
    return (
        "[cost] Background command started. " + YIELD_FIRST +
        "arm a wake-up now: CronCreate a one-shot check "
        "at the expected end (30 minutes at most) that reports elapsed time, what the command "
        "is doing, and the cut if it has not finished. Delete it (CronDelete) when the command ends first."
    ) + timer_hint()


# Waits with no planned end: a timer at "the expected end" does not exist for them.
OPEN_ENDED = re.compile(r"coordinate_state\.py\b[^\n|;&]*\s--wait\b")

# A time that lies ahead in the reply: "about 15 minutes", "takes an hour", "done by 15:30".
AHEAD = re.compile(
    r"(?:\b(?:about|around|roughly|takes?|needs?|another|up to|within|expect\w*|ETA)\b|~)\s*"
    r"(?:an?\s+)?(?:\d+\s*(?:to|-|–|and)\s*)?(?:(\d+)\s*(min\b|minutes|hours?)|()(hour))(?!\s*(?:ago|old|silent))"
    r"|\bETA\b[^.\n]{0,20}\d{1,2}:\d\d|\b(?:ends?|done|finish\w*)\b[^.\n]{0,15}\b(?:at|by)\s+(?:about\s+)?\d{1,2}:\d\d",
    re.I)


def _names_a_long_wait(reply):
    return any(not m[1] or m[2].startswith("h") or int(m[1]) >= 10 for m in AHEAD.finditer(reply))


TIMER_BLOCK = (
    "[wait] Your reply names a wait of 10 minutes or more, a background command runs, and no timer is set: "
    "{cmd!r}. CronCreate a one-shot status check for the time you expect it to end (30 minutes at most). "
    "If the named time is not about this command, say so and stop. This is asked once per command."
)


def _ask_for_timer(bg, ev):
    """2026-12-28: "about 10 minutes", no timer, and the owner asked after 35 silent minutes.
    Only a named wait fires: every running command would block 1139 turns in 7 days, this 118.
    The reminders above speak on tool calls only, so a turn that ends here hears nothing later."""
    if ev.get("stop_hook_active") or ev.get("session_crons") != []:  # a missing list: old CLI, stay silent
        return None
    if not _names_a_long_wait(str(ev.get("last_assistant_message") or "")):
        return None
    new = [v for v in bg.values() if not v.get("asked") and not OPEN_ENDED.search(v.get("cmd", ""))]
    for v in new:
        v["asked"] = True
    return {"decision": "block", "reason": TIMER_BLOCK.format(cmd=new[0]["cmd"][:120])} if new else None


def bg_reminder(entry, minutes):
    return (
        f"[cost] A background command has been running {minutes} minutes: {entry['cmd'][:120]!r}. "
        "CLAUDE.md requires an UNPROMPTED report past 30 minutes: say the elapsed time and what "
        f"it is doing. {CUT} Do not wait to be asked."
    )


def run_bg(mode, ev):
    """Background Bash tracking. Keys on tool_input.run_in_background and tool_use_id,
    never on command text. Entries: {tool_use_id: {t, cmd, bucket}}."""
    path = bg_path(ev.get("session_id"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # parallel tool calls run their hooks at once: lock the read-update-save
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _run_bg_locked(mode, ev, path)


def _keep_running(bg, tasks):
    """Keep, per command, as many entries as the Stop snapshot shows running, newest first.
    The snapshot cannot say which twin ended. A re-run after a failure is the common twin,
    and then the ended one is the older: keeping it reported 43, 63 and 90 minutes for a
    job that was 20 minutes old. Cost: when two twins run side by side and
    the newer ends first, the older one's reminder is late by the gap between their starts."""
    running = {}
    for t in tasks:
        if isinstance(t, dict) and t.get("status", "running") == "running":
            cmd = str(t.get("command") or "")
            running[cmd] = running.get(cmd, 0) + 1
    keep = {}
    for k, v in sorted(bg.items(), key=lambda kv: kv[1]["t"], reverse=True):
        cmd = v.get("cmd", "")[:1000]
        if running.get(cmd, 0) > 0:
            running[cmd] -= 1
            keep[k] = v
    return keep


def _refused(mm, call):
    """True when the call's own result is an error: a guard or the owner refused it, so it never ran.
    2026-12-24, two sessions: "running 30 minutes" and "35 minutes" for commands refused at the start."""
    at = mm.find(f'"tool_use_id":"{call}"'.encode())
    end = mm.find(b"\n", at)
    return at >= 0 and b'"is_error":true' in mm[mm.rfind(b"\n", 0, at) + 1:end if end >= 0 else len(mm)]


_TASK_ID = re.compile(rb'taskId\\*"\s*:\s*\\*"([\w-]+)|in background with ID: ([\w-]+)')


def _stopped(mm, call):
    """True when TaskStop ended the command: that sends no finished notice, so its own answer is the only sign.
    2026-12-25: "running 33 minutes" and "60 minutes" for a command stopped at once."""
    at = mm.find(f'"tool_use_id":"{call}"'.encode())
    end = mm.find(b"\n", at)
    line = mm[mm.rfind(b"\n", 0, at) + 1:end if end >= 0 else len(mm)] if at >= 0 else b""
    task = _TASK_ID.search(line)
    return bool(task) and mm.find(b"Successfully stopped task: " + (task[1] or task[2]) + b" ") >= 0


def _drop_ended(bg, transcript_path):
    """Drop entries that were refused or stopped, or whose finished notice is in the transcript. A command that ends mid-turn
    stays listed until the next Stop; its <task-notification> carries the tool-use id, which
    is the entry key. 2026-11-20: 4 reminders (53 to 274 minutes) named commands that had ended."""
    # Search the file's bytes through a memory map. The old fh.read() decoded the whole transcript
    # (up to 230 MB measured, ~1 s warm, more under memory pressure) while holding the
    # exclusive lock that every parallel tool call of the session waits on, so under load those
    # calls passed the hook timeout and were refused ("the hook did not finish").
    try:
        with open(transcript_path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            return {k: v for k, v in bg.items()
                    if mm.find(f"<tool-use-id>{k}</tool-use-id>".encode()) < 0
                    and not _refused(mm, k) and not _stopped(mm, k)}
    except (OSError, TypeError, ValueError):  # ValueError: empty file cannot be mapped
        return bg


def _run_bg_locked(mode, ev, path):
    bg = bg_load(path)
    before = json.dumps(bg, sort_keys=True)
    now = time.time()
    bg = {k: v for k, v in bg.items()
          if isinstance(v, dict) and isinstance(v.get("t"), (int, float)) and now - v["t"] < BG_MAX_AGE}
    tasks = ev.get("background_tasks")
    if mode == "stopbg" and isinstance(tasks, list):
        # shortcut: no task id in the PreToolUse payload, so match on the exact command
        # string the Stop snapshot reports (capped at 1000 chars); upgrade if ids appear.
        bg = _keep_running(bg, tasks)
    text = None
    is_subagent = mode == "pre" and bool(ev.get("agent_id"))
    if mode == "pre":
        ti = ev.get("tool_input") or {}
        if ev.get("tool_name") == "Bash" and ti.get("run_in_background") is True:
            bg[str(ev.get("tool_use_id") or now)] = {"t": now, "cmd": str(ti.get("command") or ""), "bucket": 0}
            if not is_subagent:
                first = first_time(ev.get("session_id"), "bash")
                limit = ti.get("timeout")  # ms; a command with a long limit can stay silent that long
                long = isinstance(limit, (int, float)) and limit >= BUCKET_SECONDS * 1000
                text = bg_arm_timer() if first or long else None
        elif bg and not is_subagent:
            k, v = min(bg.items(), key=lambda kv: kv[1]["t"])
            current = int((now - v["t"]) // BUCKET_SECONDS)
            if current >= 1 and current > v.get("bucket", 0):
                bg = _drop_ended(bg, ev.get("transcript_path"))  # read only when about to speak
                if k in bg:
                    v["bucket"] = current
                    text = bg_reminder(v, int((now - v["t"]) // 60))
    if mode == "stopbg" and isinstance(tasks, list):
        text = _ask_for_timer(bg, ev)
    if text or json.dumps(bg, sort_keys=True) != before or mode == "stopbg":
        bg_save(path, bg)
    return text


def _still_running(starts, tasks):
    """The Stop snapshot lists what still runs: agents by id, a workflow only by type."""
    running = [t for t in tasks if isinstance(t, dict) and t.get("status", "running") == "running"]
    ids = {str(t.get("id")) for t in running}
    types = {t.get("type") for t in running}
    # shortcut: a "t:" entry has no agent id, so it stays while any agent runs
    return [e for e in starts if (
        "workflow" in types if e[0].startswith("wf:")
        else "subagent" in types if e[0].startswith("t:")
        else e[0] in ids)]


def _stopped_keys(ev):
    """The entries this SubagentStop ends: by agent id, and by the call that started the agent."""
    keys = {str(ev.get("agent_id") or "")} - {""}
    transcript = str(ev.get("agent_transcript_path") or "")
    if transcript.endswith(".jsonl"):
        try:
            with open(transcript[: -len("jsonl")] + "meta.json", encoding="utf-8") as fh:
                call = json.load(fh).get("toolUseId")
            if call:
                keys.add(f"t:{call}")
        except (OSError, ValueError, AttributeError):
            pass  # no record: the Stop snapshot drops the entry later
    return keys


def _dispatch_key(ev, now):
    """The key of the entry this call opens, or None when it starts no agent."""
    tool = ev.get("tool_name")
    if tool == "SendMessage":
        to = str((ev.get("tool_input") or {}).get("to") or "")
        return to if AGENT_ID.fullmatch(to) else None
    return f"{'wf' if tool == 'Workflow' else 't'}:{ev.get('tool_use_id') or now}"


ENDED = (b"<status>failed", b"<status>completed", b"<status>killed", b"<status>stopped")


def _drop_finished(starts, transcript_path):
    """Drop agent and workflow entries whose last notice says they ended. A failed agent gets
    no SubagentStop, and a workflow never does, so both stayed open until the next Stop:
    2026-12-17 "216 minutes (3 dispatches open)" for 3 failed agents; 2026-12-22 "60 minutes"
    for a workflow that had completed after 4."""
    try:
        with open(transcript_path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            kept = []
            for e in starts:
                call = e[0].partition(":")[2]  # empty for a resumed agent, keyed by its agent id
                at = mm.rfind(f"<tool-use-id>{call}</tool-use-id>".encode()) if call else -1
                end = mm.find(b"</status>", at) if at >= 0 else -1
                if end < 0 or not mm[at:end].endswith(ENDED):
                    kept.append(e)
            return kept
    except (OSError, TypeError, ValueError):  # ValueError: empty file cannot be mapped
        return starts


def _remind(starts, path, now, transcript_path=None):
    if not starts:
        return None
    oldest = min(starts, key=lambda e: e[1])
    current = int((now - oldest[1]) // BUCKET_SECONDS)
    if current < 1 or current <= oldest[2]:
        return None
    kept = _drop_finished(starts, transcript_path)  # read only when about to speak
    if kept != starts:
        save(path, kept)
        return _remind(kept, path, now)
    oldest[2] = current  # per entry: a reminded agent that stops must not mute the next one
    save(path, starts)
    return reminder(int((now - oldest[1]) // 60), len(starts))


def _run_agents_locked(mode, ev, path):
    starts = load(path)
    now = time.time()
    agent_id = str(ev.get("agent_id") or "")
    if mode == "stop":
        ended = _stopped_keys(ev)
        kept = [e for e in starts if e[0] not in ended]
        if kept != starts:
            save(path, kept)
    elif mode == "stopbg":
        tasks = ev.get("background_tasks")
        if isinstance(tasks, list):
            kept = _still_running(starts, tasks)
            if kept != starts:
                save(path, kept)
    elif mode != "pre":
        return None
    elif ev.get("tool_name") in DISPATCH_TOOLS:
        key = _dispatch_key(ev, now)
        if key is None:
            return None
        if all(e[0] != key for e in starts):
            save(path, starts + [[key, now, 0]])
        # Agents run in the background unless the call says otherwise.
        if not agent_id and (ev.get("tool_input") or {}).get("run_in_background", True) is not False:
            return arm_timer() if first_time(ev.get("session_id"), "agent") else None
    elif not agent_id:
        return _remind(starts, path, now, ev.get("transcript_path"))
    return None


def run_agents(mode, ev):
    path = state_path(ev.get("session_id"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # parallel agents start and stop at once: lock the read-update-save
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _run_agents_locked(mode, ev, path)


def run(mode, ev):
    """Return the text to inject, a Stop block decision, or None. Pure enough to test directly."""
    if mode == "stopbg":
        run_agents(mode, ev)
        return run_bg(mode, ev)
    if mode == "pre" and ev.get("tool_name") not in DISPATCH_TOOLS:
        bg_text = run_bg(mode, ev)
        if bg_text:
            return bg_text
    return run_agents(mode, ev)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "pre"
    try:
        ev = json.loads(sys.stdin.read() or "{}")
        if not isinstance(ev, dict):
            return
        text = run(mode, ev)
        if text:
            out = text if isinstance(text, dict) else {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": text,
                }
            }
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
    except Exception:  # noqa: BLE001 — hook must fail open: an observer never fails the tool call
        pass  # an observer never fails the tool call it observes


if __name__ == "__main__":
    main()
