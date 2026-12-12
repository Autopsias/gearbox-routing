"""Tests for gate_policy — the per-gate block vs notify-and-continue resolver (OR-03).

The whole safety story is fail-closed: the DEFAULT is block, and
notify-and-continue is granted ONLY for an evidence-derived allowlist of gate
TYPES that also satisfy every guard. These tests lock that down so a future edit
can't silently widen auto-continue.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

import gate_policy as gp
import run_state_io as rsi

ELIGIBLE = "session_review_ack"


# ---- the happy path: an eligible, opted-in, non-checkpoint gate --------------


def test_eligible_type_default_blocks_without_optin():
    # Conservative default: an eligible type still BLOCKS until an author
    # explicitly opts in. Being on the allowlist only makes it eligible.
    assert gp.resolve_gate_policy(ELIGIBLE, {}) == "block"
    assert gp.is_notify_and_continue(ELIGIBLE, {}) is False


def test_eligible_type_explicit_opt_in():
    d = {"checkpoint_policy": "notify-and-continue"}
    assert gp.resolve_gate_policy(ELIGIBLE, d) == "notify-and-continue"


def test_bmad_elicitation_menu_is_eligible():
    d = {"checkpoint_policy": "notify-and-continue"}
    assert gp.resolve_gate_policy("bmad_elicitation_menu", d) == "notify-and-continue"
    # ...but still blocks without the opt-in.
    assert gp.resolve_gate_policy("bmad_elicitation_menu", {}) == "block"


# ---- fail-closed default: unknown / missing types block ----------------------


def test_unknown_type_blocks():
    assert gp.resolve_gate_policy("some_new_gate", {}) == "block"
    assert gp.is_notify_and_continue("some_new_gate", {}) is False


def test_unknown_type_cannot_opt_in_via_content():
    # A non-allowlisted type CANNOT escape block by setting the policy field —
    # this is a per-TYPE allowlist, never a content heuristic.
    d = {"checkpoint_policy": "notify-and-continue"}
    assert gp.resolve_gate_policy("some_new_gate", d) == "block"


def test_none_and_empty_dispatch_default_block_for_unknown():
    assert gp.resolve_gate_policy("some_new_gate", None) == "block"
    assert gp.resolve_gate_policy("some_new_gate") == "block"


# ---- absolute guards: these ALWAYS block, even on an eligible type ------------


def test_requires_human_checkpoint_always_blocks():
    d = {"requires_human_checkpoint": True, "checkpoint_policy": "notify-and-continue"}
    assert gp.resolve_gate_policy(ELIGIBLE, d) == "block"


def test_guards_irreversible_always_blocks():
    d = {"guards_irreversible": True, "checkpoint_policy": "notify-and-continue"}
    assert gp.resolve_gate_policy(ELIGIBLE, d) == "block"


def test_irreversible_flag_always_blocks():
    d = {"irreversible": True, "checkpoint_policy": "notify-and-continue"}
    assert gp.resolve_gate_policy(ELIGIBLE, d) == "block"


def test_requires_human_checkpoint_dominates_string_truthy():
    d = {"requires_human_checkpoint": "yes"}
    assert gp.resolve_gate_policy(ELIGIBLE, d) == "block"


# ---- explicit block veto on an eligible type ---------------------------------


def test_eligible_type_explicit_block_veto():
    d = {"checkpoint_policy": "block"}
    assert gp.resolve_gate_policy(ELIGIBLE, d) == "block"


def test_unrecognized_policy_token_fails_closed():
    d = {"checkpoint_policy": "maybe-continue"}
    assert gp.resolve_gate_policy(ELIGIBLE, d) == "block"


# ---- truthiness edge cases on the guard flags --------------------------------


def test_falsey_guard_values_do_not_block():
    # With an explicit opt-in present, falsey guard flags must not force a block.
    for v in (False, 0, None, "", "false", "no"):
        d = {"requires_human_checkpoint": v, "irreversible": v,
             "checkpoint_policy": "notify-and-continue"}
        assert gp.resolve_gate_policy(ELIGIBLE, d) == "notify-and-continue", v


# ---- OR-03 default-ON under --auto (full truth table) ------------------------


@pytest.mark.parametrize("gate_type", ["session_review_ack", "bmad_elicitation_menu", "unknown_gate"])
@pytest.mark.parametrize("auto_mode", [False, True])
@pytest.mark.parametrize("checkpoint_policy", ["<absent>", None, "block", "notify-and-continue", "unknown", ""])
@pytest.mark.parametrize("requires_hc", [False, True])
@pytest.mark.parametrize("guards_irrev", [False, True])
@pytest.mark.parametrize("irrev", [False, True])
def test_full_truth_table(gate_type, auto_mode, checkpoint_policy, requires_hc, guards_irrev, irrev):
    dispatch = {
        "requires_human_checkpoint": requires_hc,
        "guards_irreversible": guards_irrev,
        "irreversible": irrev,
    }
    if checkpoint_policy != "<absent>":
        dispatch["checkpoint_policy"] = checkpoint_policy

    eligible = gate_type in gp.NOTIFY_ELIGIBLE_GATE_TYPES
    guarded = requires_hc or guards_irrev or irrev
    policy_allows = (
        checkpoint_policy == "notify-and-continue"
        or (auto_mode and checkpoint_policy in ("<absent>", None))
    )
    expected = gp.NOTIFY_AND_CONTINUE if (eligible and not guarded and policy_allows) else gp.BLOCK

    assert gp.resolve_gate_policy(gate_type, dispatch, auto_mode=auto_mode) == expected
    assert gp.is_notify_and_continue(gate_type, dispatch, auto_mode=auto_mode) is (
        expected == gp.NOTIFY_AND_CONTINUE
    )


def test_auto_mode_none_dispatch_on_eligible_gate_continues():
    assert gp.resolve_gate_policy(ELIGIBLE, None, auto_mode=True) == gp.NOTIFY_AND_CONTINUE
    assert gp.is_notify_and_continue(ELIGIBLE, None, auto_mode=True) is True
    assert gp.resolve_gate_policy(ELIGIBLE, None, auto_mode=False) == gp.BLOCK
    assert gp.is_notify_and_continue(ELIGIBLE, None, auto_mode=False) is False


@pytest.mark.parametrize("bad_dispatch", ["not-a-dict", ["list"], 42, True])
def test_malformed_dispatch_fails_closed_even_under_auto_mode(bad_dispatch):
    assert gp.resolve_gate_policy(ELIGIBLE, bad_dispatch, auto_mode=True) == gp.BLOCK
    assert gp.resolve_gate_policy(ELIGIBLE, bad_dispatch, auto_mode=False) == gp.BLOCK


@pytest.mark.parametrize("bad_auto_mode", ["true", "1", 1, None, []])
def test_non_bool_auto_mode_fails_closed(bad_auto_mode):
    assert gp.resolve_gate_policy(ELIGIBLE, {}, auto_mode=bad_auto_mode) == gp.BLOCK


def test_auto_mode_string_truthy_guards_still_block():
    assert gp.resolve_gate_policy(ELIGIBLE, {"requires_human_checkpoint": "yes"}, auto_mode=True) == gp.BLOCK
    assert gp.resolve_gate_policy(ELIGIBLE, {"guards_irreversible": "true"}, auto_mode=True) == gp.BLOCK
    assert gp.resolve_gate_policy(ELIGIBLE, {"irreversible": "1"}, auto_mode=True) == gp.BLOCK


# ---- run_state_io auto_mode re-exports & log_event telemetry -----------------


def test_run_state_io_reexports_auto_mode_roundtrip(tmp_path):
    assert rsi.get_auto_mode(tmp_path) is False
    assert rsi.set_auto_mode(tmp_path, True) is True
    assert rsi.get_auto_mode(tmp_path) is True
    assert rsi.get_auto_mode(tmp_path, {"no_auto": True}) is False
    assert rsi.set_auto_mode(tmp_path, False) is False
    assert rsi.get_auto_mode(tmp_path) is False
    assert rsi.get_auto_mode(tmp_path, {"auto": True}) is True


def test_run_state_io_log_event_records_auto_mode_metadata(tmp_path):
    rsi.log_event(tmp_path, "gate_check", session_ids=["s04"])
    rsi.set_auto_mode(tmp_path, True)
    rsi.log_event(tmp_path, "gate_auto_continue", session_ids=["s04"])
    rsi.log_event(tmp_path, "explicit_override", auto_mode=False)
    rsi.set_auto_mode(tmp_path, False)
    rsi.log_event(tmp_path, "gate_blocked", session_ids=["s04"])

    rows = [json.loads(ln) for ln in (tmp_path / "run.ndjson").read_text().splitlines()]
    assert [r["event"] for r in rows] == [
        "gate_check", "gate_auto_continue", "explicit_override", "gate_blocked",
    ]
    assert [r["auto_mode"] for r in rows] == [False, True, False, False]
    assert all(isinstance(r["auto_mode"], bool) for r in rows)
    assert rows[0]["session_ids"] == ["s04"]
    assert "ts" in rows[0]


def test_run_state_io_log_event_corrupt_state_degrades_to_false(tmp_path):
    (tmp_path / "run_state.json").write_text("{not valid json")
    rsi.log_event(tmp_path, "halt_set", reason="corrupt")
    row = json.loads((tmp_path / "run.ndjson").read_text().splitlines()[-1])
    assert row["event"] == "halt_set"
    assert row["auto_mode"] is False


@pytest.mark.parametrize(
    "snippet",
    [
        "import run_state_io as r; assert callable(r.get_auto_mode) and callable(r.set_auto_mode)",
        "import auto_policy as a, run_state_io as r; assert callable(r.get_auto_mode) and callable(a.get_auto_mode)",
    ],
)
def test_run_state_io_auto_policy_import_order_no_cycle(snippet):
    scripts_dir = str(Path(__file__).resolve().parent)
    proc = subprocess.run(
        [sys.executable, "-c", snippet],
        env={"PYTHONPATH": scripts_dir},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    "flag_name",
    ["require_human_checkpoint", "requires_human_checkpoint", "guards_irreversible", "irreversible", "core_spec_cut"],
)
def test_rail4_flags_block_notify_and_continue_on_dispatch_or_session(flag_name):
    assert gp.resolve_gate_policy(ELIGIBLE, {flag_name: True}, auto_mode=True) == gp.BLOCK
    assert gp.resolve_gate_policy(ELIGIBLE, {"checkpoint_policy": "notify-and-continue"}, auto_mode=True, session={flag_name: True}) == gp.BLOCK
    assert gp.is_notify_and_continue(ELIGIBLE, {}, auto_mode=True, session={flag_name: True}) is False
