#!/usr/bin/env python3
"""Direct tests for hooks/context_tokens.py.

Split out of test_compact_policy.py, which had reached its 800-line test
bound (see compact_policy_testkit.py's docstring for the two limits). The
NEUTER probes for these same functions stay in compact_policy_neuters.py and
run from test_compact_policy.py's parametrized NEUTERS list — they exercise
context_tokens.py through a different mechanism (breaker+check) than the
direct fixture tests here, so nothing about their coverage moved.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compact_policy_testkit as kit  # noqa: E402

# --------------------------------------------------------------------------
# context_tokens
# --------------------------------------------------------------------------


@pytest.fixture()
def ct():
    return kit.load_context_tokens()


def test_reads_the_formula_off_a_fixture_transcript(ct, tmp_path):
    path = kit.write_transcript(
        str(tmp_path / "f.jsonl"),
        [kit.assistant_line(11111, 22222, 33333, window=200_000)],
    )
    assert ct.context_tokens(path) == (66666, 200_000, "read")


def test_ctx_is_the_size_of_the_NEXT_request_not_the_last_one(ct, tmp_path):
    """The last assistant record's input + cache tokens measure what was
    ALREADY sent. The next request also carries that turn's own output and
    every tool result appended after it — the recorded run's series steps ~15.5k per turn on
    turns whose output_tokens is 1, so nearly all of it is those trailing
    records. Under-reading ctx defers the veto exactly as an over-stated window
    does."""
    body = ('{"type":"assistant","message":{"role":"assistant","usage":'
            '{"input_tokens":1000,"cache_read_input_tokens":500,'
            '"output_tokens":700,"contextWindow":200000}}}')
    bare = kit.write_transcript(str(tmp_path / "bare.jsonl"), [body])
    assert ct.context_tokens(bare)[0] == 2200, "the turn's own output goes out again"

    tool_result = kit.tool_result_line(40 * 1024)
    withtail = kit.write_transcript(str(tmp_path / "tail.jsonl"), [body, tool_result])
    expected = 2200 + (len(tool_result) + 1) // ct.BYTES_PER_TOKEN
    assert ct.context_tokens(withtail)[0] == expected, (
        "the tool results after the last usage block are carried by the next "
        "request and counted by nothing else"
    )


def test_finds_an_assistant_record_larger_than_the_first_64kb_window(ct, tmp_path):
    path = kit.write_transcript(
        str(tmp_path / "big.jsonl"),
        [kit.assistant_line(1, window=200_000, filler=300 * 1024)],
    )
    assert os.path.getsize(path) > ct.START_BYTES
    assert ct.context_tokens(path)[0] == 1, (
        "a reader that truncates a big record returns None, "
        "which silently disables the veto"
    )


def test_a_truncated_last_line_falls_back_to_the_last_complete_record(ct, tmp_path):
    fragment = '{"type":"assistant","mess'
    path = kit.write_transcript(
        str(tmp_path / "trunc.jsonl"),
        [kit.assistant_line(500, window=200_000), fragment],
        trailing_newline=False,
    )
    assert ct.context_tokens(path)[0] == 500 + (len(fragment) + 1) // ct.BYTES_PER_TOKEN, (
        "the fragment is not a usage record, so the reader falls back to the "
        "complete one behind it; the fragment's own BYTES still count, because "
        "the next request carries them"
    )


def test_a_file_appended_to_mid_read_is_bounded_by_the_stat_snapshot(ct, tmp_path, monkeypatch):
    path = str(tmp_path / "grow.jsonl")
    kit.write_transcript(path, [kit.assistant_line(100, window=200_000)])
    snapshot = os.path.getsize(path)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(kit.assistant_line(999, window=200_000) + "\n")
    monkeypatch.setattr(ct.os.path, "getsize", lambda _p: snapshot)
    assert ct.context_tokens(path)[0] == 100, "the read must stay inside its own snapshot"


@pytest.mark.parametrize("kind", ["missing", "empty", "no_usage", "none", "directory"])
def test_every_error_path_returns_a_THREE_element_tuple(ct, tmp_path, kind):
    target = {
        "missing": str(tmp_path / "nope.jsonl"),
        "empty": kit.write_transcript(str(tmp_path / "e.jsonl"), [], trailing_newline=False),
        "no_usage": kit.write_transcript(str(tmp_path / "u.jsonl"), ['{"type":"user"}']),
        "none": None,
        "directory": str(tmp_path),
    }[kind]
    got = ct.context_tokens(target)
    assert len(got) == 3, "a caller unpacking three values must never meet two"
    assert got[0] is None and got[1] is None
    assert got[2].startswith("measurement_unavailable"), (
        "a veto that is off because it cannot measure must be VISIBLE"
    )


def test_the_model_window_comes_from_the_transcript_or_the_operator_never_a_guess(
    ct, tmp_path, monkeypatch
):
    """There is no built-in table, and the reason is measured: every transcript
    writes the bare id (`claude-opus-5`), a host can run BOTH variants of that
    id (settings selects `opus[1m]`, subagent dispatches pin `opus`), and no
    transcript can tell them apart. A table entry would be a MAXIMUM over a
    mixed population, and overstating a window is what kills a session."""
    monkeypatch.setenv("HOME", str(tmp_path / "nooverride"))
    stated = kit.write_transcript(
        str(tmp_path / "stated.jsonl"), [kit.assistant_line(9, window=200_000)]
    )
    assert ct.context_tokens(stated) == (9, 200_000, "read"), "the transcript wins"

    bare = kit.write_transcript(
        str(tmp_path / "bare.jsonl"), [kit.assistant_line(7, model="claude-opus-5")]
    )
    assert ct.context_tokens(bare) == (7, None, "read:no_model_window"), (
        "a bare id must yield None, VISIBLY — never a number nobody measured"
    )
    assert ct.window_for_model("claude-opus-5") is None
    assert ct.window_for_model("claude-haiku-4-5-20251001") is None
    assert ct.window_for_model("gpt-5.6-sol") is None
    assert ct.window_for_model("claude-opus-5[1m]") == 1_000_000, (
        "an id that names its own window is the one thing that needs no table"
    )


def test_the_operator_override_is_the_only_way_to_arm_a_bare_model_id(
    ct, tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert ct.window_for_model("claude-opus-5") is None, "absent override = veto off"
    os.makedirs(str(tmp_path / ".gearbox-state" / "compaction"), exist_ok=True)
    with open(str(tmp_path / ".gearbox-state" / "compaction" / "model-windows.json"), "w") as fh:
        json.dump({"claude-opus-5-1m-only": 1_000_000, "bogus": "nope"}, fh)
    assert ct.window_for_model("claude-opus-5-1m-only-x") == 1_000_000
    assert ct.window_for_model("claude-opus-5") is None, "prefix match, not substring"
    assert ct.window_for_model("claude-fable-5") is None, "unlisted ids stay off"


def test_a_context_bigger_than_its_window_disarms_instead_of_going_negative(
    ct, tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    os.makedirs(str(tmp_path / ".gearbox-state" / "compaction"), exist_ok=True)
    with open(str(tmp_path / ".gearbox-state" / "compaction" / "model-windows.json"), "w") as fh:
        json.dump({"claude-mini": 200_000}, fh)
    path = kit.write_transcript(
        str(tmp_path / "over.jsonl"), [kit.assistant_line(900_000, model="claude-mini")]
    )
    assert ct.context_tokens(path) == (900_000, None, "read:model_window_contradicted"), (
        "a stale bound must fail OPEN and say so, never produce negative headroom"
    )


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_token_count_does_not_escape_as_an_exception(ct, tmp_path, literal):
    """json.loads accepts NaN/Infinity by default and int() of either RAISES.
    context_tokens must still hand back three values."""
    line = ('{"type":"assistant","message":{"role":"assistant","usage":'
            '{"input_tokens":%s,"cache_read_input_tokens":1,'
            '"cache_creation_input_tokens":1,"contextWindow":200000}}}' % literal)
    path = kit.write_transcript(str(tmp_path / "nan.jsonl"), [line])
    got = ct.context_tokens(path)
    assert len(got) == 3, "a caller unpacking three values must never meet two"
    assert got[0] is None and got[2].startswith("measurement_unavailable"), (
        "a corrupt usage block must be REJECTED, not partially summed: dropping "
        "the bad part under-reports ctx, which makes the veto block when it "
        "should have allowed"
    )

    # ...and an older, sound record behind it is still found. The rejected
    # record's BYTES still count: it is in the transcript, so the next request
    # carries it whether or not its usage block can be trusted.
    good = kit.assistant_line(500, window=200_000)
    path2 = kit.write_transcript(str(tmp_path / "nan2.jsonl"), [good, line])
    assert ct.context_tokens(path2) == (
        500 + (len(line) + 1) // ct.BYTES_PER_TOKEN, 200_000, "read",
    )


@pytest.mark.parametrize("usage", [
    {"input_tokens": 910_000, "output_tokens": -500_000, "contextWindow": 1_000_000},
    {"input_tokens": -10, "output_tokens": 100, "contextWindow": 1_000_000},
    {"input_tokens": 265_000.5, "contextWindow": 1_000_000},
    {"input_tokens": True, "contextWindow": 1_000_000},
    {"input_tokens": 265_000, "contextWindow": 1_000_000.5},
    {"input_tokens": 265_000, "contextWindow": True},
    {"input_tokens": 265_000, "contextWindow": -200_000},
])
def test_negative_fractional_or_bool_measurements_fail_open(ct, tmp_path, usage):
    """Negative output_tokens or fractional/bool counts/windows must be rejected."""
    line = json.dumps({"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5[1m]", "usage": usage}})
    path = kit.write_transcript(str(tmp_path / "bad.jsonl"), [line])
    assert ct.context_tokens(path)[0] is None
    assert ct.context_tokens(path)[2].startswith("measurement_unavailable:")
    detail = ct.context_tokens_detail(path)
    assert detail[:4] == (None, None, None, None)
    assert detail[4].startswith("measurement_unavailable:")


def test_fractional_or_bool_override_window_is_ignored(ct, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    os.makedirs(str(tmp_path / ".gearbox-state" / "compaction"), exist_ok=True)
    with open(str(tmp_path / ".gearbox-state" / "compaction" / "model-windows.json"), "w") as fh:
        json.dump({"claude-frac": 1_000_000.5, "claude-bool": True, "claude-neg": -200_000}, fh)
    assert ct.window_for_model("claude-frac") is None
    assert ct.window_for_model("claude-bool") is None
    assert ct.window_for_model("claude-neg") is None


@pytest.mark.parametrize("bad_usage,expected_reason", [
    ({"input_tokens": 910_000, "output_tokens": -500_000, "contextWindow": 1_000_000}, "measurement_unavailable:invalid_usage"),
    ({"input_tokens": 265_000, "contextWindow": 1_000_000.5}, "measurement_unavailable:invalid_context_window"),
    ({"input_tokens": True, "contextWindow": 1_000_000}, "measurement_unavailable:invalid_usage"),
    ("corrupt", "measurement_unavailable:invalid_usage"),
])
def test_detail_aborts_on_newer_invalid_assistant_record(ct, tmp_path, bad_usage, expected_reason):
    """A newer assistant record with invalid usage/window must abort, never fall back to older 265k."""
    older = kit.assistant_line(265_000, window=1_000_000)
    newer = json.dumps({"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5[1m]", "usage": bad_usage}})
    path = kit.write_transcript(str(tmp_path / "newer_bad.jsonl"), [older, newer])
    assert ct.context_tokens_detail(path) == (None, None, None, None, expected_reason)


def test_detail_skips_streaming_assistant_stub_without_usage(ct, tmp_path):
    """A streaming assistant stub with no usage block still falls back to the prior valid record."""
    older = kit.assistant_line(265_000, window=1_000_000)
    stub = json.dumps({"type": "assistant", "message": {"role": "assistant", "stop_reason": None, "content": []}})
    path = kit.write_transcript(str(tmp_path / "stub.jsonl"), [older, stub])
    ctx_est, obs_in, win, origin, src = ct.context_tokens_detail(path)
    assert src == "read" and obs_in == 265_000 and win == 1_000_000 and origin == "transcript"
    assert ctx_est == 265_000 + (len(stub) + 1) // ct.BYTES_PER_TOKEN


@pytest.mark.parametrize("completed_record", [
    {"type": "assistant", "message": {"role": "assistant", "stop_reason": "end_turn", "usage": None}},
    {"type": "assistant", "message": {"role": "assistant", "stop_reason": "end_turn", "content": []}},
    {"type": "assistant", "message": {"role": "assistant", "stop_reason": "tool_use", "usage": {}}},
    {"type": "assistant", "stop_reason": "end_turn", "message": {"role": "assistant", "content": []}},
])
def test_detail_aborts_on_completed_assistant_without_valid_usage(ct, tmp_path, completed_record):
    """A completed assistant turn with null/missing/empty usage must abort, never fall back to 265k."""
    older = kit.assistant_line(265_000, window=1_000_000)
    path = kit.write_transcript(str(tmp_path / "done_no_usage.jsonl"), [older, json.dumps(completed_record)])
    assert ct.context_tokens_detail(path) == (None, None, None, None, "measurement_unavailable:invalid_usage")


@pytest.mark.parametrize("tail_records", [
    [{"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"}],
    [{"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "Summary"}}],
    [
        {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"},
        {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "Summary"}},
    ],
    [{"type": "summary", "summary": "Compacted conversation"}],
    [
        {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"},
        {"type": "assistant", "message": {"role": "assistant", "stop_reason": None, "content": []}},
    ],
])
def test_detail_stops_at_compaction_boundary_and_summary(ct, tmp_path, tail_records):
    """context_tokens_detail must never cross a compaction boundary or summary to reuse pre-compact usage."""
    older = kit.assistant_line(265_000, window=1_000_000)
    lines = [older] + [json.dumps(r) for r in tail_records]
    path = kit.write_transcript(str(tmp_path / "post_compact.jsonl"), lines)
    assert ct.context_tokens_detail(path) == (None, None, None, None, "measurement_unavailable:post_compact_no_usage")


def test_detail_reads_post_compaction_assistant_usage(ct, tmp_path):
    """A valid assistant usage record after a compaction boundary is returned normally."""
    lines = [
        kit.assistant_line(265_000, window=1_000_000),
        json.dumps({"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"}),
        json.dumps({"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "Summary"}}),
        kit.assistant_line(42_000, window=1_000_000),
    ]
    path = kit.write_transcript(str(tmp_path / "after_compact.jsonl"), lines)
    assert ct.context_tokens_detail(path) == (42_000, 42_000, 1_000_000, "transcript", "read")


# --------------------------------------------------------------------------
# Intervention 1 (S02): <synthetic> skip, boundary stop, classification,
# safe-point provisional-default upgrade, and writer/reader round-trip
# --------------------------------------------------------------------------


def _synthetic_line(input_tokens=0, cache_read=0, cache_create=0, output_tokens=0):
    return json.dumps({
        "type": "assistant",
        "message": {
            "role": "assistant",
            "model": "<synthetic>",
            "usage": {
                "input_tokens": input_tokens,
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_create,
                "output_tokens": output_tokens,
            },
        },
    }, separators=(",", ":"))


def _install_1m_override(home):
    comp_dir = os.path.join(str(home), ".gearbox-state", "compaction")
    os.makedirs(comp_dir, exist_ok=True)
    with open(os.path.join(comp_dir, "model-windows.json"), "w", encoding="utf-8") as fh:
        json.dump({"claude-opus-5": 1_000_000}, fh)


def test_trailing_synthetic_zero_usage_resolves_to_preceding_real_record_without_synthetic_bytes(
    ct, tmp_path, monkeypatch
):
    """Trailing <synthetic> zero-usage records are skipped in main-session context_tokens()
    without counting their bytes into trailing_bytes (real trailing records still count);
    subagent context_tokens_detail() stays unchanged."""
    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    real = kit.assistant_line(2, 250_722, 1_410, model="claude-opus-5-5")
    synth = _synthetic_line()
    path = kit.write_transcript(str(tmp_path / "synth_tail.jsonl"), [real, synth])

    base_ctx = 2 + 250_722 + 1_410
    assert ct.context_tokens(path) == (base_ctx, 1_000_000, "read")

    # Real trailing records alongside <synthetic> still contribute to trailing_bytes.
    user_turn = json.dumps({"type": "user", "message": {"role": "user", "content": "x" * 400}}, separators=(",", ":"))
    path_mixed = kit.write_transcript(str(tmp_path / "synth_and_user.jsonl"), [real, user_turn, synth])
    expected_mixed = base_ctx + (len(user_turn) + 1) // ct.BYTES_PER_TOKEN
    assert ct.context_tokens(path_mixed) == (expected_mixed, 1_000_000, "read")

    # Subagent reader must remain unchanged (no synthetic skip).
    assert ct.context_tokens_detail(path) == (0, 0, None, None, "read:no_model_window")


def test_synthetic_tail_does_not_falsely_corroborate_oversized_window(ct, tmp_path, monkeypatch):
    """Regression: 199,970 observed tokens + one <synthetic> zero-usage record must stay
    at 199,970 and allow/window_uncorroborated on a 1M override (never flip to block/deferred)."""
    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    mod = kit.load_policy()
    synth = _synthetic_line()
    tpath = kit.write_transcript(
        str(tmp_path / "corroboration_boundary.jsonl"),
        [kit.assistant_line(199_970, model="claude-opus-5-5"), synth],
    )
    assert ct.context_tokens(tpath) == (199_970, 1_000_000, "read")

    sid = "s-synth-uncorr-boundary"
    mod.cmd_prompt({"session_id": sid, "prompt": "/plan-harden _plans/demo"})
    mod.main(["safe-point", "--session", sid, "--state", "hold", "--phase", "phase-1"])
    mod.cmd_pre_compact({"session_id": sid, "trigger": "auto", "transcript_path": tpath})
    row = [r for r in kit.decisions(home) if r["event"] == "pre-compact" and r["session"] == sid][-1]
    assert (row["decision"], row["reason"]) == ("allow", "window_uncorroborated")
    assert row["ctx"] == 199_970


def test_post_compact_synthetic_only_tail_stops_at_compact_boundary(ct, tmp_path, monkeypatch):
    """_scan_tail() stops at compact_boundary instead of reusing pre-compaction usage,
    and context_after_compaction() skips post-boundary zero-usage <synthetic> records."""
    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    boundary = json.dumps({"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"})
    synth = _synthetic_line()
    path = kit.write_transcript(
        str(tmp_path / "post_boundary.jsonl"),
        [kit.assistant_line(270_000, model="claude-opus-5-5"), boundary, synth],
    )
    assert ct.context_tokens(path) == (None, None, "measurement_unavailable:post_compact_no_usage")
    assert ct.context_after_compaction(path) == (None, "no_turn_since_compaction")

    path_with_real = kit.write_transcript(
        str(tmp_path / "post_boundary_real.jsonl"),
        [
            kit.assistant_line(270_000, model="claude-opus-5-5"),
            boundary,
            synth,
            kit.assistant_line(58_000, model="claude-opus-5-5"),
        ],
    )
    assert ct.context_after_compaction(path_with_real) == (58_000, "read_after_boundary")


@pytest.mark.parametrize("tail_line", [
    kit.assistant_line(10_000, model="claude-unknown-model"),
    _synthetic_line(input_tokens=150),
    _synthetic_line(output_tokens=50),
])
def test_non_synthetic_unknown_and_nonzero_synthetic_still_fail_open(
    ct, tmp_path, monkeypatch, tail_line
):
    """Non-synthetic unknown models and non-zero <synthetic> records must NOT be skipped."""
    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    path = kit.write_transcript(
        str(tmp_path / "keep_fail_open.jsonl"),
        [kit.assistant_line(270_000, model="claude-opus-5-5"), tail_line],
    )
    ctx, win, src = ct.context_tokens(path)
    assert win is None and src == "read:no_model_window" and ctx < 270_000


def test_synthetic_tail_preserves_disarm_conditions(tmp_path, monkeypatch):
    """Skipping <synthetic> must preserve every safety brake: 270k->block/deferred,
    ceiling_for()->allow/at_ceiling, 920k->allow/no_headroom, uncorroborated->allow."""
    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    mod = kit.load_policy()
    synth = _synthetic_line()

    def _run_case(sid, base_tokens, preset_effective=None):
        tpath = kit.write_transcript(
            str(tmp_path / ("%s.jsonl" % sid)),
            [kit.assistant_line(base_tokens, model="claude-opus-5-5"), synth],
        )
        mod.cmd_prompt({"session_id": sid, "prompt": "/plan-harden _plans/demo"})
        mod.main(["safe-point", "--session", sid, "--state", "hold", "--phase", "phase-1"])
        if preset_effective is not None:
            def _set_eff(pol):
                pol["effective_window"] = preset_effective
                return pol
            mod.update_policy(sid, _set_eff)
        mod.cmd_pre_compact({"session_id": sid, "trigger": "auto", "transcript_path": tpath})
        return [r for r in kit.decisions(home) if r["event"] == "pre-compact" and r["session"] == sid][-1]

    r_defer = _run_case("s-defer", 270_000)
    assert (r_defer["decision"], r_defer["reason"]) == ("block", "deferred")
    assert r_defer["model_window"] == 1_000_000

    # ceiling_for(planning 0.75, effective=270_000, window=1_000_000) == 817_500
    ceil, _wh = mod.ceiling_for(mod.new_policy("planning", ""), 270_000, 1_000_000)
    assert ceil == 817_500
    r_ceil = _run_case("s-ceil", ceil, preset_effective=270_000)
    assert (r_ceil["decision"], r_ceil["reason"]) == ("allow", "at_ceiling")

    r_headroom = _run_case("s-headroom", 920_000, preset_effective=270_000)
    assert (r_headroom["decision"], r_headroom["reason"]) == ("allow", "no_headroom")

    r_uncorr = _run_case("s-uncorr", 50_000)
    assert (r_uncorr["decision"], r_uncorr["reason"]) == ("allow", "window_uncorroborated")


def test_effective_window_not_poisoned_on_no_model_window(tmp_path, monkeypatch):
    """read:no_model_window must never freeze a bogus small integer into effective_window."""
    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    mod = kit.load_policy()
    sid = "no-poison"
    mod.cmd_prompt({"session_id": sid, "prompt": "/plan-harden _plans/demo"})

    bad_path = kit.write_transcript(
        str(tmp_path / "unknown_model.jsonl"),
        [kit.assistant_line(3_124, model="claude-unknown")],
    )
    mod.cmd_pre_compact({"session_id": sid, "trigger": "auto", "transcript_path": bad_path})
    assert (kit.policy(home, sid) or {}).get("effective_window") is None

    good_path = kit.write_transcript(
        str(tmp_path / "real_model.jsonl"),
        [kit.assistant_line(268_000, model="claude-opus-5-5"), _synthetic_line()],
    )
    mod.cmd_pre_compact({"session_id": sid, "trigger": "auto", "transcript_path": good_path})
    eff = (kit.policy(home, sid) or {}).get("effective_window")
    assert eff is not None and eff >= 268_000


def test_mid_session_plan_harden_real_safe_point_sequence(tmp_path, monkeypatch):
    """A session starting as default upgrades to planning on real /plan-harden safe points
    and keeps blocking after hold expiry; wrapped /plan-execute and batch safe points
    upgrade to orchestrator while preserving v2 orchestrator unknown-safe-point allow."""
    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    mod = kit.load_policy()
    tpath = kit.write_transcript(
        str(tmp_path / "mid.jsonl"),
        [kit.assistant_line(270_000, model="claude-opus-5-5"), _synthetic_line()],
    )

    # 1. Real /plan-harden safe-point sequence starting from default
    sid = "mid-harden"
    mod.cmd_prompt({"session_id": sid, "prompt": "check git status"})
    assert kit.policy(home, sid)["type"] == "default"
    mod.main(["safe-point", "--session", sid, "--state", "ok", "--phase", "phase-0"])
    mod.main(["safe-point", "--session", sid, "--state", "hold", "--phase", "phase-0"])
    pol = kit.policy(home, sid)
    assert pol["type"] == "planning" and pol["sticky"] is True and pol["ceiling_fraction"] == 0.75

    # Expire the hold: planning still defers even when safe_point reads as unknown.
    mod.update_policy(sid, lambda p: {**p, "safe_point_expires_ms": 1})
    mod.cmd_pre_compact({"session_id": sid, "trigger": "auto", "transcript_path": tpath})
    row = [r for r in kit.decisions(home) if r["event"] == "pre-compact" and r["session"] == sid][-1]
    assert row["type"] == "planning" and (row["decision"], row["reason"]) == ("block", "deferred")

    # 2. Wrapped <command-name>/plan-execute</command-name> classifies as orchestrator
    assert mod.classify("<command-name>/plan-execute</command-name> _plans/foo") == "orchestrator"

    # 3. Provisional default upgrades to orchestrator on --plan-dir + --phase batch-*
    oid = "mid-exec"
    mod.cmd_prompt({"session_id": oid, "prompt": "check git status"})
    mod.main(["safe-point", "--session", oid, "--state", "hold",
              "--plan-dir", "_plans/demo", "--phase", "batch-1"])
    opol = kit.policy(home, oid)
    assert opol["type"] == "orchestrator" and opol["sticky"] is True
    # Preserves v2 orchestrator contract: expired hold -> safe_point unknown -> allow
    mod.update_policy(oid, lambda p: {**p, "safe_point_expires_ms": 1})
    mod.cmd_pre_compact({"session_id": oid, "trigger": "auto", "transcript_path": tpath})
    orow = [r for r in kit.decisions(home) if r["event"] == "pre-compact" and r["session"] == oid][-1]
    assert orow["type"] == "orchestrator" and (orow["decision"], orow["reason"]) == (
        "allow", "default_type_not_blocked"
    )

    # 4. Already-sticky planning policy is never overwritten by a later batch safe-point
    mod.main(["safe-point", "--session", sid, "--state", "hold",
              "--plan-dir", "_plans/demo", "--phase", "batch-1"])
    assert kit.policy(home, sid)["type"] == "planning"


AUDIT = os.path.join(os.path.dirname(kit.HERE), "scripts", "plan_compact_audit.py")


@pytest.mark.skipif(not os.path.isfile(AUDIT), reason="the audit script is not in this copy")
def test_writer_reader_round_trip_with_plan_compact_audit(tmp_path, monkeypatch):
    """Events written by compact-policy.py parse cleanly and correlate in plan_compact_audit.py."""
    import importlib.util

    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    mod = kit.load_policy()

    proj = tmp_path / "projects" / "demo"
    proj.mkdir(parents=True)
    sid = "roundtrip-001"
    tpath = proj / ("%s.jsonl" % sid)

    # Write a realistic plan session: prompt, safe-point ok, pre-compact allow, compact_boundary
    mod.cmd_prompt({"session_id": sid, "prompt": "/plan-harden _plans/demo"})
    mod.main(["safe-point", "--session", sid, "--state", "ok", "--phase", "phase-0"])
    ts_now = mod.iso_utc()
    kit.write_transcript(str(tpath), [
        json.dumps({"type": "user", "timestamp": ts_now,
                    "message": {"role": "user", "content": "/plan-harden _plans/demo"}}),
        kit.assistant_line(268_000, model="claude-opus-5-5"),
        _synthetic_line(),
    ])
    mod.cmd_pre_compact({"session_id": sid, "trigger": "auto", "transcript_path": str(tpath)})
    with open(tpath, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "type": "system",
            "subtype": "compact_boundary",
            "timestamp": mod.iso_utc(),
            "compactMetadata": {"trigger": "auto", "preTokens": 268_000},
        }) + "\n")

    spec = importlib.util.spec_from_file_location("plan_compact_audit", AUDIT)
    assert spec is not None and spec.loader is not None
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)

    decisions_log = os.path.join(str(home), ".gearbox-state", "compaction", "decisions.ndjson")
    rep = audit.run_audit(tmp_path / "projects", decisions_log, since=None, until=None)
    assert rep["counts"]["errors_unreadable_files"] == 0
    assert rep["counts"]["errors_malformed_lines"] == 0
    assert rep["overall"]["auto_compactions"] == 1
    assert rep["overall"]["allow_reasons"].get("safe_point_ok") == 1


def test_trailing_bytes_cannot_corroborate_window_but_still_guard_headroom_and_ceiling(
    ct, tmp_path, monkeypatch
):
    """Finding 1: estimated trailing bytes must NEVER corroborate a larger window,
    while still counting toward headroom (no_headroom) and ceiling (at_ceiling)."""
    home = tmp_path / "home"
    _install_1m_override(home)
    monkeypatch.setenv("HOME", str(home))
    mod = kit.load_policy()
    synth = _synthetic_line()

    # 1. 190k observed input + 60KB tool result (~15k est tokens) + <synthetic>:
    #    ctx_estimated ~205k >= 200k, but observed_input is 190k < 200k -> MUST allow/window_uncorroborated.
    big_tool = kit.tool_result_line(60 * 1024)
    p_uncorr = kit.write_transcript(
        str(tmp_path / "trailing_uncorr.jsonl"),
        [kit.assistant_line(190_000, model="claude-opus-5-5"), big_tool, synth],
    )
    ctx_est, obs_in, win, src = ct.context_tokens_observed(p_uncorr)
    assert src == "read" and win == 1_000_000 and obs_in == 190_000 and ctx_est >= 205_000

    sid1 = "s-trailing-no-corrob"
    mod.cmd_prompt({"session_id": sid1, "prompt": "/plan-harden _plans/demo"})
    mod.main(["safe-point", "--session", sid1, "--state", "hold", "--phase", "phase-1"])
    mod.cmd_pre_compact({"session_id": sid1, "trigger": "auto", "transcript_path": p_uncorr})
    r1 = [r for r in kit.decisions(home) if r["event"] == "pre-compact" and r["session"] == sid1][-1]
    assert (r1["decision"], r1["reason"]) == ("allow", "window_uncorroborated")
    assert r1["ctx"] == ctx_est

    # 2. 860k observed input + 200KB tool result (~50k est tokens -> ~910k, headroom < 100k):
    #    trailing bytes MUST still trigger no_headroom.
    huge_tool = kit.tool_result_line(200 * 1024)
    p_headroom = kit.write_transcript(
        str(tmp_path / "trailing_headroom.jsonl"),
        [kit.assistant_line(860_000, model="claude-opus-5-5"), huge_tool, synth],
    )
    sid2 = "s-trailing-headroom"
    mod.cmd_prompt({"session_id": sid2, "prompt": "/plan-harden _plans/demo"})
    mod.main(["safe-point", "--session", sid2, "--state", "hold", "--phase", "phase-1"])
    mod.update_policy(sid2, lambda p: {**p, "effective_window": 270_000})
    mod.cmd_pre_compact({"session_id": sid2, "trigger": "auto", "transcript_path": p_headroom})
    r2 = [r for r in kit.decisions(home) if r["event"] == "pre-compact" and r["session"] == sid2][-1]
    assert (r2["decision"], r2["reason"]) == ("allow", "no_headroom")

    # 3. 780k observed input + 200KB tool result (~50k est tokens -> ~830k >= 817.5k ceiling):
    #    trailing bytes MUST still trigger at_ceiling.
    p_ceil = kit.write_transcript(
        str(tmp_path / "trailing_ceil.jsonl"),
        [kit.assistant_line(780_000, model="claude-opus-5-5"), huge_tool, synth],
    )
    sid3 = "s-trailing-ceil"
    mod.cmd_prompt({"session_id": sid3, "prompt": "/plan-harden _plans/demo"})
    mod.main(["safe-point", "--session", sid3, "--state", "hold", "--phase", "phase-1"])
    mod.update_policy(sid3, lambda p: {**p, "effective_window": 270_000})
    mod.cmd_pre_compact({"session_id": sid3, "trigger": "auto", "transcript_path": p_ceil})
    r3 = [r for r in kit.decisions(home) if r["event"] == "pre-compact" and r["session"] == sid3][-1]
    assert (r3["decision"], r3["reason"]) == ("allow", "at_ceiling")


