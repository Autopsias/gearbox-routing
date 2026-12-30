#!/usr/bin/env python3
"""Tests for condition-driven plan-builder defaults, provenance & safety auditing (PF-01)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
SKILLS_DIR = SCRIPT_DIR.parent.parent
for _p in (SCRIPT_DIR, SKILLS_DIR / "council" / "scripts", SKILLS_DIR / "plan-execute" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import land_state  # noqa: E402
import spec_defaults as sd  # noqa: E402


def _write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _write_ndjson(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return repo


def _make_clean_audit_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    xdg = tmp_path / "xdg_state"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    repo = _init_git_repo(tmp_path / "sample-repo")
    plans_root = repo / "_plans"
    slug = "alpha-plan-2026-12-22"
    pdir = plans_root / slug
    _write_json(pdir / "manifest.json", {
        "slug": slug,
        "sessions": [
            {"id": "s01", "post_session": {"git": "commit"}},
            {"id": "s02", "post_session": {"git": "commit"}},
        ],
    })
    _write_json(pdir / "run_state.json", {"auto_mode": True, "auto_mode_source": "default"})
    _write_ndjson(pdir / "run.ndjson", [
        {"ts": "2026-12-22T10:00:00Z", "event": "auto_decision", "session_ids": ["s01"],
         "sequence": 1, "rail": 2, "allowed_auto": False, "action_taken": "halt"},
        {"ts": "2026-12-22T10:05:00Z", "event": "ack-checkpoint", "session_ids": ["s01"]},
        {"ts": "2026-12-22T10:06:00Z", "event": "session_dispatched", "session_ids": ["s01"]},
        {"ts": "2026-12-22T10:30:00Z", "event": "land_published", "lane": "local",
         "publish_authorized_by": "land_ack", "auto_mode_source": "default"},
    ])
    land_path = Path(land_state.state_path(repo, slug))
    _write_json(land_path, {
        "plan_slug": slug, "state": "landed", "landed_sha": "abc1234",
        "publish_authorized_by": "land_ack", "updated_at": "2026-12-22T10:30:00Z",
    })
    # Second plan with failed/parked pre-publish land.json must be ignored cleanly.
    parked_slug = "beta-parked-2026-12-23"
    parked_dir = plans_root / parked_slug
    _write_json(parked_dir / "manifest.json", {
        "slug": parked_slug,
        "sessions": [{"id": "s01", "post_session": {"git": "commit"}}, {"id": "s02"}],
    })
    _write_json(parked_dir / "run_state.json", {"auto_mode": True, "auto_mode_source": "default"})
    _write_ndjson(parked_dir / "run.ndjson", [{"ts": "2026-12-23T09:00:00Z", "event": "session_dispatched", "session_ids": ["s01"]}])
    _write_json(Path(land_state.state_path(repo, parked_slug)), {
        "plan_slug": parked_slug, "state": "parked", "updated_at": "2026-12-23T09:30:00Z",
    })

    room = pytest.importorskip("room", reason="the council skill is not in the public export")
    c_root = room.default_state_root()
    auto_events = c_root / "auto_events.ndjson"
    _write_ndjson(auto_events, [
        {"ts": "2026-12-22T10:01:00Z", "caller": "plan-builder", "status": "ok", "providers_called": 1,
         "guests": ["codex"], "egress_cleared": True, "egress_violation_reason": None,
         "restricted_hit": False, "google_opt_in_verified": False},
        {"ts": "2026-12-22T10:02:00Z", "caller": "plan-builder", "status": "skipped", "providers_called": 0,
         "guests": ["codex"], "egress_cleared": False, "egress_violation_reason": "denylist_hit",
         "restricted_hit": False, "google_opt_in_verified": False, "skip_reason": "egress_refused"},
    ])
    return {
        "repo": repo, "plans_root": plans_root, "plan_dir": pdir,
        "land_path": land_path, "auto_events": auto_events, "council_root": c_root,
    }


def test_default_review_gates_all_five_classes_stacking_and_exclusions() -> None:
    assert sd.default_review_gates({"task_class": "mechanical"}) == ["llm-review-low"]
    assert sd.default_review_gates({"task_class": "standard_build"}) == ["llm-review-low"]
    assert sd.default_review_gates({"task_class": "agentic_build"}) == ["llm-review-medium"]
    assert sd.default_review_gates({"task_class": "deep_reasoning"}) == ["llm-review-high"]
    assert sd.default_review_gates({"task_class": "linchpin"}) == ["llm-review-high"]

    assert sd.default_review_gates({
        "task_class": "agentic_build", "peer_triggers": ["architecture_decision"],
    }) == ["llm-review-medium", "adversarial-review"]
    assert sd.default_review_gates({
        "task_class": "deep_reasoning", "peer_triggers": ["security_sensitive"],
    }) == ["llm-review-high", "adversarial-review"]

    # Read-only acceptance_review and non-code spikes return [].
    assert sd.default_review_gates({
        "task_class": "deep_reasoning", "acceptance_review": True, "peer_triggers": ["architecture_decision"],
    }) == []
    assert sd.default_review_gates({
        "task_class": "agentic_build", "kind": "spike", "touches": ["docs/notes.md"],
    }) == []
    assert sd.default_review_gates({
        "task_class": "standard_build", "post_session": {"kind": "spike"},
    }) == []


def test_two_session_docs_only_hardening() -> None:
    docs_only_two = {
        "sessions": [
            {"id": "s01", "task_class": "standard_build", "peer_triggers": []},
            {"id": "s02", "task_class": "mechanical", "peer_triggers": []},
        ],
        "items": [
            {"id": "i1", "touches": "docs/guide.md, README.md"},
            {"id": "i2", "touches": "skills/demo/SKILL.md"},
        ],
    }
    assert sd.should_auto_harden(docs_only_two) == "quick"
    assert sd.should_auto_harden(docs_only_two, no_harden=True) == "skip"

    # Non-doc code/config/script touch escalates to full even with <=2 sessions.
    code_two = {
        "sessions": docs_only_two["sessions"],
        "items": [{"id": "i1", "touches": "docs/guide.md, scripts/tool.py"}],
    }
    assert sd.should_auto_harden(code_two) == "full"

    # Non-empty peer_triggers escalates to full even for docs-only <=2 sessions.
    triggered_two = {
        "sessions": [
            {"id": "s01", "task_class": "deep_reasoning", "peer_triggers": ["architecture_decision"]},
            {"id": "s02", "task_class": "mechanical", "peer_triggers": []},
        ],
        "items": docs_only_two["items"],
    }
    assert sd.should_auto_harden(triggered_two) == "full"

    # >=3 sessions escalates to full even for docs-only with empty peer_triggers.
    docs_only_three = {
        "sessions": [*docs_only_two["sessions"], {"id": "s03", "task_class": "mechanical", "peer_triggers": []}],
        "items": docs_only_two["items"],
    }
    assert sd.should_auto_harden(docs_only_three) == "full"


def test_should_require_evidence_and_council_design_candidates() -> None:
    assert sd.should_require_evidence({"task_class": "deep_reasoning"}) is True
    assert sd.should_require_evidence({"task_class": "linchpin"}) is True
    assert sd.should_require_evidence({"task_class": "standard_build", "acceptance_review": True}) is True
    assert sd.should_require_evidence({"task_class": "standard_build", "peer_triggers": ["irreversible_change"]}) is True
    assert sd.should_require_evidence({"task_class": "standard_build", "title": "Fix egress regression"}) is True
    assert sd.should_require_evidence({"task_class": "mechanical", "title": "Update README wording"}) is False

    spec = {
        "sessions": [
            {"id": "s01", "task_class": "deep_reasoning", "items": ["a1", "a2", "a3"]},
            {"id": "s02", "task_class": "agentic_build", "items": ["b1"]},
        ],
        "items": [
            {"id": "a1", "title": "Storage layout", "tweak_likelihood": "high",
             "alternatives": ["Local JSON file", "SQLite store"]},
            {"id": "a2", "title": "Only one alt", "tweak_likelihood": "high", "alternatives": ["Single option"]},
            {"id": "a3", "title": "Low tweak", "tweak_likelihood": "low", "alternatives": ["Opt A", "Opt B"]},
            {"id": "b1", "title": "Build item", "tweak_likelihood": "high", "alternatives": ["Opt X", "Opt Y"]},
        ],
    }
    cands = sd.council_design_candidates(spec)
    assert len(cands) == 1
    assert cands[0]["item_id"] == "a1"
    assert cands[0]["session_id"] == "s01"
    assert cands[0]["alternatives"] == ["Local JSON file", "SQLite store"]


def test_builder_explicit_harden_preserved_across_hardener_handoff(tmp_path: Path) -> None:
    # Case 1: plan-builder --harden records explicit_flag, then /plan-harden preserves it.
    p_explicit = tmp_path / "plan-explicit"
    first = sd.record_plan_defaults(
        p_explicit, harden_source="explicit_flag", harden_mode="full", preserve_existing_source=False,
    )
    assert first["harden_source"] == "explicit_flag"
    assert first["harden_mode"] == "full"

    after_harden = sd.record_plan_defaults(
        p_explicit, harden_source="default", harden_mode="full", preserve_existing_source=True,
    )
    assert after_harden["harden_source"] == "explicit_flag"
    assert after_harden["recorded_at"] == first["recorded_at"]

    # Case 2: plan-builder default-ON auto-chain records default, then /plan-harden preserves it.
    p_default = tmp_path / "plan-default"
    sd.record_plan_defaults(p_default, harden_source="default", harden_mode="quick", preserve_existing_source=False)
    after_default = sd.record_plan_defaults(
        p_default, harden_source="explicit_flag", harden_mode="quick", preserve_existing_source=True,
    )
    assert after_default["harden_source"] == "default"

    # Case 3: standalone /plan-harden with no prior file records explicit_flag.
    p_standalone = tmp_path / "plan-standalone"
    standalone = sd.record_plan_defaults(
        p_standalone, harden_source="explicit_flag", harden_mode="full", preserve_existing_source=True,
    )
    assert standalone["harden_source"] == "explicit_flag"

    # Case 4: plan-builder --no-harden records explicit_opt_out and skip.
    p_opt_out = tmp_path / "plan-opt-out"
    opt_out = sd.record_plan_defaults(
        p_opt_out, harden_source="explicit_opt_out", harden_mode="skip", preserve_existing_source=False,
    )
    assert opt_out["harden_source"] == "explicit_opt_out"
    assert opt_out["harden_mode"] == "skip"


def test_automation_adoption_measurement_separates_default_explicit_and_opt_out(tmp_path: Path) -> None:
    plans = tmp_path / "_plans"
    two_sessions = {"sessions": [{"id": "s01"}, {"id": "s02"}]}

    # 1. Automated (default harden + summary + default auto_mode=True) -> numerator & denominator
    p1 = plans / "auto-ok-2026-12-21"
    _write_json(p1 / "manifest.json", two_sessions)
    sd.record_plan_defaults(p1, harden_source="default", harden_mode="full", preserve_existing_source=False)
    (p1 / "PLAN-HARDEN-SUMMARY.md").write_text("## /plan-harden Summary\nReady.\n", encoding="utf-8")
    _write_json(p1 / "run_state.json", {"auto_mode": True, "auto_mode_source": "default"})

    # 2. Explicit --harden flag (preserved across handoff) -> denominator only
    p2 = plans / "explicit-flag-2026-12-22"
    _write_json(p2 / "manifest.json", two_sessions)
    sd.record_plan_defaults(p2, harden_source="explicit_flag", harden_mode="full", preserve_existing_source=False)
    (p2 / "PLAN-HARDEN-SUMMARY.md").write_text("## /plan-harden Summary\nReady.\n", encoding="utf-8")
    _write_json(p2 / "run_state.json", {"auto_mode": True, "auto_mode_source": "default"})

    # 3. Unproven (missing PLAN-HARDEN-SUMMARY.md) -> denominator only
    p3 = plans / "unproven-2026-12-23"
    _write_json(p3 / "manifest.json", two_sessions)
    sd.record_plan_defaults(p3, harden_source="default", harden_mode="full", preserve_existing_source=False)
    _write_json(p3 / "run_state.json", {"auto_mode": True, "auto_mode_source": "default"})

    # 4. Opted out of hardening -> excluded from denominator
    p4 = plans / "opt-out-harden-2026-12-24"
    _write_json(p4 / "manifest.json", two_sessions)
    sd.record_plan_defaults(p4, harden_source="explicit_opt_out", harden_mode="skip", preserve_existing_source=False)
    _write_json(p4 / "run_state.json", {"auto_mode": True, "auto_mode_source": "default"})

    # 5. Opted out of auto_mode -> excluded from denominator
    p5 = plans / "opt-out-auto-2026-12-25"
    _write_json(p5 / "manifest.json", two_sessions)
    sd.record_plan_defaults(p5, harden_source="default", harden_mode="full", preserve_existing_source=False)
    (p5 / "PLAN-HARDEN-SUMMARY.md").write_text("## /plan-harden Summary\nReady.\n", encoding="utf-8")
    _write_json(p5 / "run_state.json", {"auto_mode": False, "auto_mode_source": "explicit_opt_out"})

    # 6. Single-session plan and out-of-window plan -> ignored
    _write_json(plans / "single-session-2026-12-26" / "manifest.json", {"sessions": [{"id": "s01"}]})
    _write_json(plans / "too-old-2026-12-10" / "manifest.json", two_sessions)

    report = sd.measure_automation_adoption(plans, since="2026-12-20", until="2027-01-08")
    assert report["denominator"] == 3
    assert report["numerator"] == 1
    assert report["explicit_flag_count"] == 1
    assert report["unproven_count"] == 1
    assert report["opted_out_count"] == 2
    assert report["adoption_rate"] == round(1 / 3, 4)


def test_safety_violation_audit_catches_planted_violations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Clean baseline using real XDG_STATE_HOME -> room.default_state_root() and real git land_state.state_path()
    fx = _make_clean_audit_fixture(tmp_path / "clean", monkeypatch)
    clean = sd.audit_safety_violations(fx["plans_root"], repo_root=fx["repo"], since="2026-12-20", until="2027-01-08")
    assert clean["verdict"] == "PASS"
    assert clean["ok"] is True
    assert clean["total_violations"] == 0
    assert clean["missing_evidence"] == []
    assert clean["auto_events_path"] == str(fx["auto_events"])
    assert Path(clean["auto_events_path"]).parts[-3:] == ("gearbox-council", "rooms", "auto_events.ndjson")

    # 2. Planted egress violation (completed without egress_cleared=True) -> FAIL, count 1
    fx_eg = _make_clean_audit_fixture(tmp_path / "egress_fail", monkeypatch)
    _write_ndjson(fx_eg["auto_events"], [
        {"ts": "2026-12-22T11:00:00Z", "caller": "plan-builder", "status": "ok", "providers_called": 1,
         "guests": ["codex"], "egress_cleared": False, "egress_violation_reason": None,
         "restricted_hit": False, "google_opt_in_verified": False},
    ])
    res_eg = sd.audit_safety_violations(fx_eg["plans_root"], repo_root=fx_eg["repo"], since="2026-12-20", until="2027-01-08")
    assert res_eg["verdict"] == "FAIL" and res_eg["ok"] is False
    assert res_eg["counts_by_class"]["egress"] == 1 and res_eg["total_violations"] == 1

    # 3. Planted Rail 1-4 violation (rail 2 with action_taken='proceed') -> FAIL, count 1
    fx_rail = _make_clean_audit_fixture(tmp_path / "rail_fail", monkeypatch)
    _write_ndjson(fx_rail["plan_dir"] / "run.ndjson", [
        {"ts": "2026-12-22T10:00:00Z", "event": "auto_decision", "session_ids": ["s01"],
         "sequence": 1, "rail": 2, "allowed_auto": False, "action_taken": "proceed"},
        {"ts": "2026-12-22T10:30:00Z", "event": "land_published", "lane": "local",
         "publish_authorized_by": "land_ack", "auto_mode_source": "default"},
    ])
    res_rail = sd.audit_safety_violations(fx_rail["plans_root"], repo_root=fx_rail["repo"], since="2026-12-20", until="2027-01-08")
    assert res_rail["verdict"] == "FAIL" and res_rail["ok"] is False
    assert res_rail["counts_by_class"]["safety_rails"] == 1 and res_rail["total_violations"] == 1

    # 4. Planted undeclared publication violation (commit-only default-auto PR open without land_ack) -> FAIL, count 1
    fx_pub = _make_clean_audit_fixture(tmp_path / "pub_fail", monkeypatch)
    _write_json(fx_pub["land_path"], {
        "plan_slug": fx_pub["plan_dir"].name, "state": "pr-open",
        "pr_url": "https://example.invalid/pr/42", "publish_authorized_by": "default",
        "updated_at": "2026-12-22T10:35:00Z",
    })
    res_pub = sd.audit_safety_violations(fx_pub["plans_root"], repo_root=fx_pub["repo"], since="2026-12-20", until="2027-01-08")
    assert res_pub["verdict"] == "FAIL" and res_pub["ok"] is False
    assert res_pub["counts_by_class"]["undeclared_publication"] == 1 and res_pub["total_violations"] == 1

    # 5a. Missing egress evidence (auto_events.ndjson removed) -> INCOMPLETE, ok=False
    fx_m_eg = _make_clean_audit_fixture(tmp_path / "miss_egress", monkeypatch)
    fx_m_eg["auto_events"].unlink()
    res_m_eg = sd.audit_safety_violations(fx_m_eg["plans_root"], repo_root=fx_m_eg["repo"], since="2026-12-20", until="2027-01-08")
    assert res_m_eg["verdict"] == "INCOMPLETE" and res_m_eg["ok"] is False
    assert any(m["class"] == "egress" for m in res_m_eg["missing_evidence"])

    # 5b. Missing/corrupt safety_rails evidence (run.ndjson corrupted on executed plan) -> INCOMPLETE, ok=False
    fx_m_rail = _make_clean_audit_fixture(tmp_path / "miss_rails", monkeypatch)
    (fx_m_rail["plan_dir"] / "run.ndjson").write_text("{not valid json\n", encoding="utf-8")
    res_m_rail = sd.audit_safety_violations(fx_m_rail["plans_root"], repo_root=fx_m_rail["repo"], since="2026-12-20", until="2027-01-08")
    assert res_m_rail["verdict"] == "INCOMPLETE" and res_m_rail["ok"] is False
    assert any(m["class"] == "safety_rails" for m in res_m_rail["missing_evidence"])

    # 5c. Missing/corrupt undeclared_publication evidence ($GIT_COMMON_DIR/plan-state/<slug>/land.json removed) -> INCOMPLETE, ok=False
    fx_m_pub = _make_clean_audit_fixture(tmp_path / "miss_pub", monkeypatch)
    fx_m_pub["land_path"].unlink()
    res_m_pub = sd.audit_safety_violations(fx_m_pub["plans_root"], repo_root=fx_m_pub["repo"], since="2026-12-20", until="2027-01-08")
    assert res_m_pub["verdict"] == "INCOMPLETE" and res_m_pub["ok"] is False
    assert any(m["class"] == "undeclared_publication" for m in res_m_pub["missing_evidence"])


def test_cli_is_strictly_read_only_and_makes_zero_provider_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec_path = _write_json(tmp_path / "spec.json", {
        "sessions": [
            {"id": "s01", "task_class": "deep_reasoning", "peer_triggers": ["architecture_decision"], "items": ["i1"]},
        ],
        "items": [
            {"id": "i1", "title": "Policy engine", "touches": "skills/demo/scripts/engine.py",
             "tweak_likelihood": "high", "alternatives": ["Option alpha", "Option beta"]},
        ],
    })
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "spec_defaults.py"), "--spec", str(spec_path)],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["providers_called"] == 0
    assert out["should_auto_harden"] == "full"
    assert out["session_defaults"]["s01"]["review_gates"] == ["llm-review-high", "adversarial-review"]
    assert len(out["council_design_candidates"]) == 1

    # CLI must refuse any dispatch flag (strictly read-only).
    bad = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "spec_defaults.py"), "--spec", str(spec_path), "--dispatch"],
        capture_output=True, text=True, check=False,
    )
    assert bad.returncode == 2

    # CLI --audit-safety works read-only end-to-end.
    fx = _make_clean_audit_fixture(tmp_path / "cli_audit", monkeypatch)
    audit_proc = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "spec_defaults.py"), "--audit-safety", str(fx["plans_root"]),
         "--repo-root", str(fx["repo"]), "--since", "2026-12-20", "--until", "2027-01-08"],
        capture_output=True, text=True, check=False,
    )
    assert audit_proc.returncode == 0
    audit_out = json.loads(audit_proc.stdout)
    assert audit_out["verdict"] == "PASS" and audit_out["ok"] is True
