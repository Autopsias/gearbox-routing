"""Tests for the review-gate warnings in spec_warnings.py."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import spec_warnings as sw  # noqa: E402


def _resolve_verify(session, phases):
    if session.get("verify"):
        return session["verify"]
    pid = session.get("phase")
    return (phases.get(pid) or {}).get("verify") if pid else None


def test_warns_on_zero_edit_non_acceptance_session_with_diff_review(capsys):
    spec = {
        "items": [{"id": "ver-01", "touches": []}],
        "sessions": [{
            "id": "s05",
            "items": ["ver-01"],
            "acceptance_review": False,
            "verify": {"gates": ["code-review-gate", "llm-review-medium"]},
        }],
    }
    sw.warn_zero_edit_diff_review(spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "zero-edit session(s) s05 (llm-review-medium)" in err
    assert "empty_surface" in err


def test_no_warning_when_code_touches_present_or_acceptance_review(capsys):
    spec = {
        "items": [
            {"id": "f-01", "touches": "scripts/foo.py"},
            {"id": "ver-02", "touches": []},
        ],
        "sessions": [
            {
                "id": "s01",
                "items": ["f-01"],
                "acceptance_review": False,
                "verify": {"gates": ["llm-review-medium"]},
            },
            {
                "id": "s06",
                "items": ["ver-02"],
                "acceptance_review": True,
                "verify": {"gates": ["llm-review-medium"]},
            },
        ],
    }
    sw.warn_zero_edit_diff_review(spec, _resolve_verify)
    assert capsys.readouterr().err == ""


def test_no_warning_on_integrates_group_session_with_diff_review(capsys):
    spec = {
        "items": [{"id": "f-01", "touches": "scripts/foo.py"}],
        "sessions": [{
            "id": "s03",
            "items": [],
            "dispatch": {"integrates_group": "fix-and-clean", "depends_on": ["s01", "s02"]},
            "verify": {"gates": ["cross-family-review-medium"]},
        }],
    }
    sw.warn_zero_edit_diff_review(spec, _resolve_verify)
    assert capsys.readouterr().err == ""


def test_warns_when_a_reviewed_plan_has_no_land_blocking_rule(capsys):
    for gate, rule, warns in (("llm-review-medium", None, True), ("llm-review-medium", "1. x", False),
                              ("code-review-gate", None, False)):
        spec = {"land_blocking_rule": rule,
                "sessions": [{"id": "s01", "verify": {"gates": [gate], "blocking_rule": "1. x"}}]}
        sw.warn_missing_blocking_rule(spec, _resolve_verify)
        assert ("no land_blocking_rule" in capsys.readouterr().err) is warns, (gate, rule)


def test_missing_blocking_rule_warning_includes_threat_model_hint(capsys):
    spec = {
        "land_blocking_rule": "1. goal broken",
        "sessions": [{"id": "s01", "verify": {"gates": ["llm-review-medium"]}}],
    }
    sw.warn_missing_blocking_rule(spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "no verify.blocking_rule" in err
    assert "threat-model scope" in err


def test_warns_on_blanket_security_sensitive_ratio_and_tests_docs_only(capsys):
    def _mk(n, sec_count):
        items = [{"id": f"i{k}", "touches": f"src/m{k}.py"} for k in range(n)]
        sessions = [
            {"id": f"s0{k+1}", "items": [f"i{k}"],
             **({"peer_triggers": ["security_sensitive"]} if k < sec_count else {})}
            for k in range(n)
        ]
        return {"items": items, "sessions": sessions}

    sw.warn_blanket_security_sensitive(_mk(5, 3))  # 60% of 5 -> warns
    err = capsys.readouterr().err
    assert "3/5 sessions (60%)" in err and "deep_reasoning" in err

    sw.warn_blanket_security_sensitive(_mk(5, 2))  # 40% of 5 -> silent
    assert capsys.readouterr().err == ""

    sw.warn_blanket_security_sensitive(_mk(4, 3))  # <5 sessions -> silent
    assert capsys.readouterr().err == ""

    tests_docs_spec = {
        "items": [
            {"id": "t1", "touches": ["tests/test_a.py", "docs/guide.md"]},
            {"id": "c1", "touches": ["src/auth.py", "tests/test_auth.py"]},
        ],
        "sessions": [
            {"id": "s01", "items": ["t1"], "peer_triggers": ["security_sensitive"]},
            {"id": "s02", "items": ["c1"], "peer_triggers": ["security_sensitive"]},
        ],
    }
    sw.warn_blanket_security_sensitive(tests_docs_spec)
    err = capsys.readouterr().err
    assert "session(s) s01" in err and "tests/ and/or docs/" in err
    assert "s02" not in err


def test_warns_when_llm_review_gate_precedes_deterministic_gate(capsys):
    bad_spec = {
        "sessions": [
            {"id": "s01", "verify": {"gates": ["llm-review-medium", "pytest-fast", "quality-ratchet"]}},
            {"id": "s02", "verify": {"gates": ["adversarial-review", "validate-vault", "package-lockstep"]}},
            {"id": "s03", "verify": {"gates": ["pytest-fast", "quality-ratchet", "cross-family-review-high"]}},
        ],
    }
    sw.warn_review_before_deterministic(bad_spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "s01 (llm-review-medium before pytest-fast, quality-ratchet)" in err
    assert "s02 (adversarial-review before validate-vault, package-lockstep)" in err
    assert "s03" not in err

    clean_spec = {
        "sessions": [
            {"id": "s01", "verify": {"gates": ["pytest-fast", "quality-ratchet", "llm-review-medium"]}},
        ],
    }
    sw.warn_review_before_deterministic(clean_spec, _resolve_verify)
    assert capsys.readouterr().err == ""
