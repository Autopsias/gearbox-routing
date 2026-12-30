"""collect_api_spend.py against a real local GraphQL responder and planted manifests.

The fake Phoenix and the planted config live in fleet_fakes.py, shared with
test_phoenix_pricing.py since the 2026-09-17 split.
"""

import json
import socket
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_api_spend as api  # noqa: E402
import phoenix_api as gql  # noqa: E402
# fleet_fakes also carries the `phoenix` fixture. It is loaded as a plugin, not
# imported: every test below takes `phoenix` as an argument, so importing the
# name would shadow it 47 times over. A conftest.py cannot do this job either --
# scripts/conftest.py already owns that module name, and the govrun tests import
# BUDGET from it (broken 2026-09-17 by a fleet-level conftest.py).
# pytest warns that fleet_fakes cannot be assert-rewritten, because the import below
# runs before the plugin loads. That is expected and harmless: fleet_fakes holds the
# fake server and the planted config, and no test assertion lives in it.
pytest_plugins = ["fleet_fakes"]

from fleet_fakes import PID, PID2, SHAPES, answer, config, phoenix_knobs  # noqa: E402,F401


# --------------------------------------------------------------------------
# Shape 1 — Project.topModelsByCost (Phoenix 14.6.0)
# --------------------------------------------------------------------------
def test_per_model_spend_from_top_models_by_cost(tmp_path, phoenix):
    part = api.collect(config(tmp_path, phoenix.url))
    spend = part["api_spend"]
    assert spend["windows"]["30d"]["example-project"]["gpt-4o"] == {
        "tokens": 300, "usd": 1.5, "prompt_tokens": 200, "completion_tokens": 100,
        "usd_from_tokens": 3.0}  # measured and computed, side by side and distinct
    assert spend["windows"]["7d"]["example-project"]["claude-sonnet-4"]["usd"] == 0.25
    host = spend["hosts"][0]
    assert (host["repo"], host["reach"], host["status"]) == ("example-project", "tunnel", "ok")
    assert host["checked_at"] and host["projects"] == ["example-project-prod"]
    assert host["unattributed_tokens"] == {"7d": 0, "30d": 0}
    assert host["truncated_projects"] == []


def test_tokens_phoenix_cannot_price_are_reported_not_swallowed(tmp_path, phoenix):
    """topModelsByCost lists only models Phoenix has a price for; the rest must still show."""
    phoenix_knobs.project_tokens = 750  # 350 more than the two model rows account for
    part = api.collect(config(tmp_path, phoenix.url))
    assert part["api_spend"]["hosts"][0]["unattributed_tokens"] == {"7d": 350, "30d": 350}
    gap = [a for a in part["alerts"] if "no model row accounts for" in a["text"]]
    assert len(gap) == 1 and gap[0]["severity"] == "info" and "350" in gap[0]["text"]


def test_the_model_cost_query_repeats_the_project_id_and_time_range(tmp_path, phoenix):
    """Phoenix answers GenerativeModel.costSummary from a cache keyed on BOTH."""
    api.collect(config(tmp_path, phoenix.url))
    query = next(q for q in phoenix.queries if "topModelsByCost" in q)
    assert query.count(json.dumps(PID)) == 2
    window = query.split("topModelsByCost(timeRange: ")[1].split(")")[0]
    # the project's own costSummary, topModelsByCost, and the model's costSummary
    assert query.count(window) == 3
    assert "start:" in window and "end:" in window


def test_a_reachable_host_makes_its_repo_covered(tmp_path, phoenix):
    (tmp_path / "example-project").mkdir()
    part = api.collect(config(tmp_path, phoenix.url))
    assert part["api_spend"]["coverage"] == [
        {"repo": "example-project", "state": "covered", "clients": [], "flagged": False,
         "why": "", "unscanned": []}]


def test_a_cost_repo_with_a_phoenix_is_probed_like_any_other(tmp_path, phoenix):
    """A cost_repo is a repo that spends money, which is this collector's whole subject.

    The probe loop read `repos` only, while coverage_rows read both lists. So example-search
    and example-translator counted as COVERED, reported no spend, and raised no alert
    that said why -- the exact "reads as zero because nothing looked" failure the rest
    of this module exists to prevent. Every other test here leaves cost_repos empty,
    which is why nothing caught it.
    """
    (tmp_path / "example-search").mkdir()
    cfg = config(tmp_path, phoenix.url)
    cfg["repos"] = []
    cfg["cost_repos"] = [{"name": "example-search", "path": str(tmp_path / "example-search"),
                          "phoenix": {"url": phoenix.url, "reach": "local"}}]
    part = api.collect(cfg)
    spend = part["api_spend"]
    assert spend["windows"]["30d"]["example-search"]["gpt-4o"]["usd"] == 1.5
    assert [h["repo"] for h in spend["hosts"]] == ["example-search"]


# --------------------------------------------------------------------------
# Shape 2 — no topModelsByCost, aggregate spans by llm.model_name
# --------------------------------------------------------------------------
def test_span_fallback_aggregates_by_llm_model_name(tmp_path, phoenix):
    phoenix_knobs.shape = "spans"
    part = api.collect(config(tmp_path, phoenix.url))
    models = part["api_spend"]["windows"]["30d"]["example-project"]
    assert list(models) == ["gpt-4o"]  # the span with no model name is dropped, not guessed
    assert models["gpt-4o"] == {"tokens": 300, "usd": 1.5, "prompt_tokens": 200,
                                "completion_tokens": 100, "usd_from_tokens": 3.0}
    assert any("spans(" in q for q in phoenix.queries)
    assert not any("topModelsByCost" in q for q in phoenix.queries)


def test_spans_with_no_model_name_are_counted_not_dropped(tmp_path, phoenix):
    """999 tokens carry no llm.model_name; losing them would understate real spend."""
    phoenix_knobs.shape = "spans"
    part = api.collect(config(tmp_path, phoenix.url))
    host = part["api_spend"]["hosts"][0]
    assert host["unattributed_tokens"] == {"7d": 999, "30d": 999}
    gap = [a for a in part["alerts"] if "no model row accounts for" in a["text"]]
    assert len(gap) == 1 and "999" in gap[0]["text"]


def test_a_span_cost_phoenix_does_not_know_stays_null_never_zero(tmp_path, phoenix):
    phoenix_knobs.shape = "spans"
    phoenix_knobs.span_unpriced = True
    models = api.collect(config(tmp_path, phoenix.url))["api_spend"]["windows"]["30d"]["example-project"]
    assert models["mystery-1"]["tokens"] == 40      # the tokens are real and reported
    assert models["mystery-1"]["usd"] is None       # the cost is unknown, not $0.00
    assert models["gpt-4o"]["usd"] == pytest.approx(1.5)  # a known cost is unaffected


def test_span_pagination_past_the_cap_is_flagged_not_passed_off_as_a_total(tmp_path, phoenix,
                                                                          monkeypatch):
    phoenix_knobs.shape = "spans"
    phoenix_knobs.span_pages = 99  # Phoenix always says there is more
    monkeypatch.setattr(gql, "SPAN_PAGES_MAX", 2)
    part = api.collect(config(tmp_path, phoenix.url))
    # PAGED reads only. The discovery sample also says spans(, and it is deliberately
    # one unpaged call per window — counting it here would read as a paging bug.
    paged = [q for q in phoenix.queries if "spans(" in q and "token_count.total > 0" not in q]
    assert phoenix.queries.count(paged[0]) == 1
    assert len(paged) == 2 * len(api.WINDOWS)
    assert part["api_spend"]["hosts"][0]["truncated_projects"] == ["example-project-prod"]
    cut = [a for a in part["alerts"] if "FLOOR" in a["text"]]
    assert len(cut) == 1 and cut[0]["severity"] == "warn" and "example-project-prod" in cut[0]["text"]


def test_every_page_of_projects_is_read_not_just_the_first(tmp_path, phoenix):
    """projects is a Relay connection: one page and stop would lose every project past it."""
    phoenix_knobs.project_pages = 3
    part = api.collect(config(tmp_path, phoenix.url))
    host = part["api_spend"]["hosts"][0]
    assert host["projects"] == ["example-project-1", "example-project-2", "example-project-3"]
    assert host["projects_truncated"] is False
    # three projects of 300 gpt-4o tokens each, so nothing was dropped on the way
    assert part["api_spend"]["windows"]["30d"]["example-project"]["gpt-4o"]["tokens"] == 900
    assert not [a for a in part["alerts"] if "more projects than" in a["text"]]


def test_more_projects_than_the_page_budget_is_flagged_not_passed_off_as_a_total(
        tmp_path, phoenix, monkeypatch):
    phoenix_knobs.project_pages = 5
    monkeypatch.setattr(gql, "PROJECT_PAGES_MAX", 2)
    part = api.collect(config(tmp_path, phoenix.url))
    host = part["api_spend"]["hosts"][0]
    assert host["projects"] == ["example-project-1", "example-project-2"]
    assert host["projects_truncated"] is True
    cut = [a for a in part["alerts"] if "more projects than" in a["text"]]
    assert len(cut) == 1 and cut[0]["severity"] == "warn" and "FLOOR" in cut[0]["text"]
    assert phoenix.url in cut[0]["text"]


def test_a_single_page_of_projects_is_not_flagged_as_truncated(tmp_path, phoenix):
    part = api.collect(config(tmp_path, phoenix.url))
    assert part["api_spend"]["hosts"][0]["projects_truncated"] is False
    assert not [a for a in part["alerts"] if "more projects than" in a["text"]]


def test_a_complete_span_page_is_not_flagged_as_truncated(tmp_path, phoenix):
    phoenix_knobs.shape = "spans"
    part = api.collect(config(tmp_path, phoenix.url))
    assert part["api_spend"]["hosts"][0]["truncated_projects"] == []
    assert not [a for a in part["alerts"] if "FLOOR" in a["text"]]


def test_one_project_with_an_unknown_cost_makes_the_whole_model_cost_unknown(tmp_path, phoenix):
    """Summing a known 1.5 with an unknown would report 1.5 as if it were the total."""
    phoenix_knobs.two_projects = True
    models = api.collect(config(tmp_path, phoenix.url))["api_spend"]["windows"]["30d"]["example-project"]
    assert models["gpt-4o"]["tokens"] == 350        # 300 priced + 50 unpriced, both counted
    assert models["gpt-4o"]["usd"] is None
    assert models["claude-sonnet-4"]["usd"] == pytest.approx(0.25)  # only in the priced project


def test_merge_row_keeps_an_unknown_cost_unknown():
    into = {"tokens": 0, "usd": None, "prompt_tokens": 0, "completion_tokens": 0,
            "usd_unknown": False}
    gql.merge_row(into, {"tokens": 10, "usd": 2.0, "prompt_tokens": 6, "completion_tokens": 4})
    gql.merge_row(into, {"tokens": 5, "usd": None, "prompt_tokens": 3, "completion_tokens": 2})
    assert (into["tokens"], into["usd_unknown"]) == (15, True)


def test_a_phoenix_with_no_cost_fields_aborts_instead_of_reporting_zero(tmp_path, phoenix):
    phoenix_knobs.shape = "bare"
    with pytest.raises(gql.SchemaError):
        api.collect(config(tmp_path, phoenix.url))


# --------------------------------------------------------------------------
# Reachability
# --------------------------------------------------------------------------
def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_an_unreachable_host_is_an_info_alert_never_an_empty_healthy_section(tmp_path):
    url = f"http://127.0.0.1:{closed_port()}"
    part = api.collect(config(tmp_path, url))
    host = part["api_spend"]["hosts"][0]
    assert (host["status"], host["checked_at"]) == ("unreachable", None)
    alerts = [a for a in part["alerts"] if url in a["text"]]
    assert len(alerts) == 1 and alerts[0]["severity"] == "info"
    assert part["api_spend"]["coverage"][0]["state"] == "configured-unreachable"
    assert part["api_spend"]["coverage"][0]["flagged"] is False


def test_without_network_nothing_is_probed(tmp_path, phoenix):
    part = api.collect({**config(tmp_path, phoenix.url), "network": False})
    assert phoenix.queries == []
    assert part["api_spend"]["hosts"][0]["status"] == "skipped"
    assert part["api_spend"]["windows"] == {"7d": {}, "30d": {}}


def test_without_network_the_last_good_result_is_shown_and_labelled_cached(tmp_path, phoenix):
    api.collect(config(tmp_path, phoenix.url))
    part = api.collect({**config(tmp_path, phoenix.url), "network": False})
    host = part["api_spend"]["hosts"][0]
    assert host["status"] == "cached" and host["checked_at"]
    assert part["api_spend"]["windows"]["30d"]["example-project"]["gpt-4o"]["usd"] == 1.5
    assert any("cached at" in a["text"] for a in part["alerts"])


# --------------------------------------------------------------------------
# Coverage
# --------------------------------------------------------------------------
def plant(root, name, text):
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)


def test_a_repo_with_a_client_and_no_phoenix_is_flagged(tmp_path, phoenix):
    plant(tmp_path / "example-search", "pyproject.toml",
          '[project]\ndependencies = [\n  "openai>=1.0",\n  "anthropic>=0.2",\n  "httpx",\n]\n')
    plant(tmp_path / "example-project", "pyproject.toml", '[project]\ndependencies = ["httpx"]\n')
    cfg = config(tmp_path, phoenix.url)
    cfg["cost_repos"] = [{"name": "example-search", "path": str(tmp_path / "example-search")}]
    coverage = {r["repo"]: r for r in api.collect(cfg)["api_spend"]["coverage"]}
    assert coverage["example-project"]["state"] == "covered"
    assert coverage["example-search"] == {"repo": "example-search", "state": "uncovered",
                                   "clients": ["anthropic", "openai"], "flagged": True,
                                   "why": "no Phoenix is configured for it",
                                   "unscanned": []}
    flag = [a for a in api.collect(cfg)["alerts"] if a.get("repo") == "example-search"]
    assert len(flag) == 1 and flag[0]["severity"] == "warn"
    assert "no cost observability" in flag[0]["text"]


def test_a_repo_with_neither_phoenix_nor_a_client_is_omitted(tmp_path):
    plant(tmp_path / "quiet", "pyproject.toml", '[project]\ndependencies = ["httpx"]\n')
    cfg = {"repos": [{"name": "Quiet", "path": str(tmp_path / "quiet")}], "cost_repos": [],
           "cache_path": tmp_path / "c.json", "network": False}
    assert api.collect(cfg)["api_spend"]["coverage"] == []


def test_a_manifest_the_scan_cannot_read_is_alerted_not_counted_as_no_client(tmp_path):
    """The dangerous answer is a confident empty list: an unread manifest says so instead."""
    plant(tmp_path / "murky", "package.json", '{"dependencies": {"openai": "4",,,}')
    cfg = {"repos": [], "cost_repos": [{"name": "Murky", "path": str(tmp_path / "murky")}],
           "cache_path": tmp_path / "c.json", "network": False}
    part = api.collect(cfg)
    said = [a for a in part["alerts"] if a.get("repo") == "Murky"]
    assert len(said) == 1 and said[0]["severity"] == "warn"
    assert "FLOOR" in said[0]["text"] and "package.json" in said[0]["text"]


def test_a_repo_path_that_is_gone_is_alerted_not_read_as_having_no_client(tmp_path):
    cfg = {"repos": [], "cost_repos": [{"name": "Moved", "path": str(tmp_path / "moved")}],
           "cache_path": tmp_path / "c.json", "network": False}
    said = [a for a in api.collect(cfg)["alerts"] if a.get("repo") == "Moved"]
    assert len(said) == 1 and "not a directory" in said[0]["text"]


def test_a_page_that_says_more_but_names_no_cursor_is_flagged_not_read_as_complete(monkeypatch):
    """Phoenix can answer hasNextPage true and omit endCursor. There is no way to ask
    for the rest, so the answer is a floor — never a total that reads as complete."""
    def fake_post(url, query, timeout=None):
        if "projects(first" in query:
            return {"projects": {"pageInfo": {"hasNextPage": True, "endCursor": None},
                                 "edges": [{"node": {"id": "p1", "name": "one"}}]}}
        return {"node": {"spans": {"pageInfo": {"hasNextPage": True, "endCursor": None},
                                   "edges": []}}}

    monkeypatch.setattr(gql, "post", fake_post)
    assert gql.list_projects("http://x") == ([{"id": "p1", "name": "one"}], True)
    assert gql.models_by_span("http://x", "p1", "{}")[2] is True


def test_a_json_answer_that_is_not_an_object_is_an_error_not_a_crash(monkeypatch):
    """A valid JSON body that is not an object must never reach payload.get: the
    AttributeError is not caught anywhere, so one odd answer aborted collection."""
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"[]"

    monkeypatch.setattr(gql.urllib.request, "urlopen", lambda *a, **k: Response())
    with pytest.raises(gql.PhoenixError):
        gql.post("http://x", "{ __typename }")


def test_a_cached_host_is_still_covered_not_configured_unreachable(tmp_path, phoenix):
    """Offline, a host with a cached result was reached on an earlier run. Reporting
    it as a coverage gap states a problem that does not exist."""
    api.collect(config(tmp_path, phoenix.url))
    part = api.collect({**config(tmp_path, phoenix.url), "network": False})
    assert part["api_spend"]["hosts"][0]["status"] == "cached"
    assert part["api_spend"]["coverage"][0]["state"] == "covered"


# --------------------------------------------------------------------------
# Shared hosts — one Phoenix, several repos, one project each
# --------------------------------------------------------------------------
def shared_config(tmp_path, url, claims):
    """N repos on ONE Phoenix, each claiming its own project by name."""
    repos = []
    for name, project in claims:
        (tmp_path / name.lower()).mkdir(exist_ok=True)
        repos.append({"name": name, "path": str(tmp_path / name.lower()),
                      "phoenix": {"url": url, "reach": "direct", "project": project}})
    return {"repos": repos, "cost_repos": [],
            "cache_path": tmp_path / "api_spend.json", "network": True, "timeout": 5}


def test_two_repos_on_one_phoenix_each_get_their_own_spend_not_the_host_total(tmp_path, phoenix):
    """One container, per-project money — the whole reason a shared host is allowed.

    Merged, both repos would read 350 gpt-4o tokens at an unknown cost, because
    the second project's null price poisons the sum. Split, each repo's figure is
    its own and the null stays where it belongs.
    """
    phoenix_knobs.two_projects = True
    part = api.collect(shared_config(tmp_path, phoenix.url,
                                     [("example-audio", "example-project-prod"),
                                      ("example-translator", "example-project-eval")]))
    windows = part["api_spend"]["windows"]["30d"]
    assert windows["example-audio"]["gpt-4o"]["tokens"] == 300
    assert windows["example-audio"]["gpt-4o"]["usd"] == pytest.approx(1.5)
    assert windows["example-audio"]["claude-sonnet-4"]["usd"] == pytest.approx(0.25)
    assert windows["example-translator"]["gpt-4o"]["tokens"] == 50
    assert windows["example-translator"]["gpt-4o"]["usd"] is None   # Phoenix has no price for it
    assert "claude-sonnet-4" not in windows["example-translator"]   # that model ran in the OTHER project


def test_a_claimed_project_the_host_does_not_have_is_an_alert_not_a_silent_zero(tmp_path, phoenix):
    """$0.00 from 'nothing matched' looks exactly like $0.00 from 'nothing ran'."""
    part = api.collect(shared_config(tmp_path, phoenix.url, [("example-search", "example-search")]))
    assert part["api_spend"]["windows"]["30d"]["example-search"] == {}
    warn = [a for a in part["alerts"] if "no project named" in a["text"]]
    assert len(warn) == 1
    assert warn[0]["repo"] == "example-search" and warn[0]["severity"] == "warn"
    assert "PHOENIX_PROJECT=example-search" in warn[0]["fix_command"]


def test_one_shared_phoenix_is_probed_once_not_once_per_repo(tmp_path, phoenix):
    """Four repos on one host must cost one probe, not four of the same answer."""
    phoenix_knobs.two_projects = True
    api.collect(shared_config(tmp_path, phoenix.url,
                              [("example-audio", "example-project-prod"), ("example-translator", "example-project-eval")]))
    assert phoenix_knobs.project_calls == 1
    assert len([q for q in phoenix.queries if "projects(first" in q]) == 1


def test_a_cache_from_the_old_collector_is_dropped_not_read_as_per_project(tmp_path, phoenix):
    """A v1 entry holds ONE host-merged total per window. Read as v2 it would file a
    whole host's money under whichever project name happened to match — a wrong
    number that looks right. Dropping it costs one re-probe and says 'skipped'."""
    cache = tmp_path / "api_spend.json"
    cache.write_text(json.dumps({"version": 1, "hosts": {
        phoenix.url: {"checked_at": "2026-09-15T00:00:00+00:00",
                      "windows": {"30d": {"gpt-4o": {"tokens": 999, "usd": 99.0}}},
                      "projects": ["example-project-prod"], "unattributed_tokens": {},
                      "truncated_projects": [], "projects_truncated": False}}}))
    part = api.collect({**shared_config(tmp_path, phoenix.url, [("example-audio", "example-project-prod")]),
                        "network": False})
    assert part["api_spend"]["hosts"][0]["status"] == "skipped"   # not 'cached'
    assert part["api_spend"]["windows"]["30d"] == {}



def test_a_phoenix_that_holds_no_project_for_the_repo_is_not_coverage(tmp_path, phoenix):
    """'Covered' used to mean a url was configured and the host answered. It never
    asked whether that Phoenix holds the repo's traces, so example-audio — whose
    Phoenix answers, has no project of that name, and reports $0.00 — counted as
    covered and the session-start line said '0 projects without cost observability'."""
    cfg = config(tmp_path, phoenix.url)
    cfg["repos"][0]["phoenix"]["project"] = "not-a-project-here"
    row = api.collect(cfg)["api_spend"]["coverage"][0]
    assert row["state"] == "uncovered"
    assert row["flagged"] is True
    assert row["why"] == "its Phoenix has no project named not-a-project-here"


def test_a_phoenix_holding_the_repos_project_is_still_covered(tmp_path, phoenix):
    """The known positive for the check above: the fix must not flag a repo whose
    Phoenix really does hold its traces."""
    cfg = config(tmp_path, phoenix.url)
    cfg["repos"][0]["phoenix"]["project"] = "example-project-prod"
    row = api.collect(cfg)["api_spend"]["coverage"][0]
    assert (row["state"], row["flagged"], row["why"]) == ("covered", False, "")


def test_a_repo_that_is_not_expected_to_spend_is_not_a_coverage_gap(tmp_path, phoenix):
    """Four facts used to render as the same $0.00: dormant, not run yet, spends where
    nothing can see it, and makes no API call at all. A repo marked `spend: none` is
    the last of those — it owes the page nothing and must not be probed either
    (2026-09-17: example-bot, example-notes and your-private-harness were each named as a
    coverage gap while making no API call)."""
    cfg = config(tmp_path, phoenix.url)
    cfg["repos"][0]["spend"] = "none"
    part = api.collect(cfg)
    assert part["api_spend"]["coverage"] == []
    assert part["api_spend"]["hosts"] == []  # not probed: the probe is the costly half


def test_a_repo_that_spends_where_nothing_can_see_it_says_so_by_name(tmp_path):
    """example-transcripts calls orcarouter.ai and api.anthropic.com in its source and
    declares no client package, so the manifest scan never listed it and the page
    never mentioned it. Declared, it is a KNOWN gap: counted against
    coverage, named with its providers, and given no fix-it alert."""
    cfg = config(tmp_path)
    cfg["repos"][0]["spend"] = "untraced:orcarouter, anthropic"
    part = api.collect(cfg)
    row = part["api_spend"]["coverage"][0]
    assert (row["state"], row["flagged"]) == ("uncovered", True)
    assert row["why"] == "it spends through orcarouter, anthropic"
    assert not [a for a in part["alerts"] if a["severity"] == "warn"]


def test_an_empty_phoenix_reads_as_not_run_yet_not_as_misconfigured(tmp_path, phoenix):
    """The fleet Phoenix was one day old and held 0 tokens, while all
    three repos aimed at it named exactly the project their tracing sets. Calling that
    a bad project name sends the reader to fix a config that is already right."""
    phoenix_knobs.no_projects = True
    cfg = config(tmp_path, phoenix.url)
    cfg["repos"][0]["phoenix"]["project"] = "example-project"
    part = api.collect(cfg)
    assert part["api_spend"]["coverage"][0]["why"] == "its Phoenix has received no traces yet"
    assert [a for a in part["alerts"] if "received no traces yet" in a["text"]]
