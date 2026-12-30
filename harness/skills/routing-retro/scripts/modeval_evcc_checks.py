#!/usr/bin/env python3
"""EVCC class-block and challenger validation helpers for pinned modeval scorecards.

Enforces closed-world rung validation (known models and valid effort levels),
strict consistency between unresolved_rungs, evcc_usd, n_graded, and active-row
core36 outcomes, mandatory vs_incumbent comparisons for resolved challengers,
and exact evcc_views parity.
"""
from __future__ import annotations

from typing import Any

from modeval_schema_allowlist import (
    ALLOWED_CLASS_SUBSET_KEYS,
    ALLOWED_EVCC_BLOCK_KEYS,
    ALLOWED_EVCC_ENTRY_KEYS,
    ALLOWED_VS_INCUMBENT_KEYS,
    BundleValidationError,
    check_allowed_keys,
    is_finite_num,
    is_int,
    is_nonempty_str,
)

CORE36_REQUIRED_CLASSES: tuple[str, ...] = (
    "mechanical", "standard_build", "agentic_build", "deep_reasoning", "linchpin",
)
WORKFLOW24_REQUIRED_CLASSES: tuple[str, ...] = ("linchpin", "planning", "hardening", "strategic")
VALID_EFFORT_LEVELS: frozenset[str] = frozenset({"low", "medium", "high", "xhigh", "max"})


def is_valid_interval95(value: Any) -> bool:
    """True when value is a 2-element ordered finite numeric interval."""
    return (
        isinstance(value, list)
        and len(value) == 2
        and is_finite_num(value[0])
        and is_finite_num(value[1])
        and value[0] <= value[1]
    )


def _is_prob(value: Any) -> bool:
    return is_finite_num(value) and 0.0 <= value <= 1.0


def _build_evcc_context(sc: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    row_by_rung: dict[tuple[str, str], dict[str, Any]] = {}
    known_models: set[tuple[str, str]] = set()
    for row in rows:
        prov, model, level = str(row["provider"]), str(row["model"]), str(row["level"])
        bare = model.split("@", 1)[0]
        known_models.add((prov, bare))
        known_models.add((prov, model))
        row_by_rung[(prov, f"{model}@{level}")] = row
        row_by_rung[(prov, f"{bare}@{level}")] = row
    deferred = sc.get("deferred_arms")
    deferred_keys = deferred.keys() if isinstance(deferred, dict) else (deferred if isinstance(deferred, list) else ())
    for item in deferred_keys:
        if isinstance(item, str) and ":" in item:
            d_prov, d_rest = item.split(":", 1)
            known_models.add((d_prov, d_rest.split("@", 1)[0]))
    tc = sc.get("task_catalog") or []
    core36_tasks = {
        str(t["task_id"]) for t in tc
        if isinstance(t, dict) and is_nonempty_str(t.get("task_id")) and t.get("split") != "workflow24"
    }
    return {"row_by_rung": row_by_rung, "known_models": known_models, "core36_tasks": core36_tasks}


def _validate_vs_incumbent(vi: Any, key: str, lid: str, inc_id: str, rel: str) -> None:
    if not isinstance(vi, dict):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry {lid!r} vs_incumbent must be an object")
    check_allowed_keys(vi, ALLOWED_VS_INCUMBENT_KEYS, f"{rel}.evcc_by_class[{key!r}][{lid!r}].vs_incumbent")
    bare_cls = key.split(":", 1)[-1]
    expected_pop = f"workflow24:{bare_cls}" if key.startswith("wf24:") else "core36_all"
    if vi.get("incumbent_id") != inc_id or vi.get("population") != expected_pop or vi.get("cost_basis") != "token_list_price":
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry {lid!r} vs_incumbent metadata mismatch")
    if not (is_int(vi.get("shared_priced_n")) and vi["shared_priced_n"] > 0):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry {lid!r} vs_incumbent missing shared_priced_n")
    if not (is_finite_num(vi.get("incumbent_evcc_usd")) and vi["incumbent_evcc_usd"] > 0) or not (
        is_finite_num(vi.get("challenger_evcc_usd")) and vi["challenger_evcc_usd"] >= 0
    ):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry {lid!r} vs_incumbent invalid EVCC cost")
    if not (_is_prob(vi.get("incumbent_pass_rate")) and _is_prob(vi.get("challenger_pass_rate"))):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry {lid!r} vs_incumbent invalid pass rate")
    if not is_valid_interval95(vi.get("pass_rate_delta_ci95")) or not (is_finite_num(vi.get("mde_pp")) and vi["mde_pp"] > 0):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry {lid!r} vs_incumbent missing uncertainty")
    cs = vi.get("class_subset")
    if not isinstance(cs, dict):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry {lid!r} vs_incumbent missing class_subset")
    check_allowed_keys(cs, ALLOWED_CLASS_SUBSET_KEYS, f"{rel}.evcc_by_class[{key!r}][{lid!r}].vs_incumbent.class_subset")
    if (
        cs.get("task_class") != bare_cls
        or not (is_int(cs.get("shared_priced_n")) and cs["shared_priced_n"] > 0)
        or not (_is_prob(cs.get("incumbent_pass_rate")) and _is_prob(cs.get("challenger_pass_rate")))
    ):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry {lid!r} vs_incumbent invalid class_subset")


def _validate_rung_syntax_and_models(
    rungs: list[str], prov: str, known_models: set[tuple[str, str]], label: str
) -> None:
    for rg in rungs:
        if "@" not in rg:
            raise BundleValidationError("incomplete_run", f"{label} malformed rung {rg!r}")
        model_name, effort = rg.rsplit("@", 1)
        if effort not in VALID_EFFORT_LEVELS or (prov, model_name) not in known_models:
            raise BundleValidationError("incomplete_run", f"{label} unknown/invented rung {rg!r}")


def _validate_evcc_rungs_and_resolution(
    entry: dict[str, Any], key: str, lid: str, prov: str, rel: str, *, expected_n: int, ctx: dict[str, Any]
) -> None:
    rungs: list[str] = entry["rungs"]
    unres: list[str] = entry["unresolved_rungs"]
    label = f"{rel}: class {key!r} entry {lid!r}"
    row_by_rung: dict[tuple[str, str], dict[str, Any]] = ctx["row_by_rung"]
    _validate_rung_syntax_and_models(rungs, prov, ctx["known_models"], label)
    if not set(unres).issubset(set(rungs)) or any((prov, rg) in row_by_rung for rg in unres):
        raise BundleValidationError("incomplete_run", f"{label} invalid unresolved_rungs {unres!r}")
    n_graded, evcc_usd = entry.get("n_graded"), entry.get("evcc_usd")
    if not is_int(n_graded) or n_graded < 0 or n_graded > expected_n:
        raise BundleValidationError("incomplete_run", f"{label} invalid n_graded {n_graded!r}")
    if not unres:
        if any((prov, rg) not in row_by_rung for rg in rungs) or n_graded != expected_n or not (
            is_finite_num(evcc_usd) and evcc_usd >= 0
        ):
            raise BundleValidationError("incomplete_run", f"{label} resolved entry has inconsistent metrics/rungs")
        return
    if evcc_usd is not None or n_graded >= expected_n:
        raise BundleValidationError("incomplete_run", f"{label} cannot claim unresolved_rungs with complete EVCC/n_graded")
    first_u = min(rungs.index(u) for u in unres)
    prefix = rungs[:first_u]
    if any((prov, rg) not in row_by_rung for rg in prefix):
        raise BundleValidationError("incomplete_run", f"{label} prefix rung missing from active rows")
    if not key.startswith(("wf24:", "wf24-overall:")) and ctx["core36_tasks"]:
        solved = {
            tid for rg in prefix
            for tid, res in (row_by_rung[(prov, rg)].get("core36_outcomes") or {}).items()
            if tid in ctx["core36_tasks"] and (res == 1 or res is True)
        }
        if n_graded != len(solved):
            raise BundleValidationError("incomplete_run", f"{label} n_graded={n_graded} != prefix solved {len(solved)}")


def _validate_evcc_entry(
    entry: Any, key: str, rel: str, *, inc_id: str, inc_resolved: bool, expected_n: int, ctx: dict[str, Any]
) -> tuple[str, str]:
    if not isinstance(entry, dict):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} contains non-object entry")
    check_allowed_keys(entry, ALLOWED_EVCC_ENTRY_KEYS, f"{rel}.evcc_by_class[{key!r}].entry")
    lid, prov = entry.get("ladder_id"), entry.get("provider")
    rungs, unres = entry.get("rungs"), entry.get("unresolved_rungs")
    if (
        not is_nonempty_str(lid)
        or not is_nonempty_str(prov)
        or not isinstance(rungs, list)
        or not rungs
        or not all(is_nonempty_str(r) for r in rungs)
        or not isinstance(unres, list)
        or not all(is_nonempty_str(r) for r in unres)
    ):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} entry missing ladder_id/provider/rungs/unresolved_rungs")
    _validate_evcc_rungs_and_resolution(entry, key, lid, prov, rel, expected_n=expected_n, ctx=ctx)
    vi = entry.get("vs_incumbent")
    if inc_resolved and not unres and lid != inc_id and vi is None:
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} resolved challenger {lid!r} missing vs_incumbent")
    if vi is not None:
        _validate_vs_incumbent(vi, key, lid, inc_id, rel)
    return lid, prov


def _expected_class_n(sc: dict[str, Any], key: str, block: dict[str, Any], rel: str) -> int:
    if key.startswith("wf24:"):
        pop_n = block.get("population_n")
        if not is_int(pop_n) or pop_n <= 0:
            raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} missing positive population_n")
        return pop_n
    raw_vn = sc.get("view_N")
    vn: dict[str, Any] = raw_vn if isinstance(raw_vn, dict) else {}
    if key.startswith("wf24-overall:"):
        return int(vn["workflow24"])
    return int(vn.get("core36", sc["core36_N"]))


def _validate_evcc_class_block(
    sc: dict[str, Any], evcc: dict[str, Any], key: str, rel: str, expected_providers: list[str], ctx: dict[str, Any]
) -> None:
    block = evcc.get(key)
    if not isinstance(block, dict):
        raise BundleValidationError("missing_class", f"{rel}: missing required class block {key!r}")
    check_allowed_keys(block, ALLOWED_EVCC_BLOCK_KEYS, f"{rel}.evcc_by_class[{key!r}]")
    inc_id, entries = block.get("incumbent_id"), block.get("entries")
    if not is_nonempty_str(inc_id) or not isinstance(entries, list) or not entries:
        raise BundleValidationError("missing_class", f"{rel}: required class {key!r} has empty or missing EVCC entries")
    inc_entry = next((e for e in entries if isinstance(e, dict) and e.get("ladder_id") == inc_id), None)
    if inc_entry is None or not isinstance(inc_entry.get("unresolved_rungs"), list):
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} missing valid incumbent {inc_id!r}")
    inc_resolved = len(inc_entry["unresolved_rungs"]) == 0
    expected_n = _expected_class_n(sc, key, block, rel)
    ladder_ids: set[str] = set()
    entry_providers: set[str] = set()
    for entry in entries:
        lid, prov = _validate_evcc_entry(
            entry, key, rel, inc_id=inc_id, inc_resolved=inc_resolved, expected_n=expected_n, ctx=ctx
        )
        if lid in ladder_ids:
            raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} duplicate ladder_id {lid!r}")
        ladder_ids.add(lid)
        entry_providers.add(prov)
    missing_provs = sorted(set(expected_providers) - entry_providers)
    if missing_provs:
        raise BundleValidationError("incomplete_run", f"{rel}: class {key!r} missing providers {missing_provs}")


def _required_evcc_keys(sc: dict[str, Any], rel: str, mode: str) -> list[str]:
    required_keys: list[str] = []
    if mode in ("combined", "core36"):
        if not is_int(sc.get("core36_N")) or sc["core36_N"] < 36:
            raise BundleValidationError("incomplete_run", f"{rel}: core36_N={sc.get('core36_N')!r} < 36")
        required_keys.extend(CORE36_REQUIRED_CLASSES)
    if mode in ("combined", "workflow24"):
        raw_vn = sc.get("view_N")
        wf24_n = raw_vn.get("workflow24") if isinstance(raw_vn, dict) else None
        if not is_int(wf24_n) or wf24_n < 23:
            raise BundleValidationError("incomplete_run", f"{rel}: view_N.workflow24={wf24_n!r} < 23")
        raw_classes = sc.get("classes")
        classes: list[Any] = raw_classes if isinstance(raw_classes, list) else []
        for cls in WORKFLOW24_REQUIRED_CLASSES:
            if cls not in classes:
                raise BundleValidationError("missing_class", f"{rel}: missing required Workflow-24 class {cls!r}")
            required_keys.append(f"wf24:{cls}")
    return required_keys


def _validate_evcc_views_parity(sc: dict[str, Any], evcc: dict[str, Any], rel: str) -> None:
    evcc_views = sc.get("evcc_views")
    if evcc_views is None:
        return
    if not isinstance(evcc_views, dict):
        raise BundleValidationError("incomplete_run", f"{rel}: evcc_views must be an object")
    if "combined" in evcc_views and evcc_views["combined"] != evcc:
        raise BundleValidationError("incomplete_run", f"{rel}: evcc_views.combined disagrees with evcc_by_class")
    for vk in ("core36", "workflow24"):
        sub = evcc_views.get(vk)
        if isinstance(sub, dict) and any(evcc.get(ck) != cblk for ck, cblk in sub.items()):
            raise BundleValidationError("incomplete_run", f"{rel}: evcc_views.{vk} disagrees with evcc_by_class")


def validate_scorecard_classes(
    sc: dict[str, Any], rel: str, mode: str, expected_providers: list[str], rows: list[dict[str, Any]]
) -> None:
    """Validate required and extra EVCC class blocks and evcc_views parity."""
    evcc = sc.get("evcc_by_class")
    if not isinstance(evcc, dict):
        raise BundleValidationError("missing_class", f"{rel}: evcc_by_class must be an object")
    ctx = _build_evcc_context(sc, rows)
    required_keys = _required_evcc_keys(sc, rel, mode)
    checked: set[str] = set()
    for key in required_keys:
        _validate_evcc_class_block(sc, evcc, key, rel, expected_providers, ctx)
        checked.add(key)
    for extra_key in sorted(str(k) for k in evcc if str(k) not in checked):
        _validate_evcc_class_block(sc, evcc, extra_key, rel, expected_providers, ctx)
    _validate_evcc_views_parity(sc, evcc, rel)
