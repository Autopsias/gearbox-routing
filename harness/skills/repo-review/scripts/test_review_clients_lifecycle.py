"""Lifecycle and strict terminal-state negative tests for review_clients adapters."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_clients_fixture as rcf  # noqa: E402
import review_clients as rc  # noqa: E402
import review_clients_exec as rce  # noqa: E402


def _make_stub_exes(
    tmp_path: Path,
    *,
    codex_spec: dict[str, object] | None = None,
    claude_spec: dict[str, object] | None = None,
    agy_spec: dict[str, object] | None = None,
) -> rc.ClientExecutables:
    stub_dir = tmp_path / "stubs"
    c_exe, _ = rcf.make_recording_stub(stub_dir, "codex-stub", codex_spec or {})
    cl_exe, _ = rcf.make_recording_stub(stub_dir, "claude-stub", claude_spec or {})
    ag_exe, _ = rcf.make_recording_stub(stub_dir, "agy-stub", agy_spec or {})
    return rc.ClientExecutables(codex=str(c_exe), claude=str(cl_exe), agy=str(ag_exe), allow_explicit_paths=True)


def test_codex_confirmation_metadata_never_leaks_across_turns(tmp_path: Path) -> None:
    """Codex must discard foreign-turn metadata, reset on new turns, and reject duplicate/reused completions."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert codex_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")
    payload_json = json.dumps(rcf.VALID_REVIEW_PAYLOAD)

    # 1. Foreign turn.completed(t2) metadata while t1 is active must be discarded before t1 completes
    exes_foreign = _make_stub_exes(
        tmp_path / "foreign",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t2", "model": "gpt-6.2-sol", "reasoning_effort": "high", "cost_usd": 0.05}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1"}) + "\n"
            ),
            "write_last_message": payload_json,
        },
    )
    res_f = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_foreign).results[0]
    assert res_f.status == rc.STATUS_COMPLETED
    assert res_f.observed_model is None
    assert res_f.observed_thinking_level is None
    assert res_f.model_confirmation == rc.CONFIRM_UNKNOWN
    assert res_f.thinking_level_confirmation == rc.CONFIRM_UNKNOWN
    assert res_f.cost_usd is None

    # 2. Completed t1 metadata must reset when t2 starts and completes without confirmation
    exes_reset = _make_stub_exes(
        tmp_path / "reset",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6.2-sol", "reasoning_effort": "high", "cost_usd": 0.05}) + "\n"
                + json.dumps({"type": "turn.started", "turn_id": "t2"}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t2"}) + "\n"
            ),
            "write_last_message": payload_json,
        },
    )
    res_r = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_reset).results[0]
    assert res_r.status == rc.STATUS_COMPLETED
    assert res_r.observed_model is None
    assert res_r.observed_thinking_level is None
    assert res_r.model_confirmation == rc.CONFIRM_UNKNOWN
    assert res_r.thinking_level_confirmation == rc.CONFIRM_UNKNOWN
    assert res_r.cost_usd is None

    # 3. Duplicate turn.completed without a new turn cannot erase an earlier mismatch
    exes_dup = _make_stub_exes(
        tmp_path / "dup",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6-luna", "reasoning_effort": "low"}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1"}) + "\n"
            ),
            "write_last_message": payload_json,
        },
    )
    res_d = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_dup).results[0]
    assert res_d.status == rc.STATUS_MALFORMED
    assert res_d.review_payload is None

    # 4. Reusing a previously completed turn_id is rejected
    exes_reuse = _make_stub_exes(
        tmp_path / "reuse",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6-luna"}) + "\n"
                + json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
                + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n"
            ),
            "write_last_message": payload_json,
        },
    )
    res_u = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_reuse).results[0]
    assert res_u.status == rc.STATUS_MALFORMED
    assert res_u.review_payload is None


def test_codex_strict_turn_identity_rejects_anonymous_identified_mixing(tmp_path: Path) -> None:
    """Codex must require exact turn-ID equality (no wildcard None) and completed item status."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert codex_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")
    payload_json = json.dumps(rcf.VALID_REVIEW_PAYLOAD)
    msg_item = {"type": "message", "role": "assistant", "status": "completed", "text": payload_json}

    bad_streams = [
        (
            "anon_start_id_item_anon_end",
            json.dumps({"type": "turn.started"}) + "\n"
            + json.dumps({"type": "item.completed", "turn_id": "t1", "item": msg_item}) + "\n"
            + json.dumps({"type": "turn.completed", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n",
        ),
        (
            "anon_start_id_item_id_end",
            json.dumps({"type": "turn.started"}) + "\n"
            + json.dumps({"type": "item.completed", "turn_id": "t1", "item": msg_item}) + "\n"
            + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n",
        ),
        (
            "id_start_anon_item_id_end",
            json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
            + json.dumps({"type": "item.completed", "item": msg_item}) + "\n"
            + json.dumps({"type": "turn.completed", "turn_id": "t1", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n",
        ),
        (
            "id_start_id_item_anon_end",
            json.dumps({"type": "turn.started", "turn_id": "t1"}) + "\n"
            + json.dumps({"type": "item.completed", "turn_id": "t1", "item": msg_item}) + "\n"
            + json.dumps({"type": "turn.completed", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n",
        ),
        (
            "non_string_turn_id",
            json.dumps({"type": "turn.started"}) + "\n"
            + json.dumps({"type": "item.completed", "turn_id": 123, "item": msg_item}) + "\n"
            + json.dumps({"type": "turn.completed"}) + "\n",
        ),
        (
            "item_in_progress",
            json.dumps({"type": "turn.started"}) + "\n"
            + json.dumps({"type": "item.completed", "item": {"type": "message", "role": "assistant", "status": "in_progress", "text": payload_json}}) + "\n"
            + json.dumps({"type": "turn.completed"}) + "\n",
        ),
        (
            "item_null_status",
            json.dumps({"type": "turn.started"}) + "\n"
            + json.dumps({"type": "item.completed", "item": {"type": "message", "role": "assistant", "status": None, "text": payload_json}}) + "\n"
            + json.dumps({"type": "turn.completed"}) + "\n",
        ),
    ]
    for tag, stream in bad_streams:
        exes = _make_stub_exes(tmp_path / tag, codex_spec={"stdout_text": stream})
        res = rc.run_review_clients(sel, packet, catalog, policy, executables=exes).results[0]
        assert res.status == rc.STATUS_MALFORMED, f"{tag}: expected malformed, got {res.status} ({res.error})"
        assert res.review_payload is None

    # Positive control: all-anonymous real codex exec --json sequence succeeds
    exes_ok = _make_stub_exes(
        tmp_path / "anon_ok",
        codex_spec={
            "stdout_text": (
                json.dumps({"type": "thread.started", "thread_id": "th-1"}) + "\n"
                + json.dumps({"type": "turn.started"}) + "\n"
                + json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": payload_json}}) + "\n"
                + json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}) + "\n"
            )
        },
    )
    res_ok = rc.run_review_clients(sel, packet, catalog, policy, executables=exes_ok).results[0]
    assert res_ok.status == rc.STATUS_COMPLETED
    assert res_ok.review_payload == rcf.VALID_REVIEW_PAYLOAD


def test_nonterminal_and_missing_terminal_status_rejected_across_all_clients(tmp_path: Path) -> None:
    """Host, Claude, Agy, and Codex must reject in_progress/queued/missing terminal markers."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    host_e = catalog.current_session
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    agy_e = catalog.get_entry("google", "gemini-4-neon")
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert claude_e and agy_e and codex_e
    payload = rcf.VALID_REVIEW_PAYLOAD
    payload_json = json.dumps(payload)

    sel_h, pkt_h = rcf.make_selection_and_packet(repo, [host_e], None, mode="current_session", preserves_host=True)
    for bad_host in (
        {"status": "in_progress", "model": host_e.canonical_model_id, "structured_output": payload},
        {"model": host_e.canonical_model_id, "structured_output": payload},
        {"status": "completed", "response": {"status": "in_progress"}, "structured_output": payload},
    ):
        rep = rc.run_review_clients(
            sel_h, pkt_h, catalog, policy,
            host_session=rc.HostSessionConfig(handler=lambda _r, _b, d=bad_host: d),
        )
        assert rep.results[0].status == rc.STATUS_FAILED, f"host {bad_host} -> {rep.results[0]}"
        assert rep.results[0].review_payload is None

    sel_c, pkt_c = rcf.make_selection_and_packet(repo, [claude_e], "high")
    for idx, bad_claude in enumerate((
        {"type": "result", "subtype": "success", "status": "in_progress", "is_error": False, "structured_output": payload},
        {"type": "result", "is_error": False, "structured_output": payload},
        {"type": "result", "subtype": "in_progress", "is_error": False, "structured_output": payload},
        {"type": "assistant", "subtype": "success", "is_error": False, "structured_output": payload},
        {"type": "result", "subtype": "success", "is_error": 1, "structured_output": payload},
    )):
        exes = _make_stub_exes(tmp_path / f"cl_{idx}", claude_spec={"stdout_text": json.dumps(bad_claude)})
        rep = rc.run_review_clients(sel_c, pkt_c, catalog, policy, executables=exes)
        assert rep.results[0].status == rc.STATUS_FAILED, f"claude {bad_claude} -> {rep.results[0]}"
        assert rep.results[0].review_payload is None

    sel_a, pkt_a = rcf.make_selection_and_packet(repo, [agy_e], "high")
    for idx, bad_agy in enumerate((
        {"status": "IN_PROGRESS", "model": "gemini-4-neon-high", "structured_output": payload},
        {"model": "gemini-4-neon-high", "structured_output": payload},
        {"status": None, "model": "gemini-4-neon-high", "structured_output": payload},
        {"status": "SUCCESS", "state": "running", "model": "gemini-4-neon-high", "structured_output": payload},
    )):
        exes = _make_stub_exes(tmp_path / f"ag_{idx}", agy_spec={"stdout_text": json.dumps(bad_agy)})
        rep = rc.run_review_clients(sel_a, pkt_a, catalog, policy, executables=exes)
        assert rep.results[0].status == rc.STATUS_FAILED, f"agy {bad_agy} -> {rep.results[0]}"
        assert rep.results[0].review_payload is None

    sel_x, pkt_x = rcf.make_selection_and_packet(repo, [codex_e], "high")
    for idx, bad_codex in enumerate((
        {"type": "response.completed", "response": {"status": "in_progress", "model": "gpt-6.2-sol"}},
        {"type": "response.completed", "response": {"status": "completed", "output": [{"type": "message", "status": "in_progress"}]}},
        {"type": "turn.completed", "turn": {"status": "queued"}},
    )):
        exes = _make_stub_exes(tmp_path / f"cx_{idx}", codex_spec={"stdout_text": json.dumps(bad_codex) + "\n", "write_last_message": payload_json})
        rep = rc.run_review_clients(sel_x, pkt_x, catalog, policy, executables=exes)
        assert rep.results[0].status == rc.STATUS_FAILED, f"codex {bad_codex} -> {rep.results[0]}"
        assert rep.results[0].review_payload is None


def test_host_cancel_callback_is_bounded_and_unstopped_workers_are_reported(tmp_path: Path) -> None:
    """run_bounded_callable must bound blocking on_cancel callbacks and report surviving or failing threads."""
    release_hook = threading.Event()
    release_worker = threading.Event()
    worker_started = threading.Event()

    def _hung_worker(cancel_event: threading.Event) -> dict[str, object]:
        worker_started.set()
        release_worker.wait(timeout=5.0)
        return {}

    def _hung_cancel() -> None:
        release_hook.wait(timeout=5.0)

    try:
        t0 = time.monotonic()
        out = rce.run_bounded_callable(
            _hung_worker, (), timeout_seconds=0.08, on_cancel=_hung_cancel, cancel_grace_seconds=0.12,
        )
        elapsed = time.monotonic() - t0
    finally:
        release_hook.set()
        release_worker.set()

    assert worker_started.is_set() is True
    assert out.timed_out is True
    assert out.started is True
    assert out.worker_stopped is False
    assert elapsed < 1.5
    assert "host_worker_still_running" in (out.error or "")
    assert "on_cancel_still_running" in (out.error or "")

    # Raising on_cancel is reported without blocking cooperative worker stop
    def _coop(cancel_event: threading.Event) -> dict[str, object]:
        cancel_event.wait(timeout=5.0)
        return {}

    def _bad_cancel() -> None:
        raise RuntimeError("hook boom")

    out_err = rce.run_bounded_callable(
        _coop, (), timeout_seconds=0.08, on_cancel=_bad_cancel, cancel_grace_seconds=0.5,
    )
    assert out_err.timed_out is True
    assert out_err.worker_stopped is True
    assert "on_cancel_failed: RuntimeError" in (out_err.error or "")

    # Default-bound positional args must not be overwritten with the cancel_event
    out_def = rce.run_bounded_callable(lambda a, b, sentinel="kept": sentinel, (1, 2))
    assert out_def.value == "kept"
    assert out_def.worker_stopped is True

    # Subsequent host entry in the same run is refused while an earlier host worker is still running
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    host_e = catalog.current_session
    sel2, pkt2 = rcf.make_selection_and_packet(repo, [host_e, host_e], None, mode="current_session", preserves_host=True)
    hold_host = threading.Event()
    calls = [0]

    def _stuck_host(_r: object, _b: bytes) -> dict[str, object]:
        calls[0] += 1
        hold_host.wait(timeout=5.0)
        return {}

    try:
        rep2 = rc.run_review_clients(
            sel2, pkt2, catalog, policy, timeout_seconds=0.06,
            host_session=rc.HostSessionConfig(handler=_stuck_host),
        )
    finally:
        hold_host.set()
    assert calls[0] == 1
    assert rep2.results[0].status == rc.STATUS_TIMEOUT
    assert rep2.results[0].worker_stopped is False
    assert rep2.results[1].status == rc.STATUS_REFUSED
    assert "host_worker_still_running" in (rep2.results[1].error or "")
