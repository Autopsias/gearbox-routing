"""Tests for codex_supervised.py — resume targets the captured thread, never --last.

Run: pytest scripts/test_codex_supervised.py -q  (from ~/.claude)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import codex_supervised as cs  # noqa: E402

TID = "019fcd38-a476-7241-8b06-41b5ed15e86f"
FLAGS = ["--json", "-o", "out.md"]


def test_thread_id_parsed_from_real_event_shape(tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_bytes(
        b'{"type":"thread.started","thread_id":"' + TID.encode() + b'"}\n'
        b'{"type":"turn.started"}\n'
    )
    assert cs.thread_id_from_log(log) == TID


def test_thread_id_none_when_no_session_started(tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_bytes(b'{"type":"turn.started"}\n[codex] noise line, not json\n')
    assert cs.thread_id_from_log(log) is None
    assert cs.thread_id_from_log(tmp_path / "missing.jsonl") is None


def test_first_attempt_is_fresh_exec():
    argv, mode = cs.attempt_argv(1, FLAGS, None)
    assert mode == "fresh"
    assert argv[:2] == ["codex", "exec"] and argv[-1] == "-"


def test_retry_resumes_by_explicit_id_never_last():
    argv, mode = cs.attempt_argv(2, FLAGS, TID)
    assert mode == "resume"
    assert argv[:4] == ["codex", "exec", "resume", TID]
    assert "--last" not in argv


def test_retry_without_id_restarts_fresh_instead_of_last():
    argv, mode = cs.attempt_argv(2, FLAGS, None)
    assert mode == "fresh"
    assert "--last" not in argv and "resume" not in argv


def test_both_attempt_paths_turn_off_the_ref_plans_write_server():
    from argparse import Namespace
    a = Namespace(sandbox="read-only", idle_timeout=600, model="gpt-6.2-sol", effort="medium",
                  service_tier="fast")
    flags = cs.build_flags(a, "out.md")
    for n, tid in ((1, None), (2, TID)):
        argv, _ = cs.attempt_argv(n, flags, tid)
        i = argv.index(cs.NO_REF_PLANS_WRITES[1])
        assert argv[i - 1] == "-c" and "enabled=false" in argv[i]
    assert 'sandbox_mode="read-only"' in flags and "model_reasoning_effort=medium" in flags
    assert 'service_tier="fast"' in flags
    a.service_tier = None  # default: no tier is sent
    assert not any("service_tier" in f for f in cs.build_flags(a, "out.md"))


def test_flags_omit_stream_idle_timeout_key():
    # codex-cli 0.176.0 exits "unknown configuration field `stream_idle_timeout_ms`" on this -c key.
    from argparse import Namespace
    a = Namespace(sandbox="read-only", idle_timeout=600, model="gpt-6.2-sol", effort="medium",
                  service_tier="fast")
    assert not any("stream_idle_timeout_ms" in f for f in cs.build_flags(a, "out.md"))
