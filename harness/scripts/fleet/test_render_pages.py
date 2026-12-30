"""The deeper pages: project and costs.

Browser-level checks (overflow, screenshots, themes) live in test_render.py.
"""
import json
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "assets"))

import charts as C  # noqa: E402
import render as R  # noqa: E402
import render_pages as P  # noqa: E402

FIXTURE = HERE / "fixtures" / "snapshot.realistic.json"


@pytest.fixture(scope="module")
def snap():
    return R.load(FIXTURE)


@pytest.fixture(scope="module")
def site(tmp_path_factory, snap):
    out = tmp_path_factory.mktemp("pages")
    R.write(out, "index.html", R.index_page(snap))
    P.render(snap, out)
    return out


def test_one_page_per_repo(site, snap):
    rows = R.fleet(snap)
    index = (site / "index.html").read_text(encoding="utf-8")
    for repo in snap["repos"]:
        assert (site / rows[repo["name"]]["page"]).is_file()
        assert 'href="%s"' % rows[repo["name"]]["page"] in index


def _lane_x_widths(svg):
    """The x-width of every drawn fill segment, in path-emission order: the `h<w>`
    right after a path's `M<x> <y>` opener."""
    return [float(w) for w in re.findall(r'<path d="M[-\d.]+ [-\d.]+ h([-\d.]+)', svg)]


def _lane_ys(svg):
    """The y-offset of every drawn fill segment, in emission order."""
    return [float(y) for y in re.findall(r'<path d="M[-\d.]+ ([-\d.]+) h', svg)]


def test_dual_bar_scales_subscription_and_api_independently():
    """MONEY-03 (owner rule: subscription value is never added to API money). A
    row with sub=10, api=10 must not draw a wider subscription lane than a row
    with sub=20, api=0 — each lane scales against its OWN series' fleet-wide max,
    never against the row's total, which would fold API into the subscription
    bar's length."""
    tops = (20.0, 10.0)  # fleet-wide max subscription, max API
    ten_ten = C.dual_bar([(10, "c1", "Subscription"), (10, "c2", "API")],
                         width=200, tops=tops)
    twenty_zero = C.dual_bar([(20, "c1", "Subscription"), (0, "c2", "API")],
                             width=200, tops=tops)
    sub_w_ten_ten = _lane_x_widths(ten_ten)[0]
    sub_w_twenty_zero = _lane_x_widths(twenty_zero)[0]
    assert sub_w_ten_ten < sub_w_twenty_zero, (
        "a sub=10,api=10 row drew a subscription lane as wide as, or wider than, "
        "a sub=20,api=0 row — the API value leaked into the subscription length")


def test_bar_rows_split_scale_draws_two_lanes_not_one_stacked_bar():
    """MONEY-03: a bar_rows() row with split_scale=True must draw subscription
    and API on two different lanes (y-offsets), never one stacked bar sharing an
    x-axis — a shared bar's total length reads as their sum."""
    rows = [("row", [(10, "Subscription"), (10, "API")], "note")]
    series = {"Subscription": "var(--s1)", "API": "var(--s2)"}
    svg = C.bar_rows(rows, series, width=300, split_scale=True)
    ys = _lane_ys(svg)
    assert len(ys) == 2, "expected one drawn segment per series, got %r" % ys
    assert ys[0] != ys[1], (
        "Subscription and API drew at the same y — one stacked bar, its length "
        "reads as their sum, not two independently-scaled lanes")


def _lookalike_repos(snap):
    twin = json.loads(json.dumps(snap))
    twin["repos"] = [dict(snap["repos"][0], name=n) for n in ("a.b", "a-b", "a_b")]
    return twin


def test_repos_that_slug_alike_keep_separate_pages(snap, tmp_path):
    """slug() maps ".", "-" and "_" to one character, so three repos wrote one file
    and two projects vanished. Every repo must get its own page, and the landing
    page must link to the one that was actually written for it."""
    twin = _lookalike_repos(snap)
    written = P.render(twin, tmp_path)
    pages = [p for p in written if p.parent.name == "project"]
    assert len(pages) == 3 and len(set(pages)) == 3, pages
    index = R.index_page(twin)
    for repo, path in zip(twin["repos"], pages):
        html = path.read_text(encoding="utf-8")
        assert "<h1" in html and R.e(repo["name"]) in html.split("</h1>")[0]
        assert 'href="project/%s"' % path.name in index
    # the common case keeps its readable name
    assert R.fleet(snap)["beacon-recall"]["page"] == "project/beacon-recall.html"


def test_writer_refuses_to_overwrite_a_project_page(snap, tmp_path, monkeypatch):
    twin = _lookalike_repos(snap)
    rows = R.fleet(twin)
    for row in rows.values():
        row["page"] = "project/a-b.html"
    monkeypatch.setattr(P.R, "fleet", lambda _snap: rows)
    with pytest.raises(ValueError, match="two repos would write project/a-b.html"):
        P.render(twin, tmp_path)


def test_project_page_lists_its_plans_and_links_them(site, snap):
    repo = "beacon-recall"
    html = (site / "project" / ("%s.html" % repo)).read_text(encoding="utf-8")
    mine = [p for p in snap["plans"] if p["repo"] == repo]
    assert mine
    for plan in mine:
        assert R.e(plan["title"] or plan["plan"]) in html
        if plan["plan_url"]:
            assert R.e(plan["plan_url"]) in html
    # and nobody else's plans
    other = next(p for p in snap["plans"] if p["repo"] != repo)
    assert R.e(other["plan_dir"]) not in html


def test_plan_rows_use_the_shared_pill_never_the_old_state_chip(site, snap):
    """Every project page's plan table uses the same pill class as the Overview's
    pills — a plan's state is never its own one-off chip."""
    repo = "beacon-recall"
    html = (site / "project" / ("%s.html" % repo)).read_text(encoding="utf-8")
    mine = [p for p in snap["plans"] if p["repo"] == repo]
    for p in mine:
        state = R.plan_state(p)
        assert ('pill %s">%s' % (P.STATE_PILL[state], state)) in html
    assert 'class="state s-' not in html


def test_project_page_shows_only_its_own_alerts(site, snap):
    repo = "beacon-recall"
    html = (site / "project" / ("%s.html" % repo)).read_text(encoding="utf-8")
    for a in snap["alerts"]:
        if a.get("repo") and a["repo"] != repo and a.get("plan"):
            assert R.e(a["plan"]) not in html


def test_project_page_splits_spend_by_model(site, snap):
    html = (site / "project" / "beacon-recall.html").read_text(encoding="utf-8")
    for model in R.spend(snap, "30d").get("beacon-recall", {}):
        assert R.e(model) in html
    assert "Subscription" in html and "API" in html


def test_costs_page_has_both_windows_one_visible(site):
    html = (site / "costs.html").read_text(encoding="utf-8")
    assert 'data-window-panel="30d"' in html
    assert 'data-window-panel="7d" hidden' in html
    assert 'data-window="7d"' in html and 'data-window="30d"' in html


def test_costs_page_totals_and_matrix(site, snap):
    html = (site / "costs.html").read_text(encoding="utf-8")
    data = R.spend(snap, "30d")
    sub = sum(m["sub"] for v in data.values() for m in v.values())
    api = sum(m["api"] for v in data.values() for m in v.values())
    assert R.money(sub) in html and R.money(api) in html
    for project in data:
        assert R.e(project) in html
    for rate_provider in snap["subscription_usage"]["cache_hit_rate"]:
        assert R.e(rate_provider.replace("_", " ")) in html


def test_costs_page_flags_uncovered_repos(site, snap):
    html = (site / "costs.html").read_text(encoding="utf-8")
    for cov in snap["api_spend"]["coverage"]:
        assert R.e(cov["repo"]) in html
        if cov["flagged"]:
            assert "no Phoenix" in html
    for host in snap["api_spend"]["hosts"]:
        assert R.e(host["url"]) in html


@pytest.fixture
def lisbon(monkeypatch):
    import time
    monkeypatch.setenv("TZ", "Europe/Lisbon")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_snapshot_time_shows_in_local_time_with_its_zone(snap, lisbon):
    """23:54 UTC on 14 Sep is 00:54 on 15 Sep in Lisbon; the page showed the UTC clock."""
    twin = dict(snap, generated_at="2026-09-14T23:54:04+00:00")
    for html in (R.index_page(twin), P.costs_page(twin, R.model_colours(twin))):
        assert ">2026-09-15 00:54 WEST</span>" in html
        assert "2026-09-14 23:54<" not in html


def test_a_time_with_no_offset_is_shown_as_written(lisbon):
    assert R.local_time("2026-09-14T23:54:04") == "2026-09-14 23:54"
    assert R.local_time("not a time") == "not a time"[:16]
    assert R.local_time(None) == ""


def test_costs_page_says_the_total_is_a_floor_when_a_model_has_no_price(tmp_path, snap):
    """An API row with no cited price is excluded from the total. The page must say so,
    the same way a project page already does — a silent total is a wrong number."""
    holed = json.loads(json.dumps(snap))
    window = next(iter(holed["api_spend"]["windows"]))
    project = next(iter(holed["api_spend"]["windows"][window]))
    model = next(iter(holed["api_spend"]["windows"][window][project]))
    holed["api_spend"]["windows"][window][project][model]["usd"] = None
    P.render(holed, tmp_path)
    html = (tmp_path / "costs.html").read_text(encoding="utf-8")
    assert "is a floor" in html and R.e(model) in html


def test_money_priced_from_tokens_gets_its_own_tile_and_never_joins_the_api_total(tmp_path,
                                                                                  snap):
    """Phoenix prices LLM-kind spans only, so tokens on a chain or tool span are real
    money it will never bill for. The page reports that figure APART: adding it to the
    measured API total would turn a billed number into an estimate, silently."""
    plain = json.loads(json.dumps(snap))
    P.render(plain, tmp_path / "before")
    before = (tmp_path / "before" / "costs.html").read_text(encoding="utf-8")
    assert "priced from tokens" not in before  # no tile when there is nothing to say

    loaded = json.loads(json.dumps(snap))
    window = next(iter(loaded["api_spend"]["windows"]))
    project = next(iter(loaded["api_spend"]["windows"][window]))
    model = next(iter(loaded["api_spend"]["windows"][window][project]))
    loaded["api_spend"]["windows"][window][project][model]["usd_from_tokens"] = 1234.5
    P.render(loaded, tmp_path / "after")
    after = (tmp_path / "after" / "costs.html").read_text(encoding="utf-8")
    # 1234.5 prints as $1.2k (amounts of 1000+ get the "k" form) — see test_money_*
    # in this file for the formatting rule itself.
    assert "priced from tokens" in after and "$1.2k" in after
    assert "lead-3" in after

    api_tile = lambda h: h.split('real money, billed by the provider')[0][-400:]  # noqa: E731
    assert api_tile(after) == api_tile(before), "the measured API total moved"


def test_a_model_priced_from_tokens_is_not_left_reading_as_simply_unpriced():
    """The floor note names the overlap with the computed tile, or it contradicts it.

    The costs page listed `gemini-3.5-flash-lite` under 'no cited price' while the
    tile beside it priced that exact model from its tokens.
    """
    models = {"gemini-3.5-flash-lite": {"sub": 0.0, "api": 0.0, "from_tokens": 12.08,
                                        "unpriced": True},
              "glm-5.3": {"sub": 0.0, "api": 0.0, "from_tokens": 0.0, "unpriced": True}}
    note = R.floor_note(models)
    assert "2 models here have no cited price" in note
    assert "1 of them has a figure priced from tokens, shown apart." in note
    assert "have a figure" not in note


def test_the_costs_page_note_carries_the_computed_overlap_through_to_the_reader(snap):
    """Testing floor_note alone missed this: the page rebuilt the dict and dropped
    `from_tokens`, so the rendered note still read as a flat contradiction."""
    window = next(iter(snap["api_spend"]["windows"]))
    project = next(iter(snap["api_spend"]["windows"][window]))
    model = next(iter(snap["api_spend"]["windows"][window][project]))
    snap["api_spend"]["windows"][window][project][model].update(
        {"usd": None, "usd_from_tokens": 12.08})
    html = P.costs_panel(snap, window, R.SUB_API)
    assert "no cited price" in html
    assert "priced from tokens, shown apart." in html


def test_the_api_tile_never_prints_a_confident_zero_for_repos_it_cannot_see(snap):
    """A repo with no telemetry contributes 0.0, and 0.0 renders as $0.00 — the same
    glyph as a repo that genuinely spent nothing. On 2026-09-17 the page showed
    "API $0.00 — real money, billed by the provider" for a fleet of seven repos
    while measuring one, and the operator was spending real money through a router
    none of them reported to."""
    snap["api_spend"]["coverage"] = [
        {"repo": "alpha", "state": "covered", "flagged": False, "why": ""},
        {"repo": "beta", "state": "uncovered", "flagged": True,
         "why": "no Phoenix is configured for it"},
        {"repo": "gamma", "state": "uncovered", "flagged": True,
         "why": "no Phoenix is configured for it"}]
    html = P.costs_panel(snap, next(iter(snap["api_spend"]["windows"])), R.SUB_API)
    assert "1 of 3 repos, the rest report nothing" in html
    assert "The API figure covers 1 of 3 repos" in html
    assert "beta (no Phoenix is configured for it)" in html
    assert "gamma (no Phoenix is configured for it)" in html


def test_a_fleet_with_no_telemetry_at_all_says_not_measured_instead_of_a_number(snap):
    """Zero measured repos is not a $0.00 bill. It is an absence of measurement, and
    the tile has to say which one it is in words."""
    snap["api_spend"]["coverage"] = [
        {"repo": n, "state": "uncovered", "flagged": True,
         "why": "no Phoenix is configured for it"} for n in ("alpha", "beta")]
    html = P.costs_panel(snap, next(iter(snap["api_spend"]["windows"])), R.SUB_API)
    assert "not measured" in html
    assert "so this is not a zero" in html


def test_a_fully_covered_fleet_keeps_the_plain_caption(snap):
    """The warning must stay rare. A fleet whose every repo reports gets no coverage
    clause at all, or the clause becomes furniture the eye stops reading."""
    snap["api_spend"]["coverage"] = [{"repo": "alpha", "state": "covered",
                                      "flagged": False, "why": ""}]
    html = P.costs_panel(snap, next(iter(snap["api_spend"]["windows"])), R.SUB_API)
    assert "real money, billed by the provider<" in html or "provider</div>" in html
    assert "of 1 repos" not in html and "The API figure covers" not in html


# ------------------------------------------------------------ MONEY-01 (s04)

def test_money_formats_thousands_with_one_decimal_and_a_k():
    """shell.money(): the mockup shows $26.5k, not $26464 or $26,464.00 — a reader
    scans digits, not commas, past four of them. Below 1000 the old rule stands."""
    assert R.money(999.99) == "$1000"       # below 1000: today's rule, unchanged
    assert R.money(1000) == "$1.0k"         # the boundary itself gets the k form
    assert R.money(26464) == "$26.5k"       # the mockup's own worked example
    assert R.money(0) == "$0.00"
    assert R.money(None) == "—"


def test_the_two_money_tiles_are_never_summed(site, snap):
    """The owner rule: subscription value and real API money are two numbers, never
    one. Both headline labels must appear, and neither headline figure may equal
    the two totals added together."""
    html = (site / "costs.html").read_text(encoding="utf-8")
    assert "Real money spent" in html
    assert "Subscription usage, at API prices" in html
    data = R.spend(snap, "30d")
    sub = sum(m["sub"] for v in data.values() for m in v.values())
    api = sum(m["api"] for v in data.values() for m in v.values())
    assert R.money(sub) in html and R.money(api) in html
    combined = R.money(sub + api)
    if combined not in (R.money(sub), R.money(api)):   # only a meaningful check
        assert ('<div class="big">%s</div>' % R.e(combined)) not in html


def test_no_page_ever_prints_a_repos_sub_plus_api_total(site, snap):
    """The owner rule extends past the Money page's fleet-wide headline (s07): no
    per-repo figure, on the project page or the Money page's charts, may equal
    that repo's subscription value added to its API spend. beacon-recall carries
    both a non-zero subscription and API figure in this fixture, so it is the one
    that actually exercises the check."""
    data = R.spend(snap, "30d")
    by_repo = R.fleet(snap)
    costs_html = (site / "costs.html").read_text(encoding="utf-8")
    checked_one = False
    for repo, models in data.items():
        sub = sum(m["sub"] for m in models.values())
        api = sum(m["api"] for m in models.values())
        if sub <= 0 or api <= 0:
            continue
        combined = R.money(sub + api)
        if combined in (R.money(sub), R.money(api)):
            continue   # rounding collapses the check for this repo — skip it
        checked_one = True
        page_html = (site / by_repo[repo]["page"]).read_text(encoding="utf-8")
        assert combined not in page_html, (
            "%s prints %s (sub+api) for %s" % (by_repo[repo]["page"], combined, repo))
        assert combined not in costs_html, (
            "costs.html prints %s (sub+api) for %s" % (combined, repo))
    assert checked_one, "fixture must carry a repo with non-zero sub AND api for this test to mean anything"


def test_the_unpriced_note_is_not_said_a_third_time(site):
    """floor_note() already names the model and says the total is a floor, once per
    window panel. The old bottom-of-page sentence said the same fact again in
    different words — removed, so it cannot drift out of sync with the panels."""
    html = (site / "costs.html").read_text(encoding="utf-8")
    assert "No cited price for" not in html
    assert "usage shows as $0 above" not in html


def test_a_cached_phoenix_host_shows_its_age_in_days_not_a_timestamp(site, snap):
    """A host serving stale data says how stale in words a reader does not have to
    do arithmetic on — never the raw checked_at timestamp."""
    hosts = snap["api_spend"].get("hosts") or []
    cached = [h for h in hosts if h.get("status") == "cached"]
    assert cached, "fixture must carry a cached host for this test to mean anything"
    html = (site / "costs.html").read_text(encoding="utf-8")
    for h in cached:
        days = P.host_age_days(h["checked_at"], snap["generated_at"])
        assert '<span class="pill calm">data is %d days old</span>' % days in html
        assert R.local_time(h["checked_at"]) not in html.split("Phoenix hosts", 1)[1]
