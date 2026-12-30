"""The Today page in Chrome: the words of a tab beside its question, the state of a started job, and an answer from the tab."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_page_order import CHROME, NOW, ask_page, card, job, state  # noqa: E402

pytestmark = pytest.mark.skipif(not CHROME, reason="needs Chrome")
PAGE, WORDS = "scripts/run_board/today.js", "scripts/run_board/message.js"
TEXT = """## What I found

It **works** <img src=x onerror="document.title='bad'"> in `a_b`.

1. One
   - deep
2. Two

| Part | Count |
|---|---|
| `a\\|b` | 3 |

See [the pull request](https://github.com/a/b/pull/1), [a file](/Users/x/y.md) and [a trap](javascript:alert(1)).

```
| no | table |
```
"""


def report(text=TEXT, led=()):
    return {"parts": [{"head": "", "at": NOW, "text": text}], "led": list(led)}


# The harness reads the page once, so an answer of the server is there at once and not in a later step of Chrome.
NOW_JS = """function at(v, bad) { return { then: function (ok, no) { var f = bad ? no : ok, r; if (!f) { return this; } try { r = f(v); } catch (e) { return at(e, true); } return r && r.then ? r : at(r); },
  catch: function (no) { return this.then(null, no); } }; }
function server(ok, body) { w.fetch = function () { return at({ ok: ok, status: ok ? 200 : 409, json: function () { return at(body); } }); }; }
"""


def tab(does, **more):
    return {"name": "Health plan", "session": "s-h", "does": does, "for": None, "status": "idle", "changed": NOW, "now": "I read the log.", "said_at": NOW, "since": NOW - 60, **more}


@pytest.mark.planted(WORDS, 'named[2].indexOf("https://") === 0 ?', "true ?")
def test_the_words_of_a_tab_have_their_form_and_never_run(tmp_path):
    led = [{"at": NOW - 60, "who": "typed", "text": "Please look."}, {"at": NOW - 30, "who": "tab", "text": "The first report. " * 30}]
    facts = {**state([card(1, "one", context="k")]), "contexts": {"k": report(led=led)}}
    got = ask_page(tmp_path, facts, """
      var box = d.querySelector(".about .words"), all = function (q) { return Array.from(box.querySelectorAll(q)).map(function (n) { return n.textContent; }); };
      return JSON.stringify({ head: all("h4"), bold: all("strong"), code: all("p code, td code"), first: box.querySelector("ol").children.length, deep: all("ol ul li"), cells: all("td"),
        links: Array.from(box.querySelectorAll("a")).map(function (a) { return a.href; }), pre: all("pre"), images: d.images.length, title: d.title,
        text: box.textContent, led: Array.from(d.querySelectorAll(".led li")).map(function (n) { return [n.className, !!n.querySelector("details")]; }) });""")
    assert (got["head"], got["bold"], got["code"]) == (["What I found"], ["works"], ["a_b", "a|b"])
    assert (got["first"], got["deep"], got["cells"], got["pre"]) == (2, ["deep"], ["a|b", "3"], ["| no | table |"])
    assert got["links"] == ["https://github.com/a/b/pull/1"] and "a file" in got["text"] and "a trap" in got["text"]
    assert got["images"] == 0 and got["title"] != "bad" and "<img src=x" in got["text"]
    assert got["led"] == [["typed", False], ["tab", True]]


def reads(text):
    """What Node says when it gives the page's reader this text (a JavaScript expression)."""
    script = """globalThis.window = {}; globalThis.document = { createTextNode: String, createElement: function () { return { append: function () {} }; } };
      eval(require("fs").readFileSync(process.argv[1], "utf8")); window.message.blocks(%s); console.log("read");""" % text
    try:
        done = subprocess.run([shutil.which("node") or "node", "-e", script, str(Path(__file__).with_name("message.js"))], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        return -1, "too slow"
    return done.returncode, done.stdout


@pytest.mark.planted(WORDS, r"(?:\|\s*(?::?-+:?\s*)?)*$/", r"(\|\s*:?-*:?\s*)*$/")
def test_a_line_with_many_blank_cells_does_not_stop_the_page():
    assert reads('"| a |\\n|-|" + "   |".repeat(2000) + "x"') == (0, "read\n")


@pytest.mark.planted(WORDS, r"\s+(\S.*)$/, RULE", r"\s+(.*?)\s*#*$/, RULE")
def test_a_heading_with_many_signs_does_not_stop_the_page():
    assert reads('"# " + "#".repeat(300000) + "x"') == (0, "read\n")


@pytest.mark.planted(WORDS, "depth < 8 && ", "")
def test_many_quotes_inside_quotes_do_not_stop_the_page():
    assert reads('">".repeat(9000) + " x"') == (0, "read\n")


@pytest.mark.planted(PAGE, "if (last && last.key === key)", "if (false)")
def test_the_questions_of_one_message_share_its_report(tmp_path):
    facts = {**state([card(1, "one", context="k"), card(2, "one", context="k"), card(3, "two", context="m")]), "contexts": {"k": report(), "m": report("Short.")}}
    assert ask_page(tmp_path, facts, """return JSON.stringify(Array.from(d.querySelectorAll("#asks .sheet")).map(function (s) {
      return [s.querySelectorAll(".ask").length, s.querySelectorAll(".about").length, s.querySelectorAll(".visit").length]; }));""") == [[2, 1, 1], [1, 1, 1]]


@pytest.mark.planted(PAGE, "    if (has) { return progress(has); }\n", "")
def test_a_started_job_shows_what_its_tab_does_with_no_click(tmp_path):
    asks = card(1, "h", session="s-h")
    starts = {"job1": {"off": True, "text": "x", "tab": tab("works")}, "job2": {"off": True, "text": "x", "tab": tab("you")}, "job3": {"off": True, "text": "A tab for this job starts now.", "soon": True}}
    got = ask_page(tmp_path, {**state([asks], [job(1), job(2), job(3), job(4)]), "starts": starts}, """
      var row = function (n) { return d.querySelectorAll("#jobs > li")[n]; };
      return JSON.stringify({ open: d.getElementById("jobs-part").open, works: row(0).textContent, link: row(1).querySelector(".progress a").getAttribute("href"), starting: row(2).textContent,
        buttons: d.querySelectorAll("#jobs .go").length, visits: d.querySelectorAll("#jobs .visit").length, line: d.getElementById("jobline").textContent });""")
    assert got["open"] is True and got["link"] == "#ccard1" and got["buttons"] == 1 and got["visits"] == 2
    assert all(w in got["works"] for w in ("Works", "“Health plan”", "I read the log.")) and "starts now" in got["starting"]
    assert got["line"].startswith("1\u00a0job waits for an agent") and got["line"].endswith("2\u00a0more have a tab, 1\u00a0starts.")


@pytest.mark.planted(PAGE, 'button.textContent = "Starting…";', "")
def test_the_click_says_at_once_what_happens_and_a_fault_stands_in_view(tmp_path):
    got = ask_page(tmp_path, state([], [job(1)]), NOW_JS + """
      var row = d.querySelector("#jobs > li"), button = row.querySelector(".go"), seen = [];
      function look() { seen.push([button.textContent, button.disabled, row.querySelector(".result").textContent]); }
      w.fetch = function () { return new Promise(function () {}); };
      button.click(); look();
      button.disabled = false; server(false, { error: "Orca is closed." });
      button.click(); look();
      return JSON.stringify(seen);""")
    assert got[0] == ["Starting…", True, "Orca opens the tab. This takes some seconds."]
    assert got[1] == ["Start a tab for it", False, "No tab started. Orca is closed."]


@pytest.mark.planted(PAGE, "    noticed(next);\n", "")
def test_the_page_says_that_it_knows_the_answer_from_the_tab(tmp_path):
    before = state([card(1, "one")])
    after = json.loads(json.dumps(before))
    after["cards"][0].update(wrote={"ts": NOW, "text": "A1"}, closed=True)
    after["waiting"] = 0
    got = ask_page(tmp_path, before, NOW_JS + """
      server(true, %s);
      d.dispatchEvent(new w.Event("visibilitychange"));             // the owner comes back to the page: it reads at once
      return JSON.stringify([d.getElementById("sentnote").textContent, d.getElementById("headline").textContent, d.querySelectorAll("#asks .ask").length,
        d.getElementById("past").textContent, d.querySelectorAll("#past details").length]);""" % json.dumps(after))
    assert got[0].startswith("You answered “Question number 1?” in its tab ") and got[1:3] == ["Nothing waits for you", 0] and "You wrote: “A1”" in got[3] and got[4] == 0


@pytest.mark.planted(PAGE, 'done: "I did it", skip: "Skip" }[on()[0]]', 'done: "I did it", skip: "Skip" }["do"]')
def test_the_send_button_of_one_step_names_the_choice(tmp_path):
    one = card(1, "one", options=[], pick=None, steps=[{"text": "Plug in the disk.", "risk": None}])
    assert ask_page(tmp_path, state([one]), """
      var send = d.querySelector("#ccard1 .send button"), seen = [send.textContent];
      d.querySelector("#ccard1 input[value=done]").click(); seen.push(send.textContent);
      return JSON.stringify(seen);""") == ["Send “Do it”", "Send “I did it”"]
