"""What stands behind a question, an answer that the owner gives in the tab itself, and what the tab of a job does."""
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_server  # noqa: E402
import context  # noqa: E402
from questions import waiting  # noqa: E402
from test_start_tab import NOW, Desk, command, desk  # noqa: E402, F401 - `desk` is a fixture
from test_today import LETTERED, lines, said, stamp, view  # noqa: E402, F401 - `view` is a fixture

CONTEXT = "scripts/run_board/context.py"
REPORT = "The review of the last commit found two faults, and both are repaired now. " * 8


def typed(at, words):
    return {"type": "user", "timestamp": stamp(at), "sessionId": "asks", "origin": {"kind": "human"}, "message": {"content": words}}


def write(page, *recs):
    with (page.home / ".claude" / "projects" / "p" / "asks.jsonl").open("ab") as f:
        f.write(lines(*recs))


def health(page):
    return next(c for c in page.state()["cards"] if c["tab"] == "Health plan")


# --- what stands behind a question ---------------------------------------------------

@pytest.mark.planted(CONTEXT, "if len(t) >= REPORT and (at, t) not in parts]", "if False]")
def test_a_question_brings_the_whole_message_and_what_led_to_it():
    recs = [typed(10, "Please look at the health plan."), said(20, REPORT), said(30, "I run the tests now."), typed(40, "continue"), said(50, LETTERED), said(60, "Later words.")]
    data = lines(*recs)
    got = context.story({"asks": data, "data": data}, 50, LETTERED)
    assert [(p["at"], p["text"]) for p in got["parts"]] == [(50, LETTERED)]
    assert [(m["at"], m["who"]) for m in got["led"]] == [(10, "typed"), (20, "tab")]           # no short step, no "continue", nothing from after it
    assert got["led"][1]["text"] == REPORT.strip()


@pytest.mark.planted(CONTEXT, "    parts += [m for m in said[-1:] if m not in parts]\n", "")
def test_a_reminder_that_points_to_an_older_card_stands_beside_that_card():
    data = lines(said(10, LETTERED), said(20, "The tests ran again.\n\nNeeds you: I1 or I2."))
    assert [p["at"] for p in context.story({"asks": data}, 20, LETTERED)["parts"]] == [10, 20]


@pytest.mark.planted(CONTEXT, "return text if len(text) <= MOST else", "return text if True else")
def test_a_very_long_message_is_cut_and_says_so():
    assert context.short("word " * 3000).endswith("(The rest stands in the tab.)") and context.short(REPORT) == REPORT


@pytest.mark.planted(CONTEXT, '("What it checked", "check")', '("What it checked", "no")')
def test_a_followup_says_what_it_found_what_it_checked_and_where_it_comes_from():
    got = context.followup_story({"result": "3 of 5 are old.", "check": "Count the old rows.", "created": "2026-12-06", "repo": "/x/example-project/", "waits_for": "the nightly run"})
    assert [(p["head"], p["text"]) for p in got["parts"]] == [("What the check found", "3 of 5 are old."), ("What it checked", "Count the old rows."),
                                                              ("Where it comes from", "Booked on 6 December.\nIt waited for: the nightly run\nRepository: example-project.")]
    assert context.followup_story({"created": "soon"})["parts"] == []


@pytest.mark.planted("scripts/run_board/today.py", '"contexts": self.contexts, "cards"', '"contexts": {}, "cards"')
def test_the_page_gets_the_background_of_each_card(view):  # noqa: F811
    state = view.state()
    assert state["cards"] and {c["context"] for c in state["cards"]} <= set(state["contexts"])
    assert state["contexts"][health(view)["context"]]["parts"][0]["text"] == LETTERED


# --- an answer in the tab itself -----------------------------------------------------

@pytest.mark.planted(CONTEXT, "    return bool(letter) and bool(starts or", "    return bool(letter) and bool(False and")
@pytest.mark.parametrize("words, letter", [
    ("B1, but can we improve this?", "B"),
    ("Why did it get worse?\n\nA1, B3", "A"),
    ("Why did it get worse?\n\nA1, B3", "B"),
    ("A3: Opus. B1 when it is done", "B"),
    ("ok, take A1", "A"),
])
def test_an_answer_with_a_condition_or_a_question_is_an_answer(words, letter):
    assert context.picks_one(words, letter) is True


@pytest.mark.planted(CONTEXT, "    return bool(letter) and bool(starts or", "    return bool(letter) or bool(starts or")
@pytest.mark.parametrize("words, letter", [
    ("A1?", "A"),
    ("A1 or A2, what is better?", "A"),
    ("What does B1 cost?", "B"),
    ("B1, but can we improve this?", "A"),
])
def test_a_question_about_an_option_is_no_answer(words, letter):
    assert context.picks_one(words, letter) is False


@pytest.mark.planted(CONTEXT, "return spoken(words, letter) != words", "return True")
@pytest.mark.parametrize("words", ["Look at this.\n<pasted_content id=\"7\">A1</pasted_content>", "<pasted_content id=\"7\">A1 is what I recommend, because it is fast.</pasted_content>"])
def test_a_pasted_text_that_starts_with_an_option_is_no_answer(words):
    assert context.picks_one(words, "A") is False


@pytest.mark.planted(CONTEXT, "return spoken(words, letter) != words", "return False")
def test_a_pasted_text_of_codes_only_is_an_answer():
    assert context.picks_one("<pasted_content id=\"7\">A1, B2</pasted_content>", "A") is True


@pytest.mark.planted(CONTEXT, 'found.append({**c, "wrote": one, "closed": True})', "pass")
def test_an_answer_in_the_tab_moves_the_question_to_the_answered_ones(view):  # noqa: F811
    card = health(view)
    assert card["wrote"] is None
    write(view, typed(time.time(), "I1"))
    assert view.news() is True
    view.read()
    after = health(view)
    assert after["id"] == card["id"] and after["closed"] and after["wrote"]["text"] == "I1" and waiting([after]) == 0
    assert "closed" in view.pick({"card": card["id"], "seen": card["seen"], "key": "I1"})
    view.read()
    assert health(view)["closed"]                                     # it stays there, also after the next read


@pytest.mark.planted(CONTEXT, "return any(n in reader.lines(path)", "return bool(reader.lines(path)) or any(n in reader.lines(path)")
def test_only_words_about_a_question_make_the_page_read_at_once(view):  # noqa: F811
    assert view.news() is False
    write(view, said(time.time(), "I run the tests now."))
    assert view.news() is False
    write(view, said(time.time(), "Needs you: nothing."))
    assert view.news() is True
    view.read()
    assert view.news() is False
    view.ledger.write_text("[]", encoding="utf-8")
    assert view.news() is True


@pytest.mark.planted("scripts/run_board/board_server.py", "            if self.today.news():\n                return 0\n", "")
def test_the_server_reads_the_tabs_at_once_after_an_answer(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(board_server.time, "sleep", slept.append)
    monkeypatch.setattr(board_server, "TODAY_S", 0.05)
    board: Any = SimpleNamespace(due=lambda: True, today=SimpleNamespace(news=lambda: len(slept) == 2))
    assert board_server.Board.rest(board) == 0 and len(slept) == 2
    board.due = lambda: False                                         # nobody looks: no watch on the tabs
    assert board_server.Board.rest(board) == 0.5 and len(slept) == 2


# --- the tab of a job ----------------------------------------------------------------

@pytest.mark.planted("scripts/run_board/start_tab.py", "if job in held and held[job][0] in tabs else said", "if False else said")
def test_a_job_shows_what_its_tab_does(desk):  # noqa: F811
    job = desk.job()
    assert desk.click() is None
    assert desk.starts.state({"jobs": []})["starts"][job]["soon"] is True              # the page cannot read the new tab yet
    desk.opens(command("plan-execute", "search-plan"), name="Runs it", session="n")
    desk.starts.look()
    row = {"name": "Runs it", "session": "n", "does": "works", "now": "I read the plan.", "said_at": NOW}
    shown = desk.starts.state({"jobs": [], "tabs": [row]})["starts"][job]
    assert shown["off"] and shown["tab"] == {**row, "since": NOW}
    assert "tab" not in desk.starts.state({"jobs": [], "tabs": []})["starts"][job]


@pytest.mark.planted("scripts/run_board/today.py", 'if c["id"] == body.get("card")), body)', 'if c["id"] == body.get("card")), {})')
def test_the_button_at_a_job_shows_its_tab(view):  # noqa: F811
    shown: list[str] = []
    view.show = lambda tab: shown.append(tab["session"])
    assert view.visit({"session": "asks"}) is None and shown == ["asks"]
    assert view.visit({"session": "gone"}) == "This tab is closed." and view.visit({}) == "This tab is closed."
