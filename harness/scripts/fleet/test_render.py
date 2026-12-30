"""Gate for the First Mate renderer.

Renders the frozen fixture, checks its pages, then drives headless
Chrome at 400 px and 1280 px in both themes: it measures the real layout width
and saves the screenshots this session's evidence contract names.

Chrome is a prerequisite, not an option — without it there are no PNGs, so a
missing binary FAILS here rather than skipping.

  scripts/pytest-m scripts/fleet/test_render.py -q
  FLEET_SHOTS=<dir> scripts/pytest-m scripts/fleet/test_render.py -q
"""
import json
import os
import re
import shlex
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "assets"))

import render  # noqa: E402
import render_pages  # noqa: E402
import shell  # noqa: E402
from _chrome_harness import (find_chrome, interact, measure,  # noqa: E402
                             screenshot)

FIXTURE = HERE / "fixtures" / "snapshot.realistic.json"
# Unset: the test saves under its own tmp folder. A repo-relative default left an
# ignored `_evidence/` in every worktree a gate ran in (a land teardown refuses on
# that), and one shared temp folder made two runs at once lose each other's files.
SHOTS = os.environ.get("FLEET_SHOTS")
KINDS = ("post_session", "verifier_park", "pre_dispatch", "halt", "land_ack")
PAGES = ("index.html", "costs.html",
         "project/beacon-recall.html",
         "project/harness-lab.html")   # the one carrying the unpriced-model note


# ------------------------------------------------------------------ fixtures

@pytest.fixture(scope="session")
def snap():
    return render.load(FIXTURE)


@pytest.fixture(scope="session")
def site(tmp_path_factory, snap):
    out = tmp_path_factory.mktemp("site")
    render.write(out, "index.html", render.index_page(snap))
    render_pages.render(snap, out)
    return out


def _make_executable_launcher(base_dir, *parts):
    launcher = base_dir.joinpath(*parts)
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


@pytest.fixture(scope="session")
def site_with_plan_board(tmp_path_factory, snap):
    root = tmp_path_factory.mktemp("plan board checkout with spaces")
    launcher = _make_executable_launcher(
        root,
        "very long nested gearbox checkout directory with spaces",
        "scripts",
        "plan-board",
    )
    out = tmp_path_factory.mktemp("site-plan-board")
    prev = shell.PLAN_BOARD_LAUNCHER
    shell.PLAN_BOARD_LAUNCHER = launcher
    try:
        render.write(out, "index.html", render.index_page(snap))
        render_pages.render(snap, out)
    finally:
        shell.PLAN_BOARD_LAUNCHER = prev
    return out, launcher


@pytest.fixture(scope="session")
def chrome():
    found = find_chrome()
    if found:
        return found
    pytest.fail("No Chrome binary found. The screenshot evidence cannot be "
                "produced without one, so this gate fails rather than skips.")


# ---------------------------------------------------------------- page checks

def test_fixture_has_all_five_kinds(snap):
    kinds = {d["kind"] for d in snap["decisions"]}
    assert kinds == set(KINDS), "fixture kinds %s" % sorted(kinds)


def test_the_decisions_page_is_gone_and_the_menu_links_to_run_board(snap, tmp_path):
    (tmp_path / "decisions.html").write_text("an older render", encoding="utf-8")
    render_pages.render(snap, tmp_path)
    assert not (tmp_path / "decisions.html").exists()
    for page in ("costs.html", "project/beacon-recall.html"):
        html = (tmp_path / page).read_text(encoding="utf-8")
        assert '<a href="/">Today</a><a href="/money"' in html     # the same bar on every page


def test_no_token_or_port_is_baked_into_a_page(site, snap):
    for d in snap["decisions"]:
        assert all(o["command"] is None for o in d["options"] if not o["mutates"])
    html = (site / "followups.html").read_text(encoding="utf-8")    # the index quotes alert addresses
    # no token or port is baked into the file; Run Board adds its token when it serves the page
    assert 'name="board-token"' not in html.split("<script", 1)[0]
    assert "localhost:" not in html
    assert "127.0.0.1" not in html                                      # the top bar names no host


def test_pages_are_self_contained(site):
    # Fonts are embedded as base64 data URIs (LOOK-01) — a long random-looking
    # blob can spell "cdn" by pure chance, so it is stripped before the CDN
    # check runs; the check itself still catches a real external reference.
    data_uri = re.compile(r"base64,[A-Za-z0-9+/=]+")
    for path in sorted(site.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        assert "<link" not in text and "src=\"http" not in text
        head = data_uri.sub("", text.split("<body")[0])
        assert "cdn" not in head.lower()


LAND_HEAD = "Gates re-run on the merged tree"


def _alert(text, cmd, plan, severity="act", repo="r"):
    return {"source": "plans", "severity": severity, "text": text,
            "fix_command": cmd, "repo": repo, "plan": plan}


def test_grouped_alerts_keep_their_fix_commands():
    """Grouping is the common case; it must not swallow the command."""
    same = [_alert("%s: do the thing" % p, "fix --all", p) for p in ("p1", "p2", "p3")]
    html = render.alert_group(render.alert_family(same[0]), same)
    assert html.count("<code>fix --all</code>") == 1
    assert "different fix commands" not in html

    differ = [_alert("%s: do the thing" % p, "fix %s" % p, p)
              for p in ("p1", "p2", "p3")]
    html = render.alert_group(render.alert_family(differ[0]), differ)
    assert "3 different fix commands" in html
    for p in ("p1", "p2", "p3"):
        assert "<code>fix %s</code>" % p in html

    none = [_alert("%s: do the thing" % p, None, p) for p in ("p1", "p2")]
    html = render.alert_group(render.alert_family(none[0]), none)
    assert "<code>" not in html and "different fix commands" not in html


def test_a_group_where_only_some_plans_have_a_command_says_which():
    """One plan's command shown once for the group is a command applied to a plan
    it was never meant for. A missing command is a value, not a row to skip."""
    rows = [_alert("p1: do the thing", "fix p1", "p1"),
            _alert("p2: do the thing", None, "p2")]
    html = render.alert_group(render.alert_family(rows[0]), rows)
    assert "<pre><code>fix p1</code></pre>" not in html.split("<details")[0], \
        "one plan's command was shown as the group's fix"
    assert "1 of these 2 plans has a fix command and 1 has none" in html
    assert "no command" in html and "<code>fix p1</code>" in html


def test_a_group_with_no_commands_at_all_says_so():
    rows = [_alert("%s: do the thing" % p, None, p) for p in ("p1", "p2", "p3")]
    html = render.alert_group(render.alert_family(rows[0]), rows)
    assert "No fix command is recorded for these 3 plans." in html
    assert "<code>" not in html


def test_a_group_spanning_projects_never_names_just_one():
    rows = [_alert("%s: do the thing" % p, "fix %s" % p, p, repo=r)
            for p, r in (("p1", "alpha"), ("p2", "beta"), ("p3", "gamma"))]
    html = render.alert_group(render.alert_family(rows[0]), rows, True)
    meta = html.split('<p class="alert-meta">', 1)[1].split("</p>", 1)[0]
    assert "3 projects" in meta, meta
    assert "alpha" not in meta, "the first project stood in for all three"
    for repo in ("alpha", "beta", "gamma"):
        assert repo in html, "the details table lost %s" % repo


def test_unpriced_models_make_a_total_a_floor_and_name_no_leader(site, snap):
    """harness-lab runs two Codex models with no cited price: its $ figure is a
    floor, so the page must not crown a leader out of the priced remainder."""
    models = render.spend(snap, "30d")["harness-lab"]
    assert render.unpriced_models(models) == ["gpt-5.6-luna", "gpt-5.6-terra"]
    assert render.top_model(models) is None
    for name in ("index.html", "project/harness-lab.html"):
        html = (site / name).read_text(encoding="utf-8")
        assert "no cited price" in html, name
    priced = {"m1": {"sub": 3.0, "api": 0.0, "unpriced": False},
              "m2": {"sub": 1.0, "api": 0.0, "unpriced": False}}
    assert render.top_model(priced) == "m1"
    tied = {"m1": {"sub": 1.0, "api": 0.0, "unpriced": False},
            "m2": {"sub": 1.0, "api": 0.0, "unpriced": False}}
    assert render.top_model(tied) is None, "a tie named a leader"
    assert render.top_model({}) is None
    assert render.top_model({"m1": {"sub": 0.0, "api": 0.0,
                                    "unpriced": False}}) is None


def test_rows_naming_an_unlisted_project_are_counted_not_dropped(snap):
    """fleet() can place them nowhere, so the page has to say they exist."""
    odd = json.loads(json.dumps(snap))
    stray = json.loads(json.dumps(odd["plans"][0]))
    stray["repo"] = "a-project-not-in-this-snapshot"
    odd["plans"].append(stray)
    assert len(render.orphans(odd)["plans"]) == 1
    assert "name a project this snapshot does not list" in render.index_page(odd)
    assert render.orphans(snap)["plans"] == [] and render.orphans(snap)["alerts"] == []
    assert "name a project this snapshot does not list" not in render.index_page(snap)


def test_collector_failure_banner(snap, tmp_path):
    broken = json.loads(json.dumps(snap))
    broken["decisions"] = []
    broken["collector_failures"] = ["collect_plans:beacon-recall"]
    html = render.index_page(broken)
    assert "Collector failed" in html
    assert "Nothing needs you" not in html


# ------------------------------------------------------- collapsed landing page

def _closed_details_blocks(html):
    """Every <details> block's inner HTML — none of ours carry `open`, so a
    marker found in here is folded shut on load."""
    return re.findall(r"<details[^>]*>(.*?)</details>", html, re.DOTALL)


def test_collector_failure_banner_is_never_folded(snap):
    broken = json.loads(json.dumps(snap))
    broken["collector_failures"] = ["collect_plans:beacon-recall"]
    html = render.index_page(broken)
    assert not any("Collector failed" in block
                   for block in _closed_details_blocks(html))


def _without_folds(html):
    """The page as it reads on load: every <details> block removed, innermost first."""
    fold = re.compile(r"<details[^>]*>(?:(?!<details).)*?</details>", re.DOTALL)
    while True:
        shorter = fold.sub("", html)
        if shorter == html:
            return html
        html = shorter


def test_warn_and_info_alerts_fold_behind_one_summary(snap):
    html = render.index_page(snap)
    warn_n = sum(1 for a in snap["alerts"] if a["severity"] == "warn")
    info_n = sum(1 for a in snap["alerts"] if a["severity"] == "info")
    warn_text = next(a["text"] for a in snap["alerts"] if a["severity"] == "warn")
    blocks = _closed_details_blocks(html)
    assert any(render.e(warn_text) in block for block in blocks)
    assert "%d warn" % warn_n in html and "%d info" % info_n in html


def test_project_pages_list_no_alert_that_needs_the_owner(site, snap):
    mine = [a for a in snap["alerts"] if a.get("repo") and a["severity"] not in ("warn", "info")]
    assert mine
    for a in mine:
        for page in (site / "project").glob("*.html"):
            assert render.e(a["text"]) not in page.read_text(encoding="utf-8"), page.name


def test_long_alert_message_scrolls_in_place(snap):
    """A long act alert renders inside a scrollable .alert-msg with tabindex;
    a short one does not — nothing is hidden, it just scrolls in its own box."""
    from alerts import LONG_MESSAGE, alert_group

    long_family = ("act", "src", "x" * (LONG_MESSAGE + 1))
    short_family = ("act", "src", "short message")
    row = [{"severity": "act", "source": "src", "text": long_family[2],
           "plan": "p1", "repo": "r1"}]
    long_html = alert_group(long_family, row)
    short_html = alert_group(short_family, [dict(row[0], text=short_family[2])])
    assert re.search(r'<span class="alert-msg"[^>]*tabindex="0"[^>]*>%s</span>'
                      % re.escape(long_family[2]), long_html)
    assert '<span class="alert-msg">%s</span>' % short_family[2] in short_html
    assert "tabindex" not in short_html


# ------------------------------------------------------- browser measurements

@pytest.mark.parametrize("page", PAGES)
@pytest.mark.parametrize("width", [400, 1280])
def test_no_horizontal_overflow(chrome, site, site_with_plan_board,
                                tmp_path_factory, page, width):
    tmp = tmp_path_factory.mktemp("chrome")
    sw, iw, _sh, _bg = measure(chrome, tmp, site / page, width)
    assert iw == width, "viewport was %s, not %s" % (iw, width)
    assert sw <= iw, "%s overflows at %spx: scrollWidth %s > innerWidth %s" % (
        page, width, sw, iw)
    if width == 400:
        pb_site, _launcher = site_with_plan_board
        tmp_pb = tmp_path_factory.mktemp("chrome-pb")
        probe = json.loads(interact(chrome, tmp_pb, pb_site / page, """
          var btn = d.querySelector(".plan-board-copy");
          var r = btn ? btn.getBoundingClientRect() : null;
          return JSON.stringify({
            sw: d.documentElement.scrollWidth,
            iw: w.innerWidth,
            ih: w.innerHeight,
            btn: r ? {left: r.left, right: r.right, top: r.top, bottom: r.bottom,
                      width: r.width, height: r.height} : null
          });
        """, width=400))
        assert probe["iw"] == 400, probe
        assert probe["sw"] <= probe["iw"], "%s overflows with plan-board banner: %s" % (
            page, probe)
        btn = probe["btn"]
        assert btn is not None, "copy button missing on %s" % page
        assert btn["width"] > 0 and btn["height"] > 0, btn
        assert btn["left"] >= 0 and btn["right"] <= probe["iw"], btn
        assert btn["top"] >= 0 and btn["bottom"] <= probe["ih"], btn


def test_screenshots_both_themes(chrome, site, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("chrome-shots")
    shots = Path(SHOTS) if SHOTS else tmp / "shots"
    made, grounds = [], {}
    for width in (400, 1280):
        for theme, dark in (("light", False), ("dark", True)):
            sw, iw, sh, bg = measure(chrome, tmp, site / "index.html", width, dark)
            assert sw <= iw, "index overflows at %spx in %s" % (width, theme)
            grounds[(width, theme)] = bg
            made.append(screenshot(chrome, tmp, site / "index.html", width, dark,
                                   shots / ("index-%d-%s.png" % (width, theme)),
                                   min(sh, 3200)))
    for width in (400, 1280):
        assert grounds[(width, "light")] != grounds[(width, "dark")], \
            "both themes painted the same background at %spx" % width
    for page, name in (("costs.html", "costs"),
                       ("project/beacon-recall.html", "project")):
        _sw, _iw, sh, _bg = measure(chrome, tmp, site / page, 400, True)
        made.append(screenshot(chrome, tmp, site / page, 400, True,
                               shots / ("%s-400-dark.png" % name), min(sh, 3200)))
    for path in made:
        assert path.stat().st_size > 1000, "%s is empty" % path
    print("\n".join(str(p) for p in made))


# ------------------------------------------------- post-session recommendations


# --------------------------------------------------------- plan-board banner

def test_plan_board_banner_requires_launcher(snap, tmp_path, monkeypatch):
    missing = tmp_path / "scripts" / "plan-board"
    monkeypatch.setattr(shell, "PLAN_BOARD_LAUNCHER", missing)
    assert 'class="wrap plan-board-banner"' not in render.index_page(snap)

    missing.parent.mkdir(parents=True, exist_ok=True)
    missing.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    missing.chmod(0o644)
    assert 'class="wrap plan-board-banner"' not in render.index_page(snap)

    missing.chmod(0o755)
    assert 'class="wrap plan-board-banner"' in render.index_page(snap)


def test_plan_board_banner_copy_payload(snap, tmp_path, monkeypatch):
    launcher = _make_executable_launcher(
        tmp_path, "gearbox checkout with spaces", "scripts", "plan-board")
    other_cwd = tmp_path / "unrelated working dir"
    other_cwd.mkdir()
    monkeypatch.setattr(shell, "PLAN_BOARD_LAUNCHER", launcher)
    monkeypatch.chdir(other_cwd)

    expected = "%s serve --open" % shlex.quote(str(launcher.resolve()))
    html = render.index_page(snap)
    banner = html.split('<div class="plan-board-strip">', 1)[1].split(
        "</aside></div>", 1)[0]
    assert 'data-copy="%s"' % render.e(expected) in banner
    assert '<code class="plan-board-cmd">%s</code>' % render.e(expected) in banner
    assert "~/.gearbox-state/plan-board/index.html" in banner
    assert "href=" not in banner and "file://" not in banner
    assert "127.0.0.1" not in banner and "localhost:" not in banner


def test_plan_board_banner_on_every_rendered_page(site_with_plan_board):
    out, launcher = site_with_plan_board
    expected = "%s serve --open" % shlex.quote(str(launcher.resolve()))
    html_files = sorted(out.rglob("*.html"))
    assert len(html_files) >= len(PAGES), html_files
    for path in html_files:
        text = path.read_text(encoding="utf-8")
        assert text.count('class="wrap plan-board-banner"') == 1, path
        banner = text.split('<div class="plan-board-strip">', 1)[1].split(
            "</aside></div>", 1)[0]
        assert 'class="copy plan-board-copy"' in banner, path
        assert 'data-copy="%s"' % render.e(expected) in banner, path
        assert 'aria-live="polite"' in banner, path
        assert "~/.gearbox-state/plan-board/index.html" in banner, path
        assert "href=" not in banner, path
        assert "file://" not in banner, path
        assert "127.0.0.1" not in banner and "localhost:" not in banner, path


def test_plan_board_banner_copy_and_clipboard_failure(
        chrome, site_with_plan_board, tmp_path_factory):
    out, launcher = site_with_plan_board
    expected = "%s serve --open" % shlex.quote(str(launcher.resolve()))
    tmp = tmp_path_factory.mktemp("chrome-pb-copy")
    probe = json.loads(interact(chrome, tmp, out / "index.html", """
      var copied = null;
      var btn = d.querySelector(".plan-board-copy");
      var status = d.querySelector(".plan-board-banner .copy-status");
      var cmd = d.querySelector(".plan-board-cmd");

      Object.defineProperty(w.navigator, "clipboard", {configurable: true, value: {
        writeText: function (t) { copied = t; return {then: function (ok) { ok(); }}; }}});
      btn.click();
      var okText = status.textContent;
      var okErr = status.classList.contains("err");

      Object.defineProperty(w.navigator, "clipboard", {configurable: true, value: {
        writeText: function () {
          return {then: function (_ok, fail) { fail(new w.Error("blocked")); }};
        }}});
      d.execCommand = function () { return false; };
      btn.click();
      return JSON.stringify({
        copied: copied,
        okText: okText,
        okErr: okErr,
        failText: status.textContent,
        failErr: status.classList.contains("err"),
        ariaLive: status.getAttribute("aria-live"),
        cmdText: cmd.textContent,
        userSelect: w.getComputedStyle(cmd).userSelect
      });
    """))
    assert probe["copied"] == expected, probe
    assert probe["okText"] == "Copied command to clipboard.", probe
    assert probe["okErr"] is False, probe
    assert "Could not copy" in probe["failText"], probe
    assert probe["failErr"] is True, probe
    assert probe["ariaLive"] == "polite", probe
    assert probe["cmdText"] == expected, probe
    assert probe["userSelect"] != "none", probe
