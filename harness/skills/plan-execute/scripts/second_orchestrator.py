#!/usr/bin/env python3
"""Refuse a second orchestrator: another open session still has this plan's batch at DOING.

The `.lock` only covers one command, so it cannot see this. Refuses on positive
evidence only: Orca says the recorded terminal is open and runs an agent. No
terminal, no Orca, or a stale handle allows the run (crash recovery).
"""
import os
import subprocess
import sys

import run_state_io as rsi
import safe_json as sj


def _open_terminal(handle):
    # On Linux a bare `orca` outside a terminal of Orca is the screen reader of GNOME, and a call starts it.
    orca = "orca-ide" if sys.platform.startswith("linux") and not os.environ.get("ORCA_TERMINAL_HANDLE") else "orca"
    try:
        out = subprocess.run([orca, "terminal", "show", "--terminal", handle, "--json"],
                             capture_output=True, text=True, timeout=15, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    term = sj.get_dict(sj.get_dict(sj.load_dict(out), "result"), "terminal")
    return term if sj.get_bool(term, "connected") and sj.get_str(term, "agentIdentity") else None


def require(plan_dir, statuses, args):
    """Stop `plan` and `begin` when another open session owns the running batch."""
    if why := refusal(plan_dir, statuses, getattr(args, "take_over", False)):
        raise SystemExit(why)


def refusal(plan_dir, statuses, take_over=False):
    """The refusal text, or None when this session may drive the plan."""
    batch = rsi.load_state(plan_dir).get("last_batch") or {}
    owner, handle = batch.get("orchestrator_session_id"), batch.get("orchestrator_terminal")
    key = "CODEX_THREAD_ID" if batch.get("orchestrator_client") == "codex" else "CLAUDE_CODE_SESSION_ID"
    running = [s for s in batch.get("session_ids") or [] if statuses.get(s) == "DOING"]
    if not (owner and handle and running) or os.environ.get(key) == owner:
        return None
    if os.environ.get("ORCA_TERMINAL_HANDLE") == handle:  # same tab: the old session is gone
        return None
    term = _open_terminal(handle)
    if term is None:
        return None
    if take_over:
        rsi.log_event(plan_dir, "orchestrator_take_over", session_ids=running, previous=owner)
        return None
    return (f"Another open session runs this plan ({', '.join(running)} is DOING). "
            f"Orca tab \"{term.get('title')}\" in {term.get('worktreePath')}. Do not start "
            "a second one. Pass --take-over (to `plan` and `begin`) only after the owner "
            "says that session stopped.")
