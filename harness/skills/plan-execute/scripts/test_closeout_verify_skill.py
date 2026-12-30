"""verify_skill closeout field: no invalid shape accepted, no valid shape refused (I3)."""

import sys
from pathlib import Path

import jsonschema
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import auto_policy as ap  # noqa: E402
import closeout_pipeline as cp  # noqa: E402
from test_auto_closeout_surface import SID, _block, _fixture_tree, _make_closeout  # noqa: E402

BASE = {"session": "s02", "result": "DONE", "items_completed": ["w-01"], "items_blocked": [],
        "notes": {"w-01": "x"}}


def verify(**extra):
    return cp.semantic_verify({**BASE, **extra}, "s02", ["w-01"])["status"]


@pytest.mark.parametrize("vs", [
    {"result": "pass"},
    {"result": "pass", "reason": "ran clean", "evidence": "out.txt"},
    {"result": "fail", "reason": "1 teardown error", "waiver": "base f500721dc fails the same LEAK-SCAN check"},
    {"result": "not_run", "reason": "diff is docs only"},
])
def test_valid_shapes_are_accepted(vs):
    assert verify(verify_skill=vs) == "ok"


def test_missing_field_is_accepted():
    assert verify() == "ok"


@pytest.mark.parametrize("vs", [
    "pass", ["pass"], None, {}, {"result": "PASS"}, {"result": "maybe"},
    {"result": "not_run"}, {"result": "not_run", "reason": "  "}, {"result": "not_run", "reason": 3},
    {"result": "fail"}, {"result": "fail", "reason": ""}, {"result": "pass", "reason": 5},
    {"result": "fail", "reason": "10 tests failed"},  # DONE on a failed verify, no waiver
    {"result": "fail", "reason": "10 tests failed", "waiver": " "}, {"result": "pass", "waiver": 3},
])
def test_invalid_shapes_are_violations(vs):
    got = cp.semantic_verify({**BASE, "verify_skill": vs}, "s02", ["w-01"])
    assert got["status"] == "semantic_error"
    assert any("verify_skill" in m for m in got["violations"])


def test_fail_does_not_refuse_a_blocked_closeout():
    data = {"session": "s02", "result": "BLOCKED", "items_completed": [], "items_blocked": ["w-01"],
            "notes": {"w-01": "x"}, "verify_skill": {"result": "fail", "reason": "10 tests failed"}}
    assert cp.semantic_verify(data, "s02", ["w-01"])["status"] == "ok"


def test_change_exercised_requires_execution_evidence():
    claim = {"result": "pass", "coverage": "change_exercised",
             "journey_ids": ["login"], "tested_config": "defaults"}
    assert any("execution evidence" in m for m in cp.verify_skill_violations({"verify_skill": claim}))
    for empty in ("", " ", [], [""], None):
        data = {"verify_skill": {**claim, "evidence": empty}, "evidence": []}
        assert cp.verify_skill_violations(data), empty
    assert not cp.verify_skill_violations({"verify_skill": {**claim, "evidence": "3 passed"}})
    assert not cp.verify_skill_violations({"verify_skill": claim, "evidence": ["_evidence/run.txt"]})


@pytest.mark.parametrize("vs", [
    {"result": "pass", "coverage": "smoke_only"},
    {"result": "pass", "coverage": "change_exercised"},
    {"result": "pass", "coverage": "full"},
    {"result": "pass", "journey_ids": "j1", "tested_config": 3, "blind_spot": 1},
    {"result": "pass", "coverage": "smoke_only", "blind_spot": "x", "evidence": ""},
])
def test_auto_coverage_violation_gets_one_repair(tmp_path: Path, vs: dict) -> None:
    ap.set_auto_mode(tmp_path, True)
    raw = _block(_make_closeout(verify_skill=vs))
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=tmp_path, schema_repair_attempts=0)
    assert got["status"] == "semantic_error", got
    assert got.get("retryable_schema_error") is True, got


def test_verify_skill_text_evidence_is_not_a_restricted_path(tmp_path: Path) -> None:
    ap.set_auto_mode(tmp_path, True)
    vs = {"result": "pass", "coverage": "smoke_only"}
    for text in (".env", [".env"]):
        raw = _block(_make_closeout(verify_skill={**vs, "evidence": text}))
        got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=tmp_path, schema_repair_attempts=0)
        assert got.get("retryable_schema_error") is True, got
    # Positive control: the same name as closeout-level evidence still trips the rail.
    raw = _block(_make_closeout(verify_skill=vs, evidence=[".env"]))
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=tmp_path, schema_repair_attempts=0)
    assert got.get("retryable_schema_error") is False and got.get("auto_rail_blocked"), got


@pytest.mark.parametrize(("extra", "blocked"), [
    ({"verify_skill_evidence": 3}, False),
    ({"verify_skill_evidence": True}, False),
    ({"verify_skill_evidence": [".env", 3]}, False),
    ({"verify_skill_evidence": {"deploy_target": "production"}}, True),
    ({"evidence": "run.txt"}, True),  # a scalar is not a path list
    ({"evidence": "run.txt, .env"}, True),
    ({"evidence": ".env"}, True),
])
def test_only_closeout_evidence_names_paths(tmp_path: Path, extra: dict, blocked: bool) -> None:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    ap.set_auto_mode(plan_dir, True)
    vs = {"result": "pass", "coverage": "smoke_only"}
    if "verify_skill_evidence" in extra:
        vs["evidence"] = extra.pop("verify_skill_evidence")
    raw = _block(_make_closeout(session=SID, items_completed=["item-1"], verify_skill=vs, **extra))
    got = cp.run_pipeline(raw, SID, ["item-1"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert bool(got.get("auto_rail_blocked")) is blocked, got


@pytest.mark.parametrize("config", ['"flags {a: 1}"', '"a \\" } b"', '{"flag": true}'])
def test_truncated_failed_verify_is_never_repaired(tmp_path: Path, config: str) -> None:
    (tmp_path / "fail").mkdir()
    (tmp_path / "pass").mkdir()
    ap.set_auto_mode(tmp_path / "fail", True)
    ap.set_auto_mode(tmp_path / "pass", True)
    head = '<plan-execute-closeout>\n{"session": "s01", "result": "DONE", "verify_skill": {"tested_config": '
    for result, repairable in (("fail", False), ("pass", True)):
        raw = f'{head}{config}, "result": "{result}"}}, "notes": {{'
        got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=tmp_path / result, schema_repair_attempts=0)
        assert bool(got.get("retryable_schema_error")) is repairable, got


_HEAD = '<plan-execute-closeout>\n{"session": "s01", "result": "DONE", "verify_skill": {'


@pytest.mark.parametrize("body", [
    '"a": {"b": {"c": 1}}, "result": "fail"}, "notes": {',  # nested object
    '"reason": "a { b", "result": "fail"}, "notes": {',  # brace in a string
    '"reason": "a 12" disk", "result": "fail"}, "notes": {',  # stray quote in a string
    '"result": "fail", "waiver": "owner"}, "notes": {',  # waiver in unparsed text
    '"result": "fail"}, "notes": {"waiver": "x", "y": {',  # waiver elsewhere
])
def test_unparsed_failed_verify_refuses_repair(tmp_path: Path, body: str) -> None:
    ap.set_auto_mode(tmp_path, True)
    got = cp.run_pipeline(_HEAD + body, "s01", ["wake-02"], plan_dir=tmp_path, schema_repair_attempts=0)
    assert not got.get("retryable_schema_error"), got


def test_parsed_waived_failure_is_still_repairable(tmp_path: Path) -> None:
    ap.set_auto_mode(tmp_path, True)
    vs = {"result": "fail", "reason": "r", "waiver": "base abc fails too", "coverage": "smoke_only"}
    got = cp.run_pipeline(_block(_make_closeout(verify_skill=vs)), "s01", ["wake-02"], plan_dir=tmp_path,
                          schema_repair_attempts=0)
    assert got.get("retryable_schema_error") is True, got


@pytest.mark.parametrize("vs", [
    {"result": "pass", "evidence": {"log": "out.txt"}},
    {"result": "pass", "evidence": 3},
    {"result": "pass", "coverage": ""},
])
def test_generated_schema_accepts_legacy_verify_skill(vs: dict) -> None:
    session = {"id": "s02", "items": ["w-01"]}
    schema = cp.build_closeout_schema({"sessions": [session]}, [session])
    jsonschema.validate({**BASE, "verify_skill": vs}, schema)
    assert verify(verify_skill=vs) == "ok"
