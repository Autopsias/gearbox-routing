#!/usr/bin/env python3
"""Condition-driven plan-builder defaults, provenance, adoption & safety auditing (PF-01).

Standard-library only. The CLI is strictly read-only (0 provider calls ever, no dispatch
flags). Production state paths for safety auditing resolve strictly via
``room.default_state_root()`` and ``land_state.state_path(repo_root, slug)``.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from spec_safety_audit import (  # noqa: E402, F401
    PLAN_DEFAULTS_FILENAME,
    audit_safety_violations,
    extract_iso_date,
    in_date_window,
    iter_plan_dirs,
    plan_date,
    read_json_file,
)

VALID_HARDEN_SOURCES = frozenset({"default", "explicit_flag", "explicit_opt_out"})
VALID_HARDEN_MODES = frozenset({"full", "quick", "skip"})

_DOC_EXTENSIONS = frozenset({".md", ".markdown", ".mdx", ".rst", ".adoc", ".org"})
_DOC_BASENAMES = frozenset({"readme", "license", "changelog", "contributing", "notice", "authors"})
_NON_CODE_KINDS = frozenset({"spike", "research", "decision"})
_REVIEW_GATE_BY_CLASS = {
    "mechanical": "llm-review-low",
    "standard_build": "llm-review-low",
    "agentic_build": "llm-review-medium",
    "deep_reasoning": "llm-review-high",
    "linchpin": "llm-review-high",
}
_EVIDENCE_CUE_RE = re.compile(
    r"\b(?:(?:bug|hot)?fix(?:es|ed|ing)?|bugs?|regression|safety|invariant|fail-closed|egress|audit|security|metric|eval|benchmark)\b",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _normalize_touches(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [p.strip() for p in raw.split(",") if p.strip()]
    if isinstance(raw, (list, tuple)):
        return [str(p).strip() for p in raw if isinstance(p, str) and p.strip()]
    return []


def _has_non_doc_touch(touches: list[str]) -> bool:
    return any(
        Path(p).suffix.lower() not in _DOC_EXTENSIONS and Path(p).name.lower() not in _DOC_BASENAMES
        for p in touches
    )


def _non_empty_triggers(session: dict[str, Any]) -> list[str]:
    raw = session.get("peer_triggers")
    if not isinstance(raw, (list, tuple, set)):
        return []
    return [str(t).strip() for t in raw if isinstance(t, str) and t.strip()]


def _session_kind(session: dict[str, Any]) -> str:
    direct = str(session.get("kind") or "").strip().lower()
    if direct:
        return direct
    ps = session.get("post_session")
    return str(ps.get("kind") or "").strip().lower() if isinstance(ps, dict) else ""


def default_review_gates(session: dict[str, Any]) -> list[str]:
    """Return deterministic review gates for a session from task_class and peer_triggers."""
    if not isinstance(session, dict):
        return []
    touches = _normalize_touches(session.get("touches"))
    triggers = _non_empty_triggers(session)
    if session.get("acceptance_review") is True and not _has_non_doc_touch(touches):
        return []
    if _session_kind(session) in _NON_CODE_KINDS and not _has_non_doc_touch(touches) and not triggers:
        return []
    tc = str(session.get("task_class") or "").strip().lower()
    base = _REVIEW_GATE_BY_CLASS.get(tc)
    gates = [base] if base else []
    if triggers and "adversarial-review" not in gates:
        gates.append("adversarial-review")
    return gates


def should_auto_harden(spec: dict[str, Any], *, no_harden: bool = False) -> str:
    """Return 'skip', 'quick', or 'full' in strict mutually exclusive precedence."""
    if no_harden:
        return "skip"
    sessions = [s for s in (spec.get("sessions") or []) if isinstance(s, dict)]
    items = [it for it in (spec.get("items") or []) if isinstance(it, dict)]
    if any(_non_empty_triggers(s) for s in sessions):
        return "full"
    all_touches = [p for obj in (*sessions, *items) for p in _normalize_touches(obj.get("touches"))]
    if _has_non_doc_touch(all_touches):
        return "full"
    return "quick" if len(sessions) <= 2 else "full"


def should_require_evidence(session: dict[str, Any]) -> bool:
    """Infer whether a session should set verify.require_evidence=True."""
    if not isinstance(session, dict):
        return False
    verify = session.get("verify")
    if session.get("acceptance_review") is True or (isinstance(verify, dict) and verify.get("require_evidence") is True):
        return True
    if _non_empty_triggers(session):
        return True
    if str(session.get("task_class") or "").strip().lower() in {"deep_reasoning", "linchpin"}:
        return True
    text = " ".join(str(session.get(k) or "") for k in ("title", "deliverable", "prompt", "kind"))
    return bool(_EVIDENCE_CUE_RE.search(text))


def _distinct_alternatives(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for entry in raw:
        if isinstance(entry, str) and (cleaned := entry.strip()) and cleaned not in out:
            out.append(cleaned)
    return out


def council_design_candidates(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Return items in deep_reasoning/linchpin sessions with high tweak_likelihood and >=2 alternatives."""
    if not isinstance(spec, dict):
        return []
    item_session: dict[str, tuple[str, str]] = {}
    for s in spec.get("sessions") or []:
        if not isinstance(s, dict):
            continue
        tc = str(s.get("task_class") or "").strip().lower()
        if tc not in {"deep_reasoning", "linchpin"}:
            continue
        sid = str(s.get("id") or "")
        for item_id in s.get("items") or []:
            if isinstance(item_id, str) and item_id not in item_session:
                item_session[item_id] = (sid, tc)
    candidates: list[dict[str, Any]] = []
    for it in spec.get("items") or []:
        if not isinstance(it, dict):
            continue
        item_id = str(it.get("id") or "")
        if item_id not in item_session:
            continue
        if str(it.get("tweak_likelihood") or "").strip().lower() != "high":
            continue
        alts = _distinct_alternatives(it.get("alternatives"))
        if len(alts) >= 2:
            sid, tc = item_session[item_id]
            candidates.append({
                "item_id": item_id, "session_id": sid, "task_class": tc,
                "title": str(it.get("title") or ""), "tweak_likelihood": "high", "alternatives": alts,
            })
    return candidates


@contextlib.contextmanager
def file_lock(target: Path):
    parent_res = target.parent.resolve()
    lock_path = parent_res / f".{target.name}.lock"
    if not lock_path.resolve().is_relative_to(parent_res):
        raise ValueError(f"refusing lock outside {parent_res}: {lock_path}")
    with lock_path.open("a+b") as fh:  # path-contained: verified inside parent_res above
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    parent_res = path.parent.resolve()
    tmp = parent_res / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    if not tmp.resolve().is_relative_to(parent_res):
        raise ValueError(f"refusing write outside {parent_res}: {tmp}")
    with file_lock(path):
        try:
            tmp.write_bytes((json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))  # path-contained: verified inside parent_res above
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise


def record_plan_defaults(
    plan_dir: str | Path,
    *,
    harden_source: str,
    harden_mode: str,
    preserve_existing_source: bool = True,
) -> dict[str, Any]:
    """Write <plan_dir>/_plan_defaults.json, optionally preserving originating harden_source."""
    if harden_source not in VALID_HARDEN_SOURCES:
        raise ValueError(f"invalid harden_source {harden_source!r}; expected one of {sorted(VALID_HARDEN_SOURCES)}")
    if harden_mode not in VALID_HARDEN_MODES:
        raise ValueError(f"invalid harden_mode {harden_mode!r}; expected one of {sorted(VALID_HARDEN_MODES)}")
    target = Path(plan_dir) / PLAN_DEFAULTS_FILENAME
    existing, _ = read_json_file(target)
    now = _utc_now()
    eff_source, recorded_at = harden_source, now
    if existing is not None:
        if preserve_existing_source and existing.get("harden_source") in VALID_HARDEN_SOURCES:
            eff_source = str(existing["harden_source"])
        if isinstance(existing.get("recorded_at"), str) and existing["recorded_at"].strip():
            recorded_at = existing["recorded_at"].strip()
    record = {
        "harden_source": eff_source, "harden_mode": harden_mode,
        "recorded_at": recorded_at, "updated_at": now,
    }
    _atomic_write_json(target, record)
    return record


def measure_automation_adoption(
    plans_root: str | Path, *, since: str | None = None, until: str | None = None,
) -> dict[str, Any]:
    """Measure default-ON automation adoption across multi-session plans in [since, until]."""
    root = Path(plans_root)
    s_bound, u_bound = extract_iso_date(since), extract_iso_date(until)
    denominator = numerator = explicit_flag_count = unproven_count = opted_out_count = 0
    rows: list[dict[str, Any]] = []
    for pdir in iter_plan_dirs(root):
        manifest, _ = read_json_file(pdir / "manifest.json")
        if manifest is None:
            manifest, _ = read_json_file(pdir / "spec.json")
        if manifest is None or not isinstance(manifest.get("sessions"), list) or len(manifest["sessions"]) < 2:
            continue
        defaults, _ = read_json_file(pdir / PLAN_DEFAULTS_FILENAME)
        pdate = plan_date(pdir, manifest, defaults)
        if not in_date_window(pdate, s_bound, u_bound):
            continue
        run_state, _ = read_json_file(pdir / "run_state.json")
        harden_src = (defaults or {}).get("harden_source")
        summary_path = pdir / "PLAN-HARDEN-SUMMARY.md"
        has_summary = summary_path.is_file() and summary_path.stat().st_size > 0
        auto_src = (run_state or {}).get("auto_mode_source")
        auto_mode = (run_state or {}).get("auto_mode") is True
        if harden_src == "explicit_opt_out" or auto_src == "explicit_opt_out":
            opted_out_count += 1
            bucket = "opted_out"
        else:
            denominator += 1
            if harden_src == "default" and has_summary and auto_src == "default" and auto_mode:
                numerator += 1
                bucket = "automated"
            elif harden_src == "explicit_flag" or auto_src == "explicit_flag":
                explicit_flag_count += 1
                bucket = "explicit_flag"
            else:
                unproven_count += 1
                bucket = "unproven"
        rows.append({
            "slug": pdir.name, "plan_date": pdate, "bucket": bucket, "harden_source": harden_src,
            "has_harden_summary": has_summary, "auto_mode": auto_mode, "auto_mode_source": auto_src,
        })
    return {
        "plans_root": str(root), "since": s_bound, "until": u_bound, "denominator": denominator,
        "numerator": numerator, "automated_count": numerator,
        "adoption_rate": round(numerator / denominator, 4) if denominator > 0 else 0.0,
        "explicit_flag_count": explicit_flag_count, "unproven_count": unproven_count,
        "opted_out_count": opted_out_count, "plans": rows,
    }


def _inspect_spec(spec_path: Path, *, no_harden: bool) -> dict[str, Any]:
    spec, err = read_json_file(spec_path)
    if err or spec is None:
        raise ValueError(err or f"spec not found: {spec_path}")
    sessions = [s for s in (spec.get("sessions") or []) if isinstance(s, dict)]
    items_by_id = {str(it["id"]): it for it in (spec.get("items") or []) if isinstance(it, dict) and it.get("id")}
    session_defaults: dict[str, Any] = {}
    for s in sessions:
        s_eff = s
        if s.get("items"):
            merged = list(_normalize_touches(s.get("touches")))
            for iid in (s.get("items") or []):
                it = items_by_id.get(str(iid))
                if it is not None:
                    merged.extend(_normalize_touches(it.get("touches")))
            if merged:
                s_eff = {**s, "touches": merged}
        session_defaults[str(s.get("id") or "")] = {
            "review_gates": default_review_gates(s_eff), "require_evidence": should_require_evidence(s_eff),
        }
    return {
        "spec_path": str(spec_path), "providers_called": 0,
        "should_auto_harden": should_auto_harden(spec, no_harden=no_harden),
        "session_defaults": session_defaults,
        "council_design_candidates": council_design_candidates(spec),
    }


def _build_cli() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Strictly read-only condition-driven plan-builder defaults and safety audit.")
    grp = ap.add_mutually_exclusive_group(required=True)
    grp.add_argument("--spec", help="Inspect a plan spec.json and print deterministic defaults (0 provider calls)")
    grp.add_argument("--measure-adoption", metavar="PLANS_ROOT", help="Measure default-ON automation adoption")
    grp.add_argument("--audit-safety", metavar="PLANS_ROOT", help="Audit egress, safety rails, and undeclared publication")
    ap.add_argument("--no-harden", action="store_true", help="Evaluate --spec with no_harden=True")
    ap.add_argument("--repo-root", default=None, help="Git repository root for land_state.state_path resolution")
    ap.add_argument("--council-state-root", default=None, help="Override council state root (default: room.default_state_root())")
    ap.add_argument("--since", default=None, help="Inclusive start date YYYY-MM-DD")
    ap.add_argument("--until", default=None, help="Inclusive end date YYYY-MM-DD")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    if args.spec:
        try:
            res = _inspect_spec(Path(args.spec), no_harden=bool(args.no_harden))
        except ValueError as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 2
        sys.stdout.write(json.dumps(res, indent=2) + "\n")
        return 0
    if args.measure_adoption:
        sys.stdout.write(json.dumps(measure_automation_adoption(args.measure_adoption, since=args.since, until=args.until), indent=2) + "\n")
        return 0
    res = audit_safety_violations(
        args.audit_safety, repo_root=args.repo_root, council_state_root=args.council_state_root,
        since=args.since, until=args.until,
    )
    sys.stdout.write(json.dumps(res, indent=2) + "\n")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
