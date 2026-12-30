"""states.mjs on a planted page and a clean page. Skips, loudly, only when the launcher confirms no Chromium;
stage or dependency failures fail."""
import functools
import http.server
import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
FIX = SCRIPTS / "fixtures"
NO_BROWSER = "no Chrome or Chromium could start"


@pytest.fixture(scope="session")
def env(tmp_path_factory):
    # private UI_CRAFT_HOME, outside every repository; created per session, not at import
    return {**os.environ, "UI_CRAFT_HOME": str(tmp_path_factory.mktemp("ui-craft-home"))}


@pytest.fixture(scope="session")
def stage(env):
    r = subprocess.run(["bash", str(SCRIPTS / "stage.sh")], env=env, capture_output=True, text=True, timeout=600)
    if r.returncode:
        pytest.fail("stage work copy could not be built: " + r.stderr.strip()[-300:])
    return r.stdout.strip().splitlines()[-1]


def run(stage, env, page, extra_env=None, extra=()):
    return subprocess.run(["node", str(SCRIPTS / "states.mjs"), str(page), *extra], cwd=stage,
                          env={**env, **(extra_env or {})}, capture_output=True, text=True, timeout=180)


@pytest.fixture(scope="session")
def plant(stage, env):
    r = run(stage, env, FIX / "states-plant.html")
    if r.returncode == 2 and NO_BROWSER in r.stderr:  # only a confirmed missing browser skips
        print("SKIP: no browser:", r.stderr.strip())
        pytest.skip("no Chromium: " + r.stderr.strip())
    return r


def test_plant_reports_every_fault(plant):
    assert plant.returncode == 1, plant.stderr
    f = json.loads(plant.stdout)["findings"]
    pairs = {(x["kind"], x["selector"]) for x in f}
    # both #missing links are reported, though a timer flips a class and a counter in the background
    assert {("dead-link", "a#dead"), ("dead-link", "a#dead2")} <= pairs
    assert ("text-under-element", "p#covered") in pairs  # veil has pointer-events:none !important
    assert ("text-under-element", "h2#sub") in pairs
    assert ("dead-link", "a#canceled") in pairs  # preventDefault: URL unchanged is not a redirect
    assert ("text-under-element", "p#stacked") in pairs  # transparent layer above an opaque cover
    assert ("text-under-element", "p#pseud") in pairs  # opaque ::before that ignores the pointer
    assert ("text-under-element", "p#bord") in pairs  # cover that is all opaque border
    assert {x["coveredBy"] for x in f if x["selector"] == "p#stacked"} == {"div#cover2"}
    assert {x["coveredBy"] for x in f if x["selector"] == "p#covered"} == {"div#veil"}
    assert {x["coveredBy"] for x in f if x["selector"] == "h2#sub"} == {"div#disc"}


def test_allow_page_is_clean(stage, env, plant):
    # also holds a clock, an ellipsis title, an overflow:auto box, a .sr-only label, a transparent click
    # layer, and stretched-link cards (one btn-styled)
    r = run(stage, env, FIX / "states-allow.html")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["findings"] == [] and d["checked"]["points"] > 0 and d["checked"]["links"] > 0


def test_fragment_navigation_distinguishes_router_from_default(stage, env, plant, tmp_path):
    # "#missing" fails; "#" is valid by the HTML Standard (the allow page holds one below the fold
    # and is clean); "#home", "#/about", "#redir" (fragment redirect) and "#xdoc" (other document)
    # pass only because the page reacts: the same page without its script is dead on all four.
    # the clock keeps ticking in both pages; only the router script is cut
    allow = (FIX / "states-allow.html").read_text()
    norouter = tmp_path / "norouter.html"
    norouter.write_text(allow.split("<!--router-->")[0])
    f = json.loads(run(stage, env, norouter).stdout)["findings"]
    assert {(x["kind"], x["href"]) for x in f} == {("dead-link", h) for h in ("#home", "#/about", "#redir", "#xdoc", "#open-menu")}
    missing = {x["href"] for x in json.loads(plant.stdout)["findings"] if x["kind"] == "dead-link"}
    assert missing == {"#missing", "#gone2"}
    assert json.loads(run(stage, env, FIX / "states-allow.html").stdout)["findings"] == []


def test_link_to_current_route_is_alive(stage, env, plant, tmp_path):
    # a router loaded on "#/": the Home link points at where the page already is, so no change is expected
    p = tmp_path / "active.html"
    p.write_text('<!doctype html><a id="home" href="#/">Home</a><a id="gone" href="#nope">Gone</a><p>x</p>'
                 '<script>if(!location.hash)location.hash="#/"</script>')
    f = json.loads(run(stage, env, p).stdout)["findings"]
    assert {(x["kind"], x["selector"]) for x in f} == {("dead-link", "a#gone")}


def test_bare_hash_click_scrolls_to_top(stage, env, plant):
    # a real click on href="#" from a scrolled position: the browser itself returns to the top
    js = """
import { chromium } from 'playwright-core'
let b
for (const t of [{ channel: 'chrome' }, {}]) { try { b = await chromium.launch(t); break } catch {} }
const p = await b.newPage({ viewport: { width: 1366, height: 900 } })
await p.goto(process.argv[1])
await p.evaluate(() => document.getElementById('l-bare2').scrollIntoView())
const before = await p.evaluate(() => scrollY)
await p.click('#l-bare2')
await p.waitForTimeout(300)
console.log(JSON.stringify({ before, after: await p.evaluate(() => scrollY) }))
await b.close()
"""
    page = (FIX / "states-allow.html").as_uri()
    r = subprocess.run(["node", "--input-type=module", "-e", js, page], cwd=stage, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["before"] > 0 and d["after"] == 0


def test_dead_link_found_on_page_without_visible_text(stage, env, plant, tmp_path):
    p = tmp_path / "bare.html"
    p.write_text('<!doctype html><a id="x" href="#gone"></a><a id="y" href="#"></a>')
    r = run(stage, env, p)
    assert r.returncode == 1, r.stdout + r.stderr
    assert {(x["kind"], x["selector"]) for x in json.loads(r.stdout)["findings"]} == {("dead-link", "a#x")}


def test_exit_2_on_bad_init(stage, env, tmp_path):
    page = FIX / "states-allow.html"
    for extra in (["--init", str(tmp_path / "missing.js")], ["--init"], ["--widths"]):
        r = run(stage, env, page, extra=extra)
        assert r.returncode == 2 and "not checked" in r.stderr and r.stdout == "", extra
    # a seed that exists but throws must not fall through to findings for the unseeded page
    r = run(stage, env, FIX / "states-plant.html", extra=["--init", str(FIX / "states-seed-bad.js")])
    assert r.returncode == 2 and "seed" in r.stderr and r.stdout == "", r.stdout + r.stderr


def test_exit_2_when_nothing_checked(stage, env):
    r = run(stage, env, FIX / "states-allow.html", extra_env={"CHROME_PATH": "/nonexistent/chrome"})
    assert r.returncode == 2 and "not checked" in r.stderr and r.stdout == ""
    assert run(stage, env, FIX / "nope.html").returncode == 2


def test_exit_2_on_http_error(stage, env, plant, tmp_path):
    (tmp_path / "ok.html").write_text("<p>hello</p>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}/"
        r = run(stage, env, base + "missing.html")
        assert r.returncode == 2 and "HTTP 404" in r.stderr and r.stdout == ""
        assert run(stage, env, base + "ok.html").returncode == 0
    finally:
        srv.shutdown()


def test_shoot_names_a_word_that_breaks_in_the_middle(plant, stage, env, tmp_path):
    # plant is only here for its skip when no browser can start
    page = tmp_path / "words.html"
    page.write_text("<!doctype html><h1>Words</h1>"
                    "<p style='width:6ch;font:16px monospace;overflow-wrap:anywhere'>Corrections</p>"
                    "<p style='width:12ch;font:16px monospace;overflow-wrap:anywhere'>skills/repo/scripts/replay.py</p>"
                    "<p style='width:12ch;font:16px monospace'>Several words that wrap</p>")
    r = subprocess.run(["node", str(SCRIPTS / "shoot.mjs"), "--stage", stage, str(page), "--out", str(tmp_path / "out"), "--widths", "1366"],
                       env=env, capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr
    assert "SPLIT WORDS Corrections" in r.stdout
    assert json.loads((tmp_path / "out" / "shots.json").read_text())[0]["split"] == ["Corrections"]
