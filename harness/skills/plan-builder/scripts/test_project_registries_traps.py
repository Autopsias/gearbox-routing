"""Plant-and-allow tests for build-time eval-gates confinement and worktree traps."""

import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_plan as bp  # noqa: E402
import project_registries as pr  # noqa: E402


def _resolve_verify(session, phases_by_id):
    return session.get("verify") or (phases_by_id.get(session.get("phase")) or {}).get("verify")


def _sample_spec(*, version=9, s1_touches="a.py", s1_prompt="Fix a.py", s2_gates=None):
    return {
        "plan_schema_version": version,
        "items": [
            {"id": "i1", "touches": s1_touches},
            {"id": "i2", "touches": "b.py"},
        ],
        "sessions": [
            {
                "id": "s01",
                "items": ["i1"],
                "prompt": s1_prompt,
                "dispatch": {"depends_on": []},
                "verify": {"gates": ["llm-review-medium"]},
            },
            {
                "id": "s02",
                "items": ["i2"],
                "prompt": "Build b.py",
                "dispatch": {"depends_on": ["s01"]},
                "verify": {"gates": s2_gates if s2_gates is not None else ["adversarial-review"]},
            },
        ],
    }


def test_refuses_unoverridden_adversarial_review_when_project_overrides_llm_review():
    spec = _sample_spec()
    project_gates = {"llm-review-high": {"kind": "argv", "argv": ["true"]}}
    with pytest.raises(ValueError, match="adversarial-review.*missing from this project"):
        pr.validate_project_gate_traps(spec, project_gates, {}, _resolve_verify, "HINT")


def test_refuses_missing_adversarial_review_when_sensitive_path_triggers_it_at_runtime():
    # sensitive_paths.raise_gates injects adversarial-review when a session touches hooks/*, etc.
    spec = _sample_spec(s1_touches="hooks/pre_tool.py", s2_gates=["llm-review-low"])
    for key in ("llm-review-low", "cross-family-review-medium"):
        with pytest.raises(ValueError, match="s01 trigger 'adversarial-review'"):
            pr.validate_project_gate_traps(
                spec, {key: {"kind": "argv", "argv": ["true"]}}, {}, _resolve_verify, "HINT"
            )
    # Non-sensitive touches without adversarial-review or peer_triggers stay allowed.
    plain_spec = _sample_spec(s1_touches="src/plain.py", s2_gates=["llm-review-low"])
    pr.validate_project_gate_traps(
        plain_spec, {"llm-review-low": {"kind": "argv", "argv": ["true"]}}, {}, _resolve_verify, "HINT"
    )


def test_refuses_missing_adversarial_review_in_pre_deploy_gates(tmp_path):
    spec = _sample_spec(s1_touches="src/plain.py", s2_gates=["llm-review-low"])
    spec["sessions"][1]["post_session"] = {
        "git": "commit",
        "pre_deploy_gates": ["adversarial-review"],
    }
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "eval-gates.json").write_text(
        json.dumps({"llm-review-low": {"kind": "argv", "argv": ["true"]}})
    )
    with pytest.raises(ValueError, match="s02 trigger 'adversarial-review'"):
        bp.validate_verify_resolves(spec, str(tmp_path))


def test_refuses_worktree_eval_gates_edit_for_downstream_pre_deploy_gate(tmp_path):
    spec = _sample_spec(
        version=9,
        s1_touches=".claude/eval-gates.json",
        s1_prompt="Add pre-deploy-check to .claude/eval-gates.json",
        s2_gates=["llm-review-low"],
    )
    spec["sessions"][1]["post_session"] = {
        "git": "commit",
        "pre_deploy_gates": ["pre-deploy-check"],
    }
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "eval-gates.json").write_text("{}")
    with pytest.raises(ValueError, match="s01 edits .claude/eval-gates.json for gate 'pre-deploy-check'"):
        bp.validate_verify_resolves(spec, str(tmp_path))


def test_allows_adversarial_review_when_overridden_or_when_no_llm_review_overrides():
    spec = _sample_spec()
    # Allowed when project overrides no llm-review-* gates at all.
    pr.validate_project_gate_traps(spec, {"repo-checks": {"kind": "argv", "argv": ["true"]}}, {}, _resolve_verify, "HINT")
    # Allowed when project overrides both llm-review-high and adversarial-review.
    both = {
        "llm-review-high": {"kind": "argv", "argv": ["true"]},
        "adversarial-review": {"kind": "argv", "argv": ["true"]},
    }
    pr.validate_project_gate_traps(spec, both, {}, _resolve_verify, "HINT")


def test_refuses_v7_plus_session_editing_eval_gates_for_downstream_unregistered_gate():
    spec = _sample_spec(
        version=8,
        s1_touches="a.py, .claude/eval-gates.json",
        s1_prompt="Register code-review-gate in .claude/eval-gates.json",
        s2_gates=["code-review-gate"],
    )
    with pytest.raises(ValueError, match="s01 edits .claude/eval-gates.json for gate 'code-review-gate'"):
        pr.validate_project_gate_traps(spec, {}, {}, _resolve_verify, "HINT")


def test_allows_eval_gates_edit_when_gate_already_registered_or_no_downstream_consumer():
    # Allowed when the downstream gate is already present in project .claude/eval-gates.json.
    spec_existing = _sample_spec(
        version=9,
        s1_touches=".claude/eval-gates.json",
        s1_prompt="Tune llm-review-medium in .claude/eval-gates.json",
        s2_gates=["llm-review-medium"],
    )
    pr.validate_project_gate_traps(
        spec_existing,
        {
            "llm-review-medium": {"kind": "argv", "argv": ["true"]},
            "adversarial-review": {"kind": "argv", "argv": ["true"]},
        },
        {},
        _resolve_verify,
        "HINT",
    )
    # Allowed when editing .claude/eval-gates.json at the end with no downstream dependent.
    spec_tail = {
        "plan_schema_version": 9,
        "items": [{"id": "i1", "touches": "a.py"}, {"id": "i2", "touches": ".claude/eval-gates.json"}],
        "sessions": [
            {"id": "s01", "items": ["i1"], "prompt": "Work", "dispatch": {"depends_on": []}, "verify": {"gates": ["code-review-gate"]}},
            {"id": "s02", "items": ["i2"], "prompt": "Add code-review-gate", "dispatch": {"depends_on": ["s01"]}},
        ],
    }
    pr.validate_project_gate_traps(spec_tail, {}, {}, _resolve_verify, "HINT")
    # Pre-v7 plans are exempt from worktree isolation refusal.
    spec_v6 = _sample_spec(
        version=6,
        s1_touches=".claude/eval-gates.json",
        s1_prompt="Register code-review-gate",
        s2_gates=["code-review-gate"],
    )
    pr.validate_project_gate_traps(spec_v6, {}, {}, _resolve_verify, "HINT")


def test_build_plan_validate_verify_resolves_enforces_traps_end_to_end(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "eval-gates.json").write_text(
        json.dumps({"llm-review-medium": {"kind": "argv", "argv": ["true"]}})
    )
    spec = _sample_spec()
    with pytest.raises(ValueError, match="adversarial-review.*missing from this project"):
        bp.validate_verify_resolves(spec, str(tmp_path))

    (tmp_path / ".claude" / "eval-gates.json").write_text(
        json.dumps({
            "llm-review-medium": {"kind": "argv", "argv": ["true"]},
            "adversarial-review": {"kind": "argv", "argv": ["true"], "land_covered_by": "llm-review-high"},
        })
    )
    bp.validate_verify_resolves(spec, str(tmp_path))
