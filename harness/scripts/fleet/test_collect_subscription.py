"""collect_subscription.py against planted transcripts with known totals.

The totals here are arithmetic, not recordings: every fixture is written so the
expected reqs, tokens and dollars can be worked out on paper. The three that
matter are the ones that silently double or halve the fleet's spend — one request
spread over three lines, a subagent transcript, and the per-file cache.
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_subscription as sub  # noqa: E402

OPUS = "claude-opus-4-8"  # BASE: $5/MTok in, $25/MTok out, $0.50/MTok cache read
MEGA = 1_000_000


def usage(inp, cached, write, out):
    return {"input_tokens": inp, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": write, "output_tokens": out}


def assistant(rid, when, cwd, model=OPUS, use=None, **extra):
    return {"type": "assistant", "requestId": rid, "timestamp": when, "cwd": cwd,
            "message": {"id": f"msg-{rid}", "model": model, "usage": use or usage(1, 1, 1, 1)},
            **extra}


def when(days_ago, hour=12):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(
        hour=hour, minute=0, second=0, microsecond=0).isoformat().replace("+00:00", "Z")


def write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


# --------------------------------------------------------------------------
# Claude Code
# --------------------------------------------------------------------------
def test_one_request_on_three_lines_counts_once(tmp_path):
    """Counting lines instead of requests doubles the fleet's whole spend."""
    path = write_jsonl(tmp_path / "s.jsonl", [
        assistant("req-A", when(1), "/repo", use=usage(10, 0, 0, 1)),
        assistant("req-A", when(1), "/repo", use=usage(10, 0, 0, 5)),
        assistant("req-A", when(1), "/repo", use=usage(10, 0, 0, 9)),  # the last line wins
        {"type": "user", "message": {"content": "hi"}},
        assistant("req-B", when(1), "/repo", use=usage(2, 0, 0, 2)),
    ])
    rows = sub.parse_claude(path)
    assert len(rows) == 1
    day, cwd, model, chain, reqs, inp, cached, write, out, crossed = rows[0]
    assert (cwd, model, chain) == ("/repo", OPUS, "main")
    assert reqs == 2
    assert (inp, out) == (12, 11)  # req-A kept its LAST usage (10, 9), not the sum of three


def test_subagent_transcript_is_counted_and_priced_as_a_subagent(tmp_path):
    main = write_jsonl(tmp_path / "s.jsonl",
                       [assistant("m1", when(1), "/repo", use=usage(0, 0, MEGA, 0))])
    side = write_jsonl(tmp_path / "s" / "subagents" / "a.jsonl",
                       [assistant("s1", when(1), "/repo", use=usage(0, 0, MEGA, 0))])
    assert sub.parse_claude(main)[0][3] == "main"
    assert sub.parse_claude(side)[0][3] == "sub"
    base, mult = sub.baseline()
    row = {"input": 0, "cached": 0, "cache_write": MEGA, "output": 0}
    # 1 MTok of cache writes at $5/MTok, x2.0 on a main chain and x1.25 on a subagent
    assert sub.price(OPUS, "main", row, base, mult) == pytest.approx(10.0)
    assert sub.price(OPUS, "sub", row, base, mult) == pytest.approx(6.25)


def test_synthetic_records_and_records_without_usage_are_skipped(tmp_path):
    path = write_jsonl(tmp_path / "s.jsonl", [
        assistant("r1", when(1), "/repo", model="<synthetic>"),
        {"type": "assistant", "requestId": "r2", "timestamp": when(1), "cwd": "/repo",
         "message": {"model": OPUS}},
        assistant("r3", when(1), "/repo"),
    ])
    assert sum(row[4] for row in sub.parse_claude(path)) == 1


def test_sidechain_flag_also_marks_a_subagent(tmp_path):
    path = write_jsonl(tmp_path / "s.jsonl",
                       [assistant("r1", when(1), "/repo", isSidechain=True)])
    assert sub.parse_claude(path)[0][3] == "sub"


# --------------------------------------------------------------------------
# Codex
# --------------------------------------------------------------------------
def cx(inp, cached=0, out=0, write=0):
    """One Codex turn's usage. input_tokens INCLUDES cached_input_tokens, as Codex writes it."""
    return {"input_tokens": inp, "cached_input_tokens": cached,
            "cache_write_input_tokens": write, "output_tokens": out,
            "total_tokens": inp + out}


def rollout(path, cwd, turns, model="gpt-5.6-luna", started=None, meta=True, opening=None):
    """A rollout as Codex writes one: a RUNNING total_token_usage and, beside it, the
    per-turn last_token_usage that makes the day and model split possible.

    Each turn is a dict with `usage`, and optionally `when` (its own timestamp),
    `model` (a mid-session switch), `repeat` (Codex re-emitting the previous event
    unchanged on a rate-limit refresh), `reset` (a fresh thread, which restarts the
    running total) and `info` (planted whole, to write an event carrying no usage).
    `opening` seeds the running total the way a resumed session inherits one.
    """
    started = started or when(2)
    records = []
    if meta:
        records.append({"type": "session_meta", "timestamp": started,
                        "payload": {"cwd": cwd, "session_id": "x"}})
    records.append({"type": "turn_context", "timestamp": started,
                    "payload": {"cwd": cwd, "model": model}})
    running, last = dict(opening or {}), None
    for turn in turns:
        stamp = turn.get("when", started)
        if turn.get("model"):
            records.append({"type": "turn_context", "timestamp": stamp,
                            "payload": {"cwd": cwd, "model": turn["model"]}})
        if not turn.get("repeat"):
            if turn.get("reset"):
                running = {}
            last = turn["usage"]
            for key, value in last.items():
                running[key] = running.get(key, 0) + value
        info = {"total_token_usage": dict(running), "last_token_usage": dict(last or {})}
        records.append({"type": "event_msg", "timestamp": stamp,
                        "payload": {"type": "token_count", "info": turn.get("info", info)}})
    return write_jsonl(path, records)


def test_codex_sums_the_per_turn_usage_not_the_running_total(tmp_path):
    path = rollout(tmp_path / "r.jsonl", "/repo",
                   [{"usage": cx(100, cached=40, out=5)}, {"usage": cx(300, cached=250, out=11)}])
    day, cwd, model, chain, reqs, inp, cached, write, out, dropped, odd = sub.parse_codex(path)[0]
    assert (cwd, model, chain) == ("/repo", "gpt-5.6-luna", "main")
    assert reqs == 2
    assert (inp, cached, out) == (110, 290, 16)  # 60 + 50 uncached, 40 + 250 cached, 5 + 11 out
    assert (dropped, odd) == (0, 0)


def test_codex_splits_a_session_across_the_days_its_turns_ran(tmp_path):
    """The old collector booked one cumulative total on the start day. Every turn
    carries its own timestamp, so the day split is real."""
    path = rollout(tmp_path / "2026" / "09" / "02" / "rollout-x.jsonl", "/repo", [
        {"usage": cx(10, out=1), "when": "2026-09-02T23:50:00Z"},
        {"usage": cx(20, out=2), "when": "2026-09-03T00:20:00Z"},
        {"usage": cx(30, out=3), "when": "2026-09-03T01:20:00Z"},
    ], started="2026-09-02T23:40:00Z")
    rows = {row[0]: row for row in sub.parse_codex(path)}
    assert sorted(rows) == ["2026-09-02", "2026-09-03"]
    assert (rows["2026-09-02"][4], rows["2026-09-02"][5]) == (1, 10)
    assert (rows["2026-09-03"][4], rows["2026-09-03"][5]) == (2, 50)


def test_codex_splits_a_session_by_the_model_each_turn_used(tmp_path):
    """turn_context names the model for the turns that follow it, so a mid-session
    switch stops being booked entirely against whichever model happened to be last."""
    path = rollout(tmp_path / "r.jsonl", "/repo", [
        {"usage": cx(10, out=1)},
        {"usage": cx(20, out=2), "model": "gpt-6-astra"},
        {"usage": cx(30, out=3)},
    ])
    rows = {row[2]: row for row in sub.parse_codex(path)}
    assert sorted(rows) == ["gpt-5.6-luna", "gpt-6-astra"]
    assert (rows["gpt-5.6-luna"][4], rows["gpt-5.6-luna"][5]) == (1, 10)
    assert (rows["gpt-6-astra"][4], rows["gpt-6-astra"][5]) == (2, 50)


def test_a_re_emitted_token_count_is_not_counted_twice(tmp_path):
    """Codex re-emits a token_count when only its rate-limit block moved: same totals,
    same last_token_usage, no new turn. 413 of 41,312 real events in the 30d window."""
    path = rollout(tmp_path / "r.jsonl", "/repo",
                   [{"usage": cx(100, out=5)}, {"repeat": True}, {"usage": cx(200, out=7)}])
    row = sub.parse_codex(path)[0]
    assert (row[4], row[5], row[8]) == (2, 300, 12)


def test_a_resumed_session_does_not_count_the_total_it_inherited(tmp_path):
    """One real August rollout opens at 25.2M tokens it never spent. Only this
    session's own turns are its usage."""
    path = rollout(tmp_path / "r.jsonl", "/repo", [{"usage": cx(50, out=5)}],
                   opening={"input_tokens": 25_000_000, "output_tokens": 200_000,
                            "total_tokens": 25_200_000})
    row = sub.parse_codex(path)[0]
    assert (row[4], row[5], row[8]) == (1, 50, 5)


def test_an_event_carrying_no_usage_is_counted_as_unattributed(tmp_path):
    """8 real token_count events in the window carry info: null. Counted, never invented."""
    path = rollout(tmp_path / "r.jsonl", "/repo",
                   [{"usage": cx(10, out=1)}, {"usage": cx(0), "info": None}])
    row = sub.parse_codex(path)[0]
    assert (row[4], row[9]) == (1, 1), "one turn counted, one event reported as unattributed"


def test_per_turn_figures_that_disagree_with_the_final_total_are_flagged(tmp_path):
    """A fresh thread resets the running total. The per-turn figures are the fuller
    number and are kept, but the disagreement is reported rather than reconciled."""
    path = rollout(tmp_path / "r.jsonl", "/repo",
                   [{"usage": cx(100, out=5)}, {"usage": cx(200, out=7), "reset": True}])
    row = sub.parse_codex(path)[0]
    assert row[4] == 2 and row[5] == 300, "both threads' turns are kept"
    assert row[10] == 1, "the session's own final total says 207, the turns say 312"


def test_an_unreadable_event_timestamp_falls_back_to_the_rollout_directory(tmp_path):
    path = rollout(tmp_path / "2026" / "09" / "02" / "rollout-x.jsonl", "/repo",
                   [{"usage": cx(10, out=1), "when": "not-a-timestamp"}], meta=False)
    assert sub.rollout_day(path) == "2026-09-02"
    assert sub.parse_codex(path)[0][0] == "2026-09-02"


def test_a_long_running_session_lands_in_the_window_each_turn_ran(tmp_path, monkeypatch):
    """The window bug the old collector had: a session that STARTED before the 7-day
    cut had its whole spend booked outside it, turns run today included."""
    codex_root = tmp_path / "cx"
    rollout(codex_root / "d" / "rollout-x.jsonl", str(tmp_path / "gearbox"), [
        {"usage": cx(1000, out=100), "when": when(8)},
        {"usage": cx(70, out=7), "when": when(1)},
    ], started=when(8))
    monkeypatch.setattr(sub, "CLAUDE_ROOT", tmp_path / "nope")
    monkeypatch.setattr(sub, "CODEX_ROOT", codex_root)
    section = sub.collect({**config(tmp_path), "cache_dir": tmp_path / "cache"})[
        "subscription_usage"]["codex"]
    assert section["7d"]["your-private-harness"]["gpt-5.6-luna"]["input"] == 70
    assert section["30d"]["your-private-harness"]["gpt-5.6-luna"]["input"] == 1070


def test_the_snapshot_names_the_codex_usage_it_could_not_attribute(tmp_path, monkeypatch):
    """A gap is a number the reader can judge, not a silence."""
    codex_root = tmp_path / "cx"
    repo = str(tmp_path / "gearbox")
    rollout(codex_root / "d" / "rollout-ok.jsonl", repo, [{"usage": cx(10, out=1)}])
    rollout(codex_root / "d" / "rollout-silent.jsonl", repo, [])
    rollout(codex_root / "d" / "rollout-partial.jsonl", repo,
            [{"usage": cx(10, out=1)}, {"usage": cx(0), "info": None}])
    monkeypatch.setattr(sub, "CLAUDE_ROOT", tmp_path / "nope")
    monkeypatch.setattr(sub, "CODEX_ROOT", codex_root)
    part = sub.collect({**config(tmp_path), "cache_dir": tmp_path / "cache"})
    said = [a for a in part["alerts"] if "unattributed" in a["text"]]
    assert len(said) == 1 and said[0]["severity"] == "info"
    assert "1 of 3 rollouts record no token counts" in said[0]["text"]
    assert "1 token_count events carry none" in said[0]["text"]
    rows = part["subscription_usage"]["codex"]["30d"]["your-private-harness"]["gpt-5.6-luna"]
    assert rows["reqs"] == 2, "the rollout with no counts adds no phantom usage"


def test_no_gap_means_no_alert(tmp_path, monkeypatch):
    codex_root = tmp_path / "cx"
    rollout(codex_root / "d" / "rollout-ok.jsonl", str(tmp_path / "gearbox"),
            [{"usage": cx(10, out=1)}])
    monkeypatch.setattr(sub, "CLAUDE_ROOT", tmp_path / "nope")
    monkeypatch.setattr(sub, "CODEX_ROOT", codex_root)
    part = sub.collect({**config(tmp_path), "cache_dir": tmp_path / "cache"})
    assert [a for a in part["alerts"] if "unattributed" in a["text"]] == []


def test_a_cache_written_by_an_older_row_shape_is_rebuilt_not_unpacked(tmp_path):
    """The rows gained a field; reusing version-1 entries would crash fold() on real data."""
    path = write_jsonl(tmp_path / "s.jsonl", [assistant("r1", when(1), "/repo")])
    sub.cached_rows("probe", [path], sub.parse_claude, tmp_path / "cache")
    held = json.loads((tmp_path / "cache" / "probe.json").read_text())
    assert held["version"] == sub.CACHE_VERSION
    held["version"] = 1
    for entry in held["files"].values():
        entry["rows"] = [row[:9] for row in entry["rows"]]  # the old, narrower shape
    (tmp_path / "cache" / "probe.json").write_text(json.dumps(held))
    rows, parsed = sub.cached_rows("probe", [path], sub.parse_claude, tmp_path / "cache")
    assert parsed == 1, "a cache from an older row shape has to be re-parsed, not trusted"
    assert len(rows[0]) == 10


def test_a_rollout_with_no_token_counts_reports_a_gap_and_no_usage(tmp_path):
    """13 real rollouts in the 30d window hold messages but no token counts at all."""
    path = rollout(tmp_path / "r.jsonl", "/repo", [])
    row = sub.parse_codex(path)[0]
    assert row[4] == 0, "no usage is claimed"
    assert row[0] == sub.day_of(when(2)), "and the gap is filed on the day it happened"


# --------------------------------------------------------------------------
# Folding: windows, projects, pricing
# --------------------------------------------------------------------------
def config(tmp_path):
    return {"repos": [{"name": "your-private-harness", "path": str(tmp_path / "gearbox")}],
            "cost_repos": [{"name": "example-search", "path": str(tmp_path / "example-search")}]}


def test_a_worktree_belongs_to_its_repo_and_an_unknown_cwd_is_other(tmp_path):
    project_of = sub.repo_matcher(config(tmp_path))
    assert project_of(str(tmp_path / "gearbox")) == "your-private-harness"
    assert project_of(str(tmp_path / "gearbox" / ".plan-worktrees" / "p__s01")) == "your-private-harness"
    assert project_of(str(tmp_path / "example-search" / "src")) == "example-search"
    assert project_of(str(tmp_path / "gearbox-other")) == "other"
    assert project_of("") == "other"


def test_windows_pricing_and_cache_hit_rate(tmp_path):
    base, mult = sub.baseline()
    today = datetime.now(timezone.utc).date()
    repo = str(tmp_path / "gearbox")
    rows = [
        # in both windows: 1 MTok in, 2 MTok cache read, 3 MTok cache write, 4 MTok out
        [today.isoformat(), repo, OPUS, "main", 1, MEGA, 2 * MEGA, 3 * MEGA, 4 * MEGA, 0],
        # 10 days back: inside 30d, outside 7d
        [(today - timedelta(days=10)).isoformat(), repo, OPUS, "main", 1, MEGA, 0, 0, 0, 0],
    ]
    windows, hit_rate, unpriced = sub.fold(rows, sub.repo_matcher(config(tmp_path)),
                                           base, mult, today)
    assert unpriced == []
    seven = windows["7d"]["your-private-harness"][OPUS]
    assert (seven["reqs"], seven["input"], seven["cached"], seven["output"]) == (
        1, MEGA, 2 * MEGA, 4 * MEGA)
    # $5 in + $1 cache read + $30 cache write (x2.0) + $100 out
    assert seven["usd_equiv"] == pytest.approx(136.0)
    assert windows["30d"]["your-private-harness"][OPUS]["reqs"] == 2
    assert windows["30d"]["your-private-harness"][OPUS]["usd_equiv"] == pytest.approx(141.0)
    assert hit_rate["7d"]["your-private-harness"] == pytest.approx(2 / 6, abs=1e-4)
    assert hit_rate["30d"]["your-private-harness"] == pytest.approx(2 / 7, abs=1e-4)


def test_an_unpriced_model_carries_tokens_with_a_null_price(tmp_path):
    today = datetime.now(timezone.utc).date()
    rows = [[today.isoformat(), str(tmp_path / "gearbox"), "gpt-5.6-luna", "main",
             3, 10, 20, 0, 30, 0]]
    windows, hit_rate, unpriced = sub.fold(rows, sub.repo_matcher(config(tmp_path)),
                                           *sub.baseline(), today)
    assert unpriced == ["gpt-5.6-luna"]
    row = windows["30d"]["your-private-harness"]["gpt-5.6-luna"]
    assert (row["reqs"], row["input"], row["output"]) == (3, 10, 30)
    assert row["usd_equiv"] is None


def test_a_project_with_no_input_tokens_has_a_null_hit_rate(tmp_path):
    today = datetime.now(timezone.utc).date()
    rows = [[today.isoformat(), str(tmp_path / "gearbox"), OPUS, "main", 1, 0, 0, 0, 7, 0]]
    _, hit_rate, _ = sub.fold(rows, sub.repo_matcher(config(tmp_path)), *sub.baseline(), today)
    assert hit_rate["7d"]["your-private-harness"] is None


# --------------------------------------------------------------------------
# The per-file cache
# --------------------------------------------------------------------------
def test_cache_skips_unchanged_files_and_re_reads_a_changed_one(tmp_path):
    path = write_jsonl(tmp_path / "s.jsonl", [assistant("r1", when(1), "/repo")])
    calls = []

    def counted(source):
        calls.append(source)
        return sub.parse_claude(source)

    first, parsed = sub.cached_rows("probe", [path], counted, tmp_path / "cache")
    assert parsed == 1
    again, parsed = sub.cached_rows("probe", [path], counted, tmp_path / "cache")
    assert (parsed, again) == (0, first)
    write_jsonl(path, [assistant("r1", when(1), "/repo"), assistant("r2", when(1), "/repo")])
    third, parsed = sub.cached_rows("probe", [path], counted, tmp_path / "cache")
    assert parsed == 1
    assert sum(row[4] for row in third) == 2
    assert len(calls) == 2


def test_cache_drops_a_file_that_left_the_window(tmp_path):
    a = write_jsonl(tmp_path / "a.jsonl", [assistant("r1", when(1), "/repo")])
    b = write_jsonl(tmp_path / "b.jsonl", [assistant("r2", when(1), "/repo")])
    sub.cached_rows("probe", [a, b], sub.parse_claude, tmp_path / "cache")
    sub.cached_rows("probe", [a], sub.parse_claude, tmp_path / "cache")
    held = json.loads((tmp_path / "cache" / "probe.json").read_text())["files"]
    assert list(held) == [str(a)]


def test_a_corrupt_cache_is_rebuilt_rather_than_fatal(tmp_path):
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "probe.json").write_text("{not json")
    path = write_jsonl(tmp_path / "s.jsonl", [assistant("r1", when(1), "/repo")])
    rows, parsed = sub.cached_rows("probe", [path], sub.parse_claude, tmp_path / "cache")
    assert parsed == 1 and len(rows) == 1


# --------------------------------------------------------------------------
# collect()  # noqa: ERA001 — section header naming the collect() function, not code
# --------------------------------------------------------------------------
def test_collect_builds_both_providers_from_planted_roots(tmp_path, monkeypatch):
    claude_root, codex_root = tmp_path / "cc", tmp_path / "cx"
    repo = str(tmp_path / "gearbox")
    write_jsonl(claude_root / "p" / "s.jsonl", [
        assistant("r1", when(1), repo, use=usage(MEGA, 0, 0, 0)),
        assistant("r1", when(1), repo, use=usage(MEGA, 0, 0, 0)),  # same request, second line
    ])
    write_jsonl(claude_root / "p" / "s" / "subagents" / "a.jsonl",
                [assistant("r2", when(1), repo, use=usage(MEGA, 0, 0, 0))])
    rollout(codex_root / "2026" / "09" / "13" / "rollout-x.jsonl", repo,
            [{"usage": cx(10, cached=4, out=2), "when": when(1)}], started=when(1))
    monkeypatch.setattr(sub, "CLAUDE_ROOT", claude_root)
    monkeypatch.setattr(sub, "CODEX_ROOT", codex_root)
    part = sub.collect({**config(tmp_path), "cache_dir": tmp_path / "cache"})
    section = part["subscription_usage"]
    claude = section["claude_code"]["30d"]["your-private-harness"][OPUS]
    assert claude["reqs"] == 2  # two requests over three lines, subagent included
    assert claude["usd_equiv"] == pytest.approx(10.0)  # 2 MTok in at $5/MTok
    codex = section["codex"]["30d"]["your-private-harness"]["gpt-5.6-luna"]
    assert (codex["reqs"], codex["input"], codex["cached"]) == (1, 6, 4)
    assert codex["usd_equiv"] is None
    assert section["unpriced_models"] == ["gpt-5.6-luna"]
    unpriced = [a for a in part["alerts"] if "gpt-5.6-luna" in a["text"]]
    assert len(unpriced) == 1 and unpriced[0]["severity"] == "info"


def test_collect_says_so_when_a_transcript_root_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(sub, "CLAUDE_ROOT", tmp_path / "nope")
    monkeypatch.setattr(sub, "CODEX_ROOT", tmp_path / "also-nope")
    part = sub.collect({**config(tmp_path), "cache_dir": tmp_path / "cache"})
    assert part["subscription_usage"]["claude_code"] == {"7d": {}, "30d": {}}
    assert len([a for a in part["alerts"] if "no claude_code transcripts" in a["text"]]) == 1
    assert len([a for a in part["alerts"] if "no codex transcripts" in a["text"]]) == 1


def test_without_the_cost_module_only_a_full_setup_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(sub, "BASELINE_DIRS", (tmp_path,))
    assert sub.collect({**config(tmp_path), "modules_only": True}) == {}
    with pytest.raises(FileNotFoundError):
        sub.collect(config(tmp_path))


def test_prices_come_from_cost_audit_not_from_a_copy():
    base, mult = sub.baseline()
    assert base[OPUS][:3] == (5, 25, 0.5) and mult == {"main": 2.0, "sub": 1.25}
    assert not any(str(rate) in sub.__doc__ for rate in ("(5, 25", "2.0, ")), "prices copied here"


# --------------------------------------------------------------------------
# Burn-spike alerts (7d vs prior 23d)
# --------------------------------------------------------------------------
def _spike_section(project, rate_7d, rate_prior23, extra_models=None, provider="claude_code"):
    usd_7d = rate_7d * 7.0
    usd_30d = usd_7d + rate_prior23 * 23.0
    m7 = {OPUS: {"reqs": 1, "input": 0, "cached": 0, "output": 0, "usd_equiv": usd_7d}}
    m30 = {OPUS: {"reqs": 2, "input": 0, "cached": 0, "output": 0, "usd_equiv": usd_30d}}
    if extra_models:
        m7.update(extra_models)
        m30.update(extra_models)
    return {provider: {"7d": {project: m7}, "30d": {project: m30}},
            "cache_hit_rate": {provider: {"7d": {}, "30d": {}}}, "unpriced_models": []}


def test_burn_spike_3x_at_90_per_day_warns_with_repo():
    alerts = sub.burn_spike_alerts(_spike_section("your-private-harness", 90.0, 30.0))
    assert len(alerts) == 1
    got = alerts[0]
    assert got["severity"] == "warn"
    assert got["source"] == "subscription"
    assert got["repo"] == "your-private-harness"
    assert got["fix_command"] == "/cost-audit"
    assert "your-private-harness" in got["text"]
    assert "$90.00/day (7d)" in got["text"]
    assert "$30.00/day (prior 23d)" in got["text"]
    assert "3.0x" in got["text"]


def test_exact_spike_ratio_at_daily_floor_warns():
    alerts = sub.burn_spike_alerts(_spike_section("example-search", 50.0, 20.0))
    assert len(alerts) == 1
    got = alerts[0]
    assert got["severity"] == "warn"
    assert got["repo"] == "example-search"
    assert "$50.00/day (7d)" in got["text"]
    assert "$20.00/day (prior 23d)" in got["text"]
    assert "2.5x" in got["text"]


def test_burn_spike_below_ratio_stays_silent():
    assert sub.burn_spike_alerts(_spike_section("your-private-harness", 60.0, 25.0)) == []


def test_burn_spike_below_daily_floor_stays_silent():
    assert sub.burn_spike_alerts(_spike_section("your-private-harness", 30.0, 7.5)) == []


def test_zero_baseline_above_daily_floor_warns():
    alerts = sub.burn_spike_alerts(_spike_section("your-private-harness", 70.0, 0.0))
    assert len(alerts) == 1
    got = alerts[0]
    assert got["severity"] == "warn"
    assert got["repo"] == "your-private-harness"
    assert "$70.00/day (7d)" in got["text"]
    assert "prior-23d baseline unavailable/zero" in got["text"]
    assert sub.burn_spike_alerts(_spike_section("your-private-harness", 30.0, 0.0)) == []


def test_burn_spike_skips_unpriced_models_without_type_error():
    unpriced = {"gpt-5.6-luna": {"reqs": 5, "input": 100, "cached": 0, "output": 50,
                                 "usd_equiv": None}}
    alerts = sub.burn_spike_alerts(
        _spike_section("your-private-harness", 90.0, 30.0, extra_models=unpriced))
    assert len(alerts) == 1 and alerts[0]["severity"] == "warn"
    codex_only = {"codex": {"7d": {"your-private-harness": unpriced},
                            "30d": {"your-private-harness": unpriced}}}
    assert sub.burn_spike_alerts(codex_only) == []


def test_burn_spike_other_project_omits_repo_and_collect_wires_alerts(tmp_path, monkeypatch):
    other_alerts = sub.burn_spike_alerts(_spike_section("other", 90.0, 30.0))
    assert len(other_alerts) == 1 and "repo" not in other_alerts[0]

    claude_root = tmp_path / "cc"
    repo = str(tmp_path / "gearbox")
    # 100 MTok input at $5/MTok = $500 in 7d (~$71.43/day), $0 prior 23d
    write_jsonl(claude_root / "p" / "s.jsonl",
                [assistant("r1", when(1), repo, use=usage(100 * MEGA, 0, 0, 0))])
    monkeypatch.setattr(sub, "CLAUDE_ROOT", claude_root)
    monkeypatch.setattr(sub, "CODEX_ROOT", tmp_path / "nope")
    part = sub.collect({**config(tmp_path), "cache_dir": tmp_path / "cache"})
    spikes = [a for a in part["alerts"] if "burn spike" in a["text"]]
    assert len(spikes) == 1
    assert spikes[0]["severity"] == "warn"
    assert spikes[0]["repo"] == "your-private-harness"
    assert spikes[0]["fix_command"] == "/cost-audit"
