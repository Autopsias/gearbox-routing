"""Unit tests for skills/cost-audit/scripts/cache_effort_baseline.py (SP-02)."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent / "cache_effort_baseline.py"
REPO_ROOT = SCRIPT.parents[3]


def _load_module():
    spec = importlib.util.spec_from_file_location("cache_effort_baseline_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")


def _assistant(
    rid: str,
    ts: str,
    *,
    model: str = "claude-sonnet-5-5",
    effort: str = "medium",
    sid: str = "sess-1",
    sidechain: bool = False,
    cache_read: int = 0,
    cache_write: int = 0,
    inp: int = 100,
    out: int = 200,
) -> dict:
    return {
        "type": "assistant",
        "sessionId": sid,
        "isSidechain": sidechain,
        "requestId": rid,
        "timestamp": ts,
        "effort": effort,
        "message": {
            "id": rid,
            "model": model,
            "usage": {
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_write,
                "input_tokens": inp,
                "output_tokens": out,
            },
        },
    }


def _user_tool_result(
    *,
    is_error: bool,
    sid: str = "sess-1",
    sidechain: bool = False,
    tool_use_result: object = None,
) -> dict:
    rec: dict = {
        "type": "user",
        "sessionId": sid,
        "isSidechain": sidechain,
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_1",
                    "content": "boom" if is_error else "ok",
                    "is_error": is_error,
                }
            ],
        },
    }
    if tool_use_result is not None:
        rec["toolUseResult"] = tool_use_result
    return rec


def _parse_regret(stdout: str) -> dict[str, float]:
    assert "=== REGRETTABLE SPEND ===" in stdout
    rw = re.search(r"avoidable_cache_rewrites\s+n=\s*(\d+)\s+\$\s*([0-9.]+)", stdout)
    er = re.search(r"tool_error_turns\s+n=\s*(\d+)\s+\$\s*([0-9.]+)", stdout)
    cb = re.search(r"combined_regrettable\s+\$\s*([0-9.]+)\s+\(\s*([0-9.]+)% of \$([0-9,]+\.[0-9]+)\)", stdout)
    assert rw and er and cb, f"Unexpected regrettable block:\n{stdout}"
    return {
        "rewrite_n": int(rw.group(1)),
        "rewrite_usd": float(rw.group(2)),
        "error_n": int(er.group(1)),
        "error_usd": float(er.group(2)),
        "combined_usd": float(cb.group(1)),
        "pct": float(cb.group(2)),
        "total_usd": float(cb.group(3).replace(",", "")),
    }


def test_clean_session_has_zero_regrettable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    mod = _load_module()
    mod.UNPRICED.clear()
    _write_jsonl(
        tmp_path / "proj" / "clean.jsonl",
        [
            # Initial chain request writes cache — never counted as avoidable rewrite.
            _assistant("r1", "2026-12-06T10:00:00Z", cache_write=40_000, inp=100, out=500),
            _user_tool_result(is_error=False),
            # Warm cache hit on follow-up turn.
            _assistant("r2", "2026-12-06T10:01:00Z", cache_read=40_000, cache_write=500, inp=50, out=300),
        ],
    )
    monkeypatch.setattr(mod, "ROOT", str(tmp_path))
    mod.main(14)
    got = _parse_regret(capsys.readouterr().out)
    assert got["rewrite_n"] == 0
    assert got["rewrite_usd"] == 0.0
    assert got["error_n"] == 0
    assert got["error_usd"] == 0.0
    assert got["combined_usd"] == 0.0
    assert got["pct"] == 0.0
    assert got["total_usd"] > 0.0


def test_model_switch_and_error_turn_deduped_no_over_100_pct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mod = _load_module()
    mod.UNPRICED.clear()
    # Turn 2 hits BOTH avoidable model_switch rewrite AND immediately follows is_error: true
    # (with a duplicate top-level toolUseResult key that must not double-count anything).
    _write_jsonl(
        tmp_path / "proj" / "both.jsonl",
        [
            _assistant("r1", "2026-12-06T10:00:00Z", model="claude-sonnet-5-5", cache_write=50_000, inp=100, out=500),
            _user_tool_result(
                is_error=True,
                tool_use_result={"is_error": True, "stderr": "Error: exit 1"},
            ),
            # Intervening synthetic record must not clear the pending error.
            {
                "type": "assistant",
                "sessionId": "sess-1",
                "isSidechain": False,
                "timestamp": "2026-12-06T10:00:30Z",
                "message": {"model": "<synthetic>", "usage": {"input_tokens": 0}},
            },
            # Streaming duplicate of r2: first partial line, then final usage line.
            _assistant("r2", "2026-12-06T10:01:00Z", model="claude-opus-5-5", cache_read=0, cache_write=50_000, inp=100, out=10),
            _assistant("r2", "2026-12-06T10:01:02Z", model="claude-opus-5-5", cache_read=0, cache_write=50_000, inp=100, out=400),
        ],
    )
    monkeypatch.setattr(mod, "ROOT", str(tmp_path))
    mod.main(14)
    got = _parse_regret(capsys.readouterr().out)
    assert got["rewrite_n"] == 1
    assert got["error_n"] == 1
    assert got["rewrite_usd"] > 0.0
    assert got["error_usd"] > got["rewrite_usd"]
    # Combined deduplicates the overlap on r2: equals error_usd (r2 full cost), never rewrite_usd + error_usd.
    assert got["combined_usd"] == pytest.approx(got["error_usd"], abs=0.01)
    assert got["combined_usd"] <= got["total_usd"]
    assert 0.0 < got["pct"] <= 100.0


def test_idle_over_1h_excluded_from_avoidable_rewrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mod = _load_module()
    mod.UNPRICED.clear()
    _write_jsonl(
        tmp_path / "proj" / "idle.jsonl",
        [
            _assistant("r1", "2026-12-06T10:00:00Z", cache_write=50_000, inp=100, out=200),
            # 2 hours later -> idle_over_1h cache rewrite is expected, not regrettable.
            _assistant("r2", "2026-12-06T12:00:01Z", cache_read=0, cache_write=50_000, inp=100, out=200),
        ],
    )
    monkeypatch.setattr(mod, "ROOT", str(tmp_path))
    mod.main(14)
    out = capsys.readouterr().out
    assert "idle_over_1h" in out
    got = _parse_regret(out)
    assert got["rewrite_n"] == 0
    assert got["rewrite_usd"] == 0.0
    assert got["combined_usd"] == 0.0


def test_sidechain_error_does_not_bleed_into_main_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mod = _load_module()
    mod.UNPRICED.clear()
    _write_jsonl(
        tmp_path / "proj" / "sidechain.jsonl",
        [
            _assistant("r1", "2026-12-06T10:00:00Z", sidechain=False, cache_write=30_000, inp=100, out=200),
            # Error occurs on sidechain only; no subsequent sidechain assistant turn.
            _user_tool_result(is_error=True, sidechain=True),
            # Top-level toolUseResult on main chain without message.content is_error=True must be ignored.
            {
                "type": "user",
                "sessionId": "sess-1",
                "isSidechain": False,
                "toolUseResult": {"is_error": True},
                "message": {"role": "user", "content": "plain text mentioning is_error: true"},
            },
            # Main-chain follow-up turn must NOT inherit the sidechain error.
            _assistant("r2", "2026-12-06T10:01:00Z", sidechain=False, cache_read=30_000, cache_write=200, inp=50, out=200),
        ],
    )
    monkeypatch.setattr(mod, "ROOT", str(tmp_path))
    mod.main(14)
    got = _parse_regret(capsys.readouterr().out)
    assert got["error_n"] == 0
    assert got["error_usd"] == 0.0
    assert got["combined_usd"] == 0.0


def test_error_survives_compact_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    mod = _load_module()
    mod.UNPRICED.clear()
    _write_jsonl(
        tmp_path / "proj" / "compact.jsonl",
        [
            _assistant("r1", "2026-12-06T10:00:00Z", cache_write=40_000, inp=100, out=200),
            _user_tool_result(is_error=True),
            {"type": "system", "subtype": "compact_boundary", "sessionId": "sess-1"},
            # Real Claude Code transcripts emit a compaction summary user record after compact_boundary.
            {
                "type": "user",
                "sessionId": "sess-1",
                "isSidechain": False,
                "isCompactSummary": True,
                "message": {"role": "user", "content": "This session is being continued from a previous conversation."},
            },
            _assistant("r2", "2026-12-06T10:01:00Z", cache_read=0, cache_write=40_000, inp=100, out=200),
        ],
    )
    monkeypatch.setattr(mod, "ROOT", str(tmp_path))
    mod.main(14)
    got = _parse_regret(capsys.readouterr().out)
    # Compaction rewrite is not in AVOIDABLE_CAUSES, but error turn still counts.
    assert got["rewrite_n"] == 0
    assert got["error_n"] == 1
    assert got["error_usd"] > 0.0
    assert got["combined_usd"] == pytest.approx(got["error_usd"], abs=0.01)


def test_parallel_tool_results_error_then_success_counts_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mod = _load_module()
    mod.UNPRICED.clear()
    _write_jsonl(
        tmp_path / "proj" / "parallel.jsonl",
        [
            _assistant("r1", "2026-12-06T10:00:00Z", cache_write=40_000, inp=100, out=200),
            # Parallel tool calls produce separate user records; error followed by success must stick.
            _user_tool_result(is_error=True),
            _user_tool_result(is_error=False),
            _assistant("r2", "2026-12-06T10:01:00Z", cache_read=40_000, cache_write=300, inp=50, out=200),
            # Next clean turn must NOT inherit the popped error.
            _user_tool_result(is_error=False),
            _assistant("r3", "2026-12-06T10:02:00Z", cache_read=40_300, cache_write=200, inp=50, out=200),
        ],
    )
    monkeypatch.setattr(mod, "ROOT", str(tmp_path))
    mod.main(14)
    got = _parse_regret(capsys.readouterr().out)
    assert got["rewrite_n"] == 0
    assert got["error_n"] == 1
    assert got["error_usd"] > 0.0
    assert got["combined_usd"] == pytest.approx(got["error_usd"], abs=0.01)


def test_model_switch_and_effort_change_after_idle_over_1h_not_avoidable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mod = _load_module()
    mod.UNPRICED.clear()
    _write_jsonl(
        tmp_path / "proj" / "idle_switch.jsonl",
        [
            _assistant("r1", "2026-12-06T10:00:00Z", model="claude-sonnet-5-5", effort="medium", cache_write=50_000),
            # 2h + 1s later (gap=7201) with model switch: cache already expired, not avoidable.
            _assistant("r2", "2026-12-06T12:00:01Z", model="claude-opus-5-5", effort="medium", cache_write=50_000),
            # Another 2h + 1s later (gap=7201) with effort change: cache already expired, not avoidable.
            _assistant("r3", "2026-12-06T14:00:02Z", model="claude-opus-5-5", effort="high", cache_write=50_000),
        ],
    )
    monkeypatch.setattr(mod, "ROOT", str(tmp_path))
    mod.main(14)
    out = capsys.readouterr().out
    assert "model_switch" in out
    assert "effort_change" in out
    got = _parse_regret(out)
    assert got["rewrite_n"] == 0
    assert got["rewrite_usd"] == 0.0
    assert got["combined_usd"] == 0.0


def test_a_new_model_is_estimated_in_the_total_and_an_unknown_family_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """2026-12-23: Opus 5.6 had no row, and the total left out two thirds of the spend."""
    totals = {}
    for model in ("claude-opus-5-5", "claude-opus-99", "gpt-9"):
        mod = _load_module()
        mod.BASE = {"claude-opus-5": (5.0, 25.0, 0.5, 6.25, 10.0), "claude-opus-5-5": (4.0, 20.0, 0.2, 5.0, 8.0)}
        _write_jsonl(tmp_path / model / "p" / "s.jsonl", [_assistant("r1", "2026-12-23T10:00:00Z", model=model, inp=1_000_000, out=0)])
        monkeypatch.setattr(mod, "ROOT", str(tmp_path / model))
        mod.main(3650)
        out = capsys.readouterr().out
        totals[model] = _parse_regret(out)["total_usd"]
        assert ("ESTIMATED" in out) == (model == "claude-opus-99")
        assert ("NOT PRICED" in out) == (model == "gpt-9")
    assert "claude-opus-99 at the claude-opus-5-5 price" not in out
    assert totals["claude-opus-99"] == totals["claude-opus-5-5"] == 4.0 and totals["gpt-9"] == 0.0


def test_a_transcript_deleted_during_the_scan_is_skipped_and_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mod = _load_module()
    kept = tmp_path / "p" / "kept.jsonl"
    _write_jsonl(kept, [_assistant("r1", "2026-12-23T10:00:00Z", inp=1_000_000, out=0)])
    monkeypatch.setattr(mod.glob, "glob", lambda *a, **k: [str(tmp_path / "gone.jsonl"), str(kept)])
    mod.main(3650)
    out = capsys.readouterr().out
    assert "SKIPPED: 1 transcript(s)" in out and _parse_regret(out)["total_usd"] > 0


def test_base_and_write_mult_importable_and_fleet_compatible() -> None:
    mod = _load_module()
    assert isinstance(mod.BASE, dict) and len(mod.BASE) > 0
    assert mod.WRITE_MULT == {"main": 2.0, "sub": 1.25}

    fleet_path = REPO_ROOT / "scripts" / "fleet" / "collect_subscription.py"
    spec = importlib.util.spec_from_file_location("fleet_collect_sub_check", fleet_path)
    assert spec is not None and spec.loader is not None
    fleet = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fleet)
    base, write_mult = fleet.baseline()
    assert base == mod.BASE
    assert write_mult == mod.WRITE_MULT
