"""Deterministic commit-hook autofix retry, dirty-worktree hygiene, and blocked-session quarantine.

Implements SH-03 and SH-04 under `/plan-execute --auto`'s 5-rail safety policy (`auto_policy.py`).
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import tempfile
from typing import Any
import uuid

import auto_hygiene_git as ahg
import auto_policy as ap
import commit_preflight as cpf
import parallel_contract as pc
import plan_ship as pship
import run_state_io as rsi
import safe_json as sj
import worktree as wt

UTC = timezone.utc
QUARANTINE_DIR = "auto-hygiene-quarantine"
FILES_DIR = "files"  # a saved file never shares a name with sidecar.json or a patch


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalize_commit_argv(commit_argv: list[str] | tuple[str, ...]) -> list[str]:
    args = [str(a) for a in commit_argv]
    return args[1:] if args and args[0] == "git" else args


def _has_no_verify(args: list[str]) -> bool:
    head = args[:args.index("--")] if "--" in args else args
    return any(tok in ("--no-verify", "-n") for tok in head)


def _in_declared_touches(path: str, declared: list[str]) -> bool:
    norm_p = pc._norm(path)
    return any(norm_p == d or norm_p.startswith(d + "/") for d in declared if d)


def _snapshot_file_hashes(tree: Path, paths: list[str]) -> dict[str, str | None]:
    hashes: dict[str, str | None] = {}
    for rel in paths:
        target = sj.resolve_inside(tree, rel)
        try:
            hashes[rel] = _sha256_bytes(target.read_bytes()) if target.is_file() else None
        except OSError:
            hashes[rel] = None
    return hashes


def _breaker_config(plan_dir: str | Path) -> ap.CircuitBreakerConfig:
    import auto_rework as arw  # noqa: PLC0415
    return arw.build_breaker_config(plan_dir)


def _check_budget_available(plan_dir: str | Path, session_id: str) -> tuple[bool, str]:
    counts = ap.get_auto_action_counts(plan_dir, session_id)
    elapsed = ap.clock_elapsed(plan_dir, session_id)
    verdict = ap.evaluate_breaker(
        {
            **counts,
            "session_active_elapsed_s": elapsed["session_active_elapsed_s"],
            "plan_active_elapsed_s": elapsed["plan_active_elapsed_s"],
        },
        _breaker_config(plan_dir),
    )
    return (False, str(verdict["reason"])) if verdict["action"] == "halt" else (True, "")


def _is_excluded_plan_path(path: str, slug: str | None) -> bool:
    if not ahg.is_plans_path(path):
        return False
    parts = Path(path).parts
    return slug is None or len(parts) < 3 or parts[1] == slug


def _inspect_auto_index(
    tree: str | Path, plan_dir: str | Path, *, env: dict[str, str] | None = None,
    slug: str | None = None,
) -> tuple[list[str] | None, list[str], str]:
    ok, staged, err = ahg.staged_paths(tree, env=env)
    if not ok:
        return None, [], f"failed to inspect index: {err}"
    non_plans = [p for p in staged if not _is_excluded_plan_path(p, slug)]
    excluded = [p for p in staged if _is_excluded_plan_path(p, slug)]
    if not non_plans:
        return None, excluded, "no staged paths outside _plans/"
    if ap.is_restricted_or_secret_path(non_plans, plan_dir, tree=tree):
        return None, excluded, "refused: staged path hits restricted or secret path policy"
    return non_plans, excluded, ""


def _is_retryable_formatter_failure(out: str, err: str) -> bool:
    """Permit commit retry ONLY when both streams classify cleanly as an allowlisted formatter."""
    cls = cpf.classify_commit_failure(out, err)
    if cls["hard_stops"] or cls["unrecognized_blocking_lines"]:
        return False
    return ahg.match_autofix_formatter(f"{out}\n{err}") is not None


def _retry_autofix_once(
    tree: Path, base_args: list[str], non_plans: list[str], modified: list[str],
    matched_fmt: str, plan_dir: str | Path, sid: str, first_result: tuple[int, str, str],
    commit_env: dict[str, str] | None, slug: str | None = None,
) -> tuple[int, str, str]:
    rc, out, err = first_result
    rail = ap.classify_safety_rail("local_commit", {"plan_dir": str(plan_dir), "tree": str(tree), "paths": non_plans})
    if not rail.allowed_auto:
        return 1, "", f"refused by safety rail {rail.rail}: {rail.reason}"
    budget_ok, budget_reason = _check_budget_available(plan_dir, sid)
    if not budget_ok:
        return rc, out, f"{err}\nauto-budget exhausted: {budget_reason}".strip()
    ap.charge_auto_action(plan_dir, sid, "retry")
    stage_rc, stage_out, stage_err = ahg.restage_paths(tree, modified, env=commit_env)
    if stage_rc != 0:
        return stage_rc, stage_out, stage_err
    post_non_plans, post_excluded, post_err = _inspect_auto_index(tree, plan_dir, env=commit_env, slug=slug)
    if post_non_plans is None:
        return 1, "", post_err
    if post_excluded or not set(post_non_plans).issubset(set(non_plans)):
        return 1, "", "refused: unexpected paths appeared in index after hook"
    ap.record_auto_decision(
        plan_dir, sid, "commit_hook_autofix_retry", "restage_and_retry_once",
        ["restage_and_retry_once", "halt_on_hook_failure"], rail,
        f"Allowlisted formatter ({matched_fmt}) modified {len(modified)} staged file(s); retried once.",
    )
    rsi.log_event(
        plan_dir, "commit_hook_autofix_retry", session_ids=[sid],
        formatter=matched_fmt, files=modified,
        attempt1_stdout=cpf._redact_full(out)[:200],
        attempt1_stderr=cpf._redact_full(err)[:200],
    )
    rc2, out2, err2 = ahg.git_run(base_args, tree, env=commit_env)
    if rc2 == 0 and commit_env is not None:
        ahg.sync_real_index_after_temp_commit(tree, post_non_plans)
    return rc2, "\n".join(s for s in (out, out2) if s), "\n".join(s for s in (err, err2) if s)


def _commit_with_auto_retry(
    tree: Path, base_args: list[str], non_plans: list[str], plan_dir: str | Path,
    sid: str, commit_env: dict[str, str] | None, slug: str | None = None,
) -> tuple[int, str, str]:
    ok_u, pre_unstaged, _ = ahg.unstaged_modified_paths(tree, env=commit_env)
    partially_staged = pre_unstaged & set(non_plans) if ok_u else set(non_plans)
    pre_hashes = _snapshot_file_hashes(tree, non_plans)
    rc, out, err = ahg.git_run(base_args, tree, env=commit_env)
    if rc == 0:
        if commit_env is not None:
            ahg.sync_real_index_after_temp_commit(tree, non_plans)
        return 0, out, err
    if not _is_retryable_formatter_failure(out, err):
        return rc, out, err
    matched_fmt = ahg.match_autofix_formatter(f"{out}\n{err}")
    if matched_fmt is None:
        return rc, out, err
    post_hashes = _snapshot_file_hashes(tree, non_plans)
    modified = [
        p for p in non_plans
        if post_hashes.get(p) is not None and post_hashes.get(p) != pre_hashes.get(p)
    ]
    if not modified or not ok_u or any(p in partially_staged for p in modified):
        return rc, out, err
    return _retry_autofix_once(
        tree, base_args, non_plans, modified, matched_fmt,
        plan_dir, sid, (rc, out, err), commit_env, slug=slug,
    )


def safe_commit_with_autofix_retry(
    cwd: str | Path, commit_argv: list[str] | tuple[str, ...], plan_dir: str | Path,
    session_id: str | None, auto_mode: bool = False, slug: str | None = None,
) -> tuple[int, str, str]:
    """Commit with fail-closed 1x formatter autofix retry in both manual and `--auto` modes."""
    tree, args = Path(cwd), _normalize_commit_argv(commit_argv)
    if _has_no_verify(args):
        return 1, "", "refused: --no-verify is forbidden"
    if not auto_mode:
        rc, out, err = pship._git(args, str(tree))
        if rc != 0 and wt._hooks_rewrote_the_tree(str(tree)) and _is_retryable_formatter_failure(out, err):
            pship._stage(str(tree), slug=slug, plan_dir=plan_dir)
            rc2, out2, err2 = pship._git(args, str(tree))
            return rc2, "\n".join(s for s in (out, out2) if s), "\n".join(s for s in (err, err2) if s)
        return rc, out, err
    non_plans, excluded, err_msg = _inspect_auto_index(tree, plan_dir, slug=slug)
    if non_plans is None:
        return 1, "", err_msg
    base_args = args[:args.index("--")] if "--" in args else args
    sid = session_id or "plan"
    if excluded:
        if ahg.is_merge_in_progress(tree):
            return 1, "", "refused: merge in progress with staged _plans/ paths; cannot exclude _plans/ from a merge commit"
        with ahg.temp_index_without_excluded(tree, excluded) as commit_env:
            return _commit_with_auto_retry(tree, base_args, non_plans, plan_dir, sid, commit_env, slug=slug)
    return _commit_with_auto_retry(tree, base_args, non_plans, plan_dir, sid, None, slug=slug)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".sidecar-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)  # single-writer: fresh unique quarantine dir
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def _write_verified_bytes(dest: Path, data: bytes) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as fh:  # single-writer: fresh unique quarantine dir
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    digest = _sha256_bytes(data)
    if _sha256_bytes(dest.read_bytes()) != digest:
        raise OSError(f"quarantine sha256 mismatch at {dest}")
    return digest


def _make_quarantine_dir(git_dir: str | Path, slug: str, prefix: str = "") -> Path:
    base = ahg.resolve_common_git_dir(git_dir) / QUARANTINE_DIR / slug
    base.mkdir(parents=True, exist_ok=True)
    tag = f"{prefix}{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    qdir = sj.resolve_inside(base, tag)
    qdir.mkdir(parents=True, exist_ok=False)
    return qdir


def _find_unsupported_untracked(tree: Path, untracked: list[str]) -> list[str]:
    """Phase 1: validate every untracked entry via lstat (never following symlinks) before mutating."""
    unsupported: list[str] = []
    for rel in untracked:
        try:
            src = sj.resolve_inside(tree, rel)
            st = os.lstat(src)
        except (OSError, ValueError):
            unsupported.append(rel)
            continue
        if not stat.S_ISREG(st.st_mode):
            unsupported.append(rel)
    return unsupported


def _read_regular_file_bytes(src: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(src, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"refused non-regular file during quarantine: {src}")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            return fh.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _stage_untracked_to_quarantine(
    tree: Path, untracked: list[str], qdir: Path,
) -> tuple[list[dict[str, str]], list[Path]]:
    """Phase 2a: copy and sha256-verify regular untracked files without unlinking originals yet."""
    records: list[dict[str, str]] = []
    originals: list[Path] = []
    for rel in untracked:
        src, dst = sj.resolve_inside(tree, rel), sj.resolve_inside(qdir / FILES_DIR, rel)
        digest = _write_verified_bytes(dst, _read_regular_file_bytes(src))
        shutil.copymode(src, dst)
        originals.append(src)
        records.append({
            "path": rel, "sha256": digest, "quarantine": str(dst),
            "restore_command": (
                f"mkdir -p {shlex.quote(str(src.parent))} && cp -p {shlex.quote(str(dst))} {shlex.quote(str(src))}"
            ),
        })
    return records, originals


def _unlink_quarantined_originals(originals: list[Path]) -> None:
    """Phase 2b: unlink originals only after sidecar.json is durably written."""
    for src in originals:
        src.unlink()


def _hygiene_res(status: str, **extra: Any) -> dict[str, Any]:
    return {
        "status": status, "committed": [], "quarantined": [], "refused": [],
        "commit_sha": None, "quarantine_dir": None, "sidecar": None, **extra,
    }


def _blocked_res(status: str, **extra: Any) -> dict[str, Any]:
    return {
        "status": status, "staged_patch": None, "unstaged_patch": None,
        "quarantined": [], "quarantine_dir": None, "sidecar": None, **extra,
    }


def _commit_in_scope_tracked(
    tree_path: Path, in_scope: list[str], plan_dir: str | Path, sid: str, slug: str,
) -> tuple[str | None, str | None]:
    ok_pre, pre_staged_list, pre_err = ahg.staged_paths(tree_path)
    if not ok_pre:
        return None, f"failed to inspect index: {pre_err}"
    pre_staged = set(pre_staged_list)
    newly_staged = [p for p in in_scope if p not in pre_staged]
    rc_s, out_s, err_s = ahg.restage_paths(tree_path, in_scope)
    if rc_s != 0:
        return None, (err_s or out_s).strip()
    msg = f"chore({slug}): auto-hygiene commit declared touches"
    rc_c, out_c, err_c = safe_commit_with_autofix_retry(
        tree_path, ["commit", "-m", msg], plan_dir, sid, auto_mode=True, slug=slug,
    )
    if rc_c != 0:
        if newly_staged:
            ahg.git_run(["--literal-pathspecs", "reset", "-q", "--", *newly_staged], tree_path)
        return None, (err_c or out_c).strip()
    _, sha, _ = ahg.git_run(["rev-parse", "HEAD"], tree_path, check=True)
    return sha, None


def _preflight_hygiene(
    plan_dir: str | Path, tree: Path, sid: str, all_checked: list[str], kind: str,
) -> tuple[ap.SafetyDecision | None, dict[str, Any] | None]:
    budget_ok, budget_reason = _check_budget_available(plan_dir, sid)
    if not budget_ok:
        return None, {"status": "budget_exhausted", "rail": ap.RAIL_CIRCUIT_BREAKER, "reason": budget_reason}
    if ap.is_restricted_or_secret_path(all_checked, plan_dir, tree=tree):
        return None, {
            "status": "refused", "rail": ap.RAIL_SECURITY_EGRESS_WAIVER,
            "reason": "restricted or secret path detected", "refused": all_checked,
        }
    rail = ap.classify_safety_rail(kind, {"plan_dir": str(plan_dir), "tree": str(tree), "paths": all_checked})
    if not rail.allowed_auto:
        return None, {"status": "refused", "rail": rail.rail, "reason": rail.reason, "refused": all_checked}
    return rail, None


def clean_worktree_for_auto_land(
    tree: str | Path, plan_dir: str | Path,
    declared_touches: list[str] | tuple[str, ...] | str | None,
    git_dir: str | Path, session_id: str | None = None,
) -> dict[str, Any]:
    """Commit in-scope tracked edits and sha256-quarantine untracked scratch before auto-land."""
    tree_path, slug, sid = Path(tree), Path(plan_dir).resolve().name, session_id or "plan"
    if unmerged := ahg.unmerged_paths(tree_path):
        return _hygiene_res(
            "refused", rail=ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT, reason="unmerged_conflicts", refused=unmerged,
        )
    tracked, untracked, all_checked, _ = ahg.parse_porcelain_z(tree_path)
    if not tracked and not untracked:
        return _hygiene_res("clean")
    owner = pship.plan_owner_files(plan_dir)
    if theirs := [p for p in all_checked if _in_declared_touches(p, owner)]:
        return _hygiene_res(
            "refused", rail=ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT,
            reason=f"the owner commits these files (post_session.git: owner): {theirs}", refused=theirs,
        )
    declared = pc._touch_paths(declared_touches)
    in_scope = [p for p in tracked if _in_declared_touches(p, declared)]
    out_of_scope = [p for p in tracked if p not in in_scope]
    staged_deleted = ahg.staged_deleted_paths(tree_path)
    in_scope_set = set(in_scope)
    untracked = [p for p in untracked if not (p in staged_deleted and p in in_scope_set)]
    kind = "hygiene_commit" if (in_scope and not untracked) else (
        "hygiene_quarantine" if (untracked and not in_scope) else "dirty_tree_hygiene"
    )
    rail, err_res = _preflight_hygiene(plan_dir, tree_path, sid, all_checked, kind)
    if err_res is not None or rail is None:
        return _hygiene_res(**(err_res or {"status": "refused"}))
    if out_of_scope:
        return _hygiene_res(
            "refused", rail=ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT,
            reason=f"tracked edits outside declared_touches: {out_of_scope}", refused=out_of_scope,
        )
    unsupported = _find_unsupported_untracked(tree_path, untracked)
    if unsupported:
        return _hygiene_res(
            "refused", rail=ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT,
            reason="unsupported_untracked_entry", refused=unsupported,
        )
    ap.charge_auto_action(plan_dir, sid, "hygiene_commit" if (in_scope and not untracked) else "hygiene_quarantine")
    commit_sha: str | None = None
    if in_scope:
        commit_sha, fail_reason = _commit_in_scope_tracked(tree_path, in_scope, plan_dir, sid, slug)
        if fail_reason is not None:
            return _hygiene_res("commit_failed", reason=fail_reason)
    qdir = _make_quarantine_dir(git_dir, slug) if untracked else None
    quarantined, originals = _stage_untracked_to_quarantine(tree_path, untracked, qdir) if qdir else ([], [])
    sidecar_path = sj.resolve_inside(qdir, "sidecar.json") if qdir else None
    if sidecar_path:
        payload = {
            "slug": slug, "session_id": sid, "tree": str(tree_path),
            "created_at": datetime.now(UTC).isoformat(), "files": quarantined,
        }
        _write_json_atomic(sidecar_path, payload)  # single-writer: fresh unique quarantine dir
        _unlink_quarantined_originals(originals)
    chosen = "commit_declared_touches" if (in_scope and not untracked) else (
        "quarantine_untracked_scratch" if (untracked and not in_scope) else "commit_and_quarantine"
    )
    ap.record_auto_decision(
        plan_dir, sid, kind, chosen,
        ["commit_declared_touches", "quarantine_untracked_scratch", "halt_dirty_worktree"], rail,
        f"Cleaned worktree: committed {len(in_scope)} declared, quarantined {len(quarantined)} scratch.",
    )
    rsi.log_event(
        plan_dir, "worktree_auto_hygiene", session_ids=[sid], committed=in_scope,
        quarantined=[r["path"] for r in quarantined], commit_sha=commit_sha,
        quarantine_dir=str(qdir) if qdir else None, sidecar=str(sidecar_path) if sidecar_path else None,
    )
    return _hygiene_res(
        "cleaned", committed=in_scope, quarantined=quarantined, commit_sha=commit_sha,
        quarantine_dir=str(qdir) if qdir else None, sidecar=str(sidecar_path) if sidecar_path else None,
    )


def _export_patch_artifact(qdir: Path, name: str, diff_bytes: bytes) -> dict[str, Any]:
    if not diff_bytes:
        return {"present": False, "path": None, "sha256": _sha256_bytes(b"")}
    dst = sj.resolve_inside(qdir, name)
    return {"present": True, "path": str(dst), "sha256": _write_verified_bytes(dst, diff_bytes)}


def quarantine_blocked_session_edits(
    plan_dir: str | Path, session_id: str, worktree_path: str | Path,
    *, only_paths: set[str] | None = None,
) -> dict[str, Any]:
    """Patch-quarantine staged & unstaged tracked edits + untracked scratch and restore tree."""
    tree_path, slug, scoped = Path(worktree_path), Path(plan_dir).resolve().name, only_paths is not None
    if ahg.unmerged_paths(tree_path):
        return _blocked_res("refused", rail=ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT, reason="unmerged_conflicts")
    tracked, untracked, all_checked, plans_tracked = ahg.parse_porcelain_z(tree_path)
    tracked, untracked, all_checked = ahg.filter_porcelain_paths(tracked, untracked, all_checked, only_paths)
    if not tracked and not untracked:
        return _blocked_res("clean")
    # `git rm --cached` on an ignored file: git reports only the deletion, and the reset below writes over the file.
    forgotten = ahg.staged_deleted_paths(tree_path) & set(tracked)
    untracked = sorted(set(untracked) | {p for p in forgotten if os.path.lexists(tree_path / p)})
    rail, err_res = _preflight_hygiene(plan_dir, tree_path, session_id, all_checked, "hygiene_quarantine")
    if err_res is not None or rail is None:
        return _blocked_res(**{k: v for k, v in (err_res or {"status": "refused"}).items() if k != "refused"})
    if _find_unsupported_untracked(tree_path, untracked):
        return _blocked_res(
            "refused", rail=ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT, reason="unsupported_untracked_entry",
        )
    qdir = _make_quarantine_dir(ahg.git_common_dir(tree_path), slug, prefix=f"blocked-{session_id}-")
    staged_bytes, unstaged_bytes = ahg.export_quarantine_diffs(tree_path, tracked, scoped=scoped)
    staged_info = _export_patch_artifact(qdir, "staged.patch", staged_bytes)
    unstaged_info = _export_patch_artifact(qdir, "unstaged.patch", unstaged_bytes)
    staged_path = Path(staged_info["path"]) if staged_info["present"] else None
    unstaged_path = Path(unstaged_info["path"]) if unstaged_info["present"] else None
    patches_ok, patch_err = ahg.verify_quarantine_patches(tree_path, staged_path, unstaged_path, tracked)
    if not patches_ok:
        return _blocked_res(
            "refused", reason=f"patch_validation_failed: {patch_err}",
            staged_patch=staged_info, unstaged_patch=unstaged_info, quarantine_dir=str(qdir),
        )
    ap.charge_auto_action(plan_dir, session_id, "hygiene_quarantine")
    quarantined, originals = _stage_untracked_to_quarantine(tree_path, untracked, qdir)
    sidecar_path = sj.resolve_inside(qdir, "sidecar.json")
    sc = {
        "slug": slug, "session_id": session_id, "worktree_path": str(tree_path),
        "created_at": datetime.now(UTC).isoformat(),
        "staged_patch": staged_info, "unstaged_patch": unstaged_info, "untracked": quarantined,
    }
    _write_json_atomic(sidecar_path, sc)  # single-writer: fresh unique quarantine dir
    _unlink_quarantined_originals(originals)
    ahg.restore_tracked_paths(tree_path, tracked, plans_tracked, preserve_others=scoped)
    ap.record_auto_decision(
        plan_dir, session_id, "hygiene_quarantine", "quarantine_blocked_edits",
        ["quarantine_blocked_edits", "halt_with_dirty_checkout"], rail,
        f"Quarantined blocked edits ({len(tracked)} tracked, {len(quarantined)} untracked) and restored tree.",
    )
    rsi.log_event(
        plan_dir, "blocked_session_edits_quarantined", session_ids=[session_id], tracked=tracked,
        untracked=[r["path"] for r in quarantined], staged_patch=staged_info,
        unstaged_patch=unstaged_info, quarantine_dir=str(qdir), sidecar=str(sidecar_path),
    )
    return _blocked_res(
        "quarantined", staged_patch=staged_info, unstaged_patch=unstaged_info,
        quarantined=quarantined, quarantine_dir=str(qdir), sidecar=str(sidecar_path),
    )
