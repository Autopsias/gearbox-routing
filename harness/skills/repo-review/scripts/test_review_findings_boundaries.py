#!/usr/bin/env python3
"""test_review_findings_boundaries.py — regression tests for structured boundary invariants."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _review_findings_fixture as fx  # noqa: E402
import review_findings as rf  # noqa: E402
import review_findings_checks as rfchk  # noqa: E402
import review_findings_validate as rfv  # noqa: E402
import review_findings_verifiers as rfver  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_evidence_checks_accept_ordinary_prose_and_reject_chained_invented_commands() -> None:
    packet_checks = [
        {"name": "Unit-A", "command": "pytest tests/TestA.py", "status": "passed"},
        {"name": "slow-e2e", "command": "pytest tests/e2e", "status": "skipped"},
    ]
    executed = rfchk.build_executed_check_index(packet_checks)
    all_checks = rfchk.build_all_packet_check_index(packet_checks)

    accepted = [
        "Ran pytest tests/TestA.py successfully.",
        "Ran pytest tests/TestA.py quietly.",
        "Ran pytest tests/TestA.py passing.",
        "Ran pytest tests/TestA.py confirmed the bug.",
        "Ran pytest tests/TestA.py fails.",
        "Ran pytest tests/TestA.py today.",
        "Ran pytest tests/TestA.py again.",
        "Ran pytest tests/TestA.py in isolation.",
        "Ran pytest tests/TestA.py with no failures.",
        "Ran pytest tests/TestA.py without warnings.",
        "Ran pytest tests/TestA.py; 3 passed.",
        "Ran pytest tests/TestA.py, 0 errors.",
        'Ran "pytest tests/TestA.py" successfully.',
        "Ran pytest tests/TestA.py to make sure the users' config works.",
        "Ran pytest tests/TestA.py (not pytest tests/TestB.py).",
        "Ran pytest tests/TestA.py without running pytest tests/TestB.py.",
        "Ran pytest tests/TestA.py; did not run pytest tests/TestB.py.",
        "Ran pytest tests/TestA.py and Unit-A.",
        "Never ran pytest tests/TestB.py.",
        "Ran pytest tests/TestA.py; note pytest requires python 3.10.",
        "Ran pytest tests/TestA.py in 0.5s and saw Unit-A pass.",
    ]
    rejected = [
        "Ran pytest tests/TestA.py and then pytest tests/TestB.py.",
        'Ran "pytest tests/TestA.py" and "pytest tests/TestB.py".',
        "Ran 'pytest tests/TestA.py' and 'pytest tests/TestB.py'.",
        "Ran `pytest tests/TestA.py` and `pytest tests/TestB.py`.",
        'Ran `pytest tests/TestA.py` and then "pytest tests/TestB.py".',
        "Ran `pytest tests/TestA.py` and pytest tests/TestB.py.",
        "Ran pytest tests/TestA.py (0 failures) and pytest tests/TestB.py.",
        "Ran pytest tests/TestA.py, then pytest tests/TestB.py.",
        "Ran pytest tests/TestA.py and also pytest tests/TestB.py.",
        "Ran pytest tests/TestA.py and make test.",
        'Ran "pytest tests/TestA.py" --strict.',
        "Ran `pytest tests/TestA.py` --strict.",
        "Ran `pytest tests/TestA.py` && echo done.",
        "Ran pytest tests/TestA.py foo.",
        "Ran pytest tests/TestA.py tests.",
        "Ran pytest tests/TestA.py without -x.",
        "Ran pytest tests/TestA.py with tests/TestB.py.",
        'Ran pytest tests/TestA.py on "tests/TestB.py".',
        "Ran pytest tests/TestA.py (not pytest tests/TestB.py) and pytest tests/TestC.py.",
        "Ran pytest tests/TestA.py and unit-a.",
        "Ran pytest tests/TestA.py and slow-e2e.",
        'Ran pytest tests/TestA.py "extra".',
    ]
    for ev in accepted:
        _, err = rfchk.validate_cited_checks({"evidence": ev}, executed, all_packet_checks=all_checks)
        assert err is None, f"Expected acceptance for {ev!r}, got {err!r}"
    for ev in rejected:
        _, err = rfchk.validate_cited_checks({"evidence": ev}, executed, all_packet_checks=all_checks)
        assert err is not None, f"Expected rejection for {ev!r}"


def test_plan_index_strict_covers_cell_and_bullet_inactive_markers(tmp_path: Path) -> None:
    repo, wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=fx.verify_fixture_claim)
    secret = next(i for i in handoff.issues if "Hardcoded secret" in i.title)
    bypass = next(i for i in handoff.issues if "non-empty token" in i.title)

    (wt / "_plans_index.md").write_text(
        "## Active Plans (not done)\n"
        "| Slug | Title | Status | Covers |\n"
        "|---|---|---|---|\n"
        f"| `_plans/excl-1` | Exclusion 1 | active | Out of scope: {secret.id} |\n"
        f"| `_plans/excl-2` | Exclusion 2 | active | Out of scope: {secret.id}, {bypass.id} |\n"
        f"| `_plans/excl-3` | Exclusion 3 | active | excludes {secret.id} |\n"
        f"| `_plans/excl-4` | Exclusion 4 | active | {secret.id} (not {bypass.id}) |\n"
        f"| `_plans/excl-5` | Exclusion 5 | active | {secret.id}; excludes {bypass.id} |\n"
        f"| `_plans/done-paren` | Done paren | (done) | `{secret.id}` |\n"
        f"| `_plans/done-status` | Done status | status: done | `{secret.id}` |\n"
        "- (Fix)(_plans/fix-paren/PLAN.html) (done)\n"
        "- [Fix](_plans/fix-bracket/PLAN.html) [done]\n"
        "- [Fix](_plans/fix-dash/PLAN.html) - done\n"
        "- [Fix](_plans/fix-spec/spec.json) (done)\n"
        "- [x] [Fix](_plans/fix-cb/PLAN.html)\n"
        "- [DONE] [Fix](_plans/fix-badge/PLAN.html)\n"
        "- **[Fix](_plans/fix-complete/PLAN.html)** · 2026-12-18 · **COMPLETE 2026-12-18 (2/2)**\n"
        "- [Fix](_plans/fix-status/PLAN.html) (status: done)\n"
        "- [Fix](_plans/fix-date/PLAN.html) — 2026-12-18 (done)\n"
        "- [Fix done-button](_plans/active-done-btn/PLAN.html)\n"
        "- [Fail-closed guards](_plans/active-fc/PLAN.html) · run: `/plan-execute _plans/active-fc`\n"
        "- [Fix](_plans/active-not-done/PLAN.html) (not done)\n"
        "## Completed Plans\n"
        "- [Old](_plans/in-completed-section/PLAN.html)\n",
        encoding="utf-8",
    )
    res = rf.prepare_plan_inputs(handoff, repo)
    active_slugs = {p["slug"] for p in res.active_plans}
    for dead in (
        "done-paren", "done-status", "fix-paren", "fix-bracket", "fix-dash", "fix-spec",
        "fix-cb", "fix-badge", "fix-complete", "fix-status", "fix-date", "in-completed-section",
    ):
        assert dead not in active_slugs, f"{dead} should be inactive"
    for alive in ("active-done-btn", "active-fc", "active-not-done"):
        assert alive in active_slugs, f"{alive} should remain active"
    assert {p.issue_id for p in res.plan_items} == {secret.id, bypass.id}

    # Strict comma-separated Covers cell covers both issues cleanly
    (wt / "_plans_index.md").write_text(
        "| Slug | Title | Status | Covers |\n"
        "|---|---|---|---|\n"
        f"| `_plans/both-cover` | Covers both | active | `{secret.id}`, `{bypass.id}` |\n",
        encoding="utf-8",
    )
    res2 = rf.prepare_plan_inputs(handoff, repo)
    assert res2.plan_items == ()


def test_plan_touches_union_and_no_cartesian_cause_behavior_coverage(tmp_path: Path) -> None:
    repo, wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=fx.verify_fixture_claim)
    secret = next(i for i in handoff.issues if "Hardcoded secret" in i.title)

    union_dir = wt / "_plans" / "union-plan-2026-12-18"
    union_dir.mkdir(parents=True)
    (union_dir / "manifest.json").write_text(json.dumps({
        "slug": "union-plan-2026-12-18",
        "status": "active",
        "touches": ["src/auth.py"],
        "items": [{"id": "DONE-ITEM", "status": "done", "covers_issues": [secret.id]}],
    }), encoding="utf-8")
    (union_dir / "spec.json").write_text(json.dumps({
        "title": "Union Plan",
        "touches": ["src/billing.py"],
        "covers_causes": ["hardcoded secret comparison", "unrelated cause"],
        "covers_behaviors": ["unrelated behavior", "accepts hardcoded literal token"],
        "items": [
            {"id": "ITEM-1", "title": "Cache touch", "touches": ["src/cache.py"]},
            {"id": "DONE-ITEM", "title": "Still active in spec", "status": "active", "covers_issues": [secret.id]},
        ],
    }), encoding="utf-8")

    # Plan active in manifest but done in spec must be excluded
    half_done = wt / "_plans" / "half-done-2026-12-18"
    half_done.mkdir(parents=True)
    (half_done / "manifest.json").write_text(json.dumps({
        "slug": "half-done-2026-12-18", "status": "active", "covers_issues": [secret.id],
    }), encoding="utf-8")
    (half_done / "spec.json").write_text(json.dumps({"status": "done"}), encoding="utf-8")

    plans = {p["slug"]: p for p in rf.discover_active_plans(repo)}
    assert "half-done-2026-12-18" not in plans
    assert plans["union-plan-2026-12-18"]["touches"] == ["src/auth.py", "src/billing.py", "src/cache.py"]

    res = rf.prepare_plan_inputs(handoff, repo)
    secret_item = next(p for p in res.plan_items if p.issue_id == secret.id)
    union_links = [lk for lk in secret_item.related_plan_links if lk["slug"] == "union-plan-2026-12-18"]
    assert len(union_links) == 1
    assert union_links[0]["covers_issue"] is False
    assert union_links[0]["match_strength"] == "file_overlap_only"
    assert union_links[0]["matched_files"] == ["src/auth.py"]


def test_verifier_location_tuples_separate_colon_filename_from_line_number(tmp_path: Path) -> None:
    repo, _wt, _head = fx.make_source_repo(tmp_path)
    file_a = repo / "a"
    file_a1 = repo / "a:1"
    file_a.write_text("line1\n", encoding="utf-8")
    file_a1.write_text("wholefile\n", encoding="utf-8")
    fx.git_cmd(repo, "add", "a", "a:1")
    fx.git_cmd(repo, "commit", "-m", "add colon filename")
    head = fx.git_cmd(repo, "rev-parse", "HEAD")

    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    packet["files"].extend([
        {"rel_path": "a", "sha256": _sha(file_a)},
        {"rel_path": "a:1", "sha256": _sha(file_a1)},
    ])
    fx.seal_packet(packet, rep)
    rep["records"][0]["result"]["review_payload"]["findings"] = [
        {
            "id": "F-1", "severity": "high", "dimension": "Robustness and engineering practices",
            "title": "Line 1 of a", "cause": "c", "behavior": "b",
            "evidence": "a line 1", "recommendation": "Fix.",
            "locations": [{"path": "a", "line": 1}],
        },
        {
            "id": "F-1", "severity": "high", "dimension": "Robustness and engineering practices",
            "title": "Whole file a:1", "cause": "c", "behavior": "b",
            "evidence": "file a:1", "recommendation": "Fix.",
            "locations": [{"path": "a:1"}],
        },
    ]
    rep["records"][1]["result"]["review_payload"]["findings"] = []

    ver_line = tmp_path / "ver_line.json"
    ver_line.write_text(json.dumps({
        "packet_digest": packet["packet_digest"], "snapshot_digest": packet["revision"]["snapshot_digest"],
        "verdicts": [{
            "reviewer_position": 1, "requested_model": "claude-opus", "finding_id": "F-1",
            "locations": ["a:1"], "cause": "c", "behavior": "b", "status": "confirmed",
        }],
    }), encoding="utf-8")
    h1 = rf.synthesize_findings(repo, packet, rep, source_verifier=rfver.verifier_from_json(str(ver_line)))
    assert [i.title for i in h1.issues] == ["Line 1 of a"]
    assert [q.title for q in h1.open_questions] == ["Whole file a:1"]

    ver_file = tmp_path / "ver_file.json"
    ver_file.write_text(json.dumps({
        "packet_digest": packet["packet_digest"], "snapshot_digest": packet["revision"]["snapshot_digest"],
        "verdicts": [{
            "reviewer_position": 1, "requested_model": "claude-opus", "finding_id": "F-1",
            "locations": [{"path": "a:1"}], "cause": "c", "behavior": "b", "status": "confirmed",
        }],
    }), encoding="utf-8")
    h2 = rf.synthesize_findings(repo, packet, rep, source_verifier=rfver.verifier_from_json(str(ver_file)))
    assert [i.title for i in h2.issues] == ["Whole file a:1"]
    assert [q.title for q in h2.open_questions] == ["Line 1 of a"]

    bad_ver = tmp_path / "bad_ver.json"
    bad_ver.write_text(json.dumps({
        "packet_digest": packet["packet_digest"], "snapshot_digest": packet["revision"]["snapshot_digest"],
        "verdicts": [{
            "reviewer_position": 1, "requested_model": "claude-opus", "finding_id": "F-1",
            "locations": [{"path": "a", "end_line": 2}], "cause": "c", "behavior": "b", "status": "confirmed",
        }],
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="end_line_without_start_line"):
        rfver.verifier_from_json(str(bad_ver))


def test_synthesis_verifies_packet_file_hashes_and_protects_cache(tmp_path: Path) -> None:
    repo, _wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")

    # 1. Verifier receives a read-only file cache
    def try_mutate(_finding: Any, _root: Path, cache: Any) -> rf.SourceVerdict:
        with pytest.raises(TypeError):
            cache["src/auth.py"] = ("tampered",)
        return rf.SourceVerdict(status="confirmed", evidence_level="E0", detail="ok", verified_by="source_inspection")

    rf.synthesize_findings(repo, packet, rep, source_verifier=try_mutate)

    # 2. Missing sha256 for a reviewed file fails closed (even when packet digest is re-sealed)
    no_sha = json.loads(json.dumps(packet))
    rep_no_sha = json.loads(json.dumps(rep))
    del no_sha["files"][0]["sha256"]
    del no_sha["revision"]["file_hashes"]["src/auth.py"]
    fx.seal_packet(no_sha, rep_no_sha)
    with pytest.raises(ValueError, match="missing_packet_file_hash:src/auth.py"):
        rf.synthesize_findings(repo, no_sha, rep_no_sha)

    # 3. Direct validate_cited_locations rejects hash mismatch when expected_hashes is passed
    _, loc_err = rfv.validate_cited_locations(
        {"paths": ["src/auth.py:1"]}, repo, {}, expected_hashes={"src/auth.py": "0" * 64},
    )
    assert loc_err == "packet_file_hash_mismatch:src/auth.py"

    # 4. Modifying a reviewed file on disk fails synthesis instead of verifying drifted bytes
    (repo / "src" / "auth.py").write_text("def verify_token(token: str) -> bool:\n    return False\n", encoding="utf-8")
    with pytest.raises(ValueError, match="packet_file_verification_failed:reviewed_file_modified:src/auth.py"):
        rf.synthesize_findings(repo, packet, rep)

    # 5. Replacing a reviewed file with a symlink fails synthesis
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    (repo / "src" / "auth.py").unlink()
    (repo / "src" / "auth.py").symlink_to(outside)
    with pytest.raises(ValueError, match="packet_file_verification_failed:reviewed_file_missing:src/auth.py"):
        rf.synthesize_findings(repo, packet, rep)

    # 6. Deleting a reviewed file fails synthesis
    (repo / "src" / "auth.py").unlink()
    with pytest.raises(ValueError, match="packet_file_verification_failed:reviewed_file_missing:src/auth.py"):
        rf.synthesize_findings(repo, packet, rep)
