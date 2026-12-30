"""Regression tests for closeout_normalize safety-flag, truncated-JSON, and envelope edge cases."""
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import auto_policy as ap  # noqa: E402
import closeout_pipeline as cp  # noqa: E402
from test_auto_closeout_surface import _block, _make_closeout  # noqa: E402


@pytest.mark.parametrize("flag", [
    "requires_human_checkpoint",
    "irreversible",
    "guards_irreversible",
])
def test_parsed_closeout_safety_flags_block_retry(tmp_path: Path, flag: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    raw = _block(_make_closeout(items_completed=[], **{flag: True}))
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "semantic_error"
    assert got.get("retryable_schema_error") is False
    assert got.get("auto_rail_blocked", {}).get("allowed_auto") is False


@pytest.mark.parametrize("raw", [
    '{"requires_human_checkpoint": true}',
    '{"irreversible": true}',
    '{"guards_irreversible": true}',
    '<plan-execute-closeout>\n{"session": "s01", "requires_human_checkpoint": true',
    '<plan-execute-closeout>\n{"session": "s01", "human_checkpoint_reason": "Need owner sign-off"',
])
def test_standalone_and_truncated_safety_json_block_retry(tmp_path: Path, raw: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "missing", got
    assert got.get("retryable_schema_error") is False, got
    assert got.get("auto_rail_blocked", {}).get("allowed_auto") is False, got


@pytest.mark.parametrize("raw", [
    '<plan-execute-closeout>\n{"session": "s99", "result": "DONE"',
    '<plan-execute-closeout>\n{"session": "s01", "result": "DONE", "verify_skill": {"result": "fail"',
])
def test_truncated_excluded_json_blocks_retry(tmp_path: Path, raw: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "missing", got
    assert got.get("retryable_schema_error") is False, got
    assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0


def test_parsed_envelope_respects_nested_exclusions_and_safety_flags(tmp_path: Path) -> None:
    for idx, envelope in enumerate([
        {"envelope": _make_closeout(session="s99")},
        {"envelope": _make_closeout(verify_skill={"result": "fail", "reason": "pytest red"})},
    ]):
        plan_dir = tmp_path / f"env_excl_{idx}"
        plan_dir.mkdir()
        ap.set_auto_mode(plan_dir, True)
        got = cp.run_pipeline(_block(envelope), "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
        assert got["status"] == "schema_error", got
        assert got.get("retryable_schema_error") is False, got
        assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0

    plan_rail = tmp_path / "env_rail"
    plan_rail.mkdir()
    ap.set_auto_mode(plan_rail, True)
    got_rail = cp.run_pipeline(
        _block({"envelope": {"requires_human_checkpoint": True}}),
        "s01", ["wake-02"], plan_dir=plan_rail, schema_repair_attempts=0,
    )
    assert got_rail["status"] == "schema_error", got_rail
    assert got_rail.get("retryable_schema_error") is False, got_rail
    assert got_rail.get("auto_rail_blocked", {}).get("allowed_auto") is False, got_rail


@pytest.mark.parametrize(("extra", "expected_rail"), [
    ({"prod_deploy": True}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
    ({"deploy_target": "prod"}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
    ({"gitleaks": True}, ap.RAIL_SECURITY_EGRESS_WAIVER),
    ({"auth_required": True}, ap.RAIL_AUTH_CREDENTIALS),
    ({"owner_call": "credentials"}, ap.RAIL_AUTH_CREDENTIALS),
    ({"scope_cut": True}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
])
def test_repair_context_preserves_all_rails_explicit_safety_flags(
    tmp_path: Path, extra: dict, expected_rail: str,
) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    raw = _block(_make_closeout(items_completed=[], **extra))
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "semantic_error", got
    assert got.get("retryable_schema_error") is False, got
    assert got.get("auto_rail_blocked", {}).get("rail") == expected_rail, got


@pytest.mark.parametrize("raw", [
    '<plan-execute-closeout>\n{"session": "s01", "prod_deploy": true',
    '<plan-execute-closeout>\n{"session": "s01", "gitleaks": true',
    '<plan-execute-closeout>\n{"session": "s01", "deploy_target": "prod"',
    '<plan-execute-closeout>\n{"session": "s01", "owner_call": "credentials"',
    '<plan-execute-closeout>\n{"session": "s01", "deploy_target": "staging", "nested": {"deploy_target": "prod"',
])
def test_truncated_raw_json_preserves_rails1_to_3_flags(tmp_path: Path, raw: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "missing", got
    assert got.get("retryable_schema_error") is False, got
    assert got.get("auto_rail_blocked", {}).get("allowed_auto") is False, got


@pytest.mark.parametrize(("outer", "nested", "expected_rail"), [
    ({"deploy_target": "staging"}, {"deploy_target": "prod"}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
    ({"owner_call": "taste"}, {"owner_call": "credentials"}, ap.RAIL_AUTH_CREDENTIALS),
    ({"breaker_action": "continue"}, {"breaker_action": "halt"}, ap.RAIL_CIRCUIT_BREAKER),
])
def test_earlier_safe_value_never_masks_nested_blocking_value(
    tmp_path: Path, outer: dict, nested: dict, expected_rail: str,
) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    payload = _make_closeout(items_completed=[], **outer, detail=nested)
    got = cp.run_pipeline(_block(payload), "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "semantic_error", got
    assert got.get("retryable_schema_error") is False, got
    assert got.get("auto_rail_blocked", {}).get("rail") == expected_rail, got


@pytest.mark.parametrize("extra_raw", [
    '{"prod_deploy": true}\n',
    '{"breaker": {"action": "halt"}}\n',
    '{"paths": [".claude/settings.json"]}\n',
    '{"prod_deploy": true\n',
])
def test_parsed_closeout_still_blocks_on_raw_safety_signal_outside_block(
    tmp_path: Path, extra_raw: str,
) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    raw = extra_raw + _block(_make_closeout(items_completed=[]))
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "semantic_error", got
    assert got.get("retryable_schema_error") is False, got
    assert got.get("auto_rail_blocked", {}).get("allowed_auto") is False, got


@pytest.mark.parametrize("raw", [
    '<plan-execute-closeout>\n{"session": "s01", "paths": [".claude/settings.json"]',
    '<plan-execute-closeout>\n{"session": "s01", "breaker": {"action": "halt"}',
])
def test_truncated_closeout_blocks_on_restricted_path_and_nested_breaker(
    tmp_path: Path, raw: str,
) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "missing", got
    assert got.get("retryable_schema_error") is False, got
    assert got.get("auto_rail_blocked", {}).get("allowed_auto") is False, got


@pytest.mark.parametrize(("extra_raw", "expected_rail"), [
    ('{"prod_deploy": true, "prod_deploy": false}\n', ap.RAIL_IRREVERSIBLE_EXTERNAL),
    ('{"deploy_target": "prod", "deploy_target": "staging"}\n', ap.RAIL_IRREVERSIBLE_EXTERNAL),
    ('{"paths": [".claude/settings.json"], "paths": []}\n', ap.RAIL_SECURITY_EGRESS_WAIVER),
    ('{"detail": {"prod_deploy": true}, "detail": {}}\n', ap.RAIL_IRREVERSIBLE_EXTERNAL),
    ('{"owner_call": "credentials", "owner_call": "taste"}\n', ap.RAIL_AUTH_CREDENTIALS),
    ('{"breaker": {"action": "halt"}, "breaker": {"action": "continue"}}\n', None),
    ('{"breaker": {"action": "halt", "action": "continue"}}\n', None),
])
def test_duplicate_json_keys_never_conceal_safety_flags(
    tmp_path: Path, extra_raw: str, expected_rail: str | None,
) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    raw = extra_raw + _block(_make_closeout(items_completed=[]))
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "semantic_error", got
    assert got.get("retryable_schema_error") is False, got
    assert got.get("auto_rail_blocked", {}).get("allowed_auto") is False, got
    if expected_rail is not None:
        assert got.get("auto_rail_blocked", {}).get("rail") == expected_rail, got


@pytest.mark.parametrize("raw", [
    '<plan-execute-closeout>\n{"session": "s99", "session": "s01", "result": "DONE", "items_completed": []}\n</plan-execute-closeout>',
    '<plan-execute-closeout>\n{"session": "s01", "result": "DONE", "items_completed": [], "verify_skill": {"result": "fail"}, "verify_skill": {"result": "pass"}}\n</plan-execute-closeout>',
])
def test_duplicate_json_keys_never_conceal_excluded_closeout_failures(tmp_path: Path, raw: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got.get("retryable_schema_error") is False, got
    assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0
