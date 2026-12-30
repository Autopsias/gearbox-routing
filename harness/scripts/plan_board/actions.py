"""Fail-closed close and supersede actions for Plan Board (HYG-01).

Publishes ``CLOSEOUT.md`` or ``SUPERSEDED.md`` atomically in
``primary_plan_dir`` ONLY, under a per-plan ``fcntl.flock`` lock, after exact
discovery path validation and fresh (cache-bypassing) Git reconciliation.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import tempfile
from typing import Any

from ._io_cache import evaluate_lock_holder, read_json_dict, read_json_with_bak
from .collect import DEFAULT_CACHE_PATH, _rank_group_records, collect_plan_copy, is_associated_linked_copy
from .discover import DiscoveredCopy, PlanGroup, discover_workspace
from .model import LifecycleState, PlanRecord, _RecordMixin
from .reconcile import ReconcileResult, reconcile_plan

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MARKER_PREFIX = "<!-- plan-board-marker: "
_MARKER_SUFFIX = " -->"


class SafetyRefusalError(RuntimeError):
    """Raised when a close or supersede action fails a safety invariant."""

    def __init__(
        self,
        message: str,
        *,
        reasons: Sequence[str] = (),
        reconcile: ReconcileResult | None = None,
    ) -> None:
        super().__init__(message)
        self.reasons = list(reasons)
        self.reconcile = reconcile


@dataclass
class ActionResult(_RecordMixin):
    """Structured result of ``close_plan`` or ``supersede_plan``."""

    action: str
    plan_dir: str
    primary_plan_dir: str
    marker_path: str
    note: str
    replaced_by: str | None = None
    forced: bool = False
    idempotent: bool = False
    timestamp: str = ""
    marker_untracked_note: str = ""
    retire_command: str | None = None
    retire_plan_dir: str | None = None
    cleanup_commands: list[str] = field(default_factory=list)
    reconcile: ReconcileResult | None = None


def _resolve_plan_execute_run_py() -> str:
    """Resolve the installed ``plan-execute`` ``run.py`` to an absolute path."""
    candidates = (
        Path("~/.claude/skills/plan-execute/scripts/run.py").expanduser(),
        _REPO_ROOT / "skills/plan-execute/scripts/run.py",
    )
    for cand in candidates:
        if cand.is_file():
            return os.path.realpath(cand)
    return os.path.realpath(candidates[0])


def _validate_target(
    plan_dir: str | Path,
    *,
    roots: Sequence[str] | None = None,
    config_path: Path | None = None,
) -> tuple[DiscoveredCopy, PlanGroup]:
    raw_str = str(plan_dir).strip()
    if not raw_str:
        raise SafetyRefusalError("plan_dir must be non-empty")
    raw_path = Path(os.path.expanduser(raw_str))
    if ".." in raw_path.parts:
        raise SafetyRefusalError(f"path traversal ('..') is forbidden in plan_dir: {plan_dir}")
    if not raw_path.is_dir():
        raise SafetyRefusalError(f"plan_dir does not exist or is not a directory: {plan_dir}")

    canonical = os.path.realpath(raw_path)
    _, groups, _ = discover_workspace(roots=roots, config_path=config_path)
    matched_copy: DiscoveredCopy | None = None
    matched_group: PlanGroup | None = None
    for group in groups:
        for copy in group.copies:
            if copy.plan_dir == canonical:
                matched_copy = copy
                matched_group = group
                break
        if matched_copy is not None:
            break

    if matched_copy is None or matched_group is None:
        raise SafetyRefusalError(
            f"plan_dir does not match any exact discovered plan root: {canonical}",
        )

    m_st, _, m_err = read_json_dict(Path(canonical) / "manifest.json")
    if m_st != "valid":
        raise SafetyRefusalError(f"invalid or missing manifest.json at {canonical}: {m_err}")

    if not matched_group.primary_plan_dir:
        raise SafetyRefusalError(
            "linked worktree plan has no validated primary_plan_dir; refusing to publish marker",
        )
    pm_st, _, pm_err = read_json_dict(Path(matched_group.primary_plan_dir) / "manifest.json")
    if pm_st != "valid":
        raise SafetyRefusalError(
            f"primary_plan_dir has invalid or missing manifest.json: {pm_err}",
        )
    return matched_copy, matched_group


@contextlib.contextmanager
def _plan_action_lock(primary_plan_dir: str, common_dir: str | None = None) -> Generator[None, None, None]:
    canonical = os.path.realpath(primary_plan_dir)
    base_dir = Path(os.path.realpath(common_dir)) if common_dir else Path(tempfile.gettempdir())
    lock_dir = base_dir / "plan-board-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    lock_file = lock_dir / f"plan-{digest}.lock"
    with open(lock_file, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _parse_marker_header(path: Path) -> dict[str, Any] | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not text:
        return None
    first_line = text.split("\n", 1)[0].rstrip("\r")
    if not (first_line.startswith(_MARKER_PREFIX) and first_line.endswith(_MARKER_SUFFIX)):
        return None
    raw_json = first_line[len(_MARKER_PREFIX) : -len(_MARKER_SUFFIX)]
    try:
        parsed = json.loads(raw_json)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _inspect_existing_markers(
    primary_dir: Path,
    action: str,
    note: str,
    replaced_by: str | None,
) -> tuple[bool, Path | None, dict[str, Any] | None]:
    """Return ``(idempotent_match, existing_path, meta)`` or raise on conflict."""
    found: list[tuple[str, Path]] = []
    for act_name, fname in (("close", "CLOSEOUT.md"), ("supersede", "SUPERSEDED.md")):
        p = primary_dir / fname
        if p.exists():
            found.append((act_name, p))
    if not found:
        return False, None, None
    if len(found) > 1:
        raise SafetyRefusalError(f"conflicting markers already present in {primary_dir}")

    existing_act, existing_path = found[0]
    meta = _parse_marker_header(existing_path)
    if meta is None:
        raise SafetyRefusalError(
            f"existing marker {existing_path.name} has unreadable metadata; refusing to overwrite",
        )
    same_action = existing_act == action and meta.get("action") == action
    same_note = meta.get("note") == note
    same_successor = (action != "supersede") or (meta.get("replaced_by") == replaced_by)
    if same_action and same_note and same_successor:
        return True, existing_path, meta
    raise SafetyRefusalError(
        f"plan already has terminal marker {existing_path.name} with different parameters; "
        "refusing to overwrite",
    )


def _has_active_local_worktree(plan_dir: Path) -> bool:
    st, data, _ = read_json_with_bak(plan_dir / "_plan_worktree.json")
    return st == "valid" and isinstance(data, Mapping) and not bool(data.get("retired"))


def _has_active_shared_worktree(group: PlanGroup) -> bool:
    if not group.common_dir:
        return False
    ps = Path(group.common_dir) / "plan-state" / group.slug
    st, data, _ = read_json_with_bak(ps / "worktree.json")
    if st != "valid" or not isinstance(data, Mapping):
        return False
    return data.get("state") != "abandoned"


def _find_retire_target(requested_plan_dir: str, group: PlanGroup) -> str | None:
    """Return ``<abs-retire-dir>`` if active isolation state or ``.lock`` exists."""
    assert group.primary_plan_dir is not None
    primary_dir = os.path.realpath(group.primary_plan_dir)
    req_dir = os.path.realpath(requested_plan_dir)
    ordered = [primary_dir]
    if req_dir not in ordered:
        ordered.append(req_dir)
    for copy in group.copies:
        if copy.plan_dir not in ordered:
            ordered.append(copy.plan_dir)

    for cand in ordered:
        if _has_active_local_worktree(Path(cand)):
            return cand

    for cand in ordered:
        if (Path(cand) / ".lock").exists():
            return cand

    if _has_active_shared_worktree(group):
        return primary_dir
    return None


def _build_cleanup_commands(
    requested_plan_dir: str,
    group: PlanGroup,
    note: str,
) -> tuple[str | None, str | None, list[str]]:
    retire_dir = _find_retire_target(requested_plan_dir, group)
    if retire_dir is None:
        return None, None, []
    abs_run_py = _resolve_plan_execute_run_py()
    cmd = shlex.join(["python3", abs_run_py, "retire-plan", retire_dir, f"--reason={note}"])
    return cmd, retire_dir, [cmd]


def _render_marker_markdown(
    *,
    action: str,
    timestamp: str,
    note: str,
    replaced_by: str | None,
    forced: bool,
    rec: ReconcileResult,
) -> str:
    meta = {
        "action": action,
        "forced": forced,
        "note": note,
        "replaced_by": replaced_by,
        "timestamp": timestamp,
    }
    header = f"{_MARKER_PREFIX}{json.dumps(meta, sort_keys=True, ensure_ascii=True)}{_MARKER_SUFFIX}"
    title = "# Plan Closeout" if action == "close" else "# Plan Superseded"
    lines = [
        header, "", title, "",
        f"- **Timestamp (UTC):** {timestamp}",
        f"- **Action:** {action}",
        *([f"- **Replaced by:** {replaced_by}"] if replaced_by is not None else []),
        f"- **Forced:** {'yes' if forced else 'no'}",
        f"- **Note:** {note}",
        "", "## Git Evidence", "",
        f"- **Classification:** {rec.classification}",
        f"- **Integrated:** {'yes' if rec.integrated else 'no'}",
        f"- **Base ref:** {rec.base_ref or 'unresolved'} ({rec.base_sha or 'n/a'})",
    ]
    if rec.candidate_tips:
        lines.append("- **Candidate tips:**")
        lines.extend(
            f"  - `{t['label']}` ({t['sha'][:12]}): integrated={t['integrated']} ({t['detail']})"
            for t in rec.candidate_tips
        )
    if rec.dirty_worktrees:
        lines.extend(["- **Dirty worktrees:**", *(f"  - `{dw}`" for dw in rec.dirty_worktrees)])
    if rec.reasons:
        lines.extend(["- **Reasons:**", *(f"  - {r}" for r in rec.reasons)])
    lines.append("")
    return "\n".join(lines)


def _atomic_write_text(dest: Path, content: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _collect_group_fresh(group: PlanGroup) -> tuple[PlanRecord, list[str]]:
    fresh_cache: dict[str, Any] = {}
    collected: list[tuple[DiscoveredCopy, PlanRecord]] = []
    extra_refusals: list[str] = []
    for copy in group.copies:
        rec, copy_unsafe = collect_plan_copy(copy, group.primary_plan_dir, fresh_cache)
        if rec.lock_active:
            extra_refusals.append("live_lock_active")
        if copy_unsafe:
            extra_refusals.append("unstable_sidecar_read")
        collected.append((copy, rec))
    has_primary = any(c.is_primary for c, _ in collected)
    iso_paths = {os.path.realpath(r.isolated_worktree_path) for _, r in collected if r.isolated_worktree_path}
    for copy, rec in collected:
        if rec.lifecycle_state == LifecycleState.IN_FLIGHT and (
            not has_primary or is_associated_linked_copy(copy, rec, iso_paths)
        ):
            extra_refusals.append("plan_in_flight")
    return _rank_group_records(group, collected), list(dict.fromkeys(extra_refusals))


def _build_action_result(
    *, action: str, copy: DiscoveredCopy, group: PlanGroup, marker_path: Path, note: str,
    replaced_by: str | None, forced: bool, idempotent: bool, timestamp: str,
    reconcile: ReconcileResult | None = None,
) -> ActionResult:
    assert group.primary_plan_dir is not None
    retire_cmd, retire_dir, cmds = _build_cleanup_commands(copy.plan_dir, group, note)
    return ActionResult(
        action=action, plan_dir=copy.plan_dir, primary_plan_dir=group.primary_plan_dir,
        marker_path=str(marker_path), note=note, replaced_by=replaced_by, forced=forced,
        idempotent=idempotent, timestamp=timestamp,
        marker_untracked_note=f"Marker file {marker_path} is untracked in the target repository's git tree.",
        retire_command=retire_cmd, retire_plan_dir=retire_dir, cleanup_commands=cmds, reconcile=reconcile,
    )


def _acquire_one_runner_lock(pdir: str, payload: bytes) -> tuple[int, Path, bool]:
    lp = Path(pdir) / ".lock"
    try:
        fd = os.open(str(lp), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.write(fd, payload)
            os.fsync(fd)
        except OSError as exc:
            os.close(fd)
            with contextlib.suppress(OSError):
                lp.unlink()
            raise SafetyRefusalError(f"refusing without force: live_lock_active ({pdir})", reasons=["live_lock_active"]) from exc
        return fd, lp, True
    except FileExistsError:
        if evaluate_lock_holder(Path(pdir)) is not None:
            raise SafetyRefusalError(f"refusing without force: live_lock_active ({pdir})", reasons=["live_lock_active"]) from None
        try:
            fd = os.open(str(lp), os.O_RDWR)
        except OSError as exc:
            raise SafetyRefusalError(f"refusing without force: live_lock_active ({pdir})", reasons=["live_lock_active"]) from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if evaluate_lock_holder(Path(pdir)) is not None:
                raise SafetyRefusalError(f"refusing without force: live_lock_active ({pdir})", reasons=["live_lock_active"])
        except OSError as exc:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            raise SafetyRefusalError(f"refusing without force: live_lock_active ({pdir})", reasons=["live_lock_active"]) from exc
        except SafetyRefusalError:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            raise
        return fd, lp, False


@contextlib.contextmanager
def _hold_plan_runner_locks(group: PlanGroup) -> Generator[None, None, None]:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    token = f"plan-board:{os.getpid()}:{now_iso}"
    payload = json.dumps(
        {"pid": os.getpid(), "started_at": now_iso, "host": socket.gethostname(), "holder": "plan-board", "token": token},
    ).encode("utf-8")
    held: list[tuple[int, Path, bool]] = []
    try:
        for pdir in sorted({os.path.realpath(c.plan_dir) for c in group.copies}):
            held.append(_acquire_one_runner_lock(pdir, payload))
        yield
    finally:
        for fd, lp, created in reversed(held):
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)
            if created:
                with contextlib.suppress(OSError):
                    if lp.is_file() and token in lp.read_text(encoding="utf-8", errors="replace"):
                        lp.unlink()


def _lifecycle_refusal_reasons(plan: PlanRecord) -> list[str]:
    reasons: list[str] = []
    if plan.lifecycle_state == LifecycleState.IN_FLIGHT:
        reasons.append("plan_in_flight")
    if plan.lock_active:
        reasons.append("live_lock_active")
    if plan.total_sessions > 0 and plan.done_sessions < plan.total_sessions:
        reasons.append(f"unfinished_sessions ({plan.done_sessions}/{plan.total_sessions} done)")
    return reasons


def _execute_terminal_action(
    *, action: str, plan_dir: str | Path, note: str, replaced_by: str | None, force: bool,
    roots: Sequence[str] | None, config_path: Path | None, cache_path: Path | None,
) -> ActionResult:
    if not isinstance(note, str) or not note.strip():
        raise SafetyRefusalError("note/reason must be a non-empty string")
    if action == "supersede" and (not isinstance(replaced_by, str) or not replaced_by.strip()):
        raise SafetyRefusalError("replaced_by must be a non-empty string")

    copy, group = _validate_target(plan_dir, roots=roots, config_path=config_path)
    assert group.primary_plan_dir is not None
    primary_dir = Path(group.primary_plan_dir)
    eff_cache = DEFAULT_CACHE_PATH if cache_path is None else Path(cache_path).expanduser()
    marker_path = primary_dir / ("CLOSEOUT.md" if action == "close" else "SUPERSEDED.md")

    with _plan_action_lock(group.primary_plan_dir, common_dir=group.common_dir):
        matched, existing_path, existing_meta = _inspect_existing_markers(
            primary_dir, action, note, replaced_by,
        )
        if matched and existing_path is not None and existing_meta is not None:
            return _build_action_result(
                action=action, copy=copy, group=group, marker_path=existing_path, note=note,
                replaced_by=replaced_by, forced=bool(existing_meta.get("forced", False)),
                idempotent=True, timestamp=str(existing_meta.get("timestamp", "")),
            )

        fresh, copy_refusals = _collect_group_fresh(group)
        rec = reconcile_plan(fresh, cache_path=eff_cache, bypass_cache=True)
        if not force:
            reasons = list(dict.fromkeys([*_lifecycle_refusal_reasons(fresh), *copy_refusals]))
            if not rec.integrated:
                reasons.extend(rec.reasons or [rec.classification])
            if reasons:
                raise SafetyRefusalError(
                    f"refusing to {action} plan '{group.slug}' without force: {'; '.join(reasons)}",
                    reasons=reasons,
                    reconcile=rec,
                )

        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        content = _render_marker_markdown(
            action=action, timestamp=ts, note=note, replaced_by=replaced_by, forced=force, rec=rec,
        )
        lock_ctx: contextlib.AbstractContextManager[Any] = (
            contextlib.nullcontext() if force else _hold_plan_runner_locks(group)
        )
        with lock_ctx:
            _atomic_write_text(marker_path, content)
        return _build_action_result(
            action=action, copy=copy, group=group, marker_path=marker_path, note=note,
            replaced_by=replaced_by, forced=force, idempotent=False, timestamp=ts, reconcile=rec,
        )


def close_plan(
    plan_dir: str | Path, note: str, *, force: bool = False,
    roots: Sequence[str] | None = None, config_path: Path | None = None, cache_path: Path | None = None,
) -> ActionResult:
    """Publish ``CLOSEOUT.md`` in ``primary_plan_dir`` after fresh Git verification."""
    return _execute_terminal_action(
        action="close", plan_dir=plan_dir, note=note, replaced_by=None, force=force,
        roots=roots, config_path=config_path, cache_path=cache_path,
    )


def supersede_plan(
    plan_dir: str | Path, replaced_by: str, reason: str, *, force: bool = False,
    roots: Sequence[str] | None = None, config_path: Path | None = None, cache_path: Path | None = None,
) -> ActionResult:
    """Publish ``SUPERSEDED.md`` in ``primary_plan_dir`` after fresh Git verification."""
    return _execute_terminal_action(
        action="supersede", plan_dir=plan_dir, note=reason, replaced_by=replaced_by, force=force,
        roots=roots, config_path=config_path, cache_path=cache_path,
    )
