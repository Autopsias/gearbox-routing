#!/usr/bin/env python3
"""turnend-guard — Stop hook: no turn ends blind on a plan this session runs.

Pattern borrowed from kunchenguid/firstmate's `fm-turnend-guard.sh`. CLAUDE.md already
says "before ending your turn ... do that work now"; as prose that rule fails.
This makes it a mechanism: the harness refuses to end the turn instead.

WHEN IT BLOCKS (default Claude: exit 2 with stderr; --codex: JSON decision for the owning thread):
  a plan under <cwd>/_plans whose last batch THIS session dispatched
  (`run_state.json` -> last_batch.orchestrator_session_id, written by
  run_state_io.record_batch from CLAUDE_CODE_SESSION_ID or CODEX_THREAD_ID) has a session whose
  PLAN.html status is DOING with no `_closeouts/<sid>.json`, AND no background
  dispatch of this session is still running.

WHY THE BACKGROUND CHECK: Agent, Workflow and `run_in_background` Bash calls end
the orchestrator's turn legitimately — the harness re-invokes it with a
<task-notification> on completion. Those notifications carry the tool-use id,
so the transcript itself says which dispatches are outstanding. Measured:
a large plan-run transcript scans in well under a second.

LOOP SAFETY: at most MAX_BLOCKS consecutive blocks for one unchanged finding
per session (state under ~/.gearbox-state/turnend-guard/); then the turn may end.
Every failure path allows the stop — a guard that cannot read is not a guard
that should trap the session.

RESUMED AGENTS: an agent that already sent its completion notification can run
again — SendMessage resumes it ("Resuming agent ...") or queues a message for
its next tool round, and a notification can say it "stopped with background work
of its own still running". So an agent also counts as running when a resume or
queued SendMessage targeted it after its last notification (notifications carry
the agent id as <task-id>), or when its subagent transcript
(<transcript>/subagents/agent-*.jsonl) changed within RECENT_S seconds.

ponytail: a dispatch that dies without a notification stays "outstanding" and
the guard stays open for it; plan-execute's crash recovery still covers that.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# the one path guard lives in plan-execute's safe_json; appended, so it never shadows a hook module
sys.path.append(str(Path(__file__).resolve().parent.parent / "skills" / "plan-execute" / "scripts"))
from safe_json import resolve_inside  # noqa: E402

MAX_BLOCKS = 3
BG_TOOLS = ("Agent", "Workflow", "Task")
DOING_RE = re.compile(r'<article class="session" id="([^"]+)"[^>]*data-status="DOING"')
NOTE_RE = re.compile(r"<task-notification>(.*?)</task-notification>")
TASK_RE = re.compile(r"<task-id>([^<]+)</task-id>")
TOOL_RE = re.compile(r"<tool-use-id>([^<]+)</tool-use-id>")
# An agent that stops while its own background work still runs gets an INTERIM
# "completed" notification; the final one comes later under the same task-id,
# often without a tool-use-id. Seen 2026-10-14, example-site example-site-videos s98/s101.
INTERIM = "background work of its own still running"
RESUMED = ("Resuming agent", "queued for delivery")
RECENT_S = 120
# A reply that says "Needs you: nothing" beside work it names as open contradicts itself:
# CLAUDE.md "never write 'Next: nothing' beside open follow-ups you can do yourself".
# Prose failed three times (2026-10-11, 2026-11-10), so the guard checks it.
# "not checked" joined: a reply with a 'Not checked' list and 'Needs you: nothing'
# left half of the owner's request as an outline (18 of 588 such replies carry the words).
# "your uncommitted <file>" is the owner's own work from before the session, not open work of the agent's
# (2026-12-07, another repository: blocked "Your uncommitted `tools/jpr_calendar_export.py` ...").
# 2026-12-09: open work counts only from a labelled line ("Still open: x", "**Not checked**" over a list, "To do later: x"
# since 2026-12-13), never from words in prose: those blocked correct replies about the owner's files or another terminal
# (#428, #441, #442, #501). The agent's own "I did not check" stays a prose hit.
OPEN_LABEL = r"not (?:yet )?(?:checked|done|filed)|still open|left open|open follow-?ups?|open|still to do(?: later)?|to do later|later"
SELF_SKIP_RE = re.compile(r"\bI did not (?:check|examine|verify|run|test|measure)\b", re.I)
# The same skip offered for later is open work whatever 'Needs you' names (2026-12-23, a start alert repeated unchecked).
SKIP_OFFER_RE = re.compile(SELF_SKIP_RE.pattern + r"(?=[\s\S]*\btell me if you want me to\b)", re.I)
NONE_RE = re.compile(r"\W*(?:none|nothing|n/?a)\W*$", re.I)
LIST_ITEM_RE = re.compile(r"\s*(?:[-*+]|\d+\.)\s+\S")
QUOTED_RE = re.compile(r'`[^`\n]{0,60}`|"[^"\n]{0,60}"|“[^”\n]{0,60}”')
# A 'Needs you' line that asks a decision must name a pick (per the output style).
# The text rule failed twice ("what do you recommend?" came back), and
# 25 of 1,467 'Needs you' replies in the 30 latest transcripts asked with no pick.
NEEDS_RE = re.compile(r"Needs you:[ \t]*(.*)", re.I)
# A merge that goes through a gate script is the session's own step (CLAUDE.md: "After a
# session opens a pull request it runs merge_when_green.py"; example-project CLAUDE.md: "ALWAYS merge
# with scripts/merge-pr.sh"). The text rule failed a 7th time ("you do everything
# still left to be done, merges and shit"), so the guard checks a 'Needs you' that names one.
GATE_MERGE_RE = re.compile(r"merge-pr\.sh|merge_when_green")
MERGE_WORD_RE = re.compile(r"\bmerg(?:e|es|ing)\b", re.I)
# A background command or agent that TaskStop ended never gets a task-notification.
LAUNCH_ID_RE = re.compile(r"(?:with ID|agentId): ?([A-Za-z0-9_-]+)")
# A '! <command>' handed to the owner must have run once this turn (CLAUDE.md: "ALWAYS run the
# exact command once before you hand it to the operator as blocked"). The text rule failed twice
# (2026-11-29; 2026-12-06: `! kill 6379` was handed over as blocked and worked when the agent ran it).
BANG_RE = re.compile(r"`!\s*([^`\n]+?)\s*`")
# A handed-over command that reads a secret is the owner's to run: the agent never reads secret
# files (AGENTS.md), so "run it once yourself" would push it to print the secret.
# Owner-only commands: secrets, and sign-ins that only the owner can approve.
# ~/.ssh and ~/.aws/credentials are closed paths too (user CLAUDE.md): a `! sed ... ~/.ssh/config` drew 2 blocks.
SECRET_CMD_RE = re.compile(r"credentials/|\.aws/credentials|\.ssh/|secret|\.env\b|token|password|keychain|\bauth\s+login\b", re.I)
# A 'Next:' line with a date is the dated timer the block message asks for (2026-12-06: a reply
# whose Next: line named 2026-12-13 was blocked for 'uncommitted' work held to that date). A date in a path or a plan name is no timer.
DATED_NEXT_RE = re.compile(r"Next:[^\n]*?(?<![\w/.-])20\d{2}-\d{2}-\d{2}\b")
# The same date on an open-work line names its dated follow-up (2026-12-12: "Not checked: …" was blocked).
DATED_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
# A card line that opens with "Pick: D1" names the pick too (2026-12-07: "- **Pick: D1.**" was blocked);
# "which one to pick: D1 or D2?" mid-line is a question, not a pick.
PICK_RE = re.compile(
    r"\bmy pick\b|\bI recommend\b|\(Recommended\)|\brecommendation\b|\bmy vote\b"
    r"|^\s*(?:[-*]\s+)?\**pick:\**\s*\**[A-Z]?\d",
    re.I | re.M,
)


def open_work(body: str) -> str:
    """Every labelled line that names open work, and every skipped check of the agent ('' when none)."""
    lines, hits = body.split("\n"), []
    for i, line in enumerate(lines):
        bare = re.sub(r"^\s*(?:[-*+]\s+|\d+\.\s+|#{1,6}\s+)?", "", line).replace("*", "").replace("_", "").strip()
        m = re.fullmatch(rf"(?:{OPEN_LABEL})\s*(?::\s*(.*))?", bare, re.I)
        if not m:
            continue
        rest = (m.group(1) or "").strip()
        if not rest:  # a heading or a bare "Label:": its items are the list right below it
            nxt = next((x for x in lines[i + 1:] if x.strip()), "")
            rest = nxt.strip() if LIST_ITEM_RE.match(nxt) else ""
        if rest and not NONE_RE.match(rest) and not DATED_RE.search(rest):
            hits.append(line.strip()[:80])
    hits += [m.group(0) for m in SELF_SKIP_RE.finditer(QUOTED_RE.sub(" ", body))]
    return "' and '".join(dict.fromkeys(hits))


def needs_nothing(body: str) -> bool:
    """The last 'Needs you' line says nothing. An earlier one is a mention (2026-12-08: a reply that
    quoted 'Needs you: nothing' above its real 'Needs you: B1, B2 or B3' was blocked)."""
    lines = NEEDS_RE.findall(body)
    return bool(lines) and re.match(r"\W*nothing\b", lines[-1], re.I) is not None


def unpicked_decision(body: str) -> bool:
    """The last 'Needs you' line offers a choice ('?' or 'or') and the reply names no pick."""
    lines = NEEDS_RE.findall(body)
    if not lines or re.match(r"\W*nothing\b", lines[-1], re.I):
        return False
    return bool(("?" in lines[-1] or re.search(r"\bor\b", lines[-1], re.I)) and not PICK_RE.search(body))


def merge_parked_on_owner(body: str) -> bool:
    """The last 'Needs you' line hands the owner a merge, and the reply names a gate script that runs it."""
    lines = NEEDS_RE.findall(body)
    if not lines or re.match(r"\W*nothing\b", lines[-1], re.I):
        return False
    return bool(MERGE_WORD_RE.search(lines[-1]) and GATE_MERGE_RE.search(body))


def _loads(text: str):
    """json.loads, or None for text that is not JSON or is nested too deep (RecursionError on Python 3.11 to 3.15)."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _blocks(row) -> list[dict]:
    """The dict content blocks of a transcript row; [] for any other shape."""
    inner = row.get("message") if isinstance(row, dict) else None
    content = inner.get("content") if isinstance(inner, dict) else None
    return [c for c in content if isinstance(c, dict)] if isinstance(content, list) else []


def state_dir() -> Path:
    return Path(os.environ.get("TURNEND_GUARD_STATE") or Path.home() / ".gearbox-state" / "turnend-guard")


def open_sessions(plan_dir: Path) -> list[str]:
    """Sessions DOING in PLAN.html with no closeout file."""
    try:
        html = (plan_dir / "PLAN.html").read_text(errors="replace")
    except OSError:
        return []
    return sorted(s for s in DOING_RE.findall(html) if not (plan_dir / "_closeouts" / f"{s}.json").exists())


def findings_for(cwd: Path, session_id: str, client: str) -> list[tuple[Path, list[str]]]:
    out = []
    for rs in sorted((cwd / "_plans").glob("*/run_state.json")):
        try:
            state = _loads(rs.read_text())
        except OSError:
            continue
        if not isinstance(state, dict):
            continue  # a broken row is skipped, never repaired
        lb = state.get("last_batch")
        if (isinstance(lb, dict) and lb.get("orchestrator_session_id") == session_id
                and lb.get("orchestrator_client", "claude") == client):
            sessions = open_sessions(rs.parent)
            if client == "codex":
                batch = lb.get("session_ids")
                sessions = [s for s in sessions if isinstance(batch, list) and s in batch]
            if sessions:
                out.append((rs.parent, sessions))
    return out


def _codex_active(plan: Path, sessions: list[str]) -> bool:
    """The worker holds its attempt's event stream open on stdout, even during a long silent step."""
    try:
        rows = (plan / "run.ndjson").read_text(errors="replace").split("\n")
    except OSError:
        return False
    latest = {}
    for line in rows:
        ev = _loads(line)
        if isinstance(ev, dict) and ev.get("event") == "codex_dispatch":
            for sid in sessions:
                if ev.get("session_ids") == [sid]:
                    latest[sid] = ev
    logs = [Path(p + ".events.jsonl") for ev in latest.values()
            for p in (ev.get("last_message_file"), ev.get("fallback_last_message_file"))
            if isinstance(p, str) and p.endswith(".last-message.txt") and Path(p).is_absolute()]
    try:
        files = [str(p) for p in logs if p.is_file()]
        if not files:
            return False
        lsof = "/usr/sbin/lsof" if sys.platform == "darwin" else "lsof"
        r = subprocess.run([lsof, "-nP", "-a", "-d", "1", "-Faf", "--", *files],
                           capture_output=True, timeout=3)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return True  # unknown worker state: never ask for a concurrent second dispatch
    return r.returncode not in (0, 1) or bool({b"aw", b"au"}.intersection(r.stdout.split(b"\n")))


def _scan_blocks(line: str, issued: dict, results: dict, sends: dict, stopped: set | None = None) -> list:
    """One transcript line: record background tool_use ids and their tool_result text.
    Returns the agent ids a SendMessage on this line resumed or queued a message for."""
    woken = []
    for c in _blocks(_loads(line)):
        if not all(isinstance(c.get(k, ""), str) for k in ("type", "name", "id", "tool_use_id")):
            continue  # a wrong-typed field: skip the block, never repair it
        inp = c.get("input")
        inp = inp if isinstance(inp, dict) else {}
        if c.get("type") == "tool_use" and (c.get("name") in BG_TOOLS or (
            c.get("name") == "Bash" and inp.get("run_in_background")
        )):
            issued[c.get("id")] = c.get("name")
        elif c.get("type") == "tool_use" and c.get("name") == "TaskStop" and stopped is not None:
            stopped.add(str(inp.get("task_id") or ""))
        elif c.get("type") == "tool_use" and c.get("name") == "SendMessage" and isinstance(inp.get("to"), str):
            sends[c.get("id")] = inp["to"]
        elif c.get("type") == "tool_result" and c.get("tool_use_id") in sends:
            if any(m in str(c.get("content")) for m in RESUMED):
                woken.append(sends[c["tool_use_id"]])
        elif c.get("type") == "tool_result" and c.get("tool_use_id") in issued:
            results[c["tool_use_id"]] = str(c.get("content"))
    return woken


def background_outstanding(transcript_path: str | None) -> int:
    """Background dispatches issued minus those whose task-notification arrived,
    plus agents whose latest notification is interim (still waiting on their own work),
    or 1 when a notified agent was resumed or its subagent transcript is fresh."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return 0
    if subagent_recently_active(transcript_path):
        return 1
    issued, done, results, sends, waiting, stopped = {}, set(), {}, {}, set(), set()
    last_note, resumed = {}, {}  # agent id -> line number
    with open(transcript_path, errors="replace") as fh:
        for i, line in enumerate(fh):
            if '"hookName":"SessionStart:resume"' in line:  # a restart ends them all, and no notice comes
                issued, results, waiting, resumed = {}, {}, set(), {}
            if "tool_use" in line:
                resumed.update(dict.fromkeys(_scan_blocks(line, issued, results, sends, stopped), i))
            for note in NOTE_RE.findall(line) if "<task-notification>" in line else ():
                done.update(TOOL_RE.findall(note))
                task = (TASK_RE.findall(note) or [None])[0]
                last_note[task] = i
                (waiting.add if INTERIM in note else waiting.discard)(task)
    if any(i > last_note.get(a, -1) for a, i in resumed.items()):
        return 1
    # A launch is done when TaskStop ended it (no notification ever comes) or when a notification
    # names its task id but no tool-use-id. Either one held the guard open for the rest of the
    # session (measured: a stopped wait and an s07 agent silenced both reply checks).
    ended = stopped | set(last_note)
    done.update(tid for tid, res in results.items() if set(LAUNCH_ID_RE.findall(res)) & ended)
    return _count_live(issued, done, results) + len(waiting - {None})


def _count_live(issued: dict, done: set, results: dict) -> int:
    # A dispatch the harness refused (permission denied, hook block) never ran, so
    # it cannot be "still running": a background Bash counts only once its result
    # confirms the launch; an Agent/Workflow drops on a refusal text.
    live = 0
    for tid, name in issued.items():
        if tid in done:
            continue
        res = results.get(tid, "")
        if name == "Bash" and "running in background" not in res:
            continue
        if name != "Bash" and ("denied" in res or "Blocked" in res):
            continue
        live += 1
    return live


def subagent_recently_active(transcript_path: str) -> bool:
    """Any subagent transcript of this session written within RECENT_S seconds."""
    now = time.time()
    for f in Path(transcript_path).with_suffix("").joinpath("subagents").glob("agent-*.jsonl"):
        try:
            if now - f.stat().st_mtime < RECENT_S:
                return True
        except OSError:
            continue
    return False


def last_reply_text(transcript_path: str | None) -> str:
    """Text of the last assistant message in the transcript tail ('' when unreadable)."""
    try:
        with open(transcript_path or "", "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 400_000))
            lines = fh.read().decode(errors="replace").split("\n")
    except OSError:
        return ""
    for line in reversed(lines):
        msg = _loads(line)
        if not isinstance(msg, dict) or msg.get("type") != "assistant":
            continue
        text = "".join(c["text"] for c in _blocks(msg) if c.get("type") == "text" and isinstance(c.get("text"), str))
        if text:
            return text
    return ""


# A permission check that refused a call earlier in the session already answered for that exact
# command: asking for one more try only repeats the refusal (2026-12-07: two plist steps the owner
# then ran by hand were each re-tried and refused again).
DENIED_RE = re.compile(r"Permission for this action was denied")


def _turn_tool_text(transcript_path: str | None) -> str | None:
    """The string inputs of every tool call since the owner's last prompt, plus those of any call
    in the session a permission check refused; None when unreadable."""
    try:
        with open(transcript_path or "", "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 2_000_000))
            lines = fh.read().decode(errors="replace").split("\n")
    except OSError:
        return None
    parts: list[str] = []
    inputs: dict[str, list[str]] = {}
    denied: list[str] = []
    for line in lines:
        row = _loads(line)
        if not isinstance(row, dict):
            continue
        content = row.get("message", {}).get("content") if isinstance(row.get("message"), dict) else None
        if row.get("type") == "user" and isinstance(content, str) and not content.startswith("<task-notification>"):
            parts = []  # a new owner prompt starts a new turn
        for c in _blocks(row):
            if c.get("type") == "text" and row.get("type") == "user":
                parts = []
            elif c.get("type") == "tool_use" and isinstance(c.get("input"), dict):
                vals = [v for v in c["input"].values() if isinstance(v, str)]
                parts.extend(vals)
                inputs[str(c.get("id"))] = vals
            elif c.get("type") == "tool_result" and DENIED_RE.search(json.dumps(c.get("content"))):
                denied.extend(inputs.get(str(c.get("tool_use_id")), []))
    return "\n".join(parts + denied)


def unrun_bang_command(body: str, transcript_path: str | None) -> str:
    """The first '! <command>' in the reply that no tool call of this turn contains ('' when none)."""
    # A '<placeholder>' describes the shape of a command; it is no command to run.
    cmds = [c for c in BANG_RE.findall(body)
            if not re.search(r"<[^<>]+>", c) and not SECRET_CMD_RE.search(c)]
    seen = _turn_tool_text(transcript_path) if cmds else None
    if seen is None:
        return ""  # nothing handed over, or a transcript the guard cannot read: allow
    return next((c for c in cmds if c not in seen), "")


def reply_guard(payload: dict, session_id: str) -> int:
    """Block ONCE per reply that pairs 'Needs you: nothing' with open work,
    or that asks a decision in 'Needs you' and names no pick."""
    # The transcript "is written asynchronously and may lag the in-memory conversation"
    # (hooks docs, `transcript_path`), so it held the PREVIOUS reply at 2 of 3 turn ends on
    # 2026-11-17: one reply passed that the rule blocks, and the next was blocked for it.
    text = payload.get("last_assistant_message")
    if not isinstance(text, str) or not text:
        text = last_reply_text(payload.get("transcript_path"))
    # The `State:` line reports delivery ("committed no" on work that waits for a
    # gate); it is not open work. And a reply sent while background work runs is a
    # wait, not an end: both blocked every reworded status reply.
    body = re.sub(r"(?m)^State:.*$", "", text)
    hit = (open_work(body) if needs_nothing(body) and not DATED_NEXT_RE.search(body) else "") or "".join(
        SKIP_OFFER_RE.findall(QUOTED_RE.sub(" ", body))[:1])
    if hit and background_outstanding(payload.get("transcript_path")):
        return 0
    # Every fault in one block: one at a time, the owner got the same answer three times.
    faults = []
    if hit:  # the matched words, so the retry fixes the right phrase (a past-tense 'left open' blocked too)
        faults.append(f"your reply ends the turn but names open work (matched: '{hit[:400]}'). "
                      "Do the work you can do now, or put each item in a decision card or a dated timer.")
    if merge_parked_on_owner(body):
        faults.append("your 'Needs you' line hands the owner a merge that a gate script runs (merge-pr.sh "
                      "or merge_when_green.py). A merge through the gate script is yours: run it.")
    if unpicked_decision(body):
        faults.append("your 'Needs you' line asks for a decision, but the reply names no pick. Say what is "
                      "to decide, give each option in one line, and name your pick ('my pick: ...').")
    if cmd := unrun_bang_command(body, payload.get("transcript_path")):
        faults.append(f"your reply hands the owner '! {cmd}', but no tool call in this turn ran it. A refusal of "
                      "one command does not predict another: run it once yourself and report what it printed.")
    if not faults:
        return 0
    msg = ("TURN-END GUARD: " + "\nAlso: ".join(faults)
           + "\nThen send the reply again. This block fires once per reply.\n")
    try:
        sf = resolve_inside(state_dir(), f"{session_id}.reply.json")
    except ValueError:  # a session id that leaves the state folder: no state, no block
        return 0
    sig = hashlib.sha1(text.encode()).hexdigest()
    try:
        seen = _loads(sf.read_text())
    except OSError:
        seen = None
    if isinstance(seen, dict) and seen.get("sig") == sig:
        return 0
    try:
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps({"sig": sig}))  # single-writer: one file per session, only its own Stop hook
    except OSError:
        return 0
    sys.stderr.write(msg)
    return 2


def _record_block(session_id, findings):
    sig = json.dumps([(str(p), s) for p, s in findings])
    sd = state_dir()
    try:
        sf = resolve_inside(sd, f"{session_id}.json")
    except ValueError:
        return 0
    try:
        st = _loads(sf.read_text())
    except OSError:
        st = None
    if not isinstance(st, dict):
        st = {}
    n = st.get("n") if st.get("sig") == sig else 0
    if not isinstance(n, int):
        n = 0  # a counter of the wrong type restarts the count
    if n >= MAX_BLOCKS:
        return 0
    try:
        sd.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps({"sig": sig, "n": n + 1}))  # single-writer: synchronous Stop for this session ID
    except OSError:
        return 0

    return n + 1


def main() -> int:
    payload = _loads(sys.stdin.read())
    if not isinstance(payload, dict) or not (session_id := payload.get("session_id")):
        return 0
    codex = "--codex" in sys.argv
    cwd = Path(payload.get("cwd") or os.getcwd())
    findings = findings_for(cwd, session_id, "codex" if codex else "claude")
    if codex:
        if payload.get("agent_id") or any(_codex_active(p, s) for p, s in findings):
            return 0
    elif not findings:
        return reply_guard(payload, session_id)
    elif background_outstanding(payload.get("transcript_path")):
        return 0
    if not findings or not (attempt := _record_block(session_id, findings)):
        return 0
    lines = ["TURN-END GUARD: this session dispatched plan work that is still open, and no dispatched agent is running."]
    for p, s in findings:
        lines.append(f"  plan {p.name}: session(s) {', '.join(s)} are DOING with no closeout.")
    lines.append("Do not end the turn. Apply the closeout you already have, or re-dispatch the session "
                 "(`/plan-execute <plan-dir> --session sNN`, crash recovery), or set its status if the work is parked. "
                 f"Block {attempt} of {MAX_BLOCKS}; after that the turn may end.")
    if codex:
        print(json.dumps({"decision": "block", "reason": "\n".join(lines)}))
        return 0
    sys.stderr.write("\n".join(lines) + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
