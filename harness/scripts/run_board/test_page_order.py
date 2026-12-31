"""The Today page: the order of its parts, one row for a job, and a half-written answer that survives a new drawing."""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "fleet")]
import _chrome_harness as chrome_harness  # noqa: E402
import questions  # noqa: E402

CHROME = chrome_harness.find_chrome()
NOW = 1798500000.0                                   # a fixed time; the page only compares these with each other


def card(number, tab, **more):
    return {"id": "card%d" % number, "title": "Question number %d?" % number, "why": ["The <b>check</b> is not back yet."], "steps": [], "pick": "A1", "idle": "", "text": "",
            "options": [{"key": "A1", "text": "Yes", "detail": "", "risk": None}, {"key": "A2", "text": "No", "detail": "", "risk": None}], "tab": tab, "session": "s-%s" % tab,
            "asked": NOW - number, "source": "tab", "request": "Please look at the plan of the page and tell me what stands in the way of it.", "seen": "x", "sent": None, "wrote": None, **more}


def state(cards, jobs=(), directions=()):
    tabs = [{"name": name, "session": "s-" + name, "does": "you", "for": None, "status": "idle", "changed": NOW, "now": "Its own words", "said_at": NOW}
            for name in sorted({c["tab"] for c in cards if c["tab"]})]
    return {"cards": cards, "waiting": len(cards), "plans": [], "directions": list(directions), "tabs": tabs, "jobs": list(jobs), "starts": {}, "repairs": [], "coordinator": None,
            "read_at": NOW, "now": NOW, "server": "one", "problem": None,
            "boss": {"mode": "off", "live": True, "orca": True, "until": None, "looked_at": None, "busy": False, "waits": False, "why": None, "talk": [], "problem": None}}


def job(number, **more):
    return {"id": "job%d" % number, "kind": "other", "title": "Job number %d" % number, "text": "", "since": NOW - number * 86400, "cannot": None, **more}


def build(folder, facts, before=""):
    """The real page in one file, which reads `facts` in place of the server."""
    html = (HERE / "today.html").read_text(encoding="utf-8")
    css = "".join((HERE / name).read_text(encoding="utf-8") for name in ("board.css", "today.css", "viewer.css"))
    css = css.replace("url(/fonts/", "url(%s/" % (HERE.parent / "fleet" / "assets" / "fonts").as_uri())
    stub = before + "window.fetch=function(){return Promise.resolve({ok:true,json:function(){return Promise.resolve(%s);}});};" % json.dumps(facts).replace("</", "<\\/")
    html = (html.replace('<link rel="stylesheet" href="/board.css">', "<style>%s</style>" % css)
            .replace('<link rel="stylesheet" href="/today.css">', "")
            .replace('<link rel="stylesheet" href="/viewer.css">', ""))
    html = (html.replace('<script src="/message.js"></script>', "<script>%s</script>" % (HERE / "message.js").read_text(encoding="utf-8"))
            .replace('<script src="/viewer.js"></script>', "<script>%s</script>" % (HERE / "viewer.js").read_text(encoding="utf-8"))
            .replace('<script src="/today.js"></script>', "<script>%s</script><script>%s</script>" % (stub, (HERE / "today.js").read_text(encoding="utf-8"))))
    page = folder / "today-fixture.html"
    page.write_text(html, encoding="utf-8")
    return page


def ask_page(tmp_path, facts, body, before=""):
    return json.loads(chrome_harness.interact(CHROME, tmp_path, build(tmp_path, facts, before), body, width=1280))


def test_a_pasted_answer_is_the_newest_request():
    older = "The first request of this tab, which is long enough to count."
    pasted = '<pasted_content id="7">The second request, dictated by the owner and also long enough.</pasted_content>'
    said = [(NOW, "s", "", older, ""), (NOW + 1, "s", "", pasted, "")]
    assert questions.request(said) == "The second request, dictated by the owner and also long enough."


@pytest.mark.planted("scripts/run_board/today.html", '<section class="boss" id="boss"', '<i id="asks"></i><section class="boss" id="boss"')
def test_the_coordinator_stands_on_top_followed_by_questions_and_sections():
    """Owner order: coordinator status & controls sit at the top, then headline, COS brief, questions, tabs, plans, jobs, folded history."""
    html = (HERE / "today.html").read_text(encoding="utf-8")
    ids = ["boss", "headline", "jobline", "cos-part", "index", "asks", "tabs-part", "plans-part", "jobs-part", "past-part", "repairs-part", "directions-part"]
    places = [html.index('id="%s"' % name) for name in ids]
    assert places == sorted(places)


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
@pytest.mark.planted("scripts/run_board/today.js", "return keys.filter(", "return keys || keys.filter(")
def test_one_tab_stands_together_and_a_job_has_a_button_and_no_fields(tmp_path):
    cards = [card(1, "one"), card(2, "two"), card(3, "one"), card(4, None, session="", options=[], pick=None, request=None, job="job9", cannot=None)]
    same = {"at": NOW, "text": "Do it", "message": "Do it", "why": "", "reason": "", "word": "Sent", "card": None}
    got = ask_page(tmp_path, state(cards, [job(1), job(2, cannot="No folder.")], [{**same, "to": "a"}, {**same, "to": "b"}]), """
      var all = function (q) { return Array.from(d.querySelectorAll(q)); };
      return JSON.stringify({ titles: all("#asks .ask h2").map(function (n) { return n.textContent; }), index: all("#index li").length,
        bold: all("#asks b b").length + all("#asks .why b").length, fields: all("#ccard4 input").length, buttons: all("#ccard4 .go").length,
        jobs: all("#jobs .go").length, why: d.querySelector("#jobs li:last-child .result").textContent, orders: all("#directions li").length,
        above: all("#tabs li")[0].textContent, line: d.getElementById("jobline").textContent });""")
    assert got["titles"] == ["Question number 1?", "Question number 3?", "Question number 2?", "Question number 4?"]
    assert got["index"] == 4 and got["bold"] == 0 and got["fields"] == 0 and got["buttons"] == 1
    assert got["jobs"] == 1 and got["why"] == "No folder." and got["orders"] == 1
    assert "questions above" in got["above"] or "question above" in got["above"]
    assert got["line"].startswith("2\u00a0jobs wait for an agent, the oldest since ")


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
@pytest.mark.planted("scripts/run_board/today.js", "note.value = kept.note;", "")
def test_a_half_written_answer_comes_back_only_for_the_same_asking(tmp_path):
    kept = json.dumps(json.dumps({"note": "half of my", "on": ["A2"]}))
    before = "sessionStorage.clear();sessionStorage.setItem('answer:card1:'+%r, %s);sessionStorage.setItem('answer:card2:1', %s);" % (int(NOW - 1), kept, kept)
    got = ask_page(tmp_path, state([card(1, "one", asked=int(NOW - 1)), card(2, "two")]), """
      return JSON.stringify(["card1", "card2"].map(function (id) {
        var box = d.getElementById("c" + id); return [box.querySelector(".send input").value, box.querySelector("input:checked").value]; }));""", before)
    assert got == [["half of my", "A2"], ["", "A1"]]


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
@pytest.mark.planted("scripts/run_board/today.js", "...(card.box ? [] : [ownWords(card)])", "")
def test_the_owner_can_send_only_his_own_words(tmp_path):
    """No option fitted, and the field alone could not be sent."""
    got = ask_page(tmp_path, state([card(1, "one", pick=None), card(2, "two", box=True), card(3, "three")]), """
      var box = d.getElementById("ccard1"), own = box.querySelector("input[value=own]"), note = box.querySelector(".send input"), send = box.querySelector(".send button"), seen = [], posts = [];
      function look() { seen.push([send.textContent, send.disabled]); }
      function type(words) { note.value = words; note.dispatchEvent(new w.Event("input", { bubbles: true })); look(); }
      look(); own.click(); look(); type("  "); type("Wait for the audit.");
      w.fetch = function (path, what) { posts.push([path, JSON.parse(what.body)]); return new Promise(function () {}); };
      send.click();
      return JSON.stringify({ seen: seen, posts: posts, inBox: d.querySelectorAll("#ccard2 input[value=own]").length, picked: d.querySelector("#ccard3 input:checked").value });""")
    assert got["seen"] == [["Send …", True], ["Send my words", True], ["Send my words", True], ["Send my words", False]]
    (path, body), = got["posts"]
    assert path == "/pick" and (body["key"], body["note"], body["confirmed"]) == ("own", "Wait for the audit.", False)
    assert got["inBox"] == 0 and got["picked"] == "A1"


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
@pytest.mark.planted("scripts/run_board/today.js", 'b.waits ? state.now', 'false ? state.now')
@pytest.mark.parametrize("age, says", [(60, "It has your order and checks first that no agent wrote it."), (4000, "still waits for its answer.")])
def test_the_page_says_that_an_order_waits_also_while_the_coordinator_works(tmp_path, age, says):
    facts = state([card(1, "one")])
    facts["boss"].update(mode="on", until=NOW + 3600, busy=True, waits=True, looked_at=NOW - 10, talk=[{"who": "You", "at": NOW - age, "text": "Look at the disk."}])
    assert says in ask_page(tmp_path, facts, """return JSON.stringify(d.getElementById("boss-state").textContent);""")


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
@pytest.mark.planted("scripts/run_board/today.css", "position:sticky;bottom:0", "position:static")
def test_on_a_phone_the_first_send_button_is_on_the_first_screen(tmp_path):
    options = [{"key": "A%d" % n, "text": "Keep the old page and add the new part below the questions", "detail": "It takes one more day and nothing of today's page is lost.",
                "risk": None} for n in (1, 2, 3)]
    cards = [card(n, "one", title="Should the page show the questions of this tab first, number %d?" % n, options=options, pick="A1",
                  idle="The tab waits and no work is done on the page.") for n in range(1, 6)]
    body = """
      return JSON.stringify([[320, 568], [375, 667], [390, 844]].map(function (size) {
        f.style.width = size[0] + "px"; f.style.height = size[1] + "px"; w.scrollTo(0, 0);
        var q = d.querySelector("#asks .ask h2"), r = q.getBoundingClientRect(), b = d.querySelector("#asks .ask .send button").getBoundingClientRect();
        var open = [r.top + 3, r.bottom - 3].every(function (y) { return q.contains(d.elementFromPoint(r.left + 20, y)); });
        return [w.innerHeight, open, b.top > 0 && b.bottom <= w.innerHeight]; }));"""
    got = json.loads(chrome_harness.interact(CHROME, tmp_path, build(tmp_path, state(cards, [job(1)])), body, width=390))
    assert got == [[568, True, True], [667, True, True], [844, True, True]]


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
@pytest.mark.planted("scripts/run_board/today.js", "kept.on[names.indexOf(r.name)]", "kept.on[0]")
def test_a_draft_of_a_later_step_stays_on_that_step(tmp_path):
    steps = [{"text": "First", "risk": None}, {"text": "Second", "risk": None}]
    got = ask_page(tmp_path, state([card(1, "one", asked=int(NOW - 1), steps=steps, options=[], pick=None)]), """
      return JSON.stringify(Array.from(d.querySelectorAll("#ccard1 input:checked")).map(function (r) { return [r.name, r.value]; }));""",
                   "sessionStorage.clear();"
                   "sessionStorage.setItem('answer:card1:%d', JSON.stringify({note: '', on: ['do', 'skip']}));" % int(NOW - 1))
    assert got == [["card1-0", "do"], ["card1-1", "skip"]]
