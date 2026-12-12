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
