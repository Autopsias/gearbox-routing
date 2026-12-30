"""The `gate-empty-surface` brief: a plan that only changes its own record needs no owner."""
from pathlib import Path

import safe_json as sj


def record_only(plan_dir):
    """No session asked for a code review (uncommitted work already parks `plan-worktree-dirty`)."""
    try:
        manifest = sj.load_dict((Path(plan_dir) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    sessions = sj.get_list(manifest or {}, "sessions")
    if not sessions:
        return False
    return not any("review" in str(gate) for s in sessions
                   for gate in sj.get_list(sj.get_dict(sj.as_dict(s) or {}, "verify", {}), "gates", []))


def brief(plan_dir, ctx):
    head = ("LAND PARKED — files_examined: 0. Outside the plan's own record, this "
            f"land adds NOTHING to {ctx['default']}. §10.3: an unexamined zero is a "
            "check pointed at nothing")
    if not record_only(plan_dir):
        return head + ", and a land that ships no work is a decision for you, not for the state machine."
    return head + (". RECORD-ONLY PLAN: no session declared a code review. Do not ask the owner. "
                   f"Run `run.py retire-plan {plan_dir} --reason 'record-only plan'`, commit only "
                   f"this plan's folder on a branch from origin/{ctx['default']}, and open the "
                   "pull request (failure-modes.md, gate-empty-surface).")
