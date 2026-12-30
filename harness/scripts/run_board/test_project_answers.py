"""The answers of the owner on the Projects page: from the click to the tab that writes them down.
The project is invented, and no test starts the real Orca."""
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_server  # noqa: E402
import project_answers as pa  # noqa: E402
import project_facts as pr  # noqa: E402
import start_tab  # noqa: E402
from questions import seen  # noqa: E402
from test_start_tab import desk, human  # noqa: E402, F401 — `desk` is a fixture

SPEC = """---
endeavour: Bakery
---
## Outcome
Warm bread at seven.

## Requirements
- R1: The oven starts at five

## Open questions
- OQ1: Who opens the door? — owner: owner — blocks: P1
- E01-OQ-2: Which flour? It is all the same to the oven. — owner: owner — blocks: nothing
- OQ3: Does the miller agree? — owner: the miller — blocks: P1

## Plans
- P1: Oven — covers: R1 — status: ready
"""
SCREEN = {"id": "PT1", "kind": "screen", "status": "yes", "question": "Is the clock clear?", "evidence": "docs/spec/clock/", "owner_look": "waiting"}


class Shop:
    """One project in the repository `shop` of the desk, with its page and its answers."""

    def __init__(self, desk):  # noqa: F811
        self.desk, self.tree, self.sent = desk, Path(desk.shop), []
        (self.tree / "docs/spec/clock").mkdir(parents=True)
        (self.tree / "docs/spec/clock/index.html").write_text("<p>12:00", encoding="utf-8")
        (self.tree / "docs/spec/prototypes.json").write_text(json.dumps({"prototypes": [SCREEN]}), encoding="utf-8")
        self.write(SPEC)
        today = desk.page
        today.deliver = lambda rec, tab: self.sent.append((rec["note"], rec["session"])) or True
        self.projects = pr.Projects(today, snapshot=today.snapshot, home=desk.folder, find=lambda: [self.tree], show=lambda cmd, **_: self.sent.append(cmd))
        self.answers = pa.Answers(self.projects, today, desk.starts, wait=9999)

    def write(self, text):
        (self.tree / "SPEC.md").write_text(text, encoding="utf-8")

    def cards(self):
        self.projects.read_at = 0.0
        return {c["number"]: c for c in self.projects.read()["bakery"]["asks"]}

    def answer(self, number, note="", key="own", **more):
        card = self.cards()[number]
        return self.answers.pick(card, {"card": card["id"], "seen": seen(card), "key": key, "note": note, **more})

    def page(self, path="/projects/bakery"):
        self.projects.read_at = 0.0
        return self.projects.page(path)[1]

    def tabs(self, *tabs):
        self.desk.page.open = [{"session": s, "name": s, "cwd": cwd} for s, cwd in tabs]


@pytest.fixture
def shop(desk, monkeypatch):  # noqa: F811 — the fixture
    monkeypatch.setattr(pa, "time", start_tab.time)             # the clock of the desk
    return Shop(desk)


def test_only_the_questions_of_the_owner_and_a_ready_screen_are_items(shop):
    found = shop.cards()
    assert {n: (c["title"], c["now"]) for n, c in found.items()} == {"OQ1": ("Who opens the door?", True), "E01-OQ-2": ("Which flour?", False), "PT1": ("Is the clock clear?", True)}
    assert [c["number"] for c in shop.projects.now()] == ["OQ1", "PT1"]            # Today asks what stops the next plan, and a screen that is ready
    assert "clock" in shop.page() and shop.projects.open({"project": "bakery", "file": found["PT1"]["show"]}) is None and shop.sent[0][1].endswith("clock/index.html")


@pytest.mark.parametrize("words, opens", [("docs/spec/clock/index.html", True), ("17 of 27 lines are usable", False), ("../../other", False), ("/etc", False), ("docs/spec/clock/run.command", False)])
def test_a_look_opens_a_file_of_the_project_and_nothing_else(shop, words, opens):
    (shop.tree / "docs/spec/clock/run.command").write_text("echo", encoding="utf-8")
    (shop.tree / "docs/spec/prototypes.json").write_text(json.dumps({"prototypes": [{**SCREEN, "evidence": words}]}), encoding="utf-8")
    assert (shop.cards()["PT1"]["show"] is not None) is opens and ("Show it" in shop.page()) is opens and (words in shop.page()) is not opens


def test_today_and_its_clicks_wait_for_no_project_file(shop):
    gate, tree = threading.Event(), shop.tree
    shop.projects.find = lambda: [tree] if gate.wait(9) else []
    begin = time.monotonic()
    assert shop.projects.now() == [] and shop.projects.item("a question of a tab") is None and time.monotonic() - begin < 5
    gate.set()
    while not shop.projects.now() and time.monotonic() - begin < 9:
        time.sleep(0.02)
    assert [c["number"] for c in shop.projects.now()] == ["OQ1", "PT1"]


def test_the_record_that_a_session_wrote_wins_over_the_specification_of_its_plan(tmp_path):
    plan = tmp_path / "work/_plans/oven"
    (plan / "_evidence/prototypes").mkdir(parents=True)
    (plan / "spec.json").write_text(json.dumps({"prototypes": [{**SCREEN, "status": "open"}, {**SCREEN, "id": "PT2", "question": "Is it warm?"}]}), encoding="utf-8")
    (plan / "_evidence/prototypes/PT1.json").write_text(json.dumps(SCREEN), encoding="utf-8")
    found = pr.read_prototypes("bakery", tmp_path / "work/SPEC.md", [tmp_path / "work"], [{"name": "oven"}], tmp_path)
    assert [(r["id"], r["status"], Path(r["file"]).name) for r in found] == [("PT1", "yes", "PT1.json"), ("PT2", "yes", "spec.json")]


def test_an_answer_is_kept_at_once_and_the_page_shows_it_until_the_specification_has_it(shop):
    assert "2 questions wait" not in shop.page("/answers") and "3 questions wait for you" in shop.page("/answers")
    assert shop.answer("OQ1", "  Ana, at <six>  ") is None
    (rec,) = [json.loads(line) for line in shop.desk.page.picks.read_text(encoding="utf-8").split("\n") if line]
    assert (rec["note"], rec["key"], rec["project"], rec["number"], rec["repo"], rec["delivered"]) == ("Ana, at <six>", "own", "bakery", "OQ1", shop.desk.shop, False)
    assert "OQ1" in rec["question"] and str(shop.tree / "SPEC.md") in rec["question"]
    page = shop.page()
    assert "Ana, at &lt;six&gt;" in page and page.index("You answered</h2>") > page.index("Waits for you</h2>") and "It is not in the specification yet." in page
    assert "2 questions wait for you" in shop.page("/answers") and "Who opens the door?" not in shop.page("/answers")
    assert "2 things wait for you" in shop.page("/projects") and "1 answer from you is not in the specification yet." in shop.page("/projects")
    shop.write(SPEC.replace("- OQ1: Who opens", "- OQ1: closed by L4. Who opens"))
    assert "Ana" not in shop.page() and "OQ1" not in shop.cards()


@pytest.mark.parametrize("number, body, said", [
    ("OQ1", {"note": "  "}, "Write your answer"), ("OQ1", {"note": "Ana", "seen": "old"}, "words of this question changed"), ("PT1", {"key": "change"}, "Write your answer"),
    ("PT1", {"key": "no such"}, "Write your answer"), ("PT1", {"key": "yes"}, None), ("PT1", {"key": "change", "note": "bigger"}, None)])
def test_an_answer_with_no_words_or_to_other_words_is_refused(shop, number, body, said):
    problem = shop.answer(number, **body)
    assert (problem is None) if said is None else said in problem
    assert shop.desk.page.picks.exists() is (said is None)


def test_the_page_shows_the_choice_and_the_words_and_no_help_text(shop):
    assert shop.answer("PT1", "The hour hand first", "change") is None
    assert "</b> Change it first. The hour hand first</p>" in shop.page()


def test_after_the_change_the_page_asks_for_a_new_look(shop, monkeypatch, capsys):
    monkeypatch.setattr(pr, "Projects", lambda today: shop.projects)
    real = start_tab.ow.picks
    monkeypatch.setattr(pa.ow, "picks", lambda file=shop.desk.page.picks: real(file))
    shop.answer("PT1", "The hour hand first", "change")
    assert "You answered</h2>" in shop.page() and pa.main(["bakery"]) == 0 and "The hour hand first" in capsys.readouterr().out
    (shop.tree / "docs/spec/prototypes.json").write_text(json.dumps({"prototypes": [{**SCREEN, "owner_look": "waiting: The hour hand first"}]}), encoding="utf-8")
    page = shop.page()
    assert "Your last words: The hour hand first</p>" in page and "Agents changed it." in page
    assert "You answered</h2>" not in page and "3 questions wait for you" in shop.page("/answers")
    assert pa.main(["bakery"]) == 0 and "Nothing to do" in capsys.readouterr().out


def test_a_click_on_a_question_of_today_goes_to_today(shop):
    asked, board = [], board_server.Board.__new__(board_server.Board)
    board.projects, board.answers, board.today = shop.projects, shop.answers, SimpleNamespace(pick=lambda body: asked.append(body) or "today")
    card = shop.cards()["OQ1"]
    assert board.pick({"card": "c1"}) == "today" and board.pick({"card": card["id"], "seen": seen(card), "key": "own", "note": "Ana"}) is None and len(asked) == 1


def test_one_tab_starts_for_all_answers_of_a_project(shop):
    shop.answer("OQ1", "Ana")
    shop.answer("E01-OQ-2", "Rye")
    assert not shop.desk.launches and not shop.desk.boss.undelivered()            # the coordinator does not carry them too
    shop.answers.carry("bakery")
    assert shop.desk.orders() == [start_tab.PROJECT % ("bakery", "bakery")] and not shop.answers.left("bakery") and not shop.sent
    assert not [p for p in start_tab.ow.picks(shop.desk.page.picks) if p["key"] == "start"]             # the owner pressed Save, not "Start a tab"


def test_an_open_tab_of_the_project_gets_the_answers_and_no_tab_starts(shop):
    shop.tabs(("s1", shop.desk.shop + "/docs"), ("s2", shop.desk.other))
    shop.answer("OQ1", "Ana")
    shop.answers.carry("bakery")
    assert shop.sent == [("Ana", "s1")] and not shop.desk.launches and not shop.answers.left("bakery")
    shop.answers.carry("bakery")
    assert len(shop.sent) == 1


@pytest.mark.parametrize("had", [False, True])
def test_of_two_tabs_in_the_folder_only_the_one_with_the_order_counts(shop, had):
    shop.tabs(("s1", shop.desk.shop), ("n", shop.desk.shop))
    if had:
        shop.desk.opens(human(start_tab.PROJECT % ("bakery", "bakery")))
    shop.answer("OQ1", "Ana")
    shop.answers.carry("bakery")
    assert shop.sent == [("Ana", "n")] * had and len(shop.desk.launches) == 1 - had


def test_the_tab_that_runs_a_plan_of_the_project_comes_before_a_new_one(shop):
    (shop.tree / "_plans/oven").mkdir(parents=True)
    (shop.tree / "_plans/oven/manifest.json").write_text(json.dumps({"title": "Oven", "sessions": [{"id": "s1"}], "spec_ref": {"path": "SPEC.md", "plan": "P1"}}), encoding="utf-8")
    shop.tabs(("s1", "/else"), ("s2", "/else"))
    shop.desk.page.facts["plans"] = [{"plan": "oven", "tab": "s2", "repo": "shop"}]
    shop.answer("OQ1", "Ana")
    shop.answers.carry("bakery")
    assert shop.sent == [("Ana", "s2")]


def test_an_answer_that_no_tab_took_waits_on_today_and_is_tried_again(shop):
    shop.tabs(("s1", shop.desk.shop))
    shop.desk.page.deliver = lambda rec, tab: False
    shop.answer("OQ1", "Ana")
    shop.answers.carry("bakery")
    assert [j["title"] for j in shop.answers.left("bakery")] == ["Your answer about “Who opens the door?” waits for an agent"] and shop.answers.timers["bakery"].interval == pa.AGAIN_S


def test_the_tab_reads_each_answer_that_the_specification_does_not_have(shop, monkeypatch, capsys):
    monkeypatch.setattr(pa.ow, "PICKS", shop.desk.page.picks)
    monkeypatch.setattr(pa.ow.picks, "__defaults__", (shop.desk.page.picks,))
    monkeypatch.setattr(pr, "Projects", lambda today: shop.projects)
    shop.answer("OQ1", "Ben")
    shop.desk.now += 1
    shop.answer("OQ1", "Ana")
    shop.write(SPEC.replace("Who opens the door?", "Who opens the back door?"))
    shop.projects.read_at = 0.0
    assert pa.main(["bakery"]) == 0
    said = capsys.readouterr().out
    assert "Ana" in said and "Ben" not in said and "owner_word.py \"pick " in said and "changed after this answer" in said and "1 answers" not in said
    shop.write(SPEC.replace("- OQ1: Who", "- OQ1: closed by L4. Who"))
    shop.projects.read_at = 0.0
    assert pa.main(["bakery"]) == 0 and "Nothing to do" in capsys.readouterr().out
    assert pa.main(["no-such"]) == 1


def test_a_name_that_is_no_plain_word_goes_into_no_order():
    with pytest.raises(start_tab.Refused):
        start_tab.order({"id": "x", "kind": "answer", "project": "a; rm -rf b", "cannot": None})


def test_nothing_to_answer_says_so(shop):
    shop.write(SPEC.replace("owner: owner", "owner: the baker"))
    (shop.tree / "docs/spec/prototypes.json").unlink()
    assert "No question waits for you" in shop.page("/answers") and "/answers" not in shop.page("/projects")
