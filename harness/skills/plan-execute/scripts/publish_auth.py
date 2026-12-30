"""Fail-closed publication authorization, bound `land-ack` verification, and post-publish logging.

Gates implicit default-ON execution autonomy so commit-only plans cannot push, open PRs,
merge PRs, or publish locally without explicit authorization (`--auto`, manifest-declared
push/PR shipping, or a commit-bound `run.py land-ack`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import auto_policy_state as aps
import auto_rework as arw
import land_state as lst
import manifest_io as mio
import run_state_io as rsi
import safe_json as sj
from worktree import git

MANIFEST_PUBLISH_GIT_MODES = frozenset({"commit-push", "commit-push-pr"})
PR_PRE_PUBLISH_DIGEST = "pre-publish-pr"


def manifest_declares_publish(plan_dir: str | Path) -> bool:
    """True iff `manifest.json` explicitly declares `commit-push` or `commit-push-pr` shipping."""
    try:
        manifest = mio.load_manifest(str(plan_dir))
    except (mio.ManifestError, OSError, ValueError, KeyError):
        return False
    top_ps = sj.get_dict(manifest, "post_session")
    if top_ps and top_ps.get("git") in MANIFEST_PUBLISH_GIT_MODES:
        return True
    for session in sj.get_list(manifest, "sessions", []):
        if isinstance(session, dict):
            ps = sj.get_dict(session, "post_session")
            if ps and ps.get("git") in MANIFEST_PUBLISH_GIT_MODES:
                return True
    return False


def _cli_opted_out(args: Any) -> bool:
    if args is None:
        return False
    if isinstance(args, dict):
        if args.get("no_auto") or args.get("no_auto_land"):
            return True
        return ("no_auto" not in args) and (args.get("auto") is False)
    if getattr(args, "no_auto", False) or getattr(args, "no_auto_land", False):
        return True
    return (not hasattr(args, "no_auto")) and (getattr(args, "auto", None) is False)


def _is_opted_out(plan_dir: str | Path, st: dict[str, Any] | None = None, args: Any = None) -> bool:
    """True when CLI flags, `land.json`, or persisted `run_state.json` opt out of auto-publish."""
    if _cli_opted_out(args):
        return True
    explicit_cli_auto = (
        args.get("auto") is True if isinstance(args, dict) else getattr(args, "auto", None) is True
    ) if args is not None else False
    if not explicit_cli_auto:
        if st and st.get("no_auto_land"):
            return True
        try:
            if arw.get_auto_overrides(plan_dir).get("no_auto_land"):
                return True
        except (OSError, ValueError, aps.CorruptStateError):
            return True
    try:
        if aps.resolve_auto_mode_source(plan_dir, args) == "explicit_opt_out":
            return True
    except (OSError, ValueError, aps.CorruptStateError):
        return True
    return False


def is_explicit_publish_auto(
    plan_dir: str | Path, st: dict[str, Any] | None = None, args: Any = None,
) -> bool:
    """True iff NOT opted out AND (`--auto`/explicit auto_mode OR persisted `explicit_auto_land`)."""
    if _is_opted_out(plan_dir, st, args):
        return False
    try:
        if aps.is_explicit_auto_mode(plan_dir, args):
            return True
    except (OSError, ValueError, aps.CorruptStateError):
        return False
    if st and st.get("explicit_auto_land"):
        return True
    try:
        return bool(rsi.load_state(plan_dir).get("explicit_auto_land"))
    except (OSError, ValueError):
        return False


def is_implicit_default_commit_only(
    plan_dir: str | Path, st: dict[str, Any] | None = None, args: Any = None,
) -> bool:
    """True iff manifest is commit-only, default-ON auto is active, and not explicitly publish-authorized."""
    if manifest_declares_publish(plan_dir):
        return False
    if is_explicit_publish_auto(plan_dir, st, args):
        return False
    try:
        return (
            aps.resolve_auto_mode_source(plan_dir, args) == "default"
            and aps.get_auto_mode(plan_dir, args) is True
        )
    except (OSError, ValueError, aps.CorruptStateError):
        return False


def _nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _pr_record_only_advancement(
    plan_tree: str | Path | None, slug: str | None, acked_head: str, reviewed: str,
) -> bool:
    """True iff `acked_head..reviewed` is strictly linear and every commit touches ONLY run.ndjson or LAND_NOTICE.txt."""
    if not plan_tree or not slug:
        return False
    tree = str(plan_tree)
    rc_anc, _, _ = git(["merge-base", "--is-ancestor", acked_head, reviewed], tree)
    if rc_anc != 0:
        return False
    rc_list, rev_out, _ = git(["rev-list", "--parents", f"{acked_head}..{reviewed}"], tree)
    if rc_list != 0:
        return False
    lines = [ln.strip() for ln in rev_out.splitlines() if ln.strip()]
    if not lines:
        return False
    allowed = {f"_plans/{slug}/run.ndjson", f"_plans/{slug}/LAND_NOTICE.txt"}
    for line in lines:
        parts = line.split()
        if len(parts) != 2:
            return False
        sha = parts[0]
        rc_diff, diff_out, _ = git(["diff-tree", "--no-commit-id", "--name-only", "-r", "-z", sha], tree, strip=False)
        if rc_diff != 0:
            return False
        changed = [p for p in diff_out.split("\0") if p]
        if not changed or any(p not in allowed for p in changed):
            return False
    return True


def _ack_matches_candidate(
    ack: dict[str, Any], cand: dict[str, Any], *, lane: str, plan_tree: str | Path | None, slug: str | None,
) -> bool:
    if lane == "local":
        return all(
            _nonempty_str(cand.get(k)) and ack.get(k) == cand.get(k)
            for k in ("plan_head", "main_head", "gate_digest", "merge_sha")
        )
    if lane == "pr":
        if not (_nonempty_str(cand.get("main_head")) and ack.get("main_head") == cand.get("main_head")):
            return False
        if cand.get("gate_digest") != PR_PRE_PUBLISH_DIGEST or ack.get("gate_digest") != PR_PRE_PUBLISH_DIGEST:
            return False
        if cand.get("merge_sha") is not None or ack.get("merge_sha") is not None:
            return False
        acked_head, reviewed = ack.get("plan_head"), cand.get("plan_head")
        if not (_nonempty_str(acked_head) and _nonempty_str(reviewed)):
            return False
        if reviewed == acked_head:
            return True
        return _pr_record_only_advancement(plan_tree, slug, str(acked_head), str(reviewed))
    return False


def publish_authorization_source(
    plan_dir: str | Path,
    st: dict[str, Any] | None,
    *,
    lane: str,
    cand: dict[str, Any] | None,
    plan_tree: str | Path | None = None,
    slug: str | None = None,
    args: Any = None,
) -> str | None:
    """Resolve who authorized publication: `'explicit_auto'`, `'manifest_declared'`, `'land_ack'`, or `None`."""
    if is_explicit_publish_auto(plan_dir, st, args):
        return "explicit_auto"
    if not _is_opted_out(plan_dir, st, args) and manifest_declares_publish(plan_dir):
        return "manifest_declared"
    ack = st.get("ack") if isinstance(st, dict) else None
    if isinstance(ack, dict) and isinstance(cand, dict):
        if _ack_matches_candidate(ack, cand, lane=lane, plan_tree=plan_tree, slug=slug):
            return "land_ack"
    return None


def park_for_publish_ack(
    plan_dir: str | Path,
    ctx: dict[str, Any],
    st: dict[str, Any],
    *,
    lane: str,
    cand: dict[str, Any],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Park at `awaiting_review` with a bound candidate and return `land-awaits-review` (never raises `Stop`)."""
    if st.get("ack"):
        st["invalidated_from"] = st.pop("ack")
    st["lane"] = lane
    st["state"] = "awaiting_review"
    st["candidate"] = dict(cand)
    next_cmd = f"run.py land-ack {plan_dir}"
    brief = (
        f"LAND AWAITS REVIEW ({lane} lane) — implicit default-ON autonomy does not authorize "
        f"undeclared publication on a commit-only plan.\n"
        f"Approve this exact candidate to publish:\n  {next_cmd} --note '<why>'"
    )
    if extra and extra.get("command"):
        import auto_land_guards as alg            # it imports this module's callers
        land_tree = str(st.get("land_worktree") or "-")
        tree = land_tree if Path(land_tree).is_dir() else ctx["plan_tree"]
        if hit := alg.pre_publish_check(plan_dir, ctx, st, cand["main_head"], cand["merge_sha"], tree):
            next_cmd = extra["command"]           # say it before the owner answers, not after
            brief = (f"LAND AWAITS REVIEW ({lane} lane): `land-ack` refuses this merge ({hit[0]}: {hit[1]}).\n"
                     f"Give the owner that reason with the question. After a yes, run:\n  {next_cmd}\n"
                     f"then run `run.py land {plan_dir}` to finish.")
        else:
            brief += f"\nOr publish manually:\n  {extra['command']}"
    if lane == "local" and st.get("at_land_warning"):     # the PR lane asks before its gates run
        brief += f"\n{st['at_land_warning']}"
    st["brief"] = brief
    lst.save(str(plan_dir), ctx, st)
    lst.write_notice(str(plan_dir), brief)
    return {
        "action": "land-awaits-review",
        "reason": "publish_not_authorized",
        "lane": lane,
        "candidate": dict(cand),
        "next": next_cmd,
        "brief": brief,
        **(extra or {}),
    }


def stamp_pre_publish_auth(
    plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any], auth_source: str | None,
) -> str:
    """Persist `publish_authorized_by` before `_publish` runs (emits 0 `land_published` events)."""
    eff = auth_source or st.get("publish_authorized_by") or "manual_external"
    st["publish_authorized_by"] = eff
    lst.save(str(plan_dir), ctx, st)
    return eff


def _already_logged_published(plan_dir: str | Path, lane: str, marker: str) -> bool:
    ndjson = Path(plan_dir) / "run.ndjson"
    if not ndjson.is_file():
        return False
    try:
        lines = [ln for ln in ndjson.read_text(encoding="utf-8").split("\n") if ln]
    except OSError:
        return False
    for raw in lines:
        row = sj.load_dict(raw)
        if not row or row.get("event") != "land_published" or row.get("lane") != lane:
            continue
        row_marker = str(row.get("merge_sha") or row.get("reviewed_sha") or row.get("pr_url") or "")
        if row_marker == marker:
            return True
    return False


def record_published(
    plan_dir: str | Path,
    ctx: dict[str, Any],
    st: dict[str, Any],
    *,
    lane: str,
    auth_source: str | None = None,
    **details: Any,
) -> str:
    """Persist `publish_authorized_by` and emit `land_published` once strictly after publication succeeds."""
    eff = auth_source or st.get("publish_authorized_by") or "manual_external"
    st["publish_authorized_by"] = eff
    marker = str(details.get("merge_sha") or details.get("reviewed_sha") or details.get("pr_url") or "")
    dedupe_key = f"{lane}:{marker}"
    logged = st.get("land_published_keys")
    logged_list = list(logged) if isinstance(logged, list) else []
    if dedupe_key not in logged_list and not _already_logged_published(plan_dir, lane, marker):
        rsi.log_event(
            plan_dir,
            "land_published",
            session_ids=[],
            slug=(ctx or {}).get("slug"),
            lane=lane,
            publish_authorized_by=eff,
            **details,
        )
    if dedupe_key not in logged_list:
        logged_list.append(dedupe_key)
        st["land_published_keys"] = logged_list
    lst.save(str(plan_dir), ctx, st)
    return eff
