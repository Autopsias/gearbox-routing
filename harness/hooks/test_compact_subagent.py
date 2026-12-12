#!/usr/bin/env python3
"""Tests for hooks/compact_subagent.py and subagent isolation in compact hooks."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import compact_policy_neuters as neuters  # noqa: E402
import compact_policy_spec as spec  # noqa: E402
import compact_policy_testkit as kit  # noqa: E402
import compact_subagent as subagent  # noqa: E402
import context_tokens as ct  # noqa: E402

WINDOW_1M = 1_000_000
WINDOW_200K = 200_000


def _usage_line(input_tokens, output_tokens=0, window=None, model=None):
    usage = {"input_tokens": input_tokens, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    if output_tokens:
        usage["output_tokens"] = output_tokens
    if window is not None:
        usage["contextWindow"] = window
    message = {"role": "assistant", "usage": usage, **({"model": model} if model is not None else {})}
    return json.dumps({"type": "assistant", "message": message}, separators=(",", ":"))


def _make_pair(tmp_path, session="parent-1", agent_id="a1", parent_ctx=150_000,
               sub_ctx=265_000, sub_output=0, sub_window=WINDOW_1M,
               sub_model="claude-opus-5[1m]", trailing_bytes=0):
    parent = tmp_path / ("%s.jsonl" % session)
    sub_dir = tmp_path / session / "subagents"
    sub_dir.mkdir(parents=True, exist_ok=True)
    sub_file = sub_dir / ("agent-%s.jsonl" % agent_id)
    kit.write_transcript(str(parent), [_usage_line(parent_ctx, window=WINDOW_1M)])
    lines = [_usage_line(sub_ctx, output_tokens=sub_output, window=sub_window, model=sub_model)]
    if trailing_bytes:
        lines.append(kit.tool_result_line(trailing_bytes))
    kit.write_transcript(str(sub_file), lines)
    return str(parent), str(sub_file)


def _clean_env(extra=None):
    env = {k: "" for k in (
        "ANTHROPIC_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL",
        "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
        "GEARBOX_COMPACT_SUBAGENT",
    )}
    if extra:
        env.update(extra)
    return env


def _sub_pre(home, session, transcript, agent_id, agent_type="Explore", trigger="auto", env=None):
    payload = {"session_id": session, "trigger": trigger, "transcript_path": transcript, "agent_id": agent_id, "agent_type": agent_type}
    return kit.run(home, "pre-compact", stdin=payload, env=_clean_env(env))


def _sub_post(home, session, transcript, agent_id, agent_type="Explore", trigger="auto", env=None):
    payload = {"session_id": session, "trigger": trigger, "transcript_path": transcript, "agent_id": agent_id, "agent_type": agent_type}
    return kit.run(home, "post-compact", stdin=payload, env=_clean_env(env))


# --- 1. Before/after bug reproduction --------------------------------------


def test_subagent_pre_compact_reads_own_transcript_and_blocks(tmp_path):
    home = tmp_path / "home"
    parent, _sub = _make_pair(tmp_path, parent_ctx=150_000, sub_ctx=265_000)
    done = _sub_pre(home, "parent-1", parent, "a1", agent_type="research")
    assert done.returncode == 0
    out = json.loads(done.stdout)
    assert out["decision"] == "block"
    row = kit.last_event(home, "pre-compact", "parent-1")
    assert row["type"] == "subagent"
    assert row["agent_id"] == "a1"
    assert row["agent_type"] == "research"
    assert row["ctx"] == 265_000
    assert row["observed_input_ctx"] == 265_000
    assert row["decision"] == "block"
    assert row["reason"] == "subagent_deferred"
    assert not os.path.exists(kit.live_root(home, "pending", "parent-1.json"))
    assert not os.path.exists(kit.live_root(home, "policy", "parent-1.json"))


# --- 2. Safety matrix & path validation ------------------------------------


@pytest.mark.parametrize("trigger,expected_reason", [("manual", "trigger:manual"), ("error", "trigger:error")])
def test_non_auto_triggers_always_allow(trigger, expected_reason):
    assert subagent.subagent_verdict(trigger, 265_000, 265_000, WINDOW_1M, 816_250) == ("allow", expected_reason)


def test_safety_matrix_headroom_ceiling_and_unreadable(tmp_path):
    assert subagent.subagent_verdict("auto", 920_000, 920_000, WINDOW_1M, 950_000) == ("allow", "no_headroom")
    assert subagent.subagent_verdict("auto", 850_000, 850_000, WINDOW_1M, 816_250) == ("allow", "at_ceiling")
    assert subagent.subagent_verdict("auto", 110_000, 110_000, WINDOW_200K, 150_000) == ("allow", "no_headroom")
    assert subagent.subagent_verdict("auto", 80_000, 80_000, WINDOW_200K, 100_000) == ("block", "subagent_deferred")
    assert subagent.subagent_ceiling(250_000, WINDOW_1M) == (812_500, 750_000)
    assert subagent.subagent_ceiling(50_000, WINDOW_200K) == (100_000, 150_000)

    home = tmp_path / "home"
    done = _sub_pre(home, "s1", str(tmp_path / "missing.jsonl"), "a1")
    assert done.returncode == 0 and done.stdout == ""
    row = kit.last_event(home, "pre-compact", "s1")
    assert row["decision"] == "allow" and row["reason"].startswith("unreadable_context:")


@pytest.mark.parametrize("bad_id", ["../escape", "a/b", "a\\b", "a..b", "x" * 129, "bad id"])
def test_invalid_agent_id_rejected_and_fails_open(tmp_path, bad_id):
    assert subagent.subagent_transcript_path("/tmp/s.jsonl", bad_id) is None
    home = tmp_path / "home"
    parent = str(tmp_path / "s.jsonl")
    kit.write_transcript(parent, [_usage_line(265_000, window=WINDOW_1M)])
    done = _sub_pre(home, "s1", parent, bad_id)
    assert done.returncode == 0 and done.stdout == ""
    row = kit.last_event(home, "pre-compact", "s1")
    assert row["decision"] == "allow"
    assert "invalid_subagent_path" in row["reason"]


# --- 3-8. Named invariant tests --------------------------------------------


def test_trailing_estimate_cannot_corroborate_window(tmp_path):
    """190k observed input + ~60k trailing tokens on asserted 1M -> allow/window_uncorroborated."""
    sub_file = tmp_path / "agent-a1.jsonl"
    kit.write_transcript(str(sub_file), [
        _usage_line(190_000, window=WINDOW_1M),
        kit.tool_result_line(60_000 * ct.BYTES_PER_TOKEN),
    ])
    ctx_est, obs_in, win, origin, src = ct.context_tokens_detail(str(sub_file))
    assert src == "read" and win == WINDOW_1M and origin == "transcript"
    assert obs_in == 190_000
    assert ctx_est >= 250_000
    assert subagent.subagent_verdict("auto", ctx_est, obs_in, win, 812_500) == (
        "allow", "window_uncorroborated"
    )


def test_output_tokens_and_exact_200k_input_cannot_corroborate_1m_window(tmp_path):
    """200k input + 1k output fails open; 200,001 API-accepted input corroborates 1M."""
    f_exact = tmp_path / "exact.jsonl"
    kit.write_transcript(str(f_exact), [_usage_line(200_000, output_tokens=1_000, window=WINDOW_1M)])
    ctx_est, obs_in, win, _orig, _src = ct.context_tokens_detail(str(f_exact))
    assert obs_in == 200_000 and ctx_est == 201_000
    assert subagent.subagent_verdict("auto", ctx_est, obs_in, win, 812_500) == ("allow", "window_uncorroborated")

    f_over = tmp_path / "over.jsonl"
    kit.write_transcript(str(f_over), [_usage_line(200_001, output_tokens=1_000, window=WINDOW_1M)])
    ctx_est2, obs_in2, win2, _orig2, _src2 = ct.context_tokens_detail(str(f_over))
    assert obs_in2 == 200_001 and ctx_est2 == 201_001
    assert subagent.subagent_verdict("auto", ctx_est2, obs_in2, win2, 812_500) == ("block", "subagent_deferred")


def test_custom_gateway_env_blocks_override_trust(tmp_path, monkeypatch):
    """Gateway/Bedrock/Vertex env fails open across ALL origins; direct 800k rejected."""
    for origin in ("override", "model_id", "transcript"):
        assert subagent.subagent_verdict("auto", 245_000, 230_000, WINDOW_1M, 812_500, window_origin=origin, gateway_active=True) == ("allow", "gateway_window_unverified")

    home = tmp_path / "home"
    override_file = home / ".gearbox-state" / "compaction" / "model-windows.json"
    override_file.parent.mkdir(parents=True, exist_ok=True)
    override_file.write_text(json.dumps({"claude-custom": WINDOW_1M}), encoding="utf-8")

    origin_cases = [("override", None, "claude-custom"), ("model_id", None, "claude-opus-5[1m]"), ("transcript", WINDOW_1M, "claude-opus-5")]
    gateway_envs = [{"ANTHROPIC_BASE_URL": "https://gateway.internal"}, {"CLAUDE_CODE_USE_BEDROCK": "1"}]
    for origin, win, model in origin_cases:
        parent, _ = _make_pair(tmp_path / origin, agent_id="gw1", sub_ctx=230_000, sub_window=win, sub_model=model, trailing_bytes=15_000 * ct.BYTES_PER_TOKEN)
        for gw_env in gateway_envs:
            done = _sub_pre(home, "gw-" + origin, parent, "gw1", env=gw_env)
            assert done.returncode == 0 and done.stdout == ""
            row = kit.last_event(home, "pre-compact", "gw-" + origin)
            assert row["window_origin"] == origin and row["decision"] == "allow" and row["reason"] == "gateway_window_unverified"

    for direct in ("", "https://api.anthropic.com", "https://api.anthropic.com/"):
        monkeypatch.setenv("ANTHROPIC_BASE_URL", direct)
        for var in subagent._GATEWAY_ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        assert subagent.gateway_env_active() is False

    assert subagent.subagent_verdict("auto", 180_000, 180_000, 800_000, 645_000, window_origin="override", gateway_active=False) == ("allow", "unsupported_model_window")


def test_state_paths_are_disjoint(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GEARBOX_COMPACT_SOURCE", raising=False)
    prefix = "a" * 120
    id1, id2 = prefix + "-one", prefix + "-two"
    k1 = subagent.subagent_state_key("sess-1", id1)
    k2 = subagent.subagent_state_key("sess-1", id2)
    assert k1 != k2 and len(k1) <= 57 and len(k2) <= 57

    p1 = Path(subagent.subagent_policy_path("sess-1", id1))
    p2 = Path(subagent.subagent_policy_path("sess-1", id2))
    q1 = Path(subagent.subagent_pending_path("sess-1", id1))
    q2 = Path(subagent.subagent_pending_path("sess-1", id2))
    assert p1 != p2 and q1 != q2

    base = Path(kit.live_root(tmp_path))
    for path in (p1, p2, q1, q2):
        assert (base / "subagents") in path.parents
        assert (base / "policy") not in path.parents
        assert (base / "pending") not in path.parents


def test_concurrent_cleanup_and_policy_update_keep_stable_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GEARBOX_COMPACT_SOURCE", raising=False)

    subagent.record_subagent_effective_window("s-lock", "a1", 250_000)
    subagent.record_subagent_effective_window("s-lock", "a2", 250_000)
    lock_path = subagent.subagent_lock_path()
    ino_before = os.stat(lock_path).st_ino

    # Make a stale file >7 days old and verify cleanup + pruning preserve state.lock inode.
    stale_path = subagent.subagent_policy_path("s-old", "stale")
    subagent.record_subagent_effective_window("s-old", "stale", 250_000)
    old_ts = time.time() - (8 * 24 * 3600)
    os.utime(stale_path, (old_ts, old_ts))

    subagent.clear_subagent_policy("s-lock", "a1")
    subagent.prune_stale_subagent_state()
    assert not os.path.exists(subagent.subagent_policy_path("s-lock", "a1"))
    assert not os.path.exists(stale_path)
    assert os.path.exists(subagent.subagent_policy_path("s-lock", "a2"))
    assert os.stat(lock_path).st_ino == ino_before

    # Concurrent read-modify-write updates under state.lock must serialize without losing writes.
    inside = threading.Event()

    def slow(doc):
        inside.set()
        time.sleep(0.15)
        doc = dict(doc or {})
        doc["slow"] = 1
        return doc

    def fast(doc):
        doc = dict(doc or {})
        doc["fast"] = 1
        return doc

    t = threading.Thread(
        target=subagent.update_subagent_policy, args=("s-lock", "a2", slow)
    )
    t.start()
    inside.wait(timeout=5)
    subagent.update_subagent_policy("s-lock", "a2", fast)
    t.join(timeout=10)
    final_doc = json.loads(Path(subagent.subagent_policy_path("s-lock", "a2")).read_text())
    assert final_doc.get("slow") == 1 and final_doc.get("fast") == 1
    assert os.stat(lock_path).st_ino == ino_before


def test_subagent_transcript_path_idempotent_when_claude_passes_subagent_path(tmp_path):
    home = tmp_path / "home"
    _parent, sub_file = _make_pair(tmp_path, session="sess-idem", agent_id="a1", sub_ctx=265_000)
    assert subagent.subagent_transcript_path(sub_file, "a1") == sub_file
    done = _sub_pre(home, "sess-idem", sub_file, "a1")
    assert done.returncode == 0
    assert json.loads(done.stdout)["decision"] == "block"


def test_block_clears_stale_pending_before_manual_post(tmp_path):
    home = tmp_path / "home"
    parent, _sub = _make_pair(tmp_path, session="sess-pend", agent_id="a1", sub_ctx=265_000)
    # Seed a stale subagent pending record via a manual PreCompact (allowed -> writes pending).
    done_allow = _sub_pre(home, "sess-pend", parent, "a1", trigger="manual")
    assert done_allow.returncode == 0 and done_allow.stdout == ""
    # Now an auto PreCompact blocks -> must clear the stale pending record.
    done_block = _sub_pre(home, "sess-pend", parent, "a1", trigger="auto")
    assert done_block.returncode == 0 and json.loads(done_block.stdout)["decision"] == "block"
    # Subsequent manual PostCompact must see ctx_before is None.
    done_post = _sub_post(home, "sess-pend", parent, "a1", trigger="manual")
    assert done_post.returncode == 0
    row = kit.last_event(home, "compacted", "sess-pend")
    assert row["type"] == "subagent" and row["agent_id"] == "a1"
    assert row["ctx_before"] is None


def test_post_compact_does_not_report_previous_summary(tmp_path):
    home = tmp_path / "home"
    parent = tmp_path / "sess-sum.jsonl"
    sub_dir = tmp_path / "sess-sum" / "subagents"
    sub_dir.mkdir(parents=True)
    sub_file = sub_dir / "agent-a1.jsonl"
    kit.compacted_transcript(str(parent), 40_000, summary="OLD PARENT SUMMARY", window=WINDOW_1M)
    kit.compacted_transcript(str(sub_file), 265_000, summary="OLD SUBAGENT SUMMARY", window=WINDOW_1M)

    done = _sub_post(home, "sess-sum", str(parent), "a1", agent_type="Explore", trigger="auto")
    assert done.returncode == 0
    row = kit.last_event(home, "compacted", "sess-sum")
    assert row["type"] == "subagent"
    assert row["compact_summary_chars"] is None
    assert row["ctx_after"] is None
    assert row["ctx_after_deferred"] is False
    assert not os.path.exists(kit.live_root(home, "deferred", "sess-sum.json"))


# --- 9. Parent isolation, kill switches, hook-error tags, SessionStart -----


def test_parent_isolation_kill_switches_and_session_start(tmp_path):
    home = tmp_path / "home"
    parent, _sub = _make_pair(tmp_path, session="par-iso", agent_id="a1", sub_ctx=265_000)

    # Seed parent policy and pending.
    kit.prompt(home, "par-iso", "/plan-harden check")
    kit.pre_compact(home, "par-iso", parent, trigger="manual")
    parent_policy_before = kit.policy(home, "par-iso")
    parent_pending_path = kit.live_root(home, "pending", "par-iso.json")
    assert os.path.exists(parent_pending_path)

    # Subagent PreCompact + PostCompact must leave parent policy, pending, deferred untouched.
    assert json.loads(_sub_pre(home, "par-iso", parent, "a1").stdout)["decision"] == "block"
    assert _sub_post(home, "par-iso", parent, "a1", trigger="auto").returncode == 0
    assert kit.policy(home, "par-iso") == parent_policy_before
    assert os.path.exists(parent_pending_path)
    assert not os.path.exists(kit.live_root(home, "deferred", "par-iso.json"))

    # Subagent policy JSON is removed by PostCompact.
    sub_pol = os.path.join(kit.live_root(home, "subagents", "policy"), subagent.subagent_state_key("par-iso", "a1") + ".json")
    assert not os.path.exists(sub_pol)

    # Seed a subagent compacted row WITH real ctx_before so removing _last_compacted_line's
    # subagent filter would emit "Context before compaction: 265000 tokens" on parent SessionStart.
    assert _sub_pre(home, "par-iso", parent, "a1", trigger="manual").stdout == ""
    assert _sub_post(home, "par-iso", parent, "a1", trigger="manual").returncode == 0
    assert kit.last_event(home, "compacted", "par-iso")["ctx_before"] == 265_000

    # Parent SessionStart(compact) ignores subagent compacted rows.
    ss_parent = kit.session_start(home, "par-iso")
    assert ss_parent.returncode == 0
    assert "Context before compaction" not in ss_parent.stdout
    assert "265000" not in ss_parent.stdout

    # Subagent SessionStart(compact) returns 0 with empty stdout.
    ss_sub = kit.run(
        home, "session-start",
        stdin={"session_id": "par-iso", "how_started": "compact", "agent_id": "a1"},
    )
    assert ss_sub.returncode == 0 and ss_sub.stdout == ""

    # Kill switches: global env, subagent env, subagent file (all against 'a1' which has the 265k/1M transcript).
    for extra_env in ({"GEARBOX_COMPACT_POLICY": "off"}, {"GEARBOX_COMPACT_SUBAGENT": "off"}):
        res = _sub_pre(home, "par-iso", parent, "a1", env=extra_env)
        assert res.returncode == 0 and res.stdout == ""
    disabled_file = Path(kit.live_root(home, "SUBAGENT_DISABLED"))
    disabled_file.write_text("1", encoding="utf-8")
    res_file = _sub_pre(home, "par-iso", parent, "a1")
    assert res_file.returncode == 0 and res_file.stdout == ""
    disabled_file.unlink()


def test_run_stdin_hook_preserves_agent_fields_on_hook_error(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GEARBOX_COMPACT_SOURCE", raising=False)
    mod = kit.load_policy()
    payload = {"session_id": "err-sess", "agent_id": "a-err", "agent_type": "Explore"}
    monkeypatch.setattr(mod, "read_payload", lambda: payload)
    monkeypatch.setattr(mod, "cmd_pre_compact", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
    assert mod.run_stdin_hook("pre-compact") == 0
    row = kit.last_event(tmp_path, "pre-compact", "err-sess")
    assert row["reason"] == "hook-error"
    assert row["agent_id"] == "a-err"
    assert row["agent_type"] == "Explore"


def test_invalid_measurements_fail_open_in_subagent_pre_compact(tmp_path):
    """Invalid measurements, missing post-turn usage, and post-compaction tails must fail open (allow)."""
    home = tmp_path / "home"
    for tag, kw in (("neg", dict(sub_ctx=910_000, sub_output=-500_000, sub_window=WINDOW_1M)), ("frac", dict(sub_ctx=265_000, sub_window=1_000_000.5))):
        parent_p, _ = _make_pair(tmp_path / tag, session="s-" + tag, agent_id="a1", **kw)
        done = _sub_pre(home, "s-" + tag, parent_p, "a1")
        assert done.returncode == 0 and done.stdout == "" and kit.last_event(home, "pre-compact", "s-" + tag)["decision"] == "allow"
    assert subagent.subagent_verdict("auto", 410_000, 910_000, WINDOW_1M, 900_000) == ("allow", "unreadable_context")
    assert subagent.subagent_verdict("auto", 265_000, 265_000, 1_000_000.5, 812_500) == ("allow", "unreadable_context")
    for tag, tail in (
        ("neg", [_usage_line(910_000, output_tokens=-500_000, window=WINDOW_1M, model="claude-opus-5[1m]")]),
        ("frac", [_usage_line(265_000, window=1_000_000.5, model="claude-opus-5[1m]")]),
        ("null-usage", [json.dumps({"type": "assistant", "message": {"role": "assistant", "stop_reason": "end_turn", "usage": None}})]),
        ("missing-usage", [json.dumps({"type": "assistant", "message": {"role": "assistant", "stop_reason": "end_turn", "content": []}})]),
        ("post-compact", [json.dumps({"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"}), json.dumps({"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "Summary"}})]),
    ):
        parent_fb, sub_fb = _make_pair(tmp_path / ("fb-" + tag), session="s-fb-" + tag, agent_id="a1", sub_ctx=265_000)
        kit.write_transcript(sub_fb, [_usage_line(265_000, window=WINDOW_1M, model="claude-opus-5[1m]"), *tail])
        assert ct.context_tokens_detail(sub_fb)[0] is None
        done_fb = _sub_pre(home, "s-fb-" + tag, parent_fb, "a1")
        assert done_fb.returncode == 0 and done_fb.stdout == ""
        row_fb = kit.last_event(home, "pre-compact", "s-fb-" + tag)
        assert row_fb["decision"] == "allow" and row_fb["reason"].startswith("unreadable_context:measurement_unavailable:")


def test_empty_agent_id_subagent_payload_never_touches_parent_state(tmp_path):
    """Empty agent_id with agent_type or subagent transcript_path stays isolated from parent."""
    home = tmp_path / "home"
    parent, sub_file = _make_pair(tmp_path, session="par-empty", agent_id="a1", sub_ctx=265_000)
    kit.prompt(home, "par-empty", "/plan-harden check")
    kit.pre_compact(home, "par-empty", parent, trigger="manual")
    parent_policy_before = kit.policy(home, "par-empty")
    parent_pending = Path(kit.live_root(home, "pending", "par-empty.json"))
    parent_pending_before = parent_pending.read_text(encoding="utf-8")

    for bad_payload in (
        {"session_id": "par-empty", "trigger": "auto", "transcript_path": sub_file, "agent_id": "", "agent_type": "Explore"},
        {"session_id": "par-empty", "trigger": "auto", "transcript_path": sub_file},
    ):
        assert subagent.is_subagent_payload(bad_payload) is True
        res_pre = kit.run(home, "pre-compact", stdin=bad_payload, env=_clean_env())
        assert res_pre.returncode == 0 and res_pre.stdout == ""
        for extra in (None, {"GEARBOX_COMPACT_POLICY": "off"}):
            res_post = kit.run(home, "post-compact", stdin=bad_payload, env=_clean_env(extra))
            assert res_post.returncode == 0
        res_ss = kit.run(home, "session-start", stdin={**bad_payload, "how_started": "compact"}, env=_clean_env())
        assert res_ss.returncode == 0 and res_ss.stdout == ""
        assert kit.policy(home, "par-empty") == parent_policy_before
        assert parent_pending.read_text(encoding="utf-8") == parent_pending_before
        assert not os.path.exists(kit.live_root(home, "deferred", "par-empty.json"))
    # Main-thread `--agent` sessions send agent_type without agent_id and must keep main policy.
    main_agent = {"session_id": "par-agent-main", "trigger": "auto", "transcript_path": parent, "agent_type": "claude-security:claude-security"}
    assert subagent.is_subagent_payload(main_agent) is False
    kit.prompt(home, "par-agent-main", "/plan-harden check")
    parent_250k, _ = _make_pair(tmp_path / "main250k", session="par-agent-main", agent_id="a0", parent_ctx=250_000)
    res_main = kit.run(home, "pre-compact", stdin={**main_agent, "transcript_path": parent_250k}, env=_clean_env())
    assert json.loads(res_main.stdout)["decision"] == "block"


def test_failed_pending_unlink_downgrades_block_to_allow(tmp_path, monkeypatch, capsys):
    """PermissionError on clearing stale subagent pending must fail open (allow), never block."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GEARBOX_COMPACT_SOURCE", raising=False)
    for k, v in _clean_env().items():
        monkeypatch.setenv(k, v)
    parent, _sub = _make_pair(tmp_path, session="s-perm", agent_id="a1", sub_ctx=265_000)
    subagent.write_subagent_pending("s-perm", "a1", {"ctx": 260_000})
    pending_path = subagent.subagent_pending_path("s-perm", "a1")
    real_unlink = os.unlink

    def deny_pending_unlink(path, *args, **kwargs):
        if os.path.abspath(path) == os.path.abspath(pending_path):
            raise PermissionError("blocked")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", deny_pending_unlink)
    rc = subagent.handle_pre_compact({"session_id": "s-perm", "trigger": "auto", "transcript_path": parent, "agent_id": "a1", "agent_type": "Explore"})
    assert rc == 0 and capsys.readouterr().out == ""
    row = kit.last_event(home, "pre-compact", "s-perm")
    assert row["decision"] == "allow" and row["reason"] == "pending_clear_failed"
    assert json.loads(Path(pending_path).read_text(encoding="utf-8"))["ctx"] == 265_000


# --- 10. Independent spec & dual-breaker neuter probes ---------------------


def test_subagent_independent_safety_spec():
    spec.c_subagent_envelope(subagent)
    spec.c_subagent_gateway_refusal(subagent)
    spec.c_subagent_window_uncorroborated(subagent)


def _n_subagent_headroom_and_corroboration():
    setattr(subagent, "MIN_HEADROOM", 0)
    setattr(subagent, "subagent_corroborated", lambda _obs, _win: True)


def _n_subagent_corroboration_only():
    setattr(subagent, "subagent_corroborated", lambda _obs, _win: True)


def _n_subagent_gateway_bypass():
    real = subagent.subagent_verdict
    setattr(subagent, "subagent_verdict", lambda *a, **kw: real(*a, **{**kw, "gateway_active": False}))


@pytest.mark.parametrize("name,breaker,check,phrase", [
    ("subagent-envelope-dual-breaker", _n_subagent_headroom_and_corroboration, spec.c_subagent_envelope, "subagent veto blocks outside its permitted envelope"),
    ("subagent-corroboration-breaker", _n_subagent_corroboration_only, spec.c_subagent_window_uncorroborated, "subagent veto blocked at observed_input="),
    ("subagent-gateway-refusal-breaker", _n_subagent_gateway_bypass, spec.c_subagent_gateway_refusal, "gateway active must fail open"),
])
def test_subagent_neuter_probes(name, breaker, check, phrase):
    check(subagent)
    with neuters.shared_modules_restored():
        breaker()
        with pytest.raises(AssertionError) as exc:
            check(subagent)
        assert phrase in str(exc.value), "%s failed with wrong phrase: %r" % (name, str(exc.value))
    check(subagent)
