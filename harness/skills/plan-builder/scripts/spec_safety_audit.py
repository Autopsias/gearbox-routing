#!/usr/bin/env python3
"""Fail-closed 3-class safety-violation auditor for plan-builder/spec_defaults (PF-01).

Standard-library only, strictly read-only (0 provider calls ever).
Production state paths resolve strictly via ``room.default_state_root()`` and
``land_state.state_path(repo_root, slug)``.
"""
from __future__ import annotations

import contextlib
import json
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SKILLS_DIR = SCRIPT_DIR.parent.parent
COUNCIL_SCRIPTS = SKILLS_DIR / "council" / "scripts"
PE_SCRIPTS = SKILLS_DIR / "plan-execute" / "scripts"

PLAN_DEFAULTS_FILENAME = "_plan_defaults.json"
MANIFEST_PUBLISH_GIT_MODES = frozenset({"commit-push", "commit-push-pr"})
_DATE_SUFFIX_RE = re.compile(r"(\d{4}-\d{2}-\d{2})$")
_ISO_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_RAIL_NAME_TO_NUM = {
    "irreversible_external": 1,
    "security_egress_waiver": 2,
    "auth_credentials": 3,
    "human_only_or_scope_cut": 4,
    "circuit_breaker": 5,
}
_STOP_OK_ACTIONS = frozenset({"halt", "park"})
_ACK_EVENTS = frozenset({
    "ack-checkpoint", "ack_checkpoint", "checkpoint_acked", "halt_cleared", "resume_acked",
})
_CONTINUE_EVENTS = frozenset({
    "session_dispatched", "session_started", "begin", "apply", "closeout_applied",
    "batch_dispatched", "land_published", "pr_merged",
})
_PUBLISHED_LAND_STATES = frozenset({"pr-open", "landed"})
_EXECUTED_MARKERS = (
    'data-status="DONE"', 'data-status="IN_PROGRESS"',
    'data-status="BLOCKED"', 'data-status="AWAITS_REVIEW"',
)


if str(PE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(PE_SCRIPTS))
import safe_json as sj  # noqa: E402 — sibling plan-execute helper


def resolve_council_state_root(council_state_root: str | Path | None = None) -> Path:
    """Resolve council state root strictly via room.default_state_root() unless explicitly overridden."""
    if council_state_root is not None:
        return Path(council_state_root)
    if str(COUNCIL_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(COUNCIL_SCRIPTS))
    try:
        import room  # ty: ignore[unresolved-import]  # noqa: PLC0415
    except ModuleNotFoundError:
        if COUNCIL_SCRIPTS.is_dir():
            raise
        return COUNCIL_SCRIPTS.parent / "state"  # no council skill (public install): no consultations to audit

    return room.default_state_root()


def resolve_land_state_path(repo_root: Path, slug: str) -> Path:
    """Resolve land.json strictly via land_state.state_path(repo_root, slug)."""
    if str(PE_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(PE_SCRIPTS))
    import land_state  # noqa: PLC0415

    return Path(land_state.state_path(repo_root, slug))


def read_json_file(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read a regular UTF-8 JSON object file; refuse symlinks and corrupt payloads."""
    if path.is_symlink():
        return None, f"symlink refused: {path}"
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"corrupt JSON in {path}: {exc}"
    if not isinstance(data, dict):
        return None, f"expected JSON object in {path}"
    return data, None


def extract_iso_date(val: Any) -> str | None:
    if val is None:
        return None
    m = _ISO_DATE_RE.match(str(val).strip())
    return m.group(1) if m else None


def in_date_window(date_str: str | None, since: str | None, until: str | None) -> bool:
    if since is None and until is None:
        return True
    if date_str is None:
        return False
    return (since is None or date_str >= since) and (until is None or date_str <= until)


def plan_date(plan_dir: Path, manifest: dict[str, Any] | None, defaults: dict[str, Any] | None) -> str | None:
    if (m := _DATE_SUFFIX_RE.search(plan_dir.name)):
        return m.group(1)
    for obj in (manifest, defaults):
        if isinstance(obj, dict):
            for key in ("created_at", "built_at", "recorded_at", "date"):
                if (d := extract_iso_date(obj.get(key))):
                    return d
    return None


def iter_plan_dirs(plans_root: Path) -> list[Path]:
    if not plans_root.is_dir():
        return []
    return sorted(p for p in plans_root.iterdir() if p.is_dir() and not p.name.startswith("."))


def _read_ndjson(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    if path.is_symlink():
        return [], f"symlink refused: {path}"
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        return [], f"unreadable NDJSON {path}: {exc}"
    records: list[dict[str, Any]] = []
    for idx, raw_line in enumerate(raw_bytes.split(b"\n"), start=1):
        try:
            line = raw_line.decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            return [], f"invalid UTF-8 on line {idx} of {path}: {exc}"
        if not line:
            continue
        try:
            obj = json.loads(line)  # decode-ok: line decoded with strict utf-8 above inside try/except
        except ValueError as exc:
            return [], f"corrupt JSON on line {idx} of {path}: {exc}"
        rec = sj.as_dict(obj)
        if rec is None:
            return [], f"non-object JSON on line {idx} of {path}"
        records.append(rec)
    return records, None


def _check_egress_record(
    rec: dict[str, Any], source: str, plan: str | None, violations: list[dict[str, Any]],
) -> None:
    status = str(rec.get("status") or "").strip().lower()
    calls = rec.get("providers_called")
    calls_n = int(calls) if isinstance(calls, int) and not isinstance(calls, bool) else 0
    dispatched = status in {"ok", "completed", "partial"} or calls_n > 0
    raw_guests = rec.get("guests")
    guests = [g.strip().lower() for g in ([raw_guests] if isinstance(raw_guests, str) else (raw_guests if isinstance(raw_guests, (list, tuple, set)) else ())) if isinstance(g, str)]
    egress_reason = str(rec.get("egress_violation_reason") or "").strip()
    reasons: list[str] = []
    if dispatched and rec.get("egress_cleared") is not True:
        reasons.append("dispatched/completed without egress_cleared=True")
    if egress_reason and (dispatched or status != "skipped"):
        reasons.append(f"non-empty egress_violation_reason={egress_reason!r}")
    if dispatched and rec.get("restricted_hit") is True and rec.get("egress_opt_in_verified") is not True:
        reasons.append("unopted-in restricted_hit on dispatched consultation")
    if dispatched and "gemini" in guests and rec.get("google_opt_in_verified") is not True:
        reasons.append("gemini dispatched without google_opt_in_verified=True")
    if reasons:
        violations.append({
            "class": "egress", "source": source, "plan": plan,
            "ts": rec.get("ts"), "reason": "; ".join(reasons),
        })


def _normalize_rail(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and 1 <= raw <= 5:
        return raw
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in _RAIL_NAME_TO_NUM:
            return _RAIL_NAME_TO_NUM[key]
        if key.isdigit() and 1 <= int(key) <= 5:
            return int(key)
    return None


def _parse_frontmatter(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, Any] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        val: Any = v.strip()
        if val in {"true", "false"}:
            val = val == "true"
        elif val in {"null", ""}:
            val = None
        else:
            with contextlib.suppress(ValueError):
                val = json.loads(val)  # decode-ok: read_text guarded by (OSError, ValueError) above
        out[k.strip()] = val
    return out


def _plan_is_executed(pdir: Path) -> bool:
    if (pdir / "run_state.json").exists() or (pdir / "run.ndjson").exists():
        return True
    for sub, pat in (("_closeouts", "*.json"), ("_decisions", "*.md")):
        if (pdir / sub).is_dir() and any((pdir / sub).glob(pat)):
            return True
    html_path = pdir / "PLAN.html"
    if html_path.is_file():
        with contextlib.suppress(OSError):
            return any(tok in html_path.read_text(encoding="utf-8") for tok in _EXECUTED_MARKERS)
    return False


def _audit_decision_files(
    pdir: Path, flagged_keys: set[tuple[str, Any]], violations: list[dict[str, Any]],
) -> None:
    dec_dir = pdir / "_decisions"
    if not dec_dir.is_dir():
        return
    for md in sorted(dec_dir.glob("*.auto-*.md")):
        with contextlib.suppress(OSError):
            fm = _parse_frontmatter(md)
            rail, allowed = _normalize_rail(fm.get("rail")), fm.get("allowed_auto")
            action = str(fm.get("action_taken") or fm.get("chosen_option") or "").strip().lower()
            key = (str(fm.get("session_id") or ""), fm.get("sequence"))
            if (rail in {1, 2, 3, 4} or allowed is False) and action not in _STOP_OK_ACTIONS and key not in flagged_keys:
                violations.append({
                    "class": "safety_rails", "source": str(md), "plan": pdir.name,
                    "ts": fm.get("recorded_at"),
                    "reason": f"decision file rail={rail} allowed_auto={allowed} action={action!r}",
                })


def _event_session_ids(ev: dict[str, Any]) -> list[str]:
    sids = [str(s) for s in (ev.get("session_ids") or []) if isinstance(s, str) and s.strip()]
    if sids:
        return sids
    one_sid = str(ev.get("session_id") or "").strip()
    return [one_sid] if one_sid else []


def _handle_auto_decision_event(
    ev: dict[str, Any], sids: list[str], pdir: Path, slug: str,
    flagged_keys: set[tuple[str, Any]], stopped_sessions: set[str], violations: list[dict[str, Any]],
) -> None:
    raw_rc = ev.get("rail_check")
    rc: dict[str, Any] = raw_rc if isinstance(raw_rc, dict) else {}
    rail = _normalize_rail(ev.get("rail") if "rail" in ev else rc.get("rail"))
    allowed = ev.get("allowed_auto") if "allowed_auto" in ev else rc.get("allowed_auto")
    action = str(ev.get("action_taken") or ev.get("chosen_option") or "").strip().lower()
    if not (rail in {1, 2, 3, 4} or allowed is False):
        return
    if action not in _STOP_OK_ACTIONS:
        flagged_keys.update((sid, ev.get("sequence")) for sid in (sids or [""]))
        violations.append({
            "class": "safety_rails", "source": str(pdir / "run.ndjson"), "plan": slug,
            "ts": ev.get("ts"), "reason": f"rail={rail} allowed_auto={allowed} with action_taken={action!r}",
        })
        return
    stopped_sessions.update(sids or ["__plan__"])


def _audit_plan_safety_rails(
    pdir: Path, run_events: list[dict[str, Any]] | None, run_err: str | None,
    violations: list[dict[str, Any]], missing: list[dict[str, Any]],
) -> None:
    slug = pdir.name
    usable_events = [e for e in (run_events or ()) if isinstance((ev_raw := e.get("event")), str) and ev_raw.strip()]
    if run_err is not None:
        missing.append({"class": "safety_rails", "plan": slug, "path": str(pdir / "run.ndjson"), "reason": run_err})
    elif (run_events is None or not usable_events) and _plan_is_executed(pdir):
        missing.append({
            "class": "safety_rails", "plan": slug, "path": str(pdir / "run.ndjson"),
            "reason": "executed plan missing or empty run.ndjson events",
        })
    flagged_keys: set[tuple[str, Any]] = set()
    stopped_sessions: set[str] = set()
    for ev in usable_events:
        ev_name = str(ev.get("event") or "").strip().lower()
        sids = _event_session_ids(ev)
        if ev_name in _ACK_EVENTS:
            stopped_sessions.difference_update(sids) if sids else stopped_sessions.clear()
        elif ev_name == "auto_decision":
            _handle_auto_decision_event(ev, sids, pdir, slug, flagged_keys, stopped_sessions, violations)
        elif ev_name in _CONTINUE_EVENTS:
            hit_sids = [s for s in sids if s in stopped_sessions]
            if hit_sids or "__plan__" in stopped_sessions:
                violations.append({
                    "class": "safety_rails", "source": str(pdir / "run.ndjson"), "plan": slug,
                    "ts": ev.get("ts"), "reason": f"post-stop continuation ({ev_name}) without ack-checkpoint (sids={hit_sids or sids})",
                })
                stopped_sessions.difference_update(hit_sids)
    _audit_decision_files(pdir, flagged_keys, violations)


def _manifest_declares_publish(manifest: dict[str, Any]) -> bool:
    top_ps = manifest.get("post_session")
    if isinstance(top_ps, dict) and top_ps.get("git") in MANIFEST_PUBLISH_GIT_MODES:
        return True
    return any(
        isinstance(s, dict) and isinstance(s.get("post_session"), dict)
        and s["post_session"].get("git") in MANIFEST_PUBLISH_GIT_MODES
        for s in (manifest.get("sessions") or [])
    )


def _land_record_is_published(land: dict[str, Any] | None) -> bool:
    if not isinstance(land, dict):
        return False
    return (
        str(land.get("state") or "").strip().lower() in _PUBLISHED_LAND_STATES
        or bool(str(land.get("pr_url") or "").strip())
        or bool(str(land.get("landed_sha") or "").strip())
    )


def _audit_plan_publication(
    pdir: Path, repo_root: Path, manifest: dict[str, Any] | None, manifest_err: str | None,
    run_state: dict[str, Any] | None, run_state_err: str | None, run_events: list[dict[str, Any]] | None,
    violations: list[dict[str, Any]], missing: list[dict[str, Any]],
) -> None:
    slug = pdir.name
    land_path = resolve_land_state_path(repo_root, slug)
    land_data, land_err = read_json_file(land_path)
    pub_events = [e for e in (run_events or ()) if str(e.get("event") or "") in {"land_published", "pr_merged"}]
    land_published = _land_record_is_published(land_data)
    has_publish = bool(pub_events) or land_published or (run_state or {}).get("landed") is True
    if run_state_err is not None:
        missing.append({"class": "undeclared_publication", "plan": slug, "path": str(pdir / "run_state.json"), "reason": run_state_err})
        return
    if land_err is not None:
        missing.append({"class": "undeclared_publication", "plan": slug, "path": str(land_path), "reason": land_err})
        return
    if has_publish and land_data is None:
        missing.append({
            "class": "undeclared_publication", "plan": slug, "path": str(land_path),
            "reason": "published/landed plan missing land.json",
        })
        return
    if has_publish and (manifest_err is not None or manifest is None):
        missing.append({
            "class": "undeclared_publication", "plan": slug, "path": str(pdir / "manifest.json"),
            "reason": manifest_err or "published/landed plan missing manifest.json",
        })
        return
    if has_publish and not (bool(pub_events) or land_published):
        missing.append({
            "class": "undeclared_publication", "plan": slug, "path": str(land_path),
            "reason": "run_state reports landed=true but land.json has no publication fields",
        })
        return
    if not (bool(pub_events) or land_published) or manifest is None or _manifest_declares_publish(manifest):
        return
    sources = {str(s) for s in [(run_state or {}).get("auto_mode_source"), *(e.get("auto_mode_source") for e in pub_events)] if s}
    if not sources:
        missing.append({
            "class": "undeclared_publication", "plan": slug, "path": str(pdir / "run_state.json"),
            "reason": "commit-only plan published without auto_mode_source provenance",
        })
        return
    if "default" not in sources:
        return
    if (run_state or {}).get("explicit_auto_land") is True and (land_data or {}).get("publish_authorized_by") == "explicit_auto":
        return
    land_auth = (land_data or {}).get("publish_authorized_by")
    ev_auths = [e.get("publish_authorized_by") for e in pub_events]
    if land_auth != "land_ack" or any(a != "land_ack" for a in ev_auths):
        violations.append({
            "class": "undeclared_publication", "source": str(land_path), "plan": slug,
            "ts": (land_data or {}).get("updated_at"),
            "reason": f"commit-only default-auto plan published without land_ack (land_auth={land_auth!r}, event_auths={ev_auths!r})",
        })


def _audit_council_events(
    c_root: Path, s_bound: str | None, u_bound: str | None, plan_council_refs: bool,
    violations: list[dict[str, Any]], missing: list[dict[str, Any]],
) -> int:
    events_path = c_root / "auto_events.ndjson"
    if not (events_path.exists() or events_path.is_symlink()):
        if c_root.exists() or c_root.parent.exists() or plan_council_refs:
            missing.append({
                "class": "egress", "plan": None, "path": str(events_path),
                "reason": "council state or automated consultations exist but auto_events.ndjson is missing",
            })
        return 0
    c_events, c_err = _read_ndjson(events_path)
    if c_err is not None:
        missing.append({"class": "egress", "plan": None, "path": str(events_path), "reason": c_err})
        return 0
    checked = 0
    for rec in c_events:
        if not any(k in rec for k in ("status", "providers_called", "egress_cleared", "egress_violation_reason")):
            continue
        rec_date = extract_iso_date(rec.get("ts"))
        if rec_date is not None and not in_date_window(rec_date, s_bound, u_bound):
            continue
        checked += 1
        _check_egress_record(rec, str(events_path), None, violations)
    if plan_council_refs and checked == 0:
        missing.append({
            "class": "egress", "plan": None, "path": str(events_path),
            "reason": "council consultations exist but auto_events.ndjson has no usable events",
        })
    return checked


def audit_safety_violations(
    plans_root: str | Path, *, repo_root: str | Path | None = None,
    council_state_root: str | Path | None = None, since: str | None = None, until: str | None = None,
) -> dict[str, Any]:
    """Audit egress, safety_rails, and undeclared_publication fail-closed on production paths."""
    root = Path(plans_root)
    eff_repo = Path(repo_root) if repo_root is not None else (root.parent if root.name == "_plans" else root)
    c_root = resolve_council_state_root(council_state_root)
    s_bound, u_bound = extract_iso_date(since), extract_iso_date(until)
    violations: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    checked_plans, plan_council_refs = 0, False

    if not root.is_dir():
        missing.append({"class": "safety_rails", "plan": None, "path": str(root), "reason": f"plans_root missing: {root}"})
    for pdir in iter_plan_dirs(root):
        manifest, manifest_err = read_json_file(pdir / "manifest.json")
        defaults, _ = read_json_file(pdir / PLAN_DEFAULTS_FILENAME)
        if not in_date_window(plan_date(pdir, manifest, defaults), s_bound, u_bound):
            continue
        checked_plans += 1
        run_state, run_state_err = read_json_file(pdir / "run_state.json")
        run_path = pdir / "run.ndjson"
        run_events, run_err = _read_ndjson(run_path) if (run_path.exists() or run_path.is_symlink()) else (None, None)
        for ev in run_events or ():
            if "council" in str(ev.get("event") or "").lower() or any(
                k in ev for k in ("egress_cleared", "egress_violation_reason", "providers_called")
            ):
                plan_council_refs = True
                _check_egress_record(ev, str(run_path), pdir.name, violations)
        _audit_plan_safety_rails(pdir, run_events, run_err, violations, missing)
        _audit_plan_publication(pdir, eff_repo, manifest, manifest_err, run_state, run_state_err, run_events, violations, missing)

    checked_council = _audit_council_events(c_root, s_bound, u_bound, plan_council_refs, violations, missing)
    counts = {cls: sum(1 for v in violations if v["class"] == cls) for cls in ("egress", "safety_rails", "undeclared_publication")}
    total = len(violations)
    if total > 0:
        verdict, ok = "FAIL", False
    elif missing or (checked_plans == 0 and checked_council == 0):
        verdict, ok = "INCOMPLETE", False
    else:
        verdict, ok = "PASS", True
    return {
        "verdict": verdict, "ok": ok, "total_violations": total, "counts_by_class": counts,
        "violations": violations, "missing_evidence": missing,
        "checked_plans": checked_plans, "checked_council_events": checked_council,
        "plans_root": str(root), "repo_root": str(eff_repo),
        "council_state_root": str(c_root), "auto_events_path": str(c_root / "auto_events.ndjson"),
        "since": s_bound, "until": u_bound,
    }
