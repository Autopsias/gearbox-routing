"""An EMPTY review surface: not a transport failure, so never retried as one.

Both halves of one marker, like `verifier_park`: the gate prints `MARKER` on
stdout (`llm_review_surface.resolve_surface`) and still exits 2, so the
three-outcome contract is unchanged; verify reads it (`verifier_park.indeterminate`)
and calls `block`.

Why (2026-10-14, example-site-belt-lock s02): a session that shipped through merged
PRs got three identical empty diffs and a halt blaming a transport that never
failed. The remedy is the closeout field `review_base` (`review_context.declared_base`).
"""
import json
import os
from pathlib import Path
import subprocess
import sys

MARKER = "SURFACE: empty"


def _zero_edit_head(plan_dir, session_id, gate):
    """Return HEAD sha when recorded_base equals HEAD in the session's gate cwd."""
    import plan_scope as ps  # noqa: PLC0415
    import review_context as rvs  # noqa: PLC0415

    rec_base = rvs.recorded_base(plan_dir, session_id)
    if not rec_base:
        return None
    cwd = ps.gate_cwd(plan_dir, session_id, {}) or ps.wt.repo_root(plan_dir)
    if not cwd:
        return None
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
            cwd=cwd, capture_output=True, text=True, check=False, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    head = proc.stdout.strip()
    return head if head and head == rec_base else None


def report(level, surface, scope, exclude):
    """Gate side: the marker on stdout for verify, the reason on stderr."""
    print(MARKER)
    print(message(level, surface, scope, exclude), file=sys.stderr)


def message(level, surface, scope, exclude):
    """The INDETERMINATE text for a surface with nothing in it — naming whichever
    of the two filters was applied.

    NO SILENT SHRINKING on this branch either. The land re-gate excludes
    `_plans/<slug>/` and sets NO scope, so a land whose surface came out empty
    BECAUSE of the exclusion used to say nothing about it at all, and the
    operator was sent looking for a missing --base that was never the cause.
    """
    msg = (f"llm-review-{level}: INDETERMINATE — the reviewed surface is EMPTY "
           f"({surface} has 0 changed files and there are 0 untracked files), so a "
           f"green verdict would say nothing about the session's work. If the session "
           f"COMMITTED its changes, pass --base <ref> (or PLAN_EXECUTE_REVIEW_BASE) "
           f"naming the commit it started from. A plan-execute session that shipped "
           f"through MERGED PRs sets `review_base` in _closeouts/<sid>.json instead.")
    if scope:
        msg += (f" NOTE: review_scope {', '.join(scope)} was applied -- if the "
                f"session's work lives outside it, the SCOPE is wrong; an empty "
                f"scoped surface is refused here rather than passed.")
    if exclude:
        msg += (f" NOTE: {', '.join(exclude)} was EXCLUDED from the surface; if the "
                f"session's work lives there, the exclusion is wrong.")
    return msg


def _git_out(cwd, *args):
    try:
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                              check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return proc.returncode, proc.stdout.strip()


def _session_base_from_ndjson(plan_dir, session_id):
    import safe_json as sj  # noqa: PLC0415

    ndjson = Path(plan_dir) / "run.ndjson"
    try:
        lines = ndjson.read_text(encoding="utf-8").split("\n")
    except OSError:
        return None
    for ln in lines:
        rec = sj.load_dict(ln)
        if (rec and rec.get("event") == "session_base_recorded"
                and session_id in sj.get_list(rec, "session_ids", [])):
            ref = (sj.get_str(rec, "base_ref") or "").strip()
            if ref:
                return ref
    return None


def _merge_base_fallback(plan_dir, cwd):
    import plan_scope as ps  # noqa: PLC0415

    default_branch = ps.claim(plan_dir).get("default_branch") or "main"
    rc_head, head = _git_out(cwd, "rev-parse", "--verify", "--quiet", "HEAD")
    if rc_head != 0 or not head:
        return None
    pinned = ps.pinned_base(plan_dir)
    if pinned:
        rc, mb = _git_out(cwd, "merge-base", "HEAD", pinned)
        if rc == 0 and mb and mb != head:
            return mb
    for ref in (f"origin/{default_branch}", default_branch):
        if _git_out(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")[0] != 0:
            continue
        rc, mb = _git_out(cwd, "merge-base", "HEAD", ref)
        if rc != 0 or not mb or mb == head:
            return None
        return mb
    return None


def _session_filters(plan_dir, session_id):
    import llm_review_surface as lrs  # noqa: PLC0415
    import review_context as rvs  # noqa: PLC0415

    spec = rvs.session_spec(plan_dir, session_id)
    scope = rvs.get_scope(spec) or lrs.parse_scope(os.environ.get(rvs.SCOPE_ENV, ""))
    raw_excl = spec.get("review_exclude") or []
    if isinstance(raw_excl, str):
        excl_list = lrs.parse_scope(raw_excl)
    else:
        excl_list = [lrs._norm(x) for x in raw_excl if str(x).strip()]
    env_excl = lrs.parse_scope(os.environ.get(rvs.EXCLUDE_ENV, ""))
    exclude = list(dict.fromkeys([*excl_list, *env_excl]))
    return scope, exclude


def _has_net_session_work(sha, cwd, default_branch, scope=(), exclude=()):
    import llm_review_surface as lrs  # noqa: PLC0415
    import review_context as rvs  # noqa: PLC0415

    pathspec = lrs._pathspec(scope, exclude)
    origin_ref = f"origin/{default_branch}"
    if _git_out(cwd, "rev-parse", "--verify", "--quiet", f"{origin_ref}^{{commit}}")[0] == 0:
        rc_rev, commits = _git_out(
            cwd, "rev-list", "--no-merges", f"{sha}..HEAD", "--not", origin_ref, *pathspec,
        )
        if rc_rev != 0 or not commits:
            return False
    effective_base = rvs.net_of_default_merges(sha, cwd, default_branch) or sha
    rc, diff_names = _git_out(cwd, "diff", "--name-only", effective_base, "HEAD", *pathspec)
    return rc == 0 and bool(diff_names)


def _resolve_nonempty_base(plan_dir, session_id, cwd):
    import plan_scope as ps  # noqa: PLC0415
    import review_context as rvs  # noqa: PLC0415

    cand = rvs.recorded_base(plan_dir, session_id) or _session_base_from_ndjson(plan_dir, session_id)
    source = "session_base_recorded"
    if not cand:
        cand = _merge_base_fallback(plan_dir, cwd)
        source = "merge_base"
    if not cand:
        return None, None
    rc, sha = _git_out(cwd, "rev-parse", "--verify", "--quiet", f"{cand}^{{commit}}")
    rc_head, head = _git_out(cwd, "rev-parse", "--verify", "--quiet", "HEAD")
    if rc != 0 or not sha or rc_head != 0 or not head or sha == head:
        return None, None
    if _git_out(cwd, "merge-base", "--is-ancestor", sha, "HEAD")[0] != 0:
        return None, None
    default_branch = ps.claim(plan_dir).get("default_branch") or "main"
    scope, exclude = _session_filters(plan_dir, session_id)
    if not _has_net_session_work(sha, cwd, default_branch, scope=scope, exclude=exclude):
        return None, None
    return sha, source


def _auto_base_allowed(plan_dir, session_id, gate):
    """Enforce safety rail and circuit-breaker budgets before mutating review_base."""
    import auto_policy as ap  # noqa: PLC0415
    import auto_rework as arw  # noqa: PLC0415

    if not ap.get_auto_mode(plan_dir):
        return None
    rail = ap.classify_safety_rail("empty_surface_auto_base", {"session_id": session_id, "gate": gate})
    if not rail.allowed_auto:
        return None
    counts = ap.get_auto_action_counts(plan_dir, session_id)
    elapsed = ap.clock_elapsed(plan_dir, session_id)
    verdict = ap.evaluate_breaker(
        {
            **counts,
            "session_active_elapsed_s": elapsed["session_active_elapsed_s"],
            "plan_active_elapsed_s": elapsed["plan_active_elapsed_s"],
        },
        arw.build_breaker_config(plan_dir),
    )
    return rail if verdict["action"] != "halt" else None


def _try_auto_resolve_base(plan_dir, session_id, state, gate, excerpt):
    import auto_policy as ap  # noqa: PLC0415
    import auto_policy_state as aps  # noqa: PLC0415
    import plan_scope as ps  # noqa: PLC0415
    import review_context as rvs  # noqa: PLC0415
    import rework  # noqa: PLC0415
    import run_state_io as rsi  # noqa: PLC0415
    import safe_json as sj  # noqa: PLC0415

    rail = _auto_base_allowed(plan_dir, session_id, gate)
    if rail is None:
        return None
    attempt_key = f"{gate}:{state.get('rework_count', 0)}"
    if (state.get("empty_surface_auto_base_attempted") or {}).get(attempt_key):
        return None
    co_path = sj.resolve_inside(Path(plan_dir) / "_closeouts", f"{session_id}.json")
    cwd = ps.plan_cwd(plan_dir, session_id) or str(ps.project_root(plan_dir))
    with aps.state_lock(co_path):
        try:
            rec = sj.load_dict(co_path.read_bytes())
        except OSError:
            return None
        if rec is None or (sj.get_str(rec, "review_base") or "").strip():
            return None
        sha, source = _resolve_nonempty_base(plan_dir, session_id, cwd)
        if not sha:
            return None
        rec["review_base"] = sha
        rsi._atomic_write(co_path, json.dumps(rec, indent=2, ensure_ascii=False))
    if not rvs.recorded_base(plan_dir, session_id):
        rvs.record_base(plan_dir, session_id, sha)
    state.setdefault("empty_surface_auto_base_attempted", {})[attempt_key] = True
    ap.charge_auto_action(plan_dir, session_id, "repair")
    ap.record_auto_decision(
        plan_dir, session_id, "empty_surface_auto_base", "auto_resolve_review_base",
        ("auto_resolve_review_base", "halt"), rail,
        f"auto-resolved review_base={sha} ({source}) for gate {gate}",
    )
    rsi.log_event(plan_dir, "review_base_auto_resolved", session_ids=[session_id],
                  gate=gate, review_base=sha, source=source)
    out = rework._indeterminate(plan_dir, session_id, state, gate, excerpt)
    out["review_base_auto_resolved"] = sha
    return out


def block(plan_dir, session_id, state, gate, excerpt, stdout):
    """Verify side: None unless the gate printed `MARKER` at the start of a stdout
    line. Otherwise block NOW, naming the remedy: the same surface comes back on
    every run, so a retry is waste. Not charged -- the agent's work is not in question.
    """
    if not any(ln.startswith(MARKER) for ln in (stdout or "").splitlines()):
        return None
    resolved = _try_auto_resolve_base(plan_dir, session_id, state, gate, excerpt)
    if resolved is not None:
        return resolved
    import article_block as ab  # noqa: PLC0415
    import run_state_io as rsi  # noqa: PLC0415
    from verify_paths import _html, _save_state  # noqa: PLC0415

    # `halted`, not `blocked`: an empty-surface halt stops the cycle until
    # resumed, and plan_mutate treats only passed|halted as settled -- `blocked`
    # refused add-session, amend-session, and retire-session.
    state["outcome"] = "halted"
    state["empty_surface"] = True
    _save_state(plan_dir, session_id, state)
    zero_head = _zero_edit_head(plan_dir, session_id, gate)
    if zero_head:
        reason = (
            f"verify gate {gate} found an EMPTY review surface (not a transport "
            f"failure, never a finding; rework {state['rework_count']}/"
            f"{state['max_rework']} untouched). {session_id} has zero commits "
            f"since dispatch (HEAD == recorded_base {zero_head[:8]}), so "
            f"setting \"review_base\" will NOT widen the diff. If {session_id} "
            f"is a zero-edit verification session, run `clear-halt` and "
            f"`mark-done --session {session_id} --commit {zero_head[:8]} "
            f"--force --reason \"...\"`. If edits were missed or live outside "
            f"review_scope, fix that instead."
        )
    else:
        reason = (f"verify gate {gate} found an EMPTY review surface (not a transport "
                  f"failure, never a finding; rework {state['rework_count']}/"
                  f"{state['max_rework']} untouched). If {session_id} shipped its work "
                  f"through merged PRs, add \"review_base\": \"<commit its first PR "
                  f"started from>\" to _closeouts/{session_id}.json (the closeout digest "
                  f"ignores it), then `clear-halt` and `verify-begin --session "
                  f"{session_id} --resume`. If the work is uncommitted elsewhere, or "
                  f"outside review_scope, fix that instead.")
    ab.apply_mutation(_html(plan_dir), session_id, status="BLOCKED", note=reason)
    rsi.set_halt(plan_dir, f"{session_id}: {reason}", session_id)
    rsi.log_event(plan_dir, "verify_empty_surface", session_ids=[session_id],
                  gate=gate, rework_count=state["rework_count"], excerpt=excerpt[:200])
    return {"action": "halted", "session": session_id, "gate": gate, "reason": reason,
            "empty_surface": True, "rework_count": state["rework_count"]}
