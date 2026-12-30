"""Tests for default-ON execution autonomy, tri-state CLI parsers, and rail/source logging."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

import auto_policy as ap
import auto_policy_state as aps
import run_parsers as rp
import run_state_io as rsi


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="plan-execute-test")
    sub = parser.add_subparsers(dest="cmd", required=True)
    rp._add_plan_parser(sub)
    rp._add_begin_parser(sub)
    rp._add_apply_parser(sub)
    rp._add_verify_parsers(sub)
    rp._add_land_parsers(sub)
    return parser


def _subcommand_argv(cmd: str, plan_dir: Path, extra: list[str]) -> list[str]:
    if cmd == "plan":
        return ["plan", str(plan_dir), *extra]
    if cmd == "begin":
        return ["begin", str(plan_dir), "--sessions", "s01", *extra]
    if cmd == "verify-run":
        return ["verify-run", str(plan_dir), "--session", "s01", "--gate", "lint", *extra]
    if cmd == "verify-finalize":
        return ["verify-finalize", str(plan_dir), "--session", "s01", *extra]
    raise AssertionError(f"unexpected cmd: {cmd}")


@pytest.mark.parametrize("cmd", ["plan", "begin", "verify-run", "verify-finalize"])
def test_tri_state_parsers_no_flags_default_on(tmp_path: Path, cmd: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    args = _build_parser().parse_args(_subcommand_argv(cmd, plan_dir, []))

    assert args.auto is None
    assert args.no_auto is False
    assert aps.get_auto_mode(plan_dir, args) is True
    assert aps.resolve_auto_mode_source(plan_dir, args) == "default"
    assert aps.is_explicit_auto_mode(plan_dir, args) is False


@pytest.mark.parametrize("cmd", ["plan", "begin", "verify-run", "verify-finalize"])
def test_tri_state_parsers_explicit_auto_flag(tmp_path: Path, cmd: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    args = _build_parser().parse_args(_subcommand_argv(cmd, plan_dir, ["--auto"]))

    assert args.auto is True
    assert args.no_auto is False
    assert aps.get_auto_mode(plan_dir, args) is True
    assert aps.resolve_auto_mode_source(plan_dir, args) == "explicit_flag"
    assert aps.is_explicit_auto_mode(plan_dir, args) is True


@pytest.mark.parametrize("cmd", ["plan", "begin", "verify-run", "verify-finalize"])
@pytest.mark.parametrize("opt_out_flag", ["--no-auto", "--interactive"])
def test_tri_state_parsers_opt_out_flags(tmp_path: Path, cmd: str, opt_out_flag: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    args = _build_parser().parse_args(_subcommand_argv(cmd, plan_dir, [opt_out_flag]))

    assert args.auto is None
    assert args.no_auto is True
    assert aps.get_auto_mode(plan_dir, args) is False
    assert aps.resolve_auto_mode_source(plan_dir, args) == "explicit_opt_out"
    assert aps.is_explicit_auto_mode(plan_dir, args) is False


def test_precedence_no_auto_beats_auto_and_persisted(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    aps.set_auto_mode(plan_dir, True, source="explicit_flag")

    args = _build_parser().parse_args(["begin", str(plan_dir), "--sessions", "s01", "--auto", "--interactive"])
    assert aps.get_auto_mode(plan_dir, args) is False
    assert aps.resolve_auto_mode_source(plan_dir, args) == "explicit_opt_out"
    assert aps.is_explicit_auto_mode(plan_dir, args) is False


def test_precedence_auto_false_respects_has_no_distinction(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()

    # auto=False WITHOUT no_auto attribute explicitly disables auto mode.
    only_auto_false = argparse.Namespace(auto=False)
    assert aps.get_auto_mode(plan_dir, only_auto_false) is False
    assert aps.resolve_auto_mode_source(plan_dir, only_auto_false) == "explicit_opt_out"
    assert aps.is_explicit_auto_mode(plan_dir, only_auto_false) is False

    # auto=False WITH no_auto=False falls through to persisted state / default-ON.
    with_has_no = argparse.Namespace(auto=False, no_auto=False)
    assert aps.get_auto_mode(plan_dir, with_has_no) is True
    assert aps.resolve_auto_mode_source(plan_dir, with_has_no) == "default"
    assert aps.is_explicit_auto_mode(plan_dir, with_has_no) is False


@pytest.mark.parametrize("env_val", ["0", "false", "FALSE", "off", " off "])
def test_env_disable_turns_default_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_val: str) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    monkeypatch.setenv(aps.AUTO_DEFAULT_ENV, env_val)

    assert aps.auto_default_enabled() is False
    assert aps.get_auto_mode(plan_dir) is False
    assert aps.resolve_auto_mode_source(plan_dir) == "default"
    assert aps.is_explicit_auto_mode(plan_dir) is False

    # Explicit --auto still enables auto mode even when default env is off.
    args = _build_parser().parse_args(["plan", str(plan_dir), "--auto"])
    assert aps.get_auto_mode(plan_dir, args) is True
    assert aps.resolve_auto_mode_source(plan_dir, args) == "explicit_flag"
    assert aps.is_explicit_auto_mode(plan_dir, args) is True


def test_persisted_auto_mode_source_and_legacy_state(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()

    # Default sync persists default source without claiming explicit flag.
    no_flags = _build_parser().parse_args(["plan", str(plan_dir)])
    assert aps.sync_auto_mode(plan_dir, no_flags) == (True, "default")
    persisted = json.loads((plan_dir / "run_state.json").read_text(encoding="utf-8"))
    assert persisted["auto_mode"] is True
    assert persisted["auto_mode_source"] == "default"
    assert aps.is_explicit_auto_mode(plan_dir) is False

    # Explicit flag persists and survives subsequent no-flag calls.
    explicit = _build_parser().parse_args(["plan", str(plan_dir), "--auto"])
    assert aps.sync_auto_mode(plan_dir, explicit) == (True, "explicit_flag")
    assert aps.sync_auto_mode(plan_dir, no_flags) == (True, "explicit_flag")
    assert aps.is_explicit_auto_mode(plan_dir, no_flags) is True

    # Opt-out persists and stays off across no-flag calls despite default-ON.
    opt_out = _build_parser().parse_args(["plan", str(plan_dir), "--interactive"])
    assert aps.sync_auto_mode(plan_dir, opt_out) == (False, "explicit_opt_out")
    assert aps.get_auto_mode(plan_dir, no_flags) is False
    assert aps.resolve_auto_mode_source(plan_dir, no_flags) == "explicit_opt_out"
    assert aps.is_explicit_auto_mode(plan_dir, no_flags) is False

    # Legacy run_state.json without auto_mode_source treats auto_mode=True as explicit_flag.
    legacy_dir = tmp_path / "legacy_true"
    legacy_dir.mkdir()
    (legacy_dir / "run_state.json").write_text(json.dumps({"auto_mode": True}), encoding="utf-8")
    assert aps.resolve_auto_mode_source(legacy_dir) == "explicit_flag"
    assert aps.is_explicit_auto_mode(legacy_dir) is True

    legacy_false = tmp_path / "legacy_false"
    legacy_false.mkdir()
    (legacy_false / "run_state.json").write_text(json.dumps({"auto_mode": False}), encoding="utf-8")
    assert aps.resolve_auto_mode_source(legacy_false) == "explicit_opt_out"
    assert aps.is_explicit_auto_mode(legacy_false) is False

    with pytest.raises(ValueError, match="auto_mode_source"):
        aps.set_auto_mode(plan_dir, True, source="unknown_source")


def test_truthful_ndjson_auto_mode_source_and_auto_decision_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()

    # Fresh default-ON plan logs auto_mode=True and auto_mode_source='default'.
    rsi.log_event(plan_dir, "batch_started", session_ids=["s01"])

    # Allowed tactical decision logs rail=None, allowed_auto=True, action_taken='proceed'.
    ok_rail = ap.classify_safety_rail("auto_triage", {})
    aps.record_auto_decision(
        plan_dir, "s01", "auto_triage", "retry_unit_test",
        ["retry_unit_test", "halt"], ok_rail, "Isolated unit failure.",
    )

    # Park decision logs action_taken='park'.
    park_rail = ap.classify_safety_rail("human_checkpoint", {"requires_human_checkpoint": True})
    aps.record_auto_decision(
        plan_dir, "s01", "human_checkpoint", "park_for_human",
        ["park_for_human", "halt"], park_rail, "Human decision required.",
    )

    # Explicit flag and opt-out change logged auto_mode_source truthfully.
    aps.set_auto_mode(plan_dir, True, source="explicit_flag")
    rsi.log_event(plan_dir, "explicit_check", session_ids=["s01"])
    aps.set_auto_mode(plan_dir, False, source="explicit_opt_out")
    rsi.log_event(plan_dir, "opt_out_check", session_ids=["s01"])

    rows = [json.loads(line) for line in (plan_dir / "run.ndjson").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["auto_mode"] is True
    assert rows[0]["auto_mode_source"] == "default"

    assert rows[1]["event"] == "auto_decision"
    assert rows[1]["auto_mode"] is True
    assert rows[1]["auto_mode_source"] == "default"
    assert rows[1]["rail"] is None
    assert rows[1]["allowed_auto"] is True
    assert rows[1]["action_taken"] == "proceed"

    assert rows[2]["event"] == "auto_decision"
    assert rows[2]["rail"] == 4
    assert rows[2]["allowed_auto"] is False
    assert rows[2]["action_taken"] == "park"

    assert rows[3]["auto_mode"] is True
    assert rows[3]["auto_mode_source"] == "explicit_flag"
    assert rows[4]["auto_mode"] is False
    assert rows[4]["auto_mode_source"] == "explicit_opt_out"

    # With default env disabled on a fresh plan, log_event records auto_mode=False, source='default'.
    env_off_dir = tmp_path / "env_off"
    env_off_dir.mkdir()
    monkeypatch.setenv(aps.AUTO_DEFAULT_ENV, "0")
    rsi.log_event(env_off_dir, "env_off_check")
    row = json.loads((env_off_dir / "run.ndjson").read_text(encoding="utf-8").strip())
    assert row["auto_mode"] is False
    assert row["auto_mode_source"] == "default"


@pytest.mark.parametrize(
    "bad_payload",
    [
        "{not valid json",
        json.dumps({"auto_mode": "yes"}),
        json.dumps({"auto_mode": True, "auto_mode_source": "invalid_source"}),
        json.dumps({"auto_mode": True, "auto_mode_source": 42}),
    ],
)
def test_corrupt_state_raises_and_log_event_fails_closed(tmp_path: Path, bad_payload: str) -> None:
    plan_dir = tmp_path / "corrupt"
    plan_dir.mkdir()
    (plan_dir / "run_state.json").write_text(bad_payload, encoding="utf-8")

    with pytest.raises(aps.CorruptStateError):
        aps.get_auto_mode(plan_dir)
    with pytest.raises(aps.CorruptStateError):
        aps.resolve_auto_mode_source(plan_dir)
    with pytest.raises(aps.CorruptStateError):
        aps.is_explicit_auto_mode(plan_dir)
    with pytest.raises(aps.CorruptStateError):
        aps.sync_auto_mode(plan_dir)

    # log_event degrades safely to auto_mode=False on corrupt state.
    rsi.log_event(plan_dir, "halt_set", reason="corrupt state check")
    row = json.loads((plan_dir / "run.ndjson").read_text(encoding="utf-8").splitlines()[-1])
    assert row["auto_mode"] is False
    assert row["auto_mode_source"] == "default"


@pytest.mark.parametrize(
    ("event_kind", "context", "expected_rail"),
    [
        ("prod_deploy", {"deploy_target": "production"}, 1),
        ("settings_widening", {"widens_permissions": True}, 2),
        ("auth_credentials", {"auth_required": True}, 3),
        ("human_checkpoint", {"requires_human_checkpoint": True}, 4),
    ],
)
def test_rails_1_to_4_halt_under_default_on_and_log_numeric_rail(
    tmp_path: Path, event_kind: str, context: dict[str, object], expected_rail: int,
) -> None:
    plan_dir = tmp_path / f"rail_{expected_rail}"
    plan_dir.mkdir()

    # Default-ON is active with no explicit --auto flag.
    assert aps.get_auto_mode(plan_dir) is True
    verdict = ap.classify_safety_rail(event_kind, context)
    assert verdict.allowed_auto is False

    aps.record_auto_decision(
        plan_dir, "s04", event_kind, "halt", ["proceed", "halt"], verdict, verdict.reason,
    )
    row = json.loads((plan_dir / "run.ndjson").read_text(encoding="utf-8").splitlines()[-1])
    assert row["event"] == "auto_decision"
    assert row["auto_mode"] is True
    assert row["auto_mode_source"] == "default"
    assert row["rail"] == expected_rail
    assert row["allowed_auto"] is False
    assert row["action_taken"] == "halt"


def test_shipping_deploy_rail_halts_prod_under_default_on(tmp_path: Path) -> None:
    plan_dir = tmp_path / "ship_rail"
    plan_dir.mkdir()
    blocked = ap.check_shipping_deploy_rail(plan_dir, {"name": "release", "target": "production", "argv": ["deploy"]})
    assert blocked is not None
    assert blocked["reason"] == "auto-safety-rail"
    assert blocked["extra"]["rail"] == ap.RAIL_IRREVERSIBLE_EXTERNAL
