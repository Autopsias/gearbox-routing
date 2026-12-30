"""Negative-path parser and boundary tests for review_clients (duplicate keys, errors, costs, FIFO, host bounds)."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_clients_fixture as rcf  # noqa: E402
import review_clients as rc  # noqa: E402
import review_clients_codex as rcco  # noqa: E402
import review_clients_exec as rce  # noqa: E402


def _make_stub_exes(
    tmp_path: Path,
    *,
    codex_spec: dict[str, object] | None = None,
    claude_spec: dict[str, object] | None = None,
    agy_spec: dict[str, object] | None = None,
) -> tuple[rc.ClientExecutables, dict[str, Path]]:
    stub_dir = tmp_path / "stubs"
    c_exe, c_rec = rcf.make_recording_stub(stub_dir, "codex-stub", codex_spec or {})
    cl_exe, cl_rec = rcf.make_recording_stub(stub_dir, "claude-stub", claude_spec or {})
    ag_exe, ag_rec = rcf.make_recording_stub(stub_dir, "agy-stub", agy_spec or {})
    exes = rc.ClientExecutables(
        codex=str(c_exe), claude=str(cl_exe), agy=str(ag_exe), allow_explicit_paths=True
    )
    return exes, {"codex": c_rec, "claude": cl_rec, "agy": ag_rec}


def test_codex_ignores_request_metadata_and_requires_completed_turn(tmp_path: Path) -> None:
    """Codex must require turn.completed and never treat turn.started metadata as confirmation."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert codex_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")

    # 1. Stream with only turn.started + item.started (no turn.completed) -> malformed
    exes_inc, _ = _make_stub_exes(
        tmp_path / "inc",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n"
                + json.dumps({"type": "item.started", "item": {"type": "agent_message", "text": json.dumps(rcf.VALID_REVIEW_PAYLOAD)}}) + "\n"
            ),
            "write_last_message": json.dumps(rcf.VALID_REVIEW_PAYLOAD),
        },
    )
    rep_inc = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_inc)
    assert rep_inc.results[0].status == rc.STATUS_MALFORMED
    assert "missing completed turn" in (rep_inc.results[0].error or "")

    # 2. turn.started has model/effort, turn.completed omits them -> confirmation stays UNKNOWN
    exes_unk, _ = _make_stub_exes(
        tmp_path / "unk",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n"
                + json.dumps({"type": "turn.completed"}) + "\n"
            ),
            "write_last_message": json.dumps(rcf.VALID_REVIEW_PAYLOAD),
        },
    )
    rep_unk = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_unk)
    res_unk = rep_unk.results[0]
    assert res_unk.status == rc.STATUS_COMPLETED
    assert res_unk.observed_model is None
    assert res_unk.observed_thinking_level is None
    assert res_unk.model_confirmation == rc.CONFIRM_UNKNOWN
    assert res_unk.thinking_level_confirmation == rc.CONFIRM_UNKNOWN


def test_claude_multi_model_usage_triggers_mismatch(tmp_path: Path) -> None:
    """Multiple models in Claude modelUsage must raise a model conflict mismatch."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert claude_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [claude_e], "high")
    exes, _ = _make_stub_exes(
        tmp_path,
        claude_spec={
            "stdout_text": json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "model": "claude-opus-5-5",
                    "modelUsage": {"claude-opus-5-5": {"inputTokens": 10}, "claude-haiku-5-5": {"inputTokens": 5}},
                    "output_config": {"effort": "high"},
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes)
    res = report.results[0]
    assert res.status == rc.STATUS_MISMATCH
    assert res.model_confirmation == rc.CONFIRM_MISMATCH
    assert res.review_payload is None
    assert "conflicting_metadata" in (res.error or "")


def test_duplicate_json_keys_rejected_across_all_external_clients(tmp_path: Path) -> None:
    """Duplicate JSON keys in envelopes or payloads must be rejected as malformed."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    agy_e = catalog.get_entry("google", "gemini-4-neon")
    assert codex_e and claude_e and agy_e

    sel, packet = rcf.make_selection_and_packet(repo, [codex_e, claude_e, agy_e], "high")
    payload_json = json.dumps(rcf.VALID_REVIEW_PAYLOAD)
    exes, _ = _make_stub_exes(
        tmp_path,
        codex_spec={
            "stdout_text": '{"type":"turn.completed","model":"gpt-6-luna","model":"gpt-6.2-sol","reasoning_effort":"high"}\n',
            "write_last_message": payload_json,
        },
        claude_spec={
            "stdout_text": (
                '{"type":"result","is_error":false,"model":"claude-haiku-5-5","model":"claude-opus-5-5",'
                f'"output_config":{{"effort":"high"}},"structured_output":{payload_json}}}'
            )
        },
        agy_spec={
            "stdout_text": (
                '{"model":"gemini-4-neon-high","effort":"low","effort":"high",'
                f'"structured_output":{payload_json}}}'
            )
        },
    )
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes)
    for res in report.results:
        assert res.status == rc.STATUS_MALFORMED
        assert res.review_payload is None


def test_explicit_error_indicators_reject_completed_reviews(tmp_path: Path) -> None:
    """Host, Claude, and Agy must reject explicit error indicators even with valid structured_output."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    host_e = catalog.current_session
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    agy_e = catalog.get_entry("google", "gemini-4-neon")
    assert claude_e and agy_e

    sel_h, pkt_h = rcf.make_selection_and_packet(repo, [host_e], None, mode="current_session", preserves_host=True)
    rep_hf = rc.run_review_clients(
        sel_h, pkt_h, catalog, policy,
        host_session=rc.HostSessionConfig(
            handler=lambda _r, _b: {"is_error": True, "error": "upstream failed", "structured_output": rcf.VALID_REVIEW_PAYLOAD}
        ),
    )
    assert rep_hf.results[0].status == rc.STATUS_FAILED
    assert rep_hf.results[0].review_payload is None

    rep_hq = rc.run_review_clients(
        sel_h, pkt_h, catalog, policy,
        host_session=rc.HostSessionConfig(
            handler=lambda _r, _b: {"error": "HTTP 429 quota_exceeded", "structured_output": rcf.VALID_REVIEW_PAYLOAD}
        ),
    )
    assert rep_hq.results[0].status == rc.STATUS_QUOTA_REFUSED
    assert rep_hq.results[0].review_payload is None

    sel_ext, pkt_ext = rcf.make_selection_and_packet(repo, [claude_e, agy_e], "high")
    exes, _ = _make_stub_exes(
        tmp_path,
        claude_spec={
            "stdout_text": json.dumps(
                {"type": "result", "is_error": "true", "error": "bad_request", "structured_output": rcf.VALID_REVIEW_PAYLOAD}
            )
        },
        agy_spec={
            "stdout_text": json.dumps(
                {"status": "error", "message": "backend_error", "structured_output": rcf.VALID_REVIEW_PAYLOAD}
            )
        },
    )
    rep_ext = rc.run_review_clients(sel_ext, pkt_ext, catalog, policy, executables=exes)
    assert [r.status for r in rep_ext.results] == [rc.STATUS_FAILED, rc.STATUS_FAILED]
    assert all(r.review_payload is None for r in rep_ext.results)


def test_oversized_cost_named_pipe_host_bounds_and_agy_canonical_id(tmp_path: Path) -> None:
    """Covers oversized numeric costs, FIFO non-blocking read, host timeout/cancel, and Agy canonical ID."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    agy_e = catalog.get_entry("google", "gemini-4-neon")
    host_e = catalog.current_session
    assert codex_e and claude_e and agy_e

    huge_cost = 10**400
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e, claude_e, agy_e], "high")
    exes, _ = _make_stub_exes(
        tmp_path,
        codex_spec={
            "stdout_text": f'{{"type":"turn.completed","model":"gpt-6.2-sol","reasoning_effort":"high","cost_usd":{huge_cost}}}\n',
            "write_last_message": json.dumps(rcf.VALID_REVIEW_PAYLOAD),
        },
        claude_spec={
            "stdout_text": json.dumps(
                {
                    "type": "result", "subtype": "success", "is_error": False, "model": "claude-opus-5-5",
                    "output_config": {"effort": "high"}, "total_cost_usd": huge_cost,
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
        agy_spec={
            "stdout_text": json.dumps(
                {
                    "status": "SUCCESS", "model": "gemini-4-neon-high", "effort": "high", "cost_usd": huge_cost,
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )
    rep = rc.run_review_clients(sel, packet, catalog, policy, executables=exes)
    assert all(r.status == rc.STATUS_COMPLETED and r.cost_usd is None for r in rep.results)
    agy_res = rep.results[2]
    assert agy_res.requested_model == "gemini-4-neon"
    assert agy_res.observed_model == "gemini-4-neon-high"
    assert agy_res.model_confirmation == rc.CONFIRM_CONFIRMED
    assert agy_res.to_model_review_result().canonical_model_id == "gemini-4-neon"

    fifo_path = tmp_path / "codex.fifo"
    os.mkfifo(fifo_path)
    outcome = rce.SubprocessOutcome(
        0, (json.dumps({"type": "turn.completed", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n").encode("utf-8"),
        b"", False, False, False, False, 0.05,
    )
    parsed_fifo = rcco.parse_codex_output(outcome, fifo_path)
    assert parsed_fifo.is_malformed is True
    assert "not a regular file" in (parsed_fifo.error or "")

    sel_h, pkt_h = rcf.make_selection_and_packet(repo, [host_e], None, mode="current_session", preserves_host=True)
    rep_hc = rc.run_review_clients(
        sel_h, pkt_h, catalog, policy,
        host_session=rc.HostSessionConfig(
            handler=lambda _r, _b: {
                "status": "completed", "model": host_e.canonical_model_id, "cost_usd": huge_cost, "structured_output": rcf.VALID_REVIEW_PAYLOAD
            }
        ),
    )
    assert rep_hc.results[0].status == rc.STATUS_COMPLETED
    assert rep_hc.results[0].cost_usd is None

    rep_ht = rc.run_review_clients(
        sel_h, pkt_h, catalog, policy, timeout_seconds=0.15,
        host_session=rc.HostSessionConfig(handler=lambda _r, _b: (time.sleep(2.0), {})[1]),
    )
    assert rep_ht.results[0].status == rc.STATUS_TIMEOUT

    cancel_ev = threading.Event()
    started_ev = threading.Event()
    release_ev = threading.Event()

    def _blocking_host(_r: object, _b: bytes) -> dict[str, object]:
        started_ev.set()
        release_ev.wait(timeout=5.0)
        return {}

    def _trigger_cancel() -> None:
        if started_ev.wait(timeout=5.0):
            cancel_ev.set()

    watcher = threading.Thread(target=_trigger_cancel, daemon=True)
    watcher.start()
    try:
        rep_hcan = rc.run_review_clients(
            sel_h, pkt_h, catalog, policy, timeout_seconds=5.0, cancel_event=cancel_ev,
            host_session=rc.HostSessionConfig(handler=_blocking_host),
        )
    finally:
        started_ev.set()
        release_ev.set()
        watcher.join(timeout=2.0)
    assert rep_hcan.results[0].status == rc.STATUS_CANCELLED


def test_codex_ignores_request_metadata_and_reads_response_reasoning_effort(tmp_path: Path) -> None:
    """Codex must ignore completion-event metadata and read provider response.reasoning.effort."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert codex_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")
    payload_json = json.dumps(rcf.VALID_REVIEW_PAYLOAD)

    # 1. Request metadata only on turn.completed -> confirmation stays UNKNOWN
    exes_meta, _ = _make_stub_exes(
        tmp_path / "meta",
        codex_spec={
            "stdout_text": json.dumps(
                {"type": "turn.completed", "metadata": {"model": "gpt-6.2-sol", "reasoning_effort": "high"}}
            ) + "\n",
            "write_last_message": payload_json,
        },
    )
    res_meta = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_meta).results[0]
    assert res_meta.status == rc.STATUS_COMPLETED
    assert res_meta.observed_model is None
    assert res_meta.observed_thinking_level is None
    assert res_meta.model_confirmation == rc.CONFIRM_UNKNOWN
    assert res_meta.thinking_level_confirmation == rc.CONFIRM_UNKNOWN

    # 2. response.completed with response.reasoning.effort="high" confirms despite bogus metadata
    exes_ok, _ = _make_stub_exes(
        tmp_path / "resp_ok",
        codex_spec={
            "stdout_text": json.dumps(
                {
                    "type": "response.completed",
                    "metadata": {"model": "bogus-model", "reasoning_effort": "low"},
                    "response": {
                        "status": "completed",
                        "model": "gpt-6.2-sol",
                        "reasoning": {"effort": "high"},
                        "metadata": {"model": "bogus-model-2", "effort": "low"},
                    },
                }
            ) + "\n",
            "write_last_message": payload_json,
        },
    )
    res_ok = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_ok).results[0]
    assert res_ok.status == rc.STATUS_COMPLETED
    assert res_ok.observed_model == "gpt-6.2-sol"
    assert res_ok.observed_thinking_level == "high"
    assert res_ok.model_confirmation == rc.CONFIRM_CONFIRMED
    assert res_ok.thinking_level_confirmation == rc.CONFIRM_CONFIRMED

    # 3. response.reasoning.effort="low" when "high" requested -> explicit mismatch
    exes_mis, _ = _make_stub_exes(
        tmp_path / "resp_mis",
        codex_spec={
            "stdout_text": json.dumps(
                {
                    "type": "response.completed",
                    "response": {"status": "completed", "model": "gpt-6.2-sol", "reasoning": {"effort": "low"}},
                }
            ) + "\n",
            "write_last_message": payload_json,
        },
    )
    res_mis = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_mis).results[0]
    assert res_mis.status == rc.STATUS_MISMATCH
    assert res_mis.thinking_level_confirmation == rc.CONFIRM_MISMATCH
    assert res_mis.observed_thinking_level == "low"
    assert res_mis.review_payload is None


def test_codex_nested_errors_never_become_completed_reviews(tmp_path: Path) -> None:
    """Nested errors in response, turn, item, or response.output must reject even with valid -o."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert codex_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")
    payload_json = json.dumps(rcf.VALID_REVIEW_PAYLOAD)

    cases = [
        (
            "resp_failed",
            json.dumps({"type": "response.completed", "response": {"status": "failed", "error": {"message": "upstream_err"}}}) + "\n",
            rc.STATUS_FAILED,
        ),
        (
            "resp_incomplete",
            json.dumps({"type": "response.completed", "response": {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}}) + "\n",
            rc.STATUS_FAILED,
        ),
        (
            "item_error",
            json.dumps({"type": "item.completed", "item": {"type": "error", "message": "sandbox_err"}}) + "\n"
            + json.dumps({"type": "turn.completed", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n",
            rc.STATUS_FAILED,
        ),
        (
            "output_quota",
            json.dumps({"type": "response.completed", "response": {"status": "completed", "output": [{"type": "error", "message": "HTTP 429 quota_exceeded"}]}}) + "\n",
            rc.STATUS_QUOTA_REFUSED,
        ),
    ]
    for name, stdout_text, expected_status in cases:
        exes, _ = _make_stub_exes(
            tmp_path / name,
            codex_spec={"stdout_text": stdout_text, "write_last_message": payload_json},
        )
        res = rc.run_review_clients(sel, packet, catalog, policy, executables=exes).results[0]
        assert res.status == expected_status, f"case {name} returned {res.status} ({res.error})"
        assert res.review_payload is None


def test_codex_rejects_non_assistant_messages_and_unfinished_subsequent_turns(tmp_path: Path) -> None:
    """Codex must verify assistant authorship and reset completion state across turns."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert codex_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")
    payload_json = json.dumps(rcf.VALID_REVIEW_PAYLOAD)

    # 1. Generic message without role or with role=user -> rejected (no -o file)
    for tag, item_obj in (
        ("no_role", {"type": "message", "text": payload_json}),
        ("user_role", {"type": "message", "role": "user", "text": payload_json}),
    ):
        exes, _ = _make_stub_exes(
            tmp_path / tag,
            codex_spec={
                "stdout_text": (
                    json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                    + json.dumps({"type": "item.completed", "turn_id": "t1", "item": item_obj}) + "\n"
                    + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n"
                )
            },
        )
        res = rc.run_review_clients(sel, packet, catalog, policy, executables=exes).results[0]
        assert res.status == rc.STATUS_MALFORMED
        assert res.review_payload is None

    # 2. Unrelated turn_id message cannot attach to a different turn's completion
    exes_unrel, _ = _make_stub_exes(
        tmp_path / "unrel",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                + json.dumps({"type": "item.completed", "turn_id": "t2", "item": {"type": "message", "role": "assistant", "text": payload_json}}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n"
            )
        },
    )
    res_unrel = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_unrel).results[0]
    assert res_unrel.status == rc.STATUS_MALFORMED
    assert res_unrel.review_payload is None

    # 3. Turn 1 completes, then Turn 2 starts and never completes -> rejected even with valid -o
    exes_t2, _ = _make_stub_exes(
        tmp_path / "t2_unfinished",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                + json.dumps({"type": "item.completed", "turn_id": "t1", "item": {"type": "agent_message", "text": payload_json}}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n"
                + json.dumps({"type": "turn.started", "turn_id": "t2"}) + "\n"
            ),
            "write_last_message": payload_json,
        },
    )
    res_t2 = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_t2).results[0]
    assert res_t2.status == rc.STATUS_MALFORMED
    assert res_t2.review_payload is None

    # 4. Positive control: completed assistant message in matching turn succeeds without -o
    exes_ok, _ = _make_stub_exes(
        tmp_path / "assist_ok",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                + json.dumps({"type": "item.completed", "turn_id": "t1", "item": {"type": "message", "role": "assistant", "status": "completed", "text": payload_json}}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n"
            )
        },
    )
    res_ok = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_ok).results[0]
    assert res_ok.status == rc.STATUS_COMPLETED
    assert res_ok.review_payload == rcf.VALID_REVIEW_PAYLOAD


def test_deeply_nested_json_returns_malformed_without_recursion_error(tmp_path: Path) -> None:
    """A 4,000-byte deeply nested JSON array must become STATUS_MALFORMED, never RecursionError."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    agy_e = catalog.get_entry("google", "gemini-4-neon")
    assert codex_e and claude_e and agy_e

    deep_json = "[" * 2000 + "]" * 2000
    assert len(deep_json) == 4000
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e, claude_e, agy_e], "high")
    exes, _ = _make_stub_exes(
        tmp_path,
        codex_spec={"stdout_text": deep_json + "\n"},
        claude_spec={"stdout_text": deep_json},
        agy_spec={"stdout_text": deep_json},
    )
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes)
    assert report.all_temps_cleaned is True
    assert [r.status for r in report.results] == [rc.STATUS_MALFORMED] * 3
    assert all(r.review_payload is None for r in report.results)


def test_host_handler_receives_cancel_signal_and_exits_on_timeout_or_cancel(tmp_path: Path) -> None:
    """Host handlers accepting cancel_event must be signaled and joined before runner returns."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    host_e = catalog.current_session
    sel_h, pkt_h = rcf.make_selection_and_packet(repo, [host_e], None, mode="current_session", preserves_host=True)

    # 1. Timeout signals stop_event, invokes on_cancel, and reaps worker before returning
    tmo_signaled = threading.Event()
    tmo_exited = threading.Event()
    on_cancel_called = [False]

    def _coop_handler(_rec: object, _b: bytes, cancel_event: threading.Event) -> dict[str, object]:
        try:
            if cancel_event.wait(timeout=5.0):
                tmo_signaled.set()
            return {"status": "completed", "model": host_e.canonical_model_id, "structured_output": rcf.VALID_REVIEW_PAYLOAD}
        finally:
            tmo_exited.set()

    rep_t = rc.run_review_clients(
        sel_h, pkt_h, catalog, policy, timeout_seconds=0.12,
        host_session=rc.HostSessionConfig(
            handler=_coop_handler,
            on_cancel=lambda: on_cancel_called.__setitem__(0, True),
        ),
    )
    assert rep_t.results[0].status == rc.STATUS_TIMEOUT
    assert rep_t.results[0].worker_stopped is True
    assert tmo_signaled.is_set() is True
    assert tmo_exited.is_set() is True
    assert on_cancel_called[0] is True

    # 2. External cancel_event signals stop_event and reaps worker deterministically (no timer race)
    can_started = threading.Event()
    can_signaled = threading.Event()
    can_exited = threading.Event()

    def _coop_cancel(_rec: object, _b: bytes, *, cancel_event: threading.Event) -> dict[str, object]:
        try:
            can_started.set()
            if cancel_event.wait(timeout=5.0):
                can_signaled.set()
            return {"status": "completed", "model": host_e.canonical_model_id, "structured_output": rcf.VALID_REVIEW_PAYLOAD}
        finally:
            can_started.set()
            can_exited.set()

    ext_cancel = threading.Event()

    def _cancel_after_start() -> None:
        if can_started.wait(timeout=5.0):
            ext_cancel.set()

    watcher = threading.Thread(target=_cancel_after_start, daemon=True)
    watcher.start()
    try:
        rep_c = rc.run_review_clients(
            sel_h, pkt_h, catalog, policy, timeout_seconds=5.0, cancel_event=ext_cancel,
            host_session=rc.HostSessionConfig(handler=_coop_cancel),
        )
    finally:
        can_started.set()
        watcher.join(timeout=2.0)
    assert rep_c.results[0].status == rc.STATUS_CANCELLED
    assert rep_c.results[0].worker_stopped is True
    assert can_signaled.is_set() is True
    assert can_exited.is_set() is True


def test_permission_workspace_cleanup_failure_preserved_on_successful_dispatch(
    tmp_path: Path, monkeypatch
) -> None:
    """Failed permission workspace cleanup must stay false on successful host and external runs."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    host_e = catalog.current_session
    assert claude_e is not None

    real_recheck = rc._recheck_recipient_permissions

    def _dirty_recheck(pkt, rec, pol):
        data, err, _cleaned = real_recheck(pkt, rec, pol)
        return data, err, False

    monkeypatch.setattr(rc, "_recheck_recipient_permissions", _dirty_recheck)

    # 1. Successful external dispatch still surfaces perm_cleaned=False
    sel_ext, pkt_ext = rcf.make_selection_and_packet(repo, [claude_e], "high")
    exes, _ = _make_stub_exes(
        tmp_path,
        claude_spec={
            "stdout_text": json.dumps(
                {
                    "type": "result", "subtype": "success", "is_error": False, "model": "claude-opus-5-5",
                    "output_config": {"effort": "high"}, "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )
    rep_ext = rc.run_review_clients(sel_ext, pkt_ext, catalog, policy, executables=exes)
    assert rep_ext.results[0].status == rc.STATUS_COMPLETED
    assert rep_ext.results[0].temp_cleaned is False
    assert rep_ext.all_temps_cleaned is False

    # 2. Successful host dispatch still surfaces perm_cleaned=False
    sel_h, pkt_h = rcf.make_selection_and_packet(repo, [host_e], None, mode="current_session", preserves_host=True)
    rep_h = rc.run_review_clients(
        sel_h, pkt_h, catalog, policy,
        host_session=rc.HostSessionConfig(
            handler=lambda _r, _b: {"status": "completed", "model": host_e.canonical_model_id, "structured_output": rcf.VALID_REVIEW_PAYLOAD}
        ),
    )
    assert rep_h.results[0].status == rc.STATUS_COMPLETED
    assert rep_h.results[0].temp_cleaned is False
    assert rep_h.all_temps_cleaned is False


def test_agy_stream_delivery_sends_whole_packet_and_reads_last_result() -> None:
    """agy -p ignores stdin and cuts a long message, so the packet goes as stream-json turns."""
    import review_clients_agy as rca
    import review_clients_types as rct

    packet = ("x" * (rca.AGY_PART_CHARS + 10) + "TAIL").encode("utf-8")
    turns = [json.loads(line)["message"]["content"] for line in rca.build_agy_stdin(packet).decode("ascii").splitlines()]
    assert len(turns) == 2 and turns[0].startswith("Evidence packet part 1 of 2")
    assert turns[1].startswith(rct.STATIC_REVIEW_PROMPT) and turns[1].endswith("TAIL")
    assert "".join(t.rsplit("\n\n", 1)[1] for t in turns).encode("utf-8") == packet

    review = {
        "summary": "s", "dimensions_covered": ["d"],
        "findings": [{"id": "F1", "severity": "info", "dimension": "d", "title": "t", "evidence": "e",
                      "recommendation": "r", "paths": ["p"]}],
    }
    ack = {"summary": "ACK 1", "dimensions_covered": ["d"], "findings": []}

    def outcome(*results: dict) -> rce.SubprocessOutcome:
        events = [{"event": "init", "init": {"model": "gemini-4-neon-xhigh"}}]
        events += [{"event": "result", "result": r} for r in results]
        stdout = "\n".join(json.dumps(e) for e in events).encode("utf-8")
        return rce.SubprocessOutcome(0, stdout, b"", False, False, False, False, 1.0)

    ok = rca.parse_agy_output(outcome(
        {"status": "SUCCESS", "structured_output": ack}, {"status": "SUCCESS", "structured_output": review},
    ))
    assert ok.error is None and ok.review_payload is not None
    assert ok.review_payload["findings"][0]["id"] == "F1"
    assert ok.observed_model == "gemini-4-neon-xhigh"

    denied = rca.parse_agy_output(outcome(
        {"status": "SUCCESS", "response": "", "denied_actions": [{"action": "command"}]},
    ))
    assert denied.review_payload is None and "denied 1 tool call" in (denied.error or "")


def test_review_schema_requires_every_finding_property() -> None:
    """Codex structured output refuses a schema whose 'required' omits a property (HTTP 400)."""
    import review_clients_types as rct

    item = rct.REVIEW_RESPONSE_SCHEMA["properties"]["findings"]["items"]
    assert set(item["required"]) == set(item["properties"])
