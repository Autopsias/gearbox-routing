#!/usr/bin/env python3
"""review_findings_plans.py — cross-worktree active-plan discovery and private handoff I/O.

Stdlib-only. Inspects `_plans_index.md` and `_plans/*/manifest.json|spec.json`
across the current checkout, primary checkout, and active sibling git worktrees
by reading `.git` metadata directly without executing git hooks or config, and
writes optional handoff JSON strictly outside the target repository checkout.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

import review_clients_envelope as rce
import review_findings_plan_index as rfpi
import review_findings_types as rft
import review_io as rio
import review_packet_fs as rpf
import review_packet_policy as rpp

_MAX_PLAN_FILE_BYTES = rfpi.MAX_PLAN_FILE_BYTES
_INACTIVE_STATUSES = rfpi.INACTIVE_STATUSES
_is_inactive_status = rfpi.is_inactive_status
_extract_str_list = rfpi.extract_str_list
_scan_plans_index = rfpi.scan_plans_index
_EXPLICIT_ID_KEYS: tuple[str, ...] = (
    "issue_id", "issue_ids", "covers_issues", "covered_issue_ids", "covers_findings",
)
_PLAN_TEXT_KEYS: tuple[str, ...] = (
    "slug", "title", "subtitle", "summary", "description", "goal", "owner_request", "notes", "plan_text", "index_text",
)
_ITEM_TEXT_KEYS: tuple[str, ...] = (
    "id", "title", "name", "summary", "human_summary", "deliverable", "description", "detail", "notes", "text",
)


def _canon_paths(values: Sequence[str]) -> list[str]:
    out: list[str] = []
    for raw in values:
        clean, err = rft.canonicalize_rel_path(raw)
        if err is None and clean is not None:
            out.append(clean)
    return out


def _read_small_text(path: Path) -> str | None:
    try:
        if not path.is_file() or path.is_symlink():
            return None
        data = path.read_bytes()[:4096]
    except OSError:
        return None
    return data.decode("utf-8", errors="replace").strip()


def _branch_from_head_file(git_dir: Path) -> str | None:
    head = _read_small_text(git_dir / "HEAD")
    if head and head.startswith("ref: "):
        return head[len("ref: "):].strip().removeprefix("refs/heads/")
    return None


def _resolve_common_git_dir(root: Path) -> tuple[Path | None, Path | None]:
    """Return (common_git_dir, primary_worktree) without executing git hooks or config."""
    cur = root
    while True:
        marker = cur / ".git"
        if marker.is_dir() and not marker.is_symlink():
            return marker, cur
        if marker.is_file() and not marker.is_symlink():
            text = _read_small_text(marker)
            if text and text.startswith("gitdir:"):
                raw_gd = text[len("gitdir:"):].strip()
                gd = Path(os.path.realpath(str(Path(raw_gd) if os.path.isabs(raw_gd) else (cur / raw_gd))))
                commondir_txt = _read_small_text(gd / "commondir")
                if commondir_txt:
                    cd = Path(commondir_txt) if os.path.isabs(commondir_txt) else (gd / commondir_txt)
                    common = Path(os.path.realpath(str(cd)))
                    return common, common.parent
                if gd.parent.name == "worktrees":
                    return gd.parent.parent, gd.parent.parent.parent
                return gd, cur
        if cur.parent == cur:
            return None, None
        cur = cur.parent


def list_worktrees(target_root: Path) -> list[tuple[Path, str | None]]:
    """Return (worktree_path, branch) pairs for current, primary, and active sibling worktrees."""
    real_target = Path(os.path.realpath(str(target_root)))
    common_git, primary_wt = _resolve_common_git_dir(real_target)
    if common_git is None or primary_wt is None:
        return [(real_target, None)]

    entries: list[tuple[Path, str | None]] = []
    seen: set[str] = set()

    def _add(wt_path: Path, branch: str | None) -> None:
        key = os.path.realpath(str(wt_path))
        if key not in seen and os.path.isdir(key):
            seen.add(key)
            entries.append((Path(key), branch))

    _add(primary_wt, _branch_from_head_file(common_git))
    wt_admin = common_git / "worktrees"
    if wt_admin.is_dir() and not wt_admin.is_symlink():
        try:
            children = sorted(wt_admin.iterdir(), key=lambda p: p.name)
        except OSError:
            children = []
        for child in children:
            if not child.is_dir() or child.is_symlink():
                continue
            gd_text = _read_small_text(child / "gitdir")
            if not gd_text:
                continue
            gd_path = Path(gd_text) if os.path.isabs(gd_text) else (child / gd_text)
            _add(gd_path.parent if gd_path.name == ".git" else gd_path, _branch_from_head_file(child))

    if str(real_target) not in seen:
        entries.insert(0, (real_target, None))
    return entries


def _read_json_in_worktree(file_path: Path, wt_root: Path) -> dict[str, Any] | None:
    raw, err = rpf.read_regular_file_bytes(file_path, wt_root, max_bytes=_MAX_PLAN_FILE_BYTES)
    if err is not None or raw is None:
        return None
    try:
        parsed = rce.loads_strict_json(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_item_touches(raw_t: Any) -> list[str]:
    if isinstance(raw_t, list):
        return _canon_paths([p for p in raw_t if isinstance(p, str) and p.strip()])
    if isinstance(raw_t, str) and raw_t.strip():
        return _canon_paths([part for part in raw_t.split(",") if part.strip()])
    return []


def _collect_text(obj: Mapping[str, Any], keys: Sequence[str]) -> str:
    return " ".join(val.strip() for key in keys for val in (obj.get(key),) if isinstance(val, str) and val.strip())


def _opt_str(obj: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _iter_raw_items(spec: Mapping[str, Any], manifest: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw_items: list[Mapping[str, Any]] = []
    for source in (spec, manifest):
        top = source.get("items")
        if isinstance(top, list):
            raw_items.extend(item for item in top if isinstance(item, Mapping))
    categories = spec.get("categories")
    if isinstance(categories, list):
        for cat in categories:
            if isinstance(cat, Mapping) and isinstance(cat.get("items"), list):
                raw_items.extend(item for item in cat["items"] if isinstance(item, Mapping))
    return raw_items


def _extract_plan_items(spec: Mapping[str, Any], manifest: Mapping[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    raw_items = _iter_raw_items(spec, manifest)
    inactive_ids = {
        _opt_str(item, "id").lower()
        for item in raw_items
        if _is_inactive_status(item.get("status"), item_level=True) and _opt_str(item, "id")
    }
    touches: list[str] = []
    items_out: list[dict[str, Any]] = []
    seen_ids: set[tuple[str, str]] = set()
    for item in raw_items:
        if _is_inactive_status(item.get("status"), item_level=True):
            continue
        item_id = _opt_str(item, "id")
        if item_id and item_id.lower() in inactive_ids:
            continue
        item_title = _opt_str(item, "title", "name")
        item_files = _parse_item_touches(item.get("touches", []))
        touches.extend(item_files)
        explicit_ids = sorted(set(_extract_str_list(item, _EXPLICIT_ID_KEYS)))
        if not (item_id or item_title or explicit_ids or item_files):
            continue
        dedup_key = (item_id, item_title)
        if dedup_key in seen_ids and not explicit_ids:
            continue
        seen_ids.add(dedup_key)
        items_out.append({
            "id": item_id,
            "title": item_title,
            "touches": item_files,
            "explicit_ids": explicit_ids,
            "text": _collect_text(item, _ITEM_TEXT_KEYS),
        })
    return sorted(set(touches)), items_out


def _scan_plans_dir(wt_root: Path, branch: str | None) -> tuple[list[dict[str, Any]], set[str]]:
    plans_dir = wt_root / "_plans"
    if not plans_dir.is_dir() or plans_dir.is_symlink():
        return [], set()
    found: list[dict[str, Any]] = []
    inactive: set[str] = set()
    try:
        children = sorted(plans_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return [], set()
    for child in children:
        if not child.is_dir() or child.is_symlink():
            continue
        manifest = _read_json_in_worktree(child / "manifest.json", wt_root) or {}
        spec = _read_json_in_worktree(child / "spec.json", wt_root) or {}
        if not manifest and not spec:
            continue
        if _is_inactive_status(manifest.get("status")) or _is_inactive_status(spec.get("status")):
            inactive.add(child.name)
            continue
        status = (_opt_str(manifest, "status") or _opt_str(spec, "status") or "active").lower()
        item_touches, items = _extract_plan_items(spec, manifest)
        touches = sorted(
            set(item_touches)
            | set(_parse_item_touches(manifest.get("touches")))
            | set(_parse_item_touches(spec.get("touches")))
        )
        title = _opt_str(spec, "title") or _opt_str(manifest, "title") or child.name
        plan_ids = sorted(set(_extract_str_list(manifest, _EXPLICIT_ID_KEYS) + _extract_str_list(spec, _EXPLICIT_ID_KEYS)))
        plan_text = " ".join(p for p in (child.name, _collect_text(manifest, _PLAN_TEXT_KEYS), _collect_text(spec, _PLAN_TEXT_KEYS)) if p)
        found.append({
            "slug": child.name, "title": title, "status": status,
            "worktree": str(wt_root), "branch": branch, "plan_path": f"_plans/{child.name}",
            "touches": touches, "items": items, "explicit_ids": plan_ids,
            "plan_text": plan_text, "index_text": "", "source": "plans_dir",
        })
    return found, inactive


def discover_active_plans(target_root: Path) -> tuple[dict[str, Any], ...]:
    """Discover active plans across the current checkout, primary checkout, and sibling worktrees."""
    results: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for wt_root, branch in list_worktrees(target_root):
        wt_by_slug: dict[str, dict[str, Any]] = {}
        dir_entries, dir_inactive = _scan_plans_dir(wt_root, branch)
        wt_results: list[dict[str, Any]] = []
        for entry in dir_entries:
            wt_by_slug[entry["slug"]] = entry
            wt_results.append(entry)
        idx_entries, idx_inactive = _scan_plans_index(wt_root, branch, wt_by_slug, dir_inactive)
        wt_results.extend(idx_entries)
        for entry in wt_results:
            if entry["slug"] in idx_inactive:
                continue
            key = (entry["worktree"], entry["slug"])
            if key not in seen_keys:
                seen_keys.add(key)
                results.append(entry)
    return tuple(results)


def _has_structured_id(norm_issue_id: str, ids: Sequence[str]) -> bool:
    return bool(norm_issue_id and any(x.strip().lower() == norm_issue_id for x in ids))


def _item_matches_issue(item: Mapping[str, Any], norm_issue_id: str) -> bool:
    item_ids = _extract_str_list(item, ("id", "explicit_ids", *_EXPLICIT_ID_KEYS))
    return _has_structured_id(norm_issue_id, item_ids)


def _match_strength_and_note(item_covered: bool, plan_level_hit: bool, text_mentioned: bool) -> tuple[str, str]:
    if item_covered:
        return "explicit_item_reference", "planned_not_verified_fixed"
    if plan_level_hit:
        return "explicit_plan_reference", "planned_not_verified_fixed"
    if text_mentioned:
        return "text_mention_only", "mentioned_in_plan_text_requires_human_check"
    return "file_overlap_only", "related_plan_requires_human_check"


def match_issue_to_plans(
    likely_files: Sequence[str],
    issue_title: str,
    active_plans: Sequence[Mapping[str, Any]],
    *,
    cause_key: str = "",
    behavior_key: str = "",
    issue_id: str = "",
) -> tuple[dict[str, Any], ...]:
    """Return active plans that explicitly cover, mention in prose, or share files with an issue.

    `covers_issue=True` requires an explicit structured issue-ID declaration
    (plan, strict index `covers` column, or active item level — even without an
    item label). Free-text ID mentions stay `text_mention_only` and shared-file
    plans stay `file_overlap_only` (`covers_issue=False`) so exclusions or
    independent cause/behavior lists never suppress verified gaps.
    """
    _ = (issue_title, cause_key, behavior_key)
    file_set = set(_canon_paths([f for f in likely_files if isinstance(f, str) and f.strip()]))
    norm_issue_id = issue_id.strip().lower()
    if norm_issue_id == "unknown":
        norm_issue_id = ""
    id_re = re.compile(rf"(?i)(?<![a-z0-9_-]){re.escape(norm_issue_id)}(?![a-z0-9_-])") if norm_issue_id else None
    matches: list[dict[str, Any]] = []
    for plan in active_plans:
        if _is_inactive_status(plan.get("status")):
            continue
        plan_touches = set(_parse_item_touches(plan.get("touches", [])))
        plan_ids = _extract_str_list(plan, ("explicit_ids", *_EXPLICIT_ID_KEYS))
        plan_level_hit = _has_structured_id(norm_issue_id, plan_ids)
        item_covered = False
        covered_items: list[str] = []
        active_items: list[Mapping[str, Any]] = []
        for idx, item in enumerate(plan.get("items", [])):
            if not isinstance(item, Mapping) or _is_inactive_status(item.get("status"), item_level=True):
                continue
            active_items.append(item)
            plan_touches.update(_parse_item_touches(item.get("touches", [])))
            if _item_matches_issue(item, norm_issue_id):
                item_covered = True
                covered_items.append(_opt_str(item, "id", "title") or f"item[{idx}]")
        matched_files = sorted(file_set & plan_touches)
        covers_issue = bool(plan_level_hit or item_covered)
        text_mentioned = False
        if not covers_issue and id_re is not None:
            plan_text = _collect_text(plan, _PLAN_TEXT_KEYS)
            items_text = " ".join(_collect_text(it, _ITEM_TEXT_KEYS) for it in active_items)
            text_mentioned = bool(id_re.search(plan_text) or id_re.search(items_text))
        if covers_issue or text_mentioned or matched_files:
            strength, note = _match_strength_and_note(item_covered, plan_level_hit, text_mentioned)
            matches.append({
                "slug": str(plan.get("slug", "")), "title": str(plan.get("title", "")),
                "status": str(plan.get("status", "active")), "worktree": str(plan.get("worktree", "")),
                "branch": plan.get("branch"), "plan_path": str(plan.get("plan_path", "")),
                "matched_files": matched_files, "matched_items": sorted(set(covered_items)),
                "covers_issue": covers_issue, "match_strength": strength, "note": note,
            })
    return tuple(matches)


def write_handoff_private(payload: Mapping[str, Any], output_path: Path | str, target_root: Path | str) -> Path:
    """Write machine-readable handoff JSON strictly outside the target repo checkout."""
    out = Path(output_path).expanduser()
    real_target = os.path.realpath(str(target_root))
    target_git = rio._git_root_for(real_target)
    real_parent = os.path.realpath(str(out.parent))
    real_out = os.path.join(real_parent, out.name)
    real_resolved_out = os.path.realpath(str(out))
    for candidate in (real_out, real_resolved_out):
        if rpp.is_inside(candidate, real_target):
            raise ValueError(f"handoff_inside_target_checkout_refused: {out}")
        if target_git and target_git != os.path.sep and rpp.is_inside(candidate, target_git):
            raise ValueError(f"handoff_inside_target_git_root_refused: {out}")
    resolved_parent = Path(real_parent)
    resolved_out = Path(real_out)
    if resolved_out.is_symlink():
        raise ValueError(f"handoff_symlink_target_refused: {out}")
    resolved_parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".rr-handoff-", suffix=".tmp", dir=str(resolved_parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        os.replace(tmp_name, str(resolved_out))  # single-writer: private handoff # path-contained: verified outside target_root via realpath
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return resolved_out
