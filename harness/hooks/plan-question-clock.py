#!/usr/bin/env python3
"""AskUserQuestion, Stop and UserPromptSubmit: a question as text while a coordinator runs, and the --auto plan clock.

Only its own tab can answer a question box: a message to that tab waits until the box is closed. So while /coordinate
runs, the box is refused and the tab writes the question as text; the Today page then shows it with a Send button.

The plan clock does not count the owner's wait.

A question is an AskUserQuestion call (PreToolUse, PostToolUse) or a reply whose last `Needs you:`
line is not "nothing" (Stop, closed by UserPromptSubmit).
The plan of this session comes from its compact-policy record (`safe_point.py --plan-dir`, armed by
/plan-execute). Fails open with a message: a fault here must never block a question.
"""

import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "skills" / "plan-execute" / "scripts")]

ALIVE = Path.home() / ".gearbox-state" / "dispatch" / "coordinator-alive"     # scripts/coordinate_state.py --wait touches it each 30 s
ALIVE_S = 1800                                                       # a coordinator that works on an answer does not wait
AS_TEXT = """The owner answers on the Today page today, and a question box can be answered only in this tab. Ask in text, then end your turn:

**Decision A: <the question>?** <1 or 2 sentences of context>
- **A1 (my pick):** <option, and why>
- **A2:** <option, and its trade-off>
If you do nothing: <what then happens>

Needs you: decision A (my pick: A1).

Use one letter for each question. The owner did not refuse anything. The answer comes as a message with a proof line, or as text in this tab."""


def coordinator_runs() -> bool:
    try:
        return time.time() - ALIVE.stat().st_mtime < ALIVE_S
    except OSError:
        return False


NEEDS_RE = re.compile(r"Needs you\**:(.*)", re.I)


def phase(event: dict) -> str:
    name = event["hook_event_name"]
    if name in ("PreToolUse", "PermissionRequest"):
        return "open"
    # Any next prompt, typed or automatic (task notification, schedule), ends a chat wait because work
    # goes on again; and no chat wait opens while a background worker or check runs, so that time counts.
    if name != "Stop":
        return "close"
    needs = NEEDS_RE.findall(event.get("last_assistant_message") or "")
    asks = bool(needs) and not re.match(r"\W*nothing\b", needs[-1], re.I)
    busy = any(t.get("status") == "running" for t in event.get("background_tasks") or [])
    return "open" if asks and not busy else "drop"


def main() -> int:
    try:
        import auto_policy_state as aps
        import compact_store
        import safe_json as sj

        event = sj.load_dict(sys.stdin.read())
        if event is None:
            raise ValueError("the payload is not a JSON object")
        if event["hook_event_name"] == "PreToolUse" and coordinator_runs():
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": AS_TEXT}}))
            return 0

        plan = (compact_store.read_policy(event["session_id"]) or {}).get("plan_dir")
        if not plan:
            return 0
        plan_dir = Path(event.get("cwd") or ".") / plan
        if (plan_dir / "_auto_clock.json").exists():
            aps.clock_question(plan_dir, phase(event))
    except Exception as exc:  # noqa: BLE001 - fail open, the message says what did not happen
        print(f"plan-question-clock: the wait stays on the plan clock ({type(exc).__name__}: {exc})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
