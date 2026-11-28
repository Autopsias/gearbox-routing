"""Pricing and dedup tests for retro_scan, run against the shipped claude/model-routing.yaml."""
import json
from pathlib import Path

import pytest

import retro_scan

SSOT = str(Path(__file__).resolve().parents[3] / "model-routing.yaml")
M = 1_000_000


def _scan(tmp_path, records, provider="anthropic"):
    path = tmp_path / "s.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    _, _, model_to_tier = retro_scan.parse_ssot(SSOT, provider)
    return retro_scan.scan_session(str(path), retro_scan.parse_model_prices(SSOT), model_to_tier)


def _reply(model, usage, mid=None, text="ok", stop=None):
    return {"type": "assistant", "message": {"id": mid, "model": model, "usage": usage, "stop_reason": stop,
                                             "content": [{"type": "text", "text": text}]}}


@pytest.mark.parametrize("provider", ["anthropic", "openai", "gemini", "zai"])
def test_every_shipped_provider_parses(provider):
    active, tier_prices, model_to_tier = retro_scan.parse_ssot(SSOT, provider)
    assert active == provider and model_to_tier
    assert bool(tier_prices) == (provider != "zai")


def test_zai_is_unpriced_not_zero_and_keeps_the_model_mix(tmp_path):
    s = _scan(tmp_path, [_reply("glm-5.4", {"input_tokens": 10})], "zai")
    assert s["cost_usd"] is None
    assert s["unpriced_models"] == {"glm-5.4": 1}
    assert s["tiers"]["frontier_reasoner"]["messages"] == 1


def test_cache_read_uses_the_per_model_rate(tmp_path):
    s = _scan(tmp_path, [_reply("claude-sonnet-5-5", {"cache_read_input_tokens": M})])
    assert s["cost_usd"] == 0.10  # 0.05x the $2 input rate, not 0.1x


def test_long_prompt_row_prices_the_whole_request(tmp_path):
    row = retro_scan.parse_model_prices(SSOT)["claude-haiku-5-5"]
    assert row["long_prompt"]["over"] == 100000 and row["long_prompt"]["cache_write_1h"] == 1.00
    usage = {"input_tokens": 50_000, "output_tokens": 10_000, "cache_read_input_tokens": 60_000}
    assert _scan(tmp_path, [_reply("claude-haiku-5-5", usage)])["cost_usd"] == round(
        (50_000 * 0.50 + 10_000 * 2.50 + 60_000 * 0.05) / M, 4)
    usage["cache_read_input_tokens"] = 50_000  # exactly 100k is not "over"
    assert _scan(tmp_path, [_reply("claude-haiku-5-5", usage)])["cost_usd"] == round(
        (50_000 * 0.10 + 10_000 * 0.50 + 50_000 * 0.01) / M, 4)


def test_unknown_served_id_stays_unpriced_despite_a_tier_rate(tmp_path):
    served = "claude-sonnet-5-5-20990101"
    _, tier_prices, model_to_tier = retro_scan.parse_ssot(SSOT, "anthropic")
    assert retro_scan.resolve_tier(served, model_to_tier) == "workhorse" and "workhorse" in tier_prices
    s = _scan(tmp_path, [_reply(served, {"input_tokens": M}),
                         _reply("claude-sonnet-5-5", {"input_tokens": M})])
    assert s["cost_usd"] == 2.00
    assert s["unpriced_models"] == {served: 1}


def test_streamed_chunks_with_one_message_id_count_once(tmp_path):
    usage = {"input_tokens": M}
    s = _scan(tmp_path, [
        _reply("claude-sonnet-5-5", usage, "msg_1", "mechanical -> haiku"),
        _reply("claude-sonnet-5-5", usage, "msg_1", "linchpin -> opus", "max_tokens"),
        _reply("claude-sonnet-5-5", usage, "msg_1", "x", "max_tokens"),
    ])
    assert s["assistant_messages"] == 1 and s["cost_usd"] == 2.00
    assert s["max_tokens_truncations"] == 1
    assert len(s["routing_receipts"]) == 2


def test_synthetic_records_are_not_reported_as_unpriced(tmp_path):
    s = _scan(tmp_path, [_reply("<synthetic>", {})])
    assert s["unpriced_models"] == {} and s["tiers"] == {}
    assert s["unknown_models"] == {"<synthetic>": 1}
