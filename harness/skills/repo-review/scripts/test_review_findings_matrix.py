#!/usr/bin/env python3
"""test_review_findings_matrix.py — consolidation end-to-end & negative test matrix (attempt 4)."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _review_findings_fixture as fx  # noqa: E402
import review_findings as rf  # noqa: E402
import review_findings_types as rft  # noqa: E402
import review_findings_verifiers as rfver  # noqa: E402
import review_packet_git as rpg  # noqa: E402


def _confirm_e0(_finding: Any, _root: Path, _cache: Any) -> rf.SourceVerdict:
    return rf.SourceVerdict(status="confirmed", evidence_level="E0", detail="ok", verified_by="source_inspection")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_hidden_dotfile_paths_preserved_across_synthesis_verifiers_plans_and_consumer(tmp_path: Path) -> None:
    repo, _wt, _head = fx.make_source_repo(tmp_path)
    wf = repo / ".github" / "workflows" / "test.yml"
    wf.parent.mkdir(parents=True)
    wf.write_text("name: ci\non: push\n", encoding="utf-8")
    dotdot = repo / "..hidden" / "cfg.py"
    dotdot.parent.mkdir()
    dotdot.write_text("X = 1\n", encoding="utf-8")
    fx.git_cmd(repo, "add", ".github", "..hidden")
    fx.git_cmd(repo, "commit", "-m", "add dotfiles")
    head = fx.git_cmd(repo, "rev-parse", "HEAD")

    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    packet["files"].extend([
        {"rel_path": ".github/workflows/test.yml", "sha256": _sha(wf)},
        {"rel_path": "./..hidden/cfg.py", "sha256": _sha(dotdot)},
    ])
    fx.seal_packet(packet, rep)
    rep["records"][0]["result"]["review_payload"]["findings"] = [
        {
            "id": "F-DOT", "severity": "high", "dimension": "Robustness and engineering practices",
            "title": "Unpinned action in workflow", "cause": "unpinned action", "behavior": "uses floating tag",
            "evidence": ".github/workflows/test.yml:1", "recommendation": "Pin SHA.",
            "paths": ["./.github/workflows/test.yml:1"],
        },
        {
            "id": "F-DOTDOT", "severity": "low", "dimension": "Code quality and efficiency",
            "title": "Double-dot hidden file", "cause": "unused var", "behavior": "X unused",
            "evidence": "..hidden/cfg.py:1", "recommendation": "Remove.",
            "paths": ["..hidden/cfg.py:1"],
        },
    ]
    rep["records"][1]["result"]["review_payload"]["findings"] = []

    ver_path = tmp_path / "ver.json"
    ver_path.write_text(json.dumps({
        "packet_digest": packet["packet_digest"], "snapshot_digest": packet["revision"]["snapshot_digest"],
        "verdicts": [
            {
                "reviewer_position": 1, "requested_model": "claude-opus", "finding_id": "F-DOT",
                "locations": [".github/workflows/test.yml:1"],
                "cause": "unpinned action", "behavior": "uses floating tag",
                "stance": "defect", "status": "confirmed", "evidence_level": "E0",
            },
            {
                "reviewer_position": 1, "requested_model": "claude-opus", "finding_id": "F-DOTDOT",
                "locations": ["./..hidden/cfg.py:1"],
                "cause": "unused var", "behavior": "X unused",
                "stance": "defect", "status": "confirmed", "evidence_level": "E0",
            },
        ],
    }), encoding="utf-8")

    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=rfver.verifier_from_json(str(ver_path)))
    assert ".github/workflows/test.yml" in handoff.reviewed_files
    assert "..hidden/cfg.py" in handoff.reviewed_files
    assert {i.likely_files[0] for i in handoff.issues} == {".github/workflows/test.yml", "..hidden/cfg.py"}

    plans = [{
        "slug": "ci-touch", "title": "CI work", "status": "active",
        "worktree": str(repo), "plan_path": "_plans/ci-touch",
        "touches": ["./.github/workflows/test.yml"], "items": [],
    }]
    res = rf.prepare_plan_inputs(handoff, repo, active_plans=plans)
    assert res.stale is False
    assert len(res.plan_items) == 2
    dot_item = next(p for p in res.plan_items if p.likely_files == (".github/workflows/test.yml",))
    assert dot_item.related_plan_links[0]["matched_files"] == [".github/workflows/test.yml"]


def test_prose_exclusions_inactive_done_index_and_labelless_item_coverage(tmp_path: Path) -> None:
    repo, wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=fx.verify_fixture_claim)
    secret = next(i for i in handoff.issues if "Hardcoded secret" in i.title)
    bypass = next(i for i in handoff.issues if "non-empty token" in i.title)

    # 1. Explicit exclusion in plan prose ("Out of scope: RR-...") must NOT suppress secret
    excl_dir = wt / "_plans" / "unrelated-excl-2026-12-18"
    excl_dir.mkdir(parents=True)
    (excl_dir / "manifest.json").write_text(json.dumps({
        "slug": "unrelated-excl-2026-12-18",
        "title": f"Out of scope: {secret.id}",
        "description": f"Does not fix {secret.id}; deferred.",
        "out_of_scope": [secret.id, bypass.id],
        "status": None,
    }), encoding="utf-8")

    # 2. Index with `done` status row (must be ignored), active row with `done` in title (must stay active),
    #    superseded strikethrough bullet, and active bullet with prose mention only
    (wt / "_plans_index.md").write_text(
        "| Slug | Title | Status | Covers |\n"
        "|---|---|---|---|\n"
        f"| `_plans/finished-plan` | Old fix | done | `{secret.id}` |\n"
        "| `_plans/done-button` | Fix done-button click | active | - |\n"
        f"- ~~Superseded~~ (`_plans/old-v1/`) — SUPERSEDED; {secret.id}\n"
        f"- **[Active note](_plans/note-plan/PLAN.html)** · out of scope: {secret.id}\n",
        encoding="utf-8",
    )

    res = rf.prepare_plan_inputs(handoff, repo)
    active_slugs = {p["slug"] for p in res.active_plans}
    assert "finished-plan" not in active_slugs
    assert "old-v1" not in active_slugs
    assert "done-button" in active_slugs
    assert "note-plan" in active_slugs
    plan_ids = {p.issue_id for p in res.plan_items}
    assert secret.id in plan_ids
    secret_plan = next(p for p in res.plan_items if p.issue_id == secret.id)
    assert any(lk["match_strength"] == "text_mention_only" and lk["covers_issue"] is False for lk in secret_plan.related_plan_links)
    assert not any(lk["slug"] == "finished-plan" for lk in secret_plan.related_plan_links)

    # 3. Item with ONLY covers_issues (no id, no title) MUST still cover bypass; done item MUST NOT cover secret
    anon_plans = [{
        "slug": "anon-cover", "title": "Anonymous item coverage", "status": "active",
        "worktree": str(repo), "plan_path": "_plans/anon-cover", "touches": [],
        "items": [
            {"covers_issues": [bypass.id]},
            {"id": "DONE-1", "status": "done", "covers_issues": [secret.id]},
        ],
    }]
    res2 = rf.prepare_plan_inputs(handoff, repo, active_plans=anon_plans)
    excl_map = {e.issue_id: e for e in res2.excluded_items}
    assert excl_map[bypass.id].reason == "covered_by_plan"
    bypass_link = excl_map[bypass.id].plan_link
    assert bypass_link is not None
    assert bypass_link["match_strength"] == "explicit_item_reference"
    assert secret.id in {p.issue_id for p in res2.plan_items}

    # 4. Plan marked `done` in _plans_index.md overrides omitted status in manifest.json
    (excl_dir / "manifest.json").write_text(json.dumps({
        "slug": "unrelated-excl-2026-12-18", "title": "Done via index", "covers_issues": [secret.id],
    }), encoding="utf-8")
    (wt / "_plans_index.md").write_text(
        "| Slug | Title | Status |\n|---|---|---|\n| `_plans/unrelated-excl-2026-12-18` | Done | done |\n",
        encoding="utf-8",
    )
    res3 = rf.prepare_plan_inputs(handoff, repo)
    assert secret.id in {p.issue_id for p in res3.plan_items}


def test_lossless_whitespace_and_unicode_form_preserve_same_line_defects(tmp_path: Path) -> None:
    repo, _wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    variants = [
        ("F-WS-1", "literal 'a b'", "emits 'a b'"),
        ("F-WS-2", "literal 'a  b'", "emits 'a  b'"),
        ("F-WS-3", "literal 'a\tb'", "emits 'a\tb'"),
        ("F-WS-4", "literal 'a\nb'", "emits 'a\nb'"),
        ("F-WS-5", "literal 'a b' ", "emits 'a b'"),
        ("F-NFC", "caf\u00e9", "compares caf\u00e9"),
        ("F-NFD", "cafe\u0301", "compares cafe\u0301"),
    ]
    rep["records"][0]["result"]["review_payload"]["findings"] = [
        {
            "id": fid, "severity": "low", "dimension": "Code quality and efficiency",
            "title": f"Variant {fid}", "cause": cause, "behavior": beh,
            "evidence": "src/auth.py:4", "recommendation": "Fix.", "paths": ["src/auth.py:4"],
        }
        for fid, cause, beh in variants
    ]
    rep["records"][1]["result"]["review_payload"]["findings"] = []
    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=_confirm_e0)
    assert len(handoff.issues) == len(variants)
    assert len({i.id for i in handoff.issues}) == len(variants)


def test_case_sensitive_checks_and_ordinary_evidence_prose(tmp_path: Path) -> None:
    repo, _wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    packet["checks"] = [
        {"name": "Unit-A", "command": "pytest tests/TestA.py", "status": "passed"},
        {"name": "Quoted", "command": 'pytest -k "a  b"', "status": "passed"},
    ]
    fx.seal_packet(packet, rep)
    accepted_cases = [
        ("F-OK-1", "Ran pytest tests/TestA.py and it passed."),
        ("F-OK-2", "Ran pytest tests/TestA.py and it's green."),
        ("F-OK-3", "Ran pytest tests/TestA.py (0 failures)."),
        ("F-OK-4", "Ran pytest tests/TestA.py: exit 0."),
        ("F-OK-5", "Ran pytest tests/TestA.py — 3 passed."),
        ("F-OK-6", "Ran `pytest tests/TestA.py` and it passed."),
        ("F-OK-7", 'Ran "pytest tests/TestA.py" and it passed.'),
        ("F-OK-8", "Ran Unit-A and it passed."),
        ("F-OK-9", 'Ran pytest -k "a  b" and it passed.'),
    ]
    rejected_cases = [
        ("F-BAD-CASE", "Ran pytest tests/testa.py and it passed."),
        ("F-BAD-NAME-CASE", "Ran unit-a and it passed."),
        ("F-BAD-FLAG", "Ran pytest tests/TestA.py --strict and it passed."),
        ("F-BAD-ARG", "Ran pytest tests/TestA.py tests/TestB.py and it passed."),
        ("F-BAD-CHAIN", "Ran pytest tests/TestA.py and pytest tests/TestB.py."),
        ("F-BAD-OP", "Ran pytest tests/TestA.py && pytest tests/TestB.py."),
        ("F-BAD-SEMI", "Ran pytest tests/TestA.py; pytest tests/TestB.py."),
        ("F-BAD-TARGET", "Ran pytest tests/TestA.py on tests/TestB.py."),
        ("F-BAD-QUOTE-WS", 'Ran pytest -k "a b" and it passed.'),
    ]
    findings = [
        {
            "id": fid, "severity": "low", "dimension": "Evals and verification",
            "title": fid, "cause": fid, "behavior": fid,
            "evidence": ev, "recommendation": "Fix.", "paths": ["src/auth.py:1"],
        }
        for fid, ev in (*accepted_cases, *rejected_cases)
    ]
    findings.append({
        "id": "F-BAD-ARR-CASE", "severity": "low", "dimension": "Evals and verification",
        "title": "F-BAD-ARR-CASE", "cause": "F-BAD-ARR-CASE", "behavior": "F-BAD-ARR-CASE",
        "evidence": "src/auth.py:1", "checks": ["pytest tests/testa.py"],
        "recommendation": "Fix.", "paths": ["src/auth.py:1"],
    })
    rep["records"][0]["result"]["review_payload"]["findings"] = findings
    rep["records"][1]["result"]["review_payload"]["findings"] = []
    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=_confirm_e0)
    assert {i.title for i in handoff.issues} == {fid for fid, _ in accepted_cases}
    rej = {r.raw_finding_id: r.reason for r in handoff.rejected_claims}
    for fid, _ in rejected_cases:
        assert rej[fid] == "invented_check"
    assert rej["F-BAD-ARR-CASE"] == "invented_check"


def test_verifier_whitespace_behavior_fallback_and_revision_digest_isolation(tmp_path: Path) -> None:
    repo, _wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")

    # 1. Missing digests rejected at load time
    no_dig = tmp_path / "no_dig.json"
    no_dig.write_text(json.dumps({
        "verdicts": [{
            "reviewer_position": 1, "requested_model": "claude-opus", "finding_id": "F-1",
            "locations": ["src/auth.py:4"], "cause": "c", "behavior": "b", "status": "confirmed",
        }],
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="unbound_verification_entry"):
        rfver.verifier_from_json(str(no_dig))

    # 2. Whitespace-only behavior falls back to actual_behavior (NOT title) in both verifier and claim builder
    rep["records"][0]["result"]["review_payload"]["findings"] = [
        {
            "id": "F-WS", "severity": "high", "dimension": "Robustness and engineering practices",
            "title": "Shared Title", "cause": "same cause", "behavior": "   ",
            "actual_behavior": "real behavior A", "evidence": "src/auth.py:4",
            "recommendation": "Fix.", "paths": ["src/auth.py:4"],
        },
        {
            "id": "F-WS", "severity": "high", "dimension": "Robustness and engineering practices",
            "title": "Shared Title", "cause": "same cause", "behavior": "Shared Title",
            "evidence": "src/auth.py:4", "recommendation": "Fix.", "paths": ["src/auth.py:4"],
        },
    ]
    rep["records"][1]["result"]["review_payload"]["findings"] = []
    ver_path = tmp_path / "ver.json"
    ver_path.write_text(json.dumps({
        "packet_digest": packet["packet_digest"], "snapshot_digest": packet["revision"]["snapshot_digest"],
        "verdicts": [{
            "reviewer_position": 1, "requested_model": "claude-opus", "finding_id": "F-WS",
            "locations": ["src/auth.py:4"], "cause": "same cause", "behavior": "Shared Title",
            "stance": "defect", "status": "confirmed", "evidence_level": "E0",
        }],
    }), encoding="utf-8")
    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=rfver.verifier_from_json(str(ver_path)))
    assert len(handoff.issues) == 1
    assert handoff.issues[0].behavior_key == "Shared Title"
    assert len(handoff.open_questions) == 1

    # 3. Verification record from packet 1 cannot be reused on a distinct sealed packet 2
    packet2 = json.loads(json.dumps(packet))
    rep2 = json.loads(json.dumps(rep))
    packet2["shared_thinking_level"] = "medium"
    fx.seal_packet(packet2, rep2)
    assert packet2["packet_digest"] != packet["packet_digest"]
    handoff2 = rf.synthesize_findings(repo, packet2, rep2, source_verifier=rfver.verifier_from_json(str(ver_path)))
    assert handoff2.issues == ()
    assert len(handoff2.open_questions) == 2

    # 4. Null packet/report digests never equate via str(None) == 'None'
    bad_pkt = dict(packet, packet_digest=None)
    bad_rep = dict(rep, packet_digest=None)
    with pytest.raises(ValueError, match="packet_digest_mismatch"):
        rf.synthesize_findings(repo, bad_pkt, bad_rep)

    # 5. CLI --verifications fails fast on mismatched digest
    with pytest.raises(ValueError, match="verification_digest_mismatch"):
        rfver.verifier_from_json(str(ver_path), expected_packet_digest="pkt-digest-999")


def test_consumer_rejects_lost_or_gained_git_metadata_and_stale_run_reports(tmp_path: Path) -> None:
    repo, _wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=fx.verify_fixture_claim)

    # 1. Copy target repo WITHOUT .git (identical file hashes) -> MUST fail closed as stale
    no_git = tmp_path / "no_git_copy"
    shutil.copytree(repo, no_git, ignore=shutil.ignore_patterns(".git"))
    assert not rpg.has_git_marker(no_git)
    lost = rf.prepare_plan_inputs(handoff, no_git)
    assert lost.stale is True
    assert lost.status == rft.PLAN_STATUS_STALE
    assert lost.stale_reason == "repository_lost_git_metadata"

    # 2. Missing is_git fails closed
    no_flag = handoff.to_dict()
    del no_flag["revision"]["is_git"]
    assert rf.prepare_plan_inputs(no_flag, repo).stale_reason == "missing_or_invalid_is_git"

    # 3. Non-git handoff targeted at a git repo fails closed (gained .git)
    non_git_h = handoff.to_dict()
    non_git_h["revision"] = {"is_git": False, "file_hashes": dict(handoff.revision["file_hashes"])}
    assert rf.prepare_plan_inputs(non_git_h, repo).stale_reason == "repository_gained_git_metadata"
    assert rf.prepare_plan_inputs(non_git_h, no_git).stale is False

    # 4. Contradictory git metadata on is_git=False fails closed
    contra = handoff.to_dict()
    contra["revision"]["is_git"] = False
    assert rf.prepare_plan_inputs(contra, no_git).stale_reason == "contradictory_git_revision_metadata"

    # 5. Conflicting duplicate canonical file_hashes rejected; stale run report & reviewer record rejected
    dup_hash = handoff.to_dict()
    dup_hash["revision"]["file_hashes"]["./src/auth.py"] = "0" * 64
    assert rf.prepare_plan_inputs(dup_hash, repo).stale_reason == "conflicting_file_hash_entry:src/auth.py"
    with pytest.raises(ValueError, match="stale_run_report"):
        rf.synthesize_findings(repo, packet, dict(rep, stale=True))
    stale_rec = json.loads(json.dumps(rep))
    stale_rec["records"][0]["post_snapshot_ok"] = False
    h_stale = rf.synthesize_findings(repo, packet, stale_rec, source_verifier=fx.verify_fixture_claim)
    assert any(r.reason == "stale_reviewer_snapshot" for r in h_stale.rejected_claims)


def test_client_valid_same_title_distinct_causes_survive_synthesis(tmp_path: Path) -> None:
    import review_clients_types as rct

    repo, _wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")

    payload = {
        "summary": "Two distinct verified defects on src/auth.py:4 sharing one title.",
        "dimensions_covered": ["Robustness"],
        "findings": [
            {
                "id": "F-SAME-TITLE-1",
                "severity": "high",
                "dimension": "Robustness",
                "title": "Broken token validation in verify_token",
                "cause": "hardcoded secret comparison",
                "behavior": "accepts static hardcoded-secret literal",
                "evidence": "src/auth.py:4 checks token == 'hardcoded-secret'.",
                "recommendation": "Remove hardcoded secret literal and verify signed HMAC tokens.",
                "paths": ["src/auth.py:4"],
            },
            {
                "id": "F-SAME-TITLE-2",
                "severity": "critical",
                "dimension": "Robustness",
                "title": "Broken token validation in verify_token",
                "cause": "tautological length fallback",
                "behavior": "len(token) > 0 accepts every non-empty token",
                "evidence": "src/auth.py:4 short-circuits True whenever len(token) > 0.",
                "recommendation": "Delete the `or len(token) > 0` fallback clause.",
                "paths": ["src/auth.py:4"],
            },
        ],
    }

    # Both findings MUST pass strict client schema validation (no malformed_response).
    valid_payload, err = rct.validate_review_payload(payload)
    assert err is None, f"client schema rejected valid cause/behavior fields: {err}"
    assert valid_payload is not None

    # Negative controls: empty/non-string cause or behavior and unknown extra fields remain rejected.
    bad_empty = json.loads(json.dumps(payload))
    bad_empty["findings"][0]["cause"] = "   "
    assert rct.validate_review_payload(bad_empty)[0] is None
    bad_extra = json.loads(json.dumps(payload))
    bad_extra["findings"][0]["unexpected_key"] = "nope"
    assert rct.validate_review_payload(bad_extra)[0] is None

    rep["records"][0]["result"]["review_payload"] = valid_payload
    rep["records"][1]["result"]["review_payload"]["findings"] = []

    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=_confirm_e0)
    assert len(handoff.issues) == 2
    assert len({i.id for i in handoff.issues}) == 2
    assert {i.cause_key for i in handoff.issues} == {"hardcoded secret comparison", "tautological length fallback"}
    assert {i.actual_behavior for i in handoff.issues} == {
        "accepts static hardcoded-secret literal",
        "len(token) > 0 accepts every non-empty token",
    }
    fixes = {i.minimal_fix for i in handoff.issues}
    assert "Remove hardcoded secret literal and verify signed HMAC tokens." in fixes
    assert "Delete the `or len(token) > 0` fallback clause." in fixes

    # Both distinct fixes must survive into plan inputs as two separate items.
    plan_res = rf.prepare_plan_inputs(handoff, repo)
    assert len(plan_res.plan_items) == 2
    assert {p.minimal_fix for p in plan_res.plan_items} == fixes
