"""EXE-03 — tokens and cost per attempt, from transcript to ledger to retro report.

Route-at-dispatch contract rule 6. Every fixture below is cut from a REAL file of
its kind on this machine (s07), trimmed to the fields the parser reads:

  * CLAUDE_JSON — evals/routing/s09-fable-effort-canary/results/trial-5-xhigh.json
    (a headless `claude -p --output-format json` result; `result` text shortened).
  * AGENT_PARTIAL — an Agent-tool subagent transcript (subagents/agent-<id>.jsonl):
    three API messages, none with its final `stop_reason` line on disk.
  * WORKFLOW_FINAL — a Workflow member transcript
    (subagents/workflows/<wf>/agent-<id>.jsonl): every message has its final line.
  * CODEX_JSON — a `codex exec --json` stdout log, plain-text log lines included.

Values are asserted EXACTLY, never for presence: a chain that silently degrades
to source "unavailable" must fail here, not read as "no data".

Run: pytest skills/plan-execute/scripts/test_usage_ledger.py -q
"""
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[2]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "skills" / "routing-retro" / "scripts"))

import apply_guards  # noqa: E402
import attestation  # noqa: E402
import model_prices  # noqa: E402
import outcomes as outc  # noqa: E402
import run  # noqa: E402
import run_state_io as rsi  # noqa: E402
from test_outcomes import SESS, make_plan  # noqa: E402

import aggregate_outcomes as ao  # noqa: E402
import render_report  # noqa: E402
from retro_test_helpers import SSOT_FIXTURE, _rec  # noqa: E402

CLAUDE_JSON = {
    "type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
    "total_cost_usd": 0.04747199999999999, "result": "Light rope A at both ends",
    "usage": {"input_tokens": 2, "cache_creation_input_tokens": 0,
              "cache_read_input_tokens": 33518, "output_tokens": 265,
              "output_tokens_details": {"thinking_tokens": 116}},
    "modelUsage": {
        "claude-haiku-4-5-20251001": {"inputTokens": 579, "outputTokens": 21,
                                      "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0,
                                      "costUSD": 0.0006839999999999999},
        "claude-fable-5": {"inputTokens": 2, "outputTokens": 265, "cacheReadInputTokens": 33518,
                           "cacheCreationInputTokens": 0, "costUSD": 0.046787999999999996},
    },
}


def _msg(mid, stop, out, cread, ccreate, block="tool_use"):
    return {"type": "assistant", "message": {
        "id": mid, "model": "claude-opus-5-5", "stop_reason": stop, "content": [{"type": block}],
        "usage": {"input_tokens": 2, "output_tokens": out, "cache_read_input_tokens": cread,
                  "cache_creation_input_tokens": ccreate}}}


AGENT_PARTIAL = [
    {"type": "user", "message": {"role": "user", "content": "prompt"}},
    _msg("msg_011CfYJucR9SSk6vRfbj5UEv", None, 8, 0, 65087, "thinking"),
    _msg("msg_011CfYJucR9SSk6vRfbj5UEv", None, 8, 0, 65087),
    {"type": "attachment", "attachment": {"type": "hook"}},
    _msg("msg_011CfYJuvzbywpNxtdELhUZg", None, 16, 65087, 23545),
    _msg("msg_011CfYJvEFRXWBfRqUYRyggP", None, 8, 88632, 5893, "thinking"),
    _msg("msg_011CfYJvEFRXWBfRqUYRyggP", None, 8, 88632, 5893),
]
WORKFLOW_FINAL = [
    {"type": "user", "message": {"role": "user", "content": "prompt"}},
    _msg("msg_011CfSjZ2jfwzqk6MYfwobdF", "tool_use", 181, 20830, 22260),
    _msg("msg_011CfSjZH7d2HaSSQccU2Ty2", "tool_use", 116, 43090, 6241),
    _msg("msg_011CfSjZR2cmknCTsTBh4jdL", None, 5, 49331, 24958, "thinking"),
    _msg("msg_011CfSjZR2cmknCTsTBh4jdL", "tool_use", 1944, 49331, 24958),
    _msg("msg_011CfSjZR2cmknCTsTBh4jdL", None, 5, 49331, 24958),  # a late snapshot never wins
]
CODEX_TURN = {"type": "turn.completed", "usage": {
    "input_tokens": 2544789, "cached_input_tokens": 2417664, "cache_write_input_tokens": 0,
    "output_tokens": 21855, "reasoning_output_tokens": 12093}}
CODEX_JSON = "\n".join([
    "2026-09-03T23:15:19.374147Z ERROR codex_models_manager::manager: failed to load models cache",
    json.dumps({"type": "thread.started", "thread_id": "01a0698e-3c5a-7193-adb1-2414f6f34cb8"}),
    json.dumps({"type": "turn.started"}),
    json.dumps({"type": "item.completed", "item": {"id": "item_0", "type": "error"}}),
    json.dumps(CODEX_TURN),
]) + "\n"

# $/MTok. claude-fable-5 carries the SSOT's rates: priced, the claude-json fixture
# reproduces its own reported costUSD (2*10 + 265*50 + 33518*1.00 = 46,788 µ$).
TABLE = {"claude-fable-5": (10.0, 50.0, 1.0), "claude-opus-5-5": (4.0, 20.0, 0.2, 5.0, 8.0),
         "gpt-codex-test": (1.25, 10.0, 0.125)}


def _jsonl(path, events):
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    return str(path)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger" / "outcomes.ndjson"
    monkeypatch.setenv(outc.LEDGER_PATH_ENV, str(ledger))
    monkeypatch.setattr(attestation, "_price_table", lambda: (TABLE, model_prices.rates))
    return ledger


def _ledger(path):
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]


def _dispatch_and_record(plan_dir, transcript, backend="claude", agent="agent-1"):
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])
    run.cmd_record_receipt(plan_dir, "s01", agent, transcript, backend)


# --------------------------------------------------------------------------
# Transcript parsing — one real shape each
# --------------------------------------------------------------------------
def test_claude_json_usage_is_the_served_models_with_its_reported_cost(tmp_path):
    path = tmp_path / "result.json"
    path.write_text(json.dumps(CLAUDE_JSON))
    attested, usage = attestation.read_transcript("claude", str(path))
    assert attested == {"model": "claude-fable-5", "reasoning": None}
    assert usage == {"input_tokens": 2, "output_tokens": 265, "cache_read_tokens": 33518,
                     "cache_creation_tokens": 0, "cost_usd": 0.046787999999999996,
                     "cost_source": "reported", "source": "claude-json", "scope": "worker"}


def test_agent_transcript_with_snapshot_lines_leaves_output_and_cost_null(tmp_path):
    """Measured: a message with no final line records a streaming snapshot of
    output_tokens (8 for a 4,000-character turn). Summing snapshots would price
    a fraction of the output, so output is null, never partial."""
    attested, usage = attestation.read_transcript("claude", _jsonl(tmp_path / "a.jsonl", AGENT_PARTIAL))
    assert attested == {"model": "claude-opus-5-5", "reasoning": None}
    assert usage == {"input_tokens": 6, "output_tokens": None, "cache_read_tokens": 153719,
                     "cache_creation_tokens": 94525, "cost_usd": None, "cost_source": "none",
                     "source": "subagent-transcript", "scope": "worker"}


def test_workflow_member_transcript_counts_each_message_once_from_its_final_line(tmp_path):
    attested, usage = attestation.read_transcript("claude", _jsonl(tmp_path / "w.jsonl", WORKFLOW_FINAL))
    assert attested["model"] == "claude-opus-5-5"
    assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"],
            usage["cache_creation_tokens"]) == (6, 2241, 113251, 53459)
    assert usage["source"] == "subagent-transcript"
    # 6*4 + 2241*20 + 113251*0.2 + 53459*5 (all 5m: no TTL split in the transcript) = 334,789.2 µ$
    priced = attestation.price(usage, "claude-opus-5-5", TABLE, model_prices.rates)
    assert (priced["cost_usd"], priced["cost_source"]) == (0.334789, "model_prices")


def test_cache_creation_splits_5m_and_1h_when_the_transcript_reports_it(tmp_path):
    ev = _msg("m1", "end_turn", 100, 0, 1000, block="text")
    ev["message"]["usage"]["cache_creation"] = {"ephemeral_5m_input_tokens": 400,
                                                "ephemeral_1h_input_tokens": 600}
    _, usage = attestation.read_transcript("claude", _jsonl(tmp_path / "s.jsonl", [AGENT_PARTIAL[0], ev]))
    assert usage["cache_creation_tokens"] == 1000 and usage["cache_creation_1h_tokens"] == 600
    priced = attestation.price(usage, "claude-opus-5-5", TABLE, model_prices.rates)
    # 2*4 + 100*20 + 400*5 + 600*8 = 8,808 µ$; all-5m would read 7,008
    assert priced["cost_usd"] == 0.008808
    # a 3-tuple row (no write rates) still refuses to price cache creation
    assert attestation.price(usage, "claude-fable-5", TABLE, model_prices.rates)["cost_usd"] is None


def test_codex_input_is_non_cached_and_turns_are_summed(tmp_path):
    path = tmp_path / "codex.log.jsonl"
    path.write_text(CODEX_JSON)
    attested, usage = attestation.read_transcript("codex", str(path))
    assert attested is None  # no served-model field in any codex event
    assert usage == {"input_tokens": 127125, "output_tokens": 21855, "cache_read_tokens": 2417664,
                     "cache_creation_tokens": 0, "cost_usd": None, "cost_source": "none",
                     "source": "codex-json", "scope": "worker"}
    path.write_text(CODEX_JSON + json.dumps(CODEX_TURN) + "\n")  # a second turn
    _, twice = attestation.read_transcript("codex", str(path))
    assert (twice["input_tokens"], twice["output_tokens"], twice["cache_read_tokens"]) == (
        254250, 43710, 4835328)


def test_codex_priced_cost_counts_cached_tokens_once(tmp_path):
    path = tmp_path / "codex.log.jsonl"
    path.write_text(CODEX_JSON)
    _, usage = attestation.read_transcript("codex", str(path))
    priced = attestation.price(usage, "gpt-codex-test", TABLE, model_prices.rates)
    # 127125*1.25 + 21855*10 + 2417664*0.125 = 679,664.25 µ$. Billing the raw
    # input_tokens as well would read 3,701,744 µ$.
    assert priced["cost_usd"] == 0.679664
    assert priced["cost_source"] == "model_prices"


def test_codex_without_cache_write_count_leaves_input_and_cost_unknown(tmp_path):
    path = tmp_path / "codex.log.jsonl"
    turn = {**CODEX_TURN, "usage": {k: v for k, v in CODEX_TURN["usage"].items()
                                    if k != "cache_write_input_tokens"}}
    path.write_text(CODEX_JSON.replace(json.dumps(CODEX_TURN), json.dumps(turn)))
    _, usage = attestation.read_transcript("codex", str(path))
    # Unknown writes may sit inside input_tokens: never report a guessed non-cached count.
    assert (usage["input_tokens"], usage["cache_creation_tokens"]) == (None, None)
    assert (usage["output_tokens"], usage["cache_read_tokens"]) == (21855, 2417664)
    priced = attestation.price(usage, "gpt-codex-test", TABLE, model_prices.rates)
    assert (priced["cost_usd"], priced["cost_source"]) == (None, "none")


def test_price_never_uses_an_unknown_model_or_a_missing_count():
    usage = dict(attestation.UNAVAILABLE, input_tokens=2, output_tokens=265, cache_read_tokens=33518,
                 cache_creation_tokens=0, source="claude-json")
    assert attestation.price(usage, None, TABLE, model_prices.rates)["cost_source"] == "none"
    assert attestation.price(usage, "sonnet", TABLE, model_prices.rates)["cost_usd"] is None  # alias
    assert attestation.price(dict(usage, output_tokens=None), "claude-fable-5", TABLE,
                             model_prices.rates)["cost_usd"] is None
    assert attestation.price(usage, "claude-fable-5", TABLE, model_prices.rates)["cost_usd"] == 0.046788


# --------------------------------------------------------------------------
# Receipt -> ledger (record-receipt, then the real outcomes.write)
# --------------------------------------------------------------------------
def test_claude_json_usage_reaches_the_ledger(tmp_path, isolated):
    plan_dir = make_plan(tmp_path, [SESS])
    path = tmp_path / "result.json"
    path.write_text(json.dumps(CLAUDE_JSON))
    _dispatch_and_record(plan_dir, str(path))
    outc.write(plan_dir, "s01", resolution="unit", result="done_unverified", verified=False)
    rec = _ledger(isolated)[0]
    assert rec["usage"] == {"input_tokens": 2, "output_tokens": 265, "cache_read_tokens": 33518,
                            "cache_creation_tokens": 0, "cost_usd": 0.046787999999999996,
                            "cost_source": "reported", "source": "claude-json", "scope": "worker"}


def test_unreported_cost_is_priced_against_the_served_id(tmp_path, isolated):
    data = json.loads(json.dumps(CLAUDE_JSON))
    del data["modelUsage"]["claude-fable-5"]["costUSD"]
    plan_dir = make_plan(tmp_path, [SESS])  # authored alias: sonnet
    path = tmp_path / "result.json"
    path.write_text(json.dumps(data))
    _dispatch_and_record(plan_dir, str(path))
    outc.write(plan_dir, "s01", resolution="unit", result="done_unverified", verified=False)
    usage = _ledger(isolated)[0]["usage"]
    assert (usage["cost_usd"], usage["cost_source"]) == (0.046788, "model_prices")


def test_agent_and_codex_tokens_reach_the_ledger(tmp_path, isolated):
    plan_dir = make_plan(tmp_path, [SESS])
    _dispatch_and_record(plan_dir, _jsonl(tmp_path / "w.jsonl", WORKFLOW_FINAL))
    outc.write(plan_dir, "s01", resolution="a", result="rework", verified=False, attempt=1)
    codex = tmp_path / "codex.log.jsonl"
    codex.write_text(CODEX_JSON)
    _dispatch_and_record(plan_dir, str(codex), backend="codex", agent="agent-2")
    outc.write(plan_dir, "s01", resolution="b", result="done_unverified", verified=False, attempt=2)
    first, second = (r["usage"] for r in _ledger(isolated))
    assert (first["source"], first["output_tokens"], first["cache_creation_tokens"],
            first["cost_source"]) == ("subagent-transcript", 2241, 53459, "model_prices")
    assert (second["source"], second["input_tokens"], second["cache_read_tokens"],
            second["cost_usd"]) == ("codex-json", 127125, 2417664, None)


def test_resumed_builder_charges_only_the_new_part_of_its_transcript(tmp_path, isolated):
    plan_dir = make_plan(tmp_path, [SESS])
    path = tmp_path / "agent-1.jsonl"
    _dispatch_and_record(plan_dir, _jsonl(path, WORKFLOW_FINAL[:2]))
    outc.write(plan_dir, "s01", resolution="a", result="rework", verified=False, attempt=1)
    _dispatch_and_record(plan_dir, _jsonl(path, WORKFLOW_FINAL))
    outc.write(plan_dir, "s01", resolution="b", result="rework", verified=False, attempt=2)
    _dispatch_and_record(plan_dir, str(path))  # re-recorded id: the agent did no work
    outc.write(plan_dir, "s01", resolution="c", result="done_unverified", verified=False, attempt=3)
    first, second, third = (r["usage"] for r in _ledger(isolated))
    counts = lambda u: tuple(u[k] for k in attestation._TOKENS)  # noqa: E731
    assert counts(first) == (2, 181, 20830, 22260)
    assert counts(second) == (4, 2060, 92421, 31199)
    assert counts(third) == (0, 0, 0, 0)
    assert third["cost_usd"] == 0.0
    _, whole = attestation.read_transcript("claude", str(path))
    assert [sum(c) for c in zip(counts(first), counts(second))] == list(counts(whole))
    assert first["cost_usd"] + second["cost_usd"] == pytest.approx(
        attestation.price(whole, "claude-opus-5-5", TABLE, model_prices.rates)["cost_usd"])


def test_rerecording_one_dispatch_keeps_its_slice(tmp_path, isolated):
    plan_dir = make_plan(tmp_path, [SESS])
    path = tmp_path / "agent-1.jsonl"
    _dispatch_and_record(plan_dir, _jsonl(path, WORKFLOW_FINAL[:2]))
    _dispatch_and_record(plan_dir, _jsonl(path, WORKFLOW_FINAL))
    run.cmd_record_receipt(plan_dir, "s01", "agent-1", str(path), "claude")  # same dispatch again
    outc.write(plan_dir, "s01", resolution="b", result="done_unverified", verified=False, attempt=2)
    assert _ledger(isolated)[0]["usage"]["output_tokens"] == 2060


def test_a_new_agent_and_a_codex_id_reuse_are_charged_whole(tmp_path, isolated):
    plan_dir = make_plan(tmp_path, [SESS])
    _dispatch_and_record(plan_dir, _jsonl(tmp_path / "a.jsonl", WORKFLOW_FINAL))
    _dispatch_and_record(plan_dir, _jsonl(tmp_path / "b.jsonl", WORKFLOW_FINAL), agent="agent-2")
    outc.write(plan_dir, "s01", resolution="a", result="rework", verified=False, attempt=2)
    # A codex receipt's agent id is the session id, so the id repeats across separate streams.
    codex = tmp_path / "codex.log.jsonl"
    codex.write_text(CODEX_JSON)
    _dispatch_and_record(plan_dir, str(codex), backend="codex", agent="s01")
    _dispatch_and_record(plan_dir, str(codex), backend="codex", agent="s01")
    outc.write(plan_dir, "s01", resolution="b", result="done_unverified", verified=False, attempt=4)
    fresh, codex_row = (r["usage"] for r in _ledger(isolated))
    assert fresh["output_tokens"] == 2241
    assert codex_row["cache_read_tokens"] == 2417664


def test_a_transcript_that_shrank_leaves_the_slice_unknown(tmp_path, isolated):
    plan_dir = make_plan(tmp_path, [SESS])
    path = tmp_path / "agent-1.jsonl"
    _dispatch_and_record(plan_dir, _jsonl(path, WORKFLOW_FINAL))
    _dispatch_and_record(plan_dir, _jsonl(path, WORKFLOW_FINAL[:2]))
    outc.write(plan_dir, "s01", resolution="a", result="done_unverified", verified=False, attempt=2)
    usage = _ledger(isolated)[0]["usage"]
    assert (usage["output_tokens"], usage["cost_usd"], usage["cost_source"]) == (None, None, "none")


def test_no_receipt_and_stale_receipt_both_read_unavailable_with_null_counts(tmp_path, isolated):
    plan_dir = make_plan(tmp_path, [SESS])
    outc.write(plan_dir, "s01", resolution="a", result="rework", verified=False, attempt=1)
    path = tmp_path / "result.json"
    path.write_text(json.dumps(CLAUDE_JSON))
    _dispatch_and_record(plan_dir, str(path))
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])  # re-dispatch, no receipt
    outc.write(plan_dir, "s01", resolution="b", result="done_unverified", verified=False, attempt=2)
    for rec in _ledger(isolated):
        assert rec["usage"] == attestation.UNAVAILABLE


# --------------------------------------------------------------------------
# Ledger -> /routing-retro aggregate -> rendered report
# --------------------------------------------------------------------------
def _usage(cost):
    return dict(attestation.UNAVAILABLE, input_tokens=1, output_tokens=1, cache_read_tokens=0,
                cache_creation_tokens=0, cost_usd=cost, cost_source="reported", source="claude-json")


def test_ledger_to_report_shows_cost_per_attempt_and_per_completed_session(tmp_path, isolated):
    plan_dir = make_plan(tmp_path, [SESS])
    path = tmp_path / "result.json"
    path.write_text(json.dumps(CLAUDE_JSON))
    _dispatch_and_record(plan_dir, str(path))
    outc.write(plan_dir, "s01", resolution="a", result="rework", verified=False, attempt=1)
    _dispatch_and_record(plan_dir, str(path), agent="agent-2")
    outc.write(plan_dir, "s01", resolution="b", result="passed", verified=True, attempt=2)
    ssot = tmp_path / "model-routing.yaml"
    ssot.write_text(SSOT_FIXTURE)
    agg = ao.run(isolated, ssot)
    assert agg["cost_cells"] == [{
        "task_class": "standard_build", "model_ran": "claude-fable-5", "reasoning_ran": "high",
        "attempts": 2, "attempts_with_usage": 2, "attempts_with_cost": 2,
        "median_cost_per_attempt": 0.046788, "completed_sessions": 1,
        "median_cost_per_completed_session": 0.093576, "incomplete_cost_sessions": 0}]
    html = render_report.render(agg)
    assert "0.046788 USD" in html and "0.093576 USD" in html


def test_cheap_cell_that_escalates_costs_more_per_completed_session(tmp_path):
    """Operator decision: a cheap cell that fails and escalates is not
    cheap. Sonnet@medium fails at $0.50 and escalates to Opus@high at $3.00; a
    session that starts on Opus@high passes first time at $2.00. Per attempt
    Sonnet looks cheaper; per completed session it is the dearer cell."""
    cheap = dict(task_class="standard_build", model_ran="sonnet", reasoning_ran="medium")
    dear = dict(task_class="standard_build", model_ran="opus", reasoning_ran="high")
    records = [
        _rec(session="s01", attempt=1, result="rework", usage=_usage(0.5), **cheap),
        _rec(session="s01", attempt=2, result="passed", usage=_usage(3.0), **dear),
        _rec(session="s02", attempt=1, result="passed", usage=_usage(2.0), **dear),
        # incomplete-cost: one attempt carries no cost, so the session stays out
        _rec(session="s03", attempt=1, result="rework", usage=attestation.UNAVAILABLE, **cheap),
        _rec(session="s03", attempt=2, result="passed", usage=_usage(1.0), **cheap),
    ]
    ledger = tmp_path / "outcomes.ndjson"
    ledger.write_text("".join(json.dumps(r) + "\n" for r in records))
    ssot = tmp_path / "model-routing.yaml"
    ssot.write_text(SSOT_FIXTURE)
    cells = {(c["model_ran"], c["reasoning_ran"]): c for c in ao.run(ledger, ssot)["cost_cells"]}
    s, o = cells[("sonnet", "medium")], cells[("opus", "high")]
    assert (s["median_cost_per_attempt"], o["median_cost_per_attempt"]) == (0.75, 2.5)
    assert (s["median_cost_per_completed_session"], s["completed_sessions"],
            s["incomplete_cost_sessions"]) == (3.5, 1, 1)
    assert (o["median_cost_per_completed_session"], o["completed_sessions"]) == (2.0, 1)
    assert s["median_cost_per_completed_session"] > o["median_cost_per_completed_session"]
    assert (s["attempts"], s["attempts_with_usage"], s["attempts_with_cost"]) == (3, 2, 2)


# --------------------------------------------------------------------------
# A label on an attempt that no agent did
# --------------------------------------------------------------------------
def _agent_jsonl(path, timestamp):
    path.write_text(json.dumps({"type": "assistant", "timestamp": timestamp, "message": {
        "id": "m1", "model": "claude-opus-5-5", "stop_reason": "end_turn",
        "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n")
    return str(path)


def _closeout(tmp_path):
    out = tmp_path / "closeout.txt"
    out.write_text("no closeout block here")
    return str(out)




def test_no_agent_request_after_begin_is_refused_and_apply_repeats_it(tmp_path, isolated, capsys):
    plan_dir = make_plan(tmp_path, [SESS])
    path = _agent_jsonl(tmp_path / "agent-1.jsonl", "2026-01-01T00:00:00Z")
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])
    with pytest.raises(SystemExit):  # the very first attempt: the agent ran before `begin`
        run.cmd_record_receipt(plan_dir, "s01", "agent-1", path, "claude")
    assert json.loads(capsys.readouterr().out)["failure"] == "inline-fix-unlabelled"
    assert rsi.get_receipt(plan_dir, "s01") is None
    with pytest.raises(SystemExit):
        run.cmd_apply(plan_dir, "s01", _closeout(tmp_path))
    assert json.loads(capsys.readouterr().out)["failure"] == "inline-fix-unlabelled"


def test_the_reason_label_passes_apply_and_reaches_the_ledger(tmp_path, isolated, capsys):
    plan_dir = make_plan(tmp_path, [SESS])
    path = _agent_jsonl(tmp_path / "agent-1.jsonl", "2026-01-01T00:00:00Z")
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])
    with pytest.raises(SystemExit):
        run.cmd_record_receipt(plan_dir, "s01", "agent-1", path, "claude", inline_fix="   ")  # blank is no reason
    run.cmd_record_receipt(plan_dir, "s01", "agent-1", path, "claude", inline_fix="one-line test fix")
    assert rsi.get_receipt(plan_dir, "s01")["inline_fix"] == "one-line test fix"
    assert apply_guards.unlabelled_inline_fix(plan_dir, "s01") is None
    outc.write(plan_dir, "s01", resolution="a", result="rework", verified=False, attempt=1)
    assert _ledger(isolated)[0]["inline_fix"] == "one-line test fix"


def test_a_new_begin_clears_a_refused_receipt(tmp_path, isolated, capsys):
    plan_dir = make_plan(tmp_path, [SESS])
    path = _agent_jsonl(tmp_path / "agent-1.jsonl", "2026-01-01T00:00:00Z")
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])
    with pytest.raises(SystemExit):
        run.cmd_record_receipt(plan_dir, "s01", "agent-1", path, "claude")
    assert apply_guards.unlabelled_inline_fix(plan_dir, "s01")
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])
    assert apply_guards.unlabelled_inline_fix(plan_dir, "s01") is None


@pytest.mark.parametrize("backend, transcript", [("claude", None), ("codex", "future")])
def test_work_after_begin_or_no_evidence_is_accepted(tmp_path, isolated, capsys, backend, transcript):
    plan_dir = make_plan(tmp_path, [SESS])
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])
    path = None if transcript is None else _agent_jsonl(tmp_path / "a.jsonl", "2026-01-01T00:00:00Z")
    run.cmd_record_receipt(plan_dir, "s01", "agent-1", path, backend)
    assert rsi.get_receipt(plan_dir, "s01")["agent_id"] == "agent-1"
    resumed = _agent_jsonl(tmp_path / "b.jsonl", "2099-01-01T00:00:00Z")
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])
    run.cmd_record_receipt(plan_dir, "s01", "agent-1", resumed, "claude")  # a resume that did real work
    assert rsi.get_receipt(plan_dir, "s01")["inline_fix"] is None


def test_the_agent_id_finds_its_transcript_when_none_is_passed(tmp_path, isolated, monkeypatch, capsys):
    import transcript_find
    root = tmp_path / "projects"
    home = root / "p" / "sess" / "subagents"
    home.mkdir(parents=True)
    _agent_jsonl(home / "agent-abc.jsonl", "2026-01-01T00:00:00Z")
    monkeypatch.setenv(transcript_find.ROOT_ENV, str(root))
    assert transcript_find.by_agent("abc") == home / "agent-abc.jsonl"
    assert transcript_find.by_agent("missing") is None
    plan_dir = make_plan(tmp_path, [SESS])
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s01"])
    with pytest.raises(SystemExit):
        run.cmd_record_receipt(plan_dir, "s01", "abc", None, "claude")


# --------------------------------------------------------------------------
# RC-01 / RC-02 — omitted transcripts, fresh enrichment, resume safety, lock
# --------------------------------------------------------------------------
def _ts_msg(mid, ts, model, inp, out, cread, ccreate, stop="end_turn"):
    return {"type": "assistant", "timestamp": ts, "message": {
        "id": mid, "model": model, "stop_reason": stop, "content": [{"type": "text"}],
        "usage": {"input_tokens": inp, "output_tokens": out,
                  "cache_read_input_tokens": cread, "cache_creation_input_tokens": ccreate}}}


def _log_dispatch_at(plan_dir, session_id, ts):
    with open(Path(plan_dir) / "run.ndjson", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": ts, "event": "dispatch_started", "session_ids": [session_id]}) + "\n")


def test_record_receipt_omitted_path_prices_unique_agent(tmp_path, isolated, monkeypatch):
    """Real `run.py record-receipt` CLI without --transcript resolves a unique
    agent transcript at receipt time and prices it on outcomes.compose."""
    import os
    import subprocess
    import transcript_find

    root = tmp_path / "projects"
    sub = root / "-proj" / "sess" / "subagents"
    sub.mkdir(parents=True)
    monkeypatch.setenv(transcript_find.ROOT_ENV, str(root))
    plan_dir = make_plan(tmp_path, [SESS])
    _log_dispatch_at(plan_dir, "s01", "2026-12-01T10:00:00+00:00")
    tpath = sub / "agent-uniq01.jsonl"
    _jsonl(tpath, [
        {"type": "user", "timestamp": "2026-12-01T10:00:05+00:00",
         "message": {"role": "user", "content": "work s01"}},
        _ts_msg("m1", "2026-12-01T10:00:10+00:00", "claude-opus-5-5", 100, 250, 1000, 500),
    ])
    env = dict(os.environ, **{transcript_find.ROOT_ENV: str(root), outc.LEDGER_PATH_ENV: str(isolated)})
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "run.py"), "record-receipt", str(plan_dir),
         "--session", "s01", "--agent-id", "uniq01", "--backend", "claude"],
        env=env, capture_output=True, text=True, check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["recorded"] is True and payload["attested"] is True
    receipt = rsi.get_receipt(plan_dir, "s01")
    assert receipt["attested"] == {"model": "claude-opus-5-5", "reasoning": None}
    assert receipt["usage"]["source"] == "subagent-transcript"
    assert (receipt["usage"]["input_tokens"], receipt["usage"]["output_tokens"]) == (100, 250)
    assert receipt["usage"]["cost_usd"] is None

    row = outc.compose(plan_dir, "s01", resolution="cli", result="done_unverified", verified=False)
    assert row["model_ran_source"] == outc.SOURCE_ATTESTED
    assert row["model_ran"] == "claude-opus-5-5"
    assert row["usage"]["source"] == "subagent-transcript"
    assert row["usage"]["cost_source"] == "model_prices"
    # 100*4 + 250*20 + 1000*0.2 + 500*5 = 8,100 µ$ -> 0.0081
    assert row["usage"]["cost_usd"] == 0.0081

    # Stable sibling lockfile created and kept on write
    outc.write(plan_dir, "s01", resolution="cli", result="done_unverified", verified=False)
    assert isolated.with_name(isolated.name + ".lock").exists()


def test_fresh_receipt_retries_incomplete_explicit_transcript(tmp_path, isolated):
    """An explicit transcript that was partial at receipt time is retried at
    compose time once final stop_reason lines land, priced, and persisted."""
    plan_dir = make_plan(tmp_path, [SESS])
    path = tmp_path / "explicit.jsonl"
    _dispatch_and_record(plan_dir, _jsonl(path, AGENT_PARTIAL), agent="exp-1")
    assert rsi.get_receipt(plan_dir, "s01")["usage"]["output_tokens"] is None

    _jsonl(path, WORKFLOW_FINAL)
    row = outc.compose(plan_dir, "s01", resolution="unit", result="done_unverified", verified=False)
    assert row["model_ran_source"] == outc.SOURCE_ATTESTED
    assert row["usage"]["source"] == "subagent-transcript"
    assert row["usage"]["output_tokens"] == 2241
    assert row["usage"]["cost_usd"] == 0.334789
    assert rsi.get_receipt(plan_dir, "s01")["usage"]["output_tokens"] == 2241


def _subagent_user(ts, text="work"):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": text}}


def _mk_subplan(tmp_path, name):
    d = tmp_path / name
    d.mkdir()
    return make_plan(d, [SESS])


def test_omitted_transcript_resumed_agent_requires_proven_base(tmp_path, isolated, monkeypatch):
    """Cumulative resumed transcripts require a proven complete prior base,
    matching in-window model, single-read byte parsing, and no post-window rows."""
    import transcript_find

    root = tmp_path / "projects"
    sub = root / "-proj" / "sess" / "subagents"
    sub.mkdir(parents=True)
    monkeypatch.setenv(transcript_find.ROOT_ENV, str(root))

    # (a) Prior receipt without persisted usage -> cumulative transcript stays unavailable
    plan_a = _mk_subplan(tmp_path, "a")
    _log_dispatch_at(plan_a, "s01", "2026-12-01T10:00:00+00:00")
    run.cmd_record_receipt(plan_a, "s01", "res-a", None, "claude")
    _log_dispatch_at(plan_a, "s01", "2026-12-01T10:10:00+00:00")
    _jsonl(sub / "agent-res-a.jsonl", [
        _subagent_user("2026-12-01T10:01:00+00:00", "d1"),
        _ts_msg("m1", "2026-12-01T10:02:00+00:00", "claude-opus-5-5", 10, 100, 500, 200),
        _ts_msg("m2", "2026-12-01T10:11:00+00:00", "claude-opus-5-5", 20, 200, 600, 300),
    ])
    run.cmd_record_receipt(plan_a, "s01", "res-a", None, "claude")
    assert outc.compose(plan_a, "s01", resolution="a", result="done_unverified",
                        verified=False)["usage"] == attestation.UNAVAILABLE

    # (b) + (f) Compose-time enrichment on dispatch 1 persists to run_state.json for dispatch 2
    plan_b = _mk_subplan(tmp_path, "b")
    _log_dispatch_at(plan_b, "s01", "2026-12-01T11:00:00+00:00")
    run.cmd_record_receipt(plan_b, "s01", "res-b", None, "claude")
    t_b = sub / "agent-res-b.jsonl"
    d1 = [_subagent_user("2026-12-01T11:00:05+00:00", "d1"),
          _ts_msg("m1", "2026-12-01T11:00:10+00:00", "claude-opus-5-5", 10, 100, 500, 200)]
    _jsonl(t_b, d1)
    assert outc.compose(plan_b, "s01", resolution="b1", result="rework",
                        verified=False, attempt=1)["usage"]["output_tokens"] == 100
    assert rsi.get_receipt(plan_b, "s01")["usage"]["output_tokens"] == 100

    _log_dispatch_at(plan_b, "s01", "2026-12-01T11:10:00+00:00")
    d2 = d1 + [_ts_msg("m2", "2026-12-01T11:11:00+00:00", "claude-opus-5-5", 30, 250, 700, 400)]
    _jsonl(t_b, d2)
    run.cmd_record_receipt(plan_b, "s01", "res-b", None, "claude")
    u_b2 = outc.compose(plan_b, "s01", resolution="b2", result="rework", verified=False, attempt=2)["usage"]
    assert (u_b2["input_tokens"], u_b2["output_tokens"], u_b2["cache_read_tokens"],
            u_b2["cache_creation_tokens"], u_b2["cost_source"]) == (30, 250, 700, 400, "model_prices")

    # (c) Smaller different-model (Sonnet) appended to Opus transcript -> unavailable, NEVER $0
    _log_dispatch_at(plan_b, "s01", "2026-12-01T11:20:00+00:00")
    _jsonl(t_b, d2 + [_ts_msg("m3", "2026-12-01T11:21:00+00:00", "claude-sonnet-5-5", 5, 10, 0, 0)])
    run.cmd_record_receipt(plan_b, "s01", "res-b", None, "claude")
    assert outc.compose(plan_b, "s01", resolution="c", result="done_unverified",
                        verified=False, attempt=3)["usage"] == attestation.UNAVAILABLE

    # (d) Single-read proof: mutating the file between validation and parsing never alters parsed bytes
    plan_d = _mk_subplan(tmp_path, "d")
    _log_dispatch_at(plan_d, "s01", "2026-12-01T12:00:00+00:00")
    t_d = sub / "agent-res-d.jsonl"
    d_base = [_subagent_user("2026-12-01T12:00:05+00:00", "d1"),
              _ts_msg("m1", "2026-12-01T12:00:10+00:00", "claude-opus-5-5", 10, 100, 500, 200)]
    _jsonl(t_d, d_base)
    run.cmd_record_receipt(plan_d, "s01", "res-d", None, "claude")
    _log_dispatch_at(plan_d, "s01", "2026-12-01T12:10:00+00:00")
    _jsonl(t_d, d_base + [_ts_msg("m2", "2026-12-01T12:11:00+00:00", "claude-opus-5-5", 20, 150, 300, 100)])
    real_validate, mutated = attestation._validate_subagent_window, []

    def _validate_and_append(events, window, base):
        res = real_validate(events, window, base)
        if not mutated:
            mutated.append(True)
            with open(t_d, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(_ts_msg("m_late", "2026-12-01T12:12:00+00:00",
                                            "claude-sonnet-5-5", 999, 999, 0, 0)) + "\n")
        return res

    with monkeypatch.context() as mp:
        mp.setattr(attestation, "_validate_subagent_window", _validate_and_append)
        run.cmd_record_receipt(plan_d, "s01", "res-d", None, "claude")
    assert mutated == [True]
    u_d = outc.compose(plan_d, "s01", resolution="d", result="done_unverified", verified=False, attempt=2)["usage"]
    assert (u_d["input_tokens"], u_d["output_tokens"]) == (20, 150)

    # (e) Later same-model post-window request already present before read -> rejected, never priced
    plan_e = _mk_subplan(tmp_path, "e")
    _log_dispatch_at(plan_e, "s01", "2026-12-01T13:00:00+00:00")
    _log_dispatch_at(plan_e, "s02", "2026-12-01T13:05:00+00:00")
    _jsonl(sub / "agent-res-e.jsonl", [
        _subagent_user("2026-12-01T13:00:05+00:00", "s01"),
        _ts_msg("m1", "2026-12-01T13:01:00+00:00", "claude-opus-5-5", 10, 100, 500, 200),
        _ts_msg("m2", "2026-12-01T13:06:00+00:00", "claude-opus-5-5", 50, 500, 500, 200),
    ])
    run.cmd_record_receipt(plan_e, "s01", "res-e", None, "claude")
    assert outc.compose(plan_e, "s01", resolution="e", result="done_unverified",
                        verified=False)["usage"] == attestation.UNAVAILABLE


def test_inline_fix_omitted_path_keeps_usage_unavailable(tmp_path, isolated, monkeypatch):
    """Reusing a real agent ID with --inline-fix and no --transcript never
    auto-recovers or prices that agent's transcript."""
    import transcript_find

    root = tmp_path / "projects"
    sub = root / "-proj" / "sess" / "subagents"
    sub.mkdir(parents=True)
    monkeypatch.setenv(transcript_find.ROOT_ENV, str(root))
    plan_dir = make_plan(tmp_path, [SESS])
    _log_dispatch_at(plan_dir, "s01", "2026-12-01T14:00:00+00:00")
    _jsonl(sub / "agent-real1.jsonl", [
        {"type": "user", "timestamp": "2026-12-01T14:00:05+00:00", "message": {"role": "user", "content": "s01"}},
        _ts_msg("m1", "2026-12-01T14:00:10+00:00", "claude-opus-5-5", 100, 250, 1000, 500),
    ])
    run.cmd_record_receipt(plan_dir, "s01", "real1", None, "claude", inline_fix="orchestrator hotfix")
    receipt = rsi.get_receipt(plan_dir, "s01")
    assert receipt["inline_fix"] == "orchestrator hotfix"
    assert receipt["transcript"] is None and receipt["attested"] is None and receipt["usage"] is None
    row = outc.compose(plan_dir, "s01", resolution="inline", result="done_unverified", verified=False)
    assert row["inline_fix"] == "orchestrator hotfix"
    assert row["usage"] == attestation.UNAVAILABLE


def test_skipped_receipt_gap_subtracts_explicit_and_rejects_omitted(tmp_path, isolated, monkeypatch):
    """When attempt 2 skips record-receipt for a resumed agent, attempt 3 with
    explicit --transcript still subtracts attempt 1 (no double charge), while
    omitted --transcript rejects the non-contiguous cumulative base."""
    import transcript_find

    root = tmp_path / "projects"
    sub = root / "-proj" / "sess" / "subagents"
    sub.mkdir(parents=True)
    monkeypatch.setenv(transcript_find.ROOT_ENV, str(root))

    # (1) Explicit --transcript: attempt 1 recorded, attempt 2 skipped, attempt 3 explicit
    plan_exp = _mk_subplan(tmp_path, "gap_exp")
    t_exp = tmp_path / "gap-exp.jsonl"
    d1 = [_subagent_user("2026-12-01T15:00:05+00:00", "d1"),
          _ts_msg("m1", "2026-12-01T15:00:10+00:00", "claude-opus-5-5", 100, 1000, 500, 200)]
    _log_dispatch_at(plan_exp, "s01", "2026-12-01T15:00:00+00:00")
    run.cmd_record_receipt(plan_exp, "s01", "gap-x", _jsonl(t_exp, d1), "claude")
    _log_dispatch_at(plan_exp, "s01", "2026-12-01T15:10:00+00:00")  # attempt 2 skips record-receipt
    _log_dispatch_at(plan_exp, "s01", "2026-12-01T15:20:00+00:00")  # attempt 3
    d3 = d1 + [
        _ts_msg("m2", "2026-12-01T15:11:00+00:00", "claude-opus-5-5", 50, 500, 200, 100),
        _ts_msg("m3", "2026-12-01T15:21:00+00:00", "claude-opus-5-5", 150, 1500, 300, 100),
    ]
    run.cmd_record_receipt(plan_exp, "s01", "gap-x", _jsonl(t_exp, d3), "claude")
    u_exp = outc.compose(plan_exp, "s01", resolution="exp", result="done_unverified",
                         verified=False, attempt=3)["usage"]
    # Attempt 1 (100, 1000, 500, 200) is subtracted, never double-charged
    assert (u_exp["input_tokens"], u_exp["output_tokens"],
            u_exp["cache_read_tokens"], u_exp["cache_creation_tokens"]) == (200, 2000, 500, 200)
    assert u_exp["cost_source"] == "model_prices"

    # (2) Omitted --transcript: same skipped-receipt gap rejects cumulative recovery
    plan_omit = _mk_subplan(tmp_path, "gap_omit")
    t_omit = sub / "agent-gap-y.jsonl"
    _log_dispatch_at(plan_omit, "s01", "2026-12-01T16:00:00+00:00")
    _jsonl(t_omit, [
        _subagent_user("2026-12-01T16:00:05+00:00", "d1"),
        _ts_msg("m1", "2026-12-01T16:00:10+00:00", "claude-opus-5-5", 100, 1000, 500, 200),
    ])
    run.cmd_record_receipt(plan_omit, "s01", "gap-y", None, "claude")
    assert rsi.get_receipt(plan_omit, "s01")["usage"]["output_tokens"] == 1000
    _log_dispatch_at(plan_omit, "s01", "2026-12-01T16:10:00+00:00")  # attempt 2 skips record-receipt
    _log_dispatch_at(plan_omit, "s01", "2026-12-01T16:20:00+00:00")  # attempt 3
    _jsonl(t_omit, [
        _subagent_user("2026-12-01T16:00:05+00:00", "d1"),
        _ts_msg("m1", "2026-12-01T16:00:10+00:00", "claude-opus-5-5", 100, 1000, 500, 200),
        _ts_msg("m2", "2026-12-01T16:11:00+00:00", "claude-opus-5-5", 50, 500, 200, 100),
        _ts_msg("m3", "2026-12-01T16:21:00+00:00", "claude-opus-5-5", 150, 1500, 300, 100),
    ])
    run.cmd_record_receipt(plan_omit, "s01", "gap-y", None, "claude")
    u_omit = outc.compose(plan_omit, "s01", resolution="omit", result="done_unverified",
                          verified=False, attempt=3)["usage"]
    assert u_omit == attestation.UNAVAILABLE


def test_null_usage_attempt_carries_usage_base_non_contiguous(tmp_path, isolated, monkeypatch):
    """Attempt 1 explicit, attempt 2 omitted with no transcript found -> attempt 3
    explicit subtracts attempt 1 (never double-charging it), while attempt 3 omitted
    stays unavailable; a subsequent attempt 4 explicit still subtracts attempt 1."""
    import transcript_find

    root = tmp_path / "projects"
    sub = root / "-proj" / "sess" / "subagents"
    sub.mkdir(parents=True)
    monkeypatch.setenv(transcript_find.ROOT_ENV, str(root))

    # (1) Attempt 1 explicit (100,1000,500,200), attempt 2 omitted (no file), attempt 3 explicit (+1,2,3,4)
    plan_exp = _mk_subplan(tmp_path, "carry_exp")
    t_exp = tmp_path / "carry-exp.jsonl"
    d1 = [_subagent_user("2026-12-01T17:00:05+00:00", "d1"),
          _ts_msg("m1", "2026-12-01T17:00:10+00:00", "claude-opus-5-5", 100, 1000, 500, 200)]
    _log_dispatch_at(plan_exp, "s01", "2026-12-01T17:00:00+00:00")
    run.cmd_record_receipt(plan_exp, "s01", "carry-x", _jsonl(t_exp, d1), "claude")

    _log_dispatch_at(plan_exp, "s01", "2026-12-01T17:10:00+00:00")
    run.cmd_record_receipt(plan_exp, "s01", "carry-x", None, "claude")
    r2 = rsi.get_receipt(plan_exp, "s01")
    assert r2["usage"] is None and r2["usage_base"]["output_tokens"] == 1000

    _log_dispatch_at(plan_exp, "s01", "2026-12-01T17:20:00+00:00")
    d3 = d1 + [_ts_msg("m3", "2026-12-01T17:21:00+00:00", "claude-opus-5-5", 1, 2, 3, 4)]
    run.cmd_record_receipt(plan_exp, "s01", "carry-x", _jsonl(t_exp, d3), "claude")
    assert rsi.get_receipt(plan_exp, "s01")["usage_base"]["contiguous"] is False
    u3 = outc.compose(plan_exp, "s01", resolution="exp", result="done_unverified",
                      verified=False, attempt=3)["usage"]
    assert (u3["input_tokens"], u3["output_tokens"],
            u3["cache_read_tokens"], u3["cache_creation_tokens"]) == (1, 2, 3, 4)
    assert u3["cost_source"] == "model_prices"

    # (2) Attempt 1 explicit, attempt 2 omitted (no file), attempt 3 omitted (file present) -> unavailable;
    #     then attempt 4 explicit (+5,6,7,8 on top of d3) still subtracts attempt 1 across multiple null attempts
    plan_omit = _mk_subplan(tmp_path, "carry_omit")
    t_omit = sub / "agent-carry-y.jsonl"
    t_omit_exp = tmp_path / "carry-y-exp.jsonl"
    d1_omit = [_subagent_user("2026-12-01T18:00:05+00:00", "d1"),
               _ts_msg("m1", "2026-12-01T18:00:10+00:00", "claude-opus-5-5", 100, 1000, 500, 200)]
    _log_dispatch_at(plan_omit, "s01", "2026-12-01T18:00:00+00:00")
    run.cmd_record_receipt(plan_omit, "s01", "carry-y", _jsonl(t_omit_exp, d1_omit), "claude")

    _log_dispatch_at(plan_omit, "s01", "2026-12-01T18:10:00+00:00")
    run.cmd_record_receipt(plan_omit, "s01", "carry-y", None, "claude")
    assert rsi.get_receipt(plan_omit, "s01")["usage"] is None

    _log_dispatch_at(plan_omit, "s01", "2026-12-01T18:20:00+00:00")
    d3_omit = d1_omit + [_ts_msg("m3", "2026-12-01T18:21:00+00:00", "claude-opus-5-5", 1, 2, 3, 4)]
    _jsonl(t_omit, d3_omit)
    run.cmd_record_receipt(plan_omit, "s01", "carry-y", None, "claude")
    assert rsi.get_receipt(plan_omit, "s01")["usage_base"]["contiguous"] is False
    u3_omit = outc.compose(plan_omit, "s01", resolution="omit", result="rework",
                           verified=False, attempt=3)["usage"]
    assert u3_omit == attestation.UNAVAILABLE

    _log_dispatch_at(plan_omit, "s01", "2026-12-01T18:30:00+00:00")
    d4 = d3_omit + [_ts_msg("m4", "2026-12-01T18:31:00+00:00", "claude-opus-5-5", 5, 6, 7, 8)]
    run.cmd_record_receipt(plan_omit, "s01", "carry-y", _jsonl(t_omit_exp, d4), "claude")
    u4 = outc.compose(plan_omit, "s01", resolution="exp4", result="done_unverified",
                      verified=False, attempt=4)["usage"]
    assert (u4["input_tokens"], u4["output_tokens"],
            u4["cache_read_tokens"], u4["cache_creation_tokens"]) == (6, 8, 10, 12)
    assert u4["cost_source"] == "model_prices"
