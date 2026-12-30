"""The pricing pass: what it computes, and what it does when it runs out of time.

Split from test_collect_api_spend.py along the same seam as the
source (phoenix_api reads what Phoenix already measured; phoenix_pricing works out
what Phoenix will never cost). The collector tests stayed behind.
"""

import sys
from pathlib import Path

import pytest  # noqa: F401

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_api_spend as api  # noqa: E402
import phoenix_api as gql  # noqa: E402,F401
import phoenix_pricing as pricing  # noqa: E402
# fleet_fakes also carries the `phoenix` fixture. It is loaded as a plugin, not
# imported: every test below takes `phoenix` as an argument, so importing the
# name would shadow it 47 times over. A conftest.py cannot do this job either --
# scripts/conftest.py already owns that module name, and the govrun tests import
# BUDGET from it (broken 2026-09-17 by a fleet-level conftest.py).
# pytest warns that fleet_fakes cannot be assert-rewritten, because the import below
# runs before the plugin loads. That is expected and harmless: fleet_fakes holds the
# fake server and the planted config, and no test assertion lives in it.
pytest_plugins = ["fleet_fakes"]

from fleet_fakes import PID, PID2, answer, config, phoenix_knobs  # noqa: E402,F401


# --------------------------------------------------------------------------
# Priced from tokens — the money Phoenix holds the tokens for but will not cost
# --------------------------------------------------------------------------
def _models(part, window="30d", repo="example-project"):
    return part["api_spend"]["windows"][window][repo]


def test_tokens_phoenix_will_not_cost_get_a_figure_computed_from_its_own_prices(tmp_path,
                                                                               phoenix):
    """Phoenix prices LLM-kind spans only. The tokens on every other kind are real
    money, and its own price rows are enough to say how much."""
    part = api.collect(config(tmp_path, phoenix.url))
    # 400,000 prompt at $2.50/M + 200,000 completion at $10/M = $1.00 + $2.00
    assert _models(part)["gpt-4o"]["usd_from_tokens"] == pytest.approx(3.0)
    computed = part["api_spend"]["hosts"][0]["priced_from_tokens"]["30d"]
    assert computed["usd"] == pytest.approx(3.0)
    assert computed["tokens_reached"] == 600_000


def test_the_computed_figure_never_moves_the_measured_one(tmp_path, phoenix):
    """Both passes read the SAME spans. Adding their tokens would bill one call twice,
    and overwriting usd would turn a measured number into an estimate."""
    part = api.collect(config(tmp_path, phoenix.url))
    row = _models(part)["gpt-4o"]
    assert row["usd"] == pytest.approx(1.5)   # exactly what Phoenix reported
    assert row["tokens"] == 300               # Phoenix's count, not 600,000
    assert row["prompt_tokens"] == 200 and row["completion_tokens"] == 100


def test_a_model_with_no_price_row_is_named_with_its_tokens_and_no_figure(tmp_path, phoenix):
    """Never invent a price. An unpriced model must still be visible, or its spend
    reads as $0.00 exactly like a model that cost nothing."""
    phoenix_knobs.span_unpriced = True
    part = api.collect(config(tmp_path, phoenix.url))
    row = _models(part)["mystery-1"]
    assert "usd_from_tokens" not in row
    assert row["usd"] is None and row["tokens"] == 50
    assert part["api_spend"]["hosts"][0]["priced_from_tokens"]["30d"]["usd"] == pytest.approx(3.0)


def test_a_price_row_that_is_not_a_regex_is_skipped_not_guessed(phoenix):
    """One unusable row must not take the whole catalogue down with it, and must
    never match by accident: the fake serves '([' at $999/M beside a real row."""
    prices = pricing.token_prices(phoenix.url, 5)
    assert len(prices) == 1
    assert pricing.price_of("gpt-4o", prices) == (2.5, 10.0)
    assert pricing.price_of("something-else", prices) is None


def test_more_models_than_the_cap_is_flagged_not_passed_off_as_a_total(tmp_path, phoenix,
                                                                      monkeypatch):
    """A filtered aggregate costs Phoenix a full scan of the window. The cap is why
    the collector cannot wedge a host, and `capped` is how it says the figure is a floor."""
    phoenix_knobs.span_unpriced = True
    monkeypatch.setattr(pricing, "PRICED_MODELS_MAX", 1)
    part = api.collect(config(tmp_path, phoenix.url))
    assert part["api_spend"]["hosts"][0]["priced_from_tokens"]["30d"]["capped"] is True


def test_a_model_the_first_page_does_not_show_is_still_found_and_priced(tmp_path, phoenix,
                                                                        monkeypatch):
    """One page of spans is a biased sample, so discovery excludes what it already found.

    Against example-project a single page found `gemini-3.5-flash-lite` in the 30-day window
    and `google/gemini-3.5-flash-lite` in the 7-day one — the same model under two
    spellings — so each window priced about half its tokens and the 30-day total came
    out SMALLER than its own 7-day total.
    """
    phoenix_knobs.span_unpriced = True   # puts mystery-1 in the pool behind gpt-4o
    phoenix_knobs.span_page = 1          # ...and one page can only ever show one of them
    named = _models(api.collect(config(tmp_path, phoenix.url)))
    assert {"gpt-4o", "mystery-1"} <= set(named), sorted(named)


def test_tokens_reached_is_counted_against_every_token_in_the_window(tmp_path, phoenix):
    """The denominator is tokenCountTotal, never the priced total.

    costSummary counts the tokens Phoenix COSTED, and those are the ones this pass
    exists because Phoenix did not cost. Reading the gap against it printed
    '3,577,045 of 12,475 seen' — a ratio above 1 that means nothing.
    """
    computed = api.collect(config(tmp_path, phoenix.url))["api_spend"]["hosts"][0][
        "priced_from_tokens"]["30d"]
    assert computed["tokens_present"] == phoenix_knobs.window_tokens
    assert 0 < computed["tokens_reached"] < computed["tokens_present"]


def test_a_pricing_pass_that_runs_out_of_time_says_so_instead_of_grinding(tmp_path, phoenix):
    """Nothing bounded this pass before 2026-09-17, and three snapshot runs cost about
    33 minutes of wall clock. A spent budget must stop it and mark the figure a floor."""
    part = api.collect({**config(tmp_path, phoenix.url), "priced_budget": -1})
    computed = part["api_spend"]["hosts"][0]["priced_from_tokens"]["30d"]
    assert computed["partial"] is True
    assert computed["usd"] == 0.0        # it priced nothing, and does not pretend otherwise
    assert [a for a in part["alerts"] if "time budget" in a["text"]]


def test_a_complete_pass_is_not_marked_a_floor(tmp_path, phoenix):
    """The known positive for the test above: the same host, a budget it can meet."""
    part = api.collect(config(tmp_path, phoenix.url))
    assert part["api_spend"]["hosts"][0]["priced_from_tokens"]["30d"]["partial"] is False


def test_a_partial_pass_never_replaces_a_complete_figure(tmp_path, phoenix, monkeypatch):
    """A pass that reached fewer projects reports a SMALLER total. Taking it would make
    the 30-day spend fall for a reason no reader of the page can see."""
    cached = {"priced_at": "2020-01-01T00:00:00", "windows": {},
              "priced_from_tokens": {"30d": {"usd": 9.0, "partial": False}}}
    monkeypatch.setattr(api, "price_host",
                        lambda *a, **k: {"at": "2026-09-17T00:00:00", "partial": True,
                                         "windows": {}, "totals": {"30d": {"usd": 1.0}}})
    kept = api.priced_for(phoenix.url, {}, cached, api.datetime.now(), {})
    assert kept["totals"]["30d"]["usd"] == 9.0
    assert kept["at"] == "2020-01-01T00:00:00"   # and the page can see how old that is


def test_an_unfinished_window_is_not_read_as_an_empty_phoenix(tmp_path, phoenix):
    """A window the pass never finished counted no tokens because it stopped. Reading
    that as an emptiness tells the reader the repo never ran, which is a different fault."""
    assert api.host_is_empty({"priced_from_tokens": {"30d": {"tokens_present": 0,
                                                             "partial": True}}}) is False
    assert api.host_is_empty({"priced_from_tokens": {"30d": {"tokens_present": 0,
                                                             "partial": False}}}) is True


def test_a_host_that_answers_with_no_computed_spend_says_so(tmp_path, phoenix, monkeypatch):
    """A failed pricing pass is swallowed on purpose — the measured spend is still good.
    Swallowing it SILENTLY is what made example-project read as priced when it
    was not, and an absent figure looks exactly like a zero one."""
    monkeypatch.setattr(api, "price_host", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    part = api.collect(config(tmp_path, phoenix.url))
    assert [a for a in part["alerts"] if "computed spend could not be worked out" in a["text"]]


def test_a_host_that_priced_normally_raises_no_such_alert(tmp_path, phoenix):
    """The known positive: the same host, a pricing pass that worked."""
    part = api.collect(config(tmp_path, phoenix.url))
    assert part["api_spend"]["hosts"][0]["priced_at"]
    assert not [a for a in part["alerts"] if "computed spend could not be worked out" in a["text"]]


def test_a_call_that_times_out_costs_its_project_not_the_whole_pass(phoenix, monkeypatch):
    """The budget stopped the grinding but threw the pass away with it. example-project hit this
   : one filtered scan over 1.58M traces timed out, the error left
    price_host, the caller swallowed it, and a host that HAD priced work reported none."""
    def slow(*a, **k):
        raise TimeoutError("timed out")
    monkeypatch.setattr(pricing, "models_in_spans", slow)
    out = pricing.price_host(phoenix.url, api.datetime.now(), {"p": PID}, 5, 5)
    assert out["partial"] is True          # it returned, and says the figure is a floor
    assert out["totals"]["30d"]["usd"] == 0.0


def test_a_pass_where_nothing_times_out_is_not_partial(phoenix):
    """The known positive: the same host, every call answering."""
    out = pricing.price_host(phoenix.url, api.datetime.now(), {"p": PID}, 5, 60)
    assert out["partial"] is False
    assert out["totals"]["30d"]["usd"] == pytest.approx(3.0)


def test_a_schema_fault_still_raises_and_is_never_read_as_slowness(phoenix, monkeypatch):
    """Only the clock is caught. A parse or schema fault has a different fix, and
    reporting it as 'ran out of time' would send the reader to raise a budget."""
    def broken(*a, **k):
        raise ValueError("not JSON")
    monkeypatch.setattr(pricing, "models_in_spans", broken)
    with pytest.raises(ValueError):
        pricing.price_host(phoenix.url, api.datetime.now(), {"p": PID}, 5, 60)


def test_a_host_can_set_its_own_probe_timeout(tmp_path, phoenix, monkeypatch):
    """example-project's probe is 1.7s warm and 9.8s cold against a 10s global bound, so the
    first run of the day was a coin flip and the repo flapped. Raising the global bound
    would make every genuinely dead host take that much longer to say so."""
    seen = []
    real = api.probe_host
    monkeypatch.setattr(api, "probe_host",
                        lambda u, n, t: (seen.append(t), real(u, n, t))[1])
    cfg = config(tmp_path, phoenix.url)
    cfg["repos"][0]["phoenix"]["timeout"] = 42
    api.collect(cfg)
    assert seen == [42]


def test_a_host_with_no_timeout_of_its_own_still_takes_the_global_one(tmp_path, phoenix,
                                                                     monkeypatch):
    """The known positive: the per-host key is an override, not a new requirement."""
    seen = []
    real = api.probe_host
    monkeypatch.setattr(api, "probe_host",
                        lambda u, n, t: (seen.append(t), real(u, n, t))[1])
    api.collect(config(tmp_path, phoenix.url))   # config() sets a global timeout of 5
    assert seen == [5]


def test_a_slow_host_can_set_its_own_pricing_budget(tmp_path, phoenix, monkeypatch):
    """One filtered scan on example-project took 188.6s against 1.58M traces -- more than the
    whole 120s global budget. The `time budget` alert tells the reader to raise it FOR
    THAT HOST, so that key has to exist; before this it only read a global value."""
    seen = []
    monkeypatch.setattr(api, "price_host",
                        lambda u, n, p, t, b: seen.append((t, b)) or {})
    cfg = config(tmp_path, phoenix.url)
    cfg["repos"][0]["phoenix"]["priced_budget"] = 900
    cfg["repos"][0]["phoenix"]["priced_timeout"] = 600
    api.collect(cfg)
    assert seen == [(600, 900)]


def test_a_host_with_no_budget_of_its_own_still_takes_the_global_one(tmp_path, phoenix,
                                                                    monkeypatch):
    """The known positive: the per-host keys are an override, not a new requirement."""
    seen = []
    monkeypatch.setattr(api, "price_host",
                        lambda u, n, p, t, b: seen.append((t, b)) or {})
    api.collect(config(tmp_path, phoenix.url))
    assert seen == [(api.PRICED_TIMEOUT_S, api.PRICED_BUDGET_S)]
