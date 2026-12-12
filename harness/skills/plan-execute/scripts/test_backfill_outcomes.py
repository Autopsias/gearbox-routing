"""Tests for skills/plan-execute/scripts/backfill_outcomes.py (BF-01)."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

import pytest

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import attestation  # noqa: E402
import backfill_outcomes as bf  # noqa: E402


def _make_row(
    *,
    project="demo-proj",
    plan="demo-plan-2026-12-06",
    session="s01",
    ts="2026-12-06T10:10:00+00:00",
    record_id="rec-001",
    generation=0,
    attempt=1,
    backend="claude",
    model_ran="sonnet",
    reasoning_ran="medium",
    tier_ran="sonnet@medium",
    model_ran_source="requested",
    usage=None,
    inline_fix=None,
):
    return {
        "ts": ts,
        "project": project,
        "plan": plan,
        "session": session,
        "generation": generation,
        "task_class": "agentic_build",
        "backend": backend,
        "model_authored": "sonnet",
        "reasoning_authored": "medium",
        "tier_authored": "sonnet@medium",
        "model_ran": model_ran,
        "reasoning_ran": reasoning_ran,
        "tier_ran": tier_ran,
        "model_ran_source": model_ran_source,
        "effort_mechanism": "tier_agent",
        "orchestrator_ctx_tokens": None,
        "usage": usage or dict(attestation.UNAVAILABLE),
        "inline_fix": inline_fix,
        "degraded_from": None,
        "escalated_from": None,
        "routing_experiment": None,
        "routing_provenance": "default_resolved",
        "ssot_version_ran": 47,
        "attempt": attempt,
        "rework_count": 0,
        "stuck_armed": False,
        "gates_failed": [],
        "result": "passed",
        "verified": True,
        "record_id": record_id,
    }


def _make_plan(repo_root, plan_slug="demo-plan-2026-12-06", dispatches=None, receipts=None):
    (repo_root / ".git").mkdir(parents=True, exist_ok=True)
    plan_dir = repo_root / "_plans" / plan_slug
    plan_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    for ts, sids in (dispatches or []):
        lines.append(json.dumps({"ts": ts, "event": "dispatch_started", "session_ids": list(sids)}))
    (plan_dir / "run.ndjson").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    if receipts is not None:
        state = {"schema_version": 2, "dispatch_receipts": receipts}
        (plan_dir / "run_state.json").write_text(json.dumps(state), encoding="utf-8")
    return plan_dir


def _write_transcript(
    projects_root,
    agent_id,
    *,
    plan_slug="demo-plan-2026-12-06",
    session="s01",
    start_ts="2026-12-06T10:01:00+00:00",
    assistant_events=None,
    agent_type="tier-sonnet-medium",
):
    sub = projects_root / "proj-a" / "sess-1" / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    t_path = sub / f"agent-{agent_id}.jsonl"
    events = [
        {
            "type": "user",
            "timestamp": start_ts,
            "message": {"role": "user", "content": f"Execute session {session} for {plan_slug}"},
        },
    ]
    for ev in (assistant_events or [
        ("2026-12-06T10:05:00+00:00", "msg-1", "claude-sonnet-5-5",
         {"input_tokens": 100, "output_tokens": 200, "cache_read_input_tokens": 1000,
          "cache_creation_input_tokens": 50}, "end_turn"),
    ]):
        ts, mid, model, usage, stop = ev
        events.append({
            "type": "assistant",
            "timestamp": ts,
            "message": {"id": mid, "model": model, "usage": usage, "stop_reason": stop},
        })
    t_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    if agent_type is not None:
        (sub / f"agent-{agent_id}.meta.json").write_text(
            json.dumps({"agentType": agent_type}), encoding="utf-8",
        )
    return t_path


def _write_ledger(path, rows_or_raw):
    chunks = []
    for item in rows_or_raw:
        if isinstance(item, bytes):
            chunks.append(item)
        else:
            chunks.append((json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8"))
    path.write_bytes(b"".join(chunks))
    return path


def test_historical_backfill_rejects_post_outcome_resume(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo = tmp_path / "demo-proj"
    _make_plan(repo, dispatches=[("2026-12-06T10:00:00+00:00", ["s01"])])

    # Part 1: transcript already contains a post-outcome assistant turn -> rejected.
    t_resumed = _write_transcript(
        projects_root, "resumed1",
        assistant_events=[
            ("2026-12-06T10:05:00+00:00", "m1", "claude-sonnet-5-5",
             {"input_tokens": 100, "output_tokens": 200, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 0}, "end_turn"),
            ("2026-12-06T10:15:00+00:00", "m2", "claude-sonnet-5-5",
             {"input_tokens": 500, "output_tokens": 900, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 0}, "end_turn"),
        ],
    )
    ledger = _write_ledger(tmp_path / "outcomes.ndjson", [_make_row(ts="2026-12-06T10:10:00+00:00")])
    rep1 = bf.run_backfill(ledger, plans_roots=[repo / "_plans"], apply=True)
    assert rep1["updated"] == 0
    assert rep1["skipped"].get("post_outcome_activity") == 1
    t_resumed.unlink()

    # Part 2: append a post-cutoff request BETWEEN validation and pricing to prove single-read parsing.
    t_valid = _write_transcript(
        projects_root, "valid1",
        assistant_events=[
            ("2026-12-06T10:05:00+00:00", "m1", "claude-sonnet-5-5",
             {"input_tokens": 100, "output_tokens": 200, "cache_read_input_tokens": 1000,
              "cache_creation_input_tokens": 50}, "end_turn"),
        ],
    )
    orig_validate = bf._validate_captured_events
    appended = []

    def _validate_then_append(*args, **kwargs):
        err = orig_validate(*args, **kwargs)
        if err is None and not appended:
            appended.append(True)
            extra = {
                "type": "assistant",
                "timestamp": "2026-12-06T10:20:00+00:00",
                "message": {
                    "id": "m-late",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 999999, "output_tokens": 999999,
                              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                    "stop_reason": "end_turn",
                },
            }
            with open(t_valid, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(extra) + "\n")
        return err

    monkeypatch.setattr(bf, "_validate_captured_events", _validate_then_append)
    rep2 = bf.run_backfill(ledger, plans_roots=[repo / "_plans"], apply=True)
    assert appended == [True]
    assert rep2["applied"] is True
    assert rep2["priced"] == 1
    row_after = json.loads(ledger.read_text(encoding="utf-8").strip())
    assert row_after["model_ran"] == "claude-sonnet-5-5"
    assert row_after["usage"]["input_tokens"] == 100
    assert row_after["usage"]["output_tokens"] == 200


def test_historical_backfill_rejects_duplicate_plan_identity(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo1 = tmp_path / "a" / "demo-proj"
    repo2 = tmp_path / "b" / "demo-proj"
    _make_plan(repo1, dispatches=[("2026-12-06T10:00:00+00:00", ["s01"])])
    _make_plan(repo2, dispatches=[("2026-12-06T10:00:00+00:00", ["s01"])])
    _write_transcript(projects_root, "dup1")
    ledger = _write_ledger(tmp_path / "outcomes.ndjson", [_make_row()])
    before = ledger.read_bytes()

    rep = bf.run_backfill(ledger, plans_roots=[repo1 / "_plans", repo2 / "_plans"], apply=True)
    assert rep["applied"] is False
    assert rep["updated"] == 0
    assert rep["skipped"].get("duplicate_plan_identity") == 1
    assert ledger.read_bytes() == before


def test_historical_backfill_keeps_exact_receipt_authoritative(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo = tmp_path / "demo-proj"
    # A valid transcript exists on disk that transcript_find.find would match if allowed to fall back.
    _write_transcript(projects_root, "other-valid")
    bad_path = tmp_path / "nonexistent-agent.jsonl"
    receipts = {
        "s01": {
            "agent_id": "missing-agent",
            "transcript": str(bad_path),
            "backend": "claude",
            "generation": 0,
            "attempt": 1,
            "recorded_at": "2026-12-06T10:05:00+00:00",
        },
        "s02": {
            "agent_id": "missing-by-id",
            "transcript": None,
            "backend": "claude",
            "generation": 0,
            "attempt": 1,
            "recorded_at": "2026-12-06T10:05:00+00:00",
        },
    }
    _make_plan(
        repo,
        dispatches=[("2026-12-06T10:00:00+00:00", ["s01", "s02"])],
        receipts=receipts,
    )
    _write_transcript(projects_root, "other-valid-s02", session="s02")
    ledger = _write_ledger(tmp_path / "outcomes.ndjson", [
        _make_row(session="s01", record_id="r-s01"),
        _make_row(session="s02", record_id="r-s02"),
    ])
    before = ledger.read_bytes()

    rep = bf.run_backfill(ledger, plans_roots=[repo / "_plans"], apply=True)
    assert rep["applied"] is False
    assert rep["updated"] == 0
    assert rep["skipped"].get("authoritative_receipt_invalid") == 2
    assert ledger.read_bytes() == before


def test_historical_backfill_skips_repeat_resolutions_and_shared_transcript(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo = tmp_path / "demo-proj"
    t_s01 = _write_transcript(projects_root, "a-s01", session="s01")
    t_shared = _write_transcript(projects_root, "a-shared", session="s02")
    receipts = {
        "s01": {"agent_id": "a-s01", "transcript": str(t_s01), "backend": "claude",
                "generation": 0, "attempt": 1, "recorded_at": "2026-12-06T10:05:00+00:00"},
        "s02": {"agent_id": "a-shared", "transcript": str(t_shared), "backend": "claude",
                "generation": 0, "attempt": 1, "recorded_at": "2026-12-06T10:05:00+00:00"},
        "s03": {"agent_id": "a-shared", "transcript": str(t_shared), "backend": "claude",
                "generation": 0, "attempt": 1, "recorded_at": "2026-12-06T10:05:00+00:00"},
    }
    _make_plan(repo, dispatches=[("2026-12-06T10:00:00+00:00", ["s01", "s02", "s03"])], receipts=receipts)
    attested_usage = {
        "input_tokens": 100, "output_tokens": 200, "cache_read_tokens": 0, "cache_creation_tokens": 0,
        "cost_usd": 0.01, "cost_source": "model_prices", "source": "subagent-transcript", "scope": "worker",
    }
    ledger = _write_ledger(tmp_path / "outcomes.ndjson", [
        # s01 has an already-attested row AND an unattested second resolution for the SAME dispatch.
        _make_row(session="s01", record_id="r-s01-a", attempt=1, model_ran="claude-sonnet-5-5",
                  tier_ran="claude-sonnet-5-5@medium", model_ran_source="attested", usage=attested_usage),
        _make_row(session="s01", record_id="r-s01-b", attempt=2, ts="2026-12-06T10:12:00+00:00"),
        # s02 already attested on t_shared; s03 points to the SAME t_shared.
        _make_row(session="s02", record_id="r-s02", model_ran="claude-sonnet-5-5",
                  tier_ran="claude-sonnet-5-5@medium", model_ran_source="attested", usage=attested_usage),
        _make_row(session="s03", record_id="r-s03"),
    ])
    before = ledger.read_bytes()

    rep = bf.run_backfill(ledger, plans_roots=[repo / "_plans"], apply=True)
    assert rep["applied"] is False
    assert rep["updated"] == 0
    assert rep["skipped"].get("already_complete") == 2
    assert rep["skipped"].get("multiple_resolutions_for_dispatch") == 1
    assert rep["skipped"].get("shared_transcript") == 1
    assert ledger.read_bytes() == before


def _wait_for_file(path, timeout, msg):
    deadline = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists(), msg


def test_cross_plan_transcript_not_attributed_across_plans(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo = tmp_path / "demo-proj"
    attested_usage = {
        "input_tokens": 100, "output_tokens": 200, "cache_read_tokens": 0, "cache_creation_tokens": 0,
        "cost_usd": 0.01, "cost_source": "model_prices", "source": "subagent-transcript", "scope": "worker",
    }

    # Case 1: alpha-plan is already complete; its s01 transcript mentions beta-plan only in a later user message.
    # beta-plan has an overlapping s01 dispatch with no transcript of its own -> must NOT receive alpha-plan's tokens.
    _make_plan(repo, plan_slug="alpha-plan", dispatches=[("2026-12-06T10:00:00+00:00", ["s01"])])
    _make_plan(repo, plan_slug="beta-plan", dispatches=[("2026-12-06T10:00:00+00:00", ["s01"])])
    t_alpha = _write_transcript(projects_root, "alpha1", plan_slug="alpha-plan", session="s01")
    with open(t_alpha, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "type": "user",
            "timestamp": "2026-12-06T10:06:00+00:00",
            "message": {"role": "user", "content": "ls: beta-plan"},
        }) + "\n")
    ledger1 = _write_ledger(tmp_path / "outcomes1.ndjson", [
        _make_row(plan="alpha-plan", session="s01", record_id="r-alpha", model_ran="claude-sonnet-5-5",
                  tier_ran="claude-sonnet-5-5@medium", model_ran_source="attested", usage=attested_usage),
        _make_row(plan="beta-plan", session="s01", record_id="r-beta"),
    ])
    before1 = ledger1.read_bytes()
    rep1 = bf.run_backfill(ledger1, plans_roots=[repo / "_plans"], apply=True)
    assert rep1["applied"] is False
    assert rep1["updated"] == 0
    assert rep1["skipped"].get("already_complete") == 1
    assert rep1["skipped"].get("shared_transcript") == 1 or rep1["skipped"].get("prompt_mismatch") == 1
    assert ledger1.read_bytes() == before1

    # Case 2: alpha-plan is already complete with a receipt pointing to transcript a1, and beta-plan ALSO appears
    # in a1's first prompt -> beta-plan must still NOT claim a1 (excluded via cross-plan receipt/ownership scan).
    t_alpha.unlink()
    t_a1 = _write_transcript(projects_root, "a1", plan_slug="alpha-plan (replaces beta-plan)", session="s01")
    _make_plan(
        repo,
        plan_slug="alpha-plan",
        dispatches=[("2026-12-06T10:00:00+00:00", ["s01"])],
        receipts={
            "s01": {"agent_id": "a1", "transcript": str(t_a1), "backend": "claude",
                    "generation": 0, "attempt": 1, "recorded_at": "2026-12-06T10:05:00+00:00"},
        },
    )
    ledger2 = _write_ledger(tmp_path / "outcomes2.ndjson", [
        _make_row(plan="alpha-plan", session="s01", record_id="r-alpha-2", model_ran="claude-sonnet-5-5",
                  tier_ran="claude-sonnet-5-5@medium", model_ran_source="attested", usage=attested_usage),
        _make_row(plan="beta-plan", session="s01", record_id="r-beta-2"),
    ])
    before2 = ledger2.read_bytes()
    rep2 = bf.run_backfill(ledger2, plans_roots=[repo / "_plans"], apply=True)
    assert rep2["applied"] is False
    assert rep2["updated"] == 0
    assert rep2["skipped"].get("already_complete") == 1
    assert rep2["skipped"].get("shared_transcript") == 1
    assert ledger2.read_bytes() == before2

    # Case 3: only beta-plan is in the ledger, and the only transcript on disk belongs to gamma-plan
    # (mentioning beta-plan only in a later user message) -> rejected as prompt_mismatch.
    t_a1.unlink()
    t_gamma = _write_transcript(projects_root, "gamma1", plan_slug="gamma-plan", session="s01")
    with open(t_gamma, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "type": "user",
            "timestamp": "2026-12-06T10:06:00+00:00",
            "message": {"role": "user", "content": "ls: beta-plan"},
        }) + "\n")
    ledger3 = _write_ledger(tmp_path / "outcomes3.ndjson", [_make_row(plan="beta-plan", session="s01", record_id="r-beta-3")])
    before3 = ledger3.read_bytes()
    rep3 = bf.run_backfill(ledger3, plans_roots=[repo / "_plans"], apply=True)
    assert rep3["applied"] is False
    assert rep3["updated"] == 0
    assert rep3["skipped"].get("prompt_mismatch") == 1
    assert ledger3.read_bytes() == before3


def test_append_during_backfill_survives_replace(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo = tmp_path / "demo-proj"
    _make_plan(repo, dispatches=[("2026-12-06T10:00:00+00:00", ["s01"])])
    _write_transcript(projects_root, "conc1")
    ledger = _write_ledger(tmp_path / "outcomes.ndjson", [_make_row(record_id="rec-initial")])
    bf_started = tmp_path / "bf-started"
    app_started = tmp_path / "app-started"
    ready_file = tmp_path / "lock-held"
    release_file = tmp_path / "release-lock"
    appended_file = tmp_path / "append-done"

    backfill_code = f"""
import os, sys, time
from pathlib import Path
sys.path.insert(0, {_SCRIPTS_DIR!r})
import backfill_outcomes as bf
orig_merge = bf._merge_planned
def slow_merge(*a, **kw):
    res = orig_merge(*a, **kw)
    Path({str(ready_file)!r}).write_text("ready")
    deadline = time.monotonic() + 30.0
    while not Path({str(release_file)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    return res
bf._merge_planned = slow_merge
Path({str(bf_started)!r}).write_text("started")
rep = bf.run_backfill(Path({str(ledger)!r}), plans_roots=[Path({str(repo / '_plans')!r})], apply=True)
assert rep["applied"] is True and rep["priced"] == 1, rep
"""
    append_code = f"""
import sys, time
from pathlib import Path
sys.path.insert(0, {_SCRIPTS_DIR!r})
import outcomes
rec = {{"record_id": "rec-concurrent", "ts": "2026-12-06T10:15:00+00:00", "session": "s99"}}
Path({str(app_started)!r}).write_text("started")
res = outcomes._append_dedup(Path({str(ledger)!r}), rec)
assert res["written"] is True, res
Path({str(appended_file)!r}).write_text(str(time.monotonic()))
"""
    env = dict(os.environ, **{bf.transcript_find.ROOT_ENV: str(projects_root)})
    p_bf = subprocess.Popen([sys.executable, "-c", backfill_code], env=env)
    p_app = None
    try:
        _wait_for_file(bf_started, 30.0, "backfill worker never finished startup/imports")
        _wait_for_file(ready_file, 10.0, "backfill worker never reached locked section")

        p_app = subprocess.Popen([sys.executable, "-c", append_code], env=env)
        _wait_for_file(app_started, 30.0, "append worker never finished startup/imports")
        time.sleep(0.25)
        # Because both processes share the same flock, append MUST still be waiting while backfill holds the lock.
        assert not appended_file.exists(), "append completed while backfill held the lock — shared lock missing!"
        release_file.write_text("go")

        assert p_bf.wait(timeout=10) == 0
        assert p_app.wait(timeout=10) == 0
    finally:
        for proc in (p_bf, p_app):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
    ids = [r["record_id"] for r in rows]
    assert ids == ["rec-initial", "rec-concurrent"]
    assert rows[0]["model_ran_source"] == "attested"
    assert rows[0]["usage"]["cost_usd"] is not None


def test_scan_runs_unlocked_and_revalidates_concurrent_changes(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo = tmp_path / "demo-proj"
    _make_plan(repo, dispatches=[("2026-12-06T10:00:00+00:00", ["s01", "s02", "s03"])])
    _write_transcript(projects_root, "scan-s01", session="s01")
    _write_transcript(projects_root, "scan-s02", session="s02")
    _write_transcript(projects_root, "scan-s03", session="s03")
    ledger = _write_ledger(tmp_path / "outcomes.ndjson", [
        _make_row(session="s01", record_id="rec-s01"),
        _make_row(session="s02", record_id="rec-s02"),
        _make_row(session="s03", record_id="rec-s03"),
    ])
    bf_started = tmp_path / "scan-bf-started"
    app_started = tmp_path / "scan-app-started"
    ready_file = tmp_path / "scan-ready"
    release_file = tmp_path / "scan-release"
    report_file = tmp_path / "report.json"

    backfill_code = f"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, {_SCRIPTS_DIR!r})
import backfill_outcomes as bf
orig_plan = bf._plan_backfill
def paused_plan(*a, **kw):
    res = orig_plan(*a, **kw)
    Path({str(ready_file)!r}).write_text("ready")
    deadline = time.monotonic() + 30.0
    while not Path({str(release_file)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    return res
bf._plan_backfill = paused_plan
Path({str(bf_started)!r}).write_text("started")
rep = bf.run_backfill(Path({str(ledger)!r}), plans_roots=[Path({str(repo / '_plans')!r})], apply=True)
Path({str(report_file)!r}).write_text(json.dumps(rep), encoding="utf-8")
"""
    concurrent_other = _make_row(session="s99", record_id="rec-other", ts="2026-12-06T10:15:00+00:00")
    concurrent_s02_dup = _make_row(session="s02", record_id="rec-s02-dup", attempt=2, ts="2026-12-06T10:12:00+00:00")
    append_code = f"""
import json, sys
from pathlib import Path
sys.path.insert(0, {_SCRIPTS_DIR!r})
import outcomes
ledger = Path({str(ledger)!r})
Path({str(app_started)!r}).write_text("started")
assert outcomes._append_dedup(ledger, {concurrent_other!r})["written"] is True
assert outcomes._append_dedup(ledger, {concurrent_s02_dup!r})["written"] is True
"""
    env = dict(os.environ, **{bf.transcript_find.ROOT_ENV: str(projects_root)})
    p_bf = subprocess.Popen([sys.executable, "-c", backfill_code], env=env)
    p_app = None
    try:
        _wait_for_file(bf_started, 30.0, "backfill worker never finished startup/imports")
        _wait_for_file(ready_file, 10.0, "backfill worker never reached scan phase")

        # (a) Lock MUST NOT be held during transcript scanning: separate process appends immediately after startup.
        p_app = subprocess.Popen([sys.executable, "-c", append_code], env=env)
        _wait_for_file(app_started, 30.0, "append worker never finished startup/imports")
        assert p_app.wait(timeout=5) == 0, "append blocked during transcript scan — lock was held!"

        # (b) Also mutate rec-s03 in place while scan is paused to verify mutated rows are not overwritten.
        lines = ledger.read_text(encoding="utf-8").splitlines()
        mutated = []
        for ln in lines:
            obj = json.loads(ln)
            if obj["record_id"] == "rec-s03":
                obj["verified"] = False
                mutated.append(json.dumps(obj, ensure_ascii=False))
            else:
                mutated.append(ln)
        ledger.write_text("\n".join(mutated) + "\n", encoding="utf-8")

        release_file.write_text("go")
        assert p_bf.wait(timeout=10) == 0
    finally:
        for proc in (p_bf, p_app):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()

    rep = json.loads(report_file.read_text(encoding="utf-8"))
    assert rep["applied"] is True
    assert rep["updated"] == 1
    assert rep["priced"] == 1
    assert rep["skipped"].get("multiple_resolutions_for_dispatch") == 1
    assert rep["skipped"].get("concurrent_modification") == 1

    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
    by_id = {r["record_id"]: r for r in rows}
    assert [r["record_id"] for r in rows] == ["rec-s01", "rec-s02", "rec-s03", "rec-other", "rec-s02-dup"]
    assert by_id["rec-s01"]["model_ran_source"] == "attested"
    assert by_id["rec-s01"]["usage"]["cost_usd"] is not None
    assert by_id["rec-s02"]["model_ran_source"] == "requested"
    assert by_id["rec-s03"]["model_ran_source"] == "requested"
    assert by_id["rec-s03"]["verified"] is False
    assert by_id["rec-other"]["session"] == "s99"
    assert by_id["rec-s02-dup"]["attempt"] == 2


def test_unsafe_ledger_is_rejected_before_lock_creation(tmp_path):
    real_ledger = _write_ledger(tmp_path / "real.ndjson", [_make_row()])
    sub = tmp_path / "sub"
    sub.mkdir()
    traversal = sub / ".." / "real.ndjson"
    sym_file = tmp_path / "sym.ndjson"
    sym_file.symlink_to(real_ledger)
    sym_dir = tmp_path / "symdir"
    sym_dir.symlink_to(tmp_path)
    sym_parent_ledger = sym_dir / "real.ndjson"
    outside = Path(__file__).resolve().parents[3] / "evals" / "routing" / "outcomes.ndjson"

    for bad in (traversal, sym_file, sym_parent_ledger, outside):
        with pytest.raises(ValueError):
            bf.run_backfill(bad, plans_roots=[], apply=True)
        assert not Path(str(real_ledger) + ".lock").exists()
        assert not Path(str(sym_file) + ".lock").exists()

    # Symlink lock file is also rejected before opening.
    sym_lock = Path(str(real_ledger) + ".lock")
    sym_lock.symlink_to(tmp_path / "other.lock")
    with pytest.raises(ValueError):
        bf.run_backfill(real_ledger, plans_roots=[], apply=True)
    assert not (tmp_path / "other.lock").exists()


@pytest.mark.parametrize("payload,err_sub", [
    (b'{"record_id": "a"}\n{broken\n', "malformed line 2"),
    (b'{"record_id": "a"}', "missing final newline"),
    (b'[1, 2, 3]\n', "non-object line 1"),
    (b'{"session": "s01"}\n', "missing record_id"),
    (b'{"record_id": "dup"}\n{"record_id": "dup"}\n', "duplicate record_id"),
])
def test_malformed_ledger_apply_leaves_original_bytes(tmp_path, payload, err_sub):
    ledger = tmp_path / "outcomes.ndjson"
    ledger.write_bytes(payload)
    rep = bf.run_backfill(ledger, plans_roots=[], apply=True)
    assert rep["applied"] is False
    assert any(err_sub in e for e in rep["errors"]), rep["errors"]
    assert ledger.read_bytes() == payload


def test_dry_run_creates_no_files_and_cli_flags(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo = tmp_path / "demo-proj"
    _make_plan(repo, dispatches=[("2026-12-06T10:00:00+00:00", ["s01"])])
    _write_transcript(projects_root, "dry1")
    ledger = _write_ledger(tmp_path / "outcomes.ndjson", [_make_row(ts="2026-12-06T10:10:00+00:00")])
    before_files = set(p.name for p in tmp_path.iterdir())

    rep = bf.run_backfill(ledger, plans_roots=[repo / "_plans"], apply=False)
    assert rep["mode"] == "dry-run"
    assert rep["applied"] is False
    assert rep["priced"] == 1
    assert set(p.name for p in tmp_path.iterdir()) == before_files

    # Timezone-aware --since filters older rows; invalid --since raises ValueError.
    rep_after = bf.run_backfill(ledger, since="2026-12-06T12:00:00+00:00", plans_roots=[repo / "_plans"], apply=False)
    assert rep_after["skipped"].get("before_since") == 1
    with pytest.raises(ValueError):
        bf.parse_since("not-a-date")

    # --dry-run and --apply are mutually exclusive.
    with pytest.raises(SystemExit):
        bf.build_parser().parse_args(["--dry-run", "--apply"])


def test_apply_priced_unpriced_tier_mode_untouched_bytes_and_idempotent_noop(tmp_path, monkeypatch):
    projects_root = tmp_path / "projects"
    monkeypatch.setenv(bf.transcript_find.ROOT_ENV, str(projects_root))
    repo = tmp_path / "demo-proj"
    _make_plan(repo, dispatches=[("2026-12-06T10:00:00+00:00", ["s01", "s02"])])
    _write_transcript(
        projects_root, "priced1", session="s01",
        assistant_events=[
            ("2026-12-06T10:05:00+00:00", "m1", "claude-sonnet-5-5",
             {"input_tokens": 1000, "output_tokens": 500, "cache_read_input_tokens": 2000,
              "cache_creation_input_tokens": 100}, "end_turn"),
        ],
    )
    _write_transcript(
        projects_root, "unpriced1", session="s02",
        assistant_events=[
            ("2026-12-06T10:05:00+00:00", "m2", "claude-unknown-future-model",
             {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 0}, "end_turn"),
        ],
    )
    protected_line = b'{"ts": "2026-12-06T10:10:00+00:00",  "backend": "codex", "record_id": "rec-protected"}\n'
    blank_line = b"\n"
    ledger = _write_ledger(tmp_path / "outcomes.ndjson", [
        protected_line,
        blank_line,
        _make_row(session="s01", record_id="rec-priced", reasoning_ran="high", tier_ran="sonnet@high"),
        _make_row(session="s02", record_id="rec-unpriced", reasoning_ran="low", tier_ran="sonnet@low"),
    ])
    os.chmod(ledger, 0o640)

    rep1 = bf.run_backfill(ledger, plans_roots=[repo / "_plans"], apply=True)
    assert rep1["applied"] is True
    assert rep1["priced"] == 1
    assert rep1["attested_unpriced"] == 1
    assert stat.S_IMODE(ledger.stat().st_mode) == 0o640

    lines = ledger.read_bytes().splitlines(keepends=True)
    assert lines[0] == protected_line
    assert lines[1] == blank_line
    r_priced = json.loads(lines[2].decode("utf-8"))
    r_unpriced = json.loads(lines[3].decode("utf-8"))
    assert r_priced["record_id"] == "rec-priced"
    assert r_priced["model_ran"] == "claude-sonnet-5-5"
    assert r_priced["reasoning_ran"] == "high"
    assert r_priced["tier_ran"] == "claude-sonnet-5-5@high"
    assert r_priced["model_ran_source"] == "attested"
    assert r_priced["usage"]["cost_usd"] is not None
    assert r_unpriced["model_ran"] == "claude-unknown-future-model"
    assert r_unpriced["tier_ran"] == "claude-unknown-future-model@low"
    assert r_unpriced["model_ran_source"] == "attested"
    assert r_unpriced["usage"]["cost_usd"] is None

    # Second apply on the already-backfilled ledger (with unpriced row still having cost_usd=None,
    # it is unchanged so updated == 0 and applied is False -> no replacement!).
    inode_before = ledger.stat().st_ino
    bytes_before = ledger.read_bytes()
    rep2 = bf.run_backfill(ledger, plans_roots=[repo / "_plans"], apply=True)
    assert rep2["applied"] is False
    assert rep2["updated"] == 0
    assert rep2["priced"] == 0
    assert rep2["attested_unpriced"] == 0
    assert rep2["skipped"].get("unchanged") == 1
    assert ledger.stat().st_ino == inode_before
    assert ledger.read_bytes() == bytes_before
