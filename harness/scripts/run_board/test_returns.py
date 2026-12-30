"""A step that does not say why it needs the owner goes back to its tab once. No test starts the real Claude or Orca."""
import json
import time

import pytest
import returns
# ruff: noqa: F811 — the fixtures are imported by name
from test_coordinator import Page, answer, co, desk, live, sent  # noqa: F401
from test_today import lines, said, stamp, view  # noqa: F401

ASKED = 1_800_000_000.0                 # a fixed time: the check compares it with the time in the transcript


def card(number, *steps, session="Disk", **more):
    return {"id": number, "tab": session, "session": session, "title": "To do", "why": [], "options": [], "pick": None, "asked": ASKED,
            "steps": [{"text": s, "risk": None} for s in steps], **more}


def names(desk, *pairs):
    def gives(prompt):
        desk.prompts.append(prompt)
        return {**answer(), "returns": [{"card": c, "step": s} for c, s in pairs]}, 0.05, ""
    desk.gives = gives


def writes(home, session, *recs):
    """More lines at the end of the transcript of a tab."""
    folder = home / ".claude" / "projects" / "p"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / (session + ".jsonl")).open("ab") as f:
        f.write(lines(*recs))


def asks(at=ASKED, step="Run the tests."):
    return said(at, "1. %s\n\nNeeds you: step 1 above." % step)


def owner(at, text):
    return {"type": "user", "timestamp": stamp(at), "sessionId": "Disk", "origin": {"kind": "human"}, "message": {"content": text}}


def start(desk, *cards):
    for session in {c["session"] for c in cards}:
        writes(desk.today.home, session, asks())
    desk.today.facts["cards"] = list(cards)
    assert desk.click({"do": "start"}) is None
    desk.tick()


def test_one_return_and_no_second_one_also_with_new_words_and_after_a_restart(live):
    names(live, ("c1", 1))
    start(live, card("c1", "Run the tests."))
    (to, body), = sent(live)
    assert to == "term_1" and returns.ASK in body and "Run the tests." in body
    assert "card c1 of the tab Disk" in live.prompts[0] and live.directions()[0]["card"] == "c1" and live.directions()[0]["keys"] == []
    live.tick()
    assert len(live.prompts) == 1                                   # the same card starts no run
    live.today.facts["cards"] = [card("c2", "Run all the tests again.")]
    names(live, ("c2", 1))
    live.tick()
    assert len(sent(live)) == 1 and len(live.prompts) == 1          # new words have a new number, and the tab still gets nothing
    page = Page(live.today.home)
    page.facts["cards"] = live.today.facts["cards"]
    again = co.Coordinator(page, live.path, ask=live.ask, orca=live.orca, pressed=lambda clicks: [False] * len(clicks))
    assert returns.waiting(again, True) == []                       # the record is in the ledger
    live.today.picks.write_text(json.dumps({"id": "p", "ts": time.time() + 1, "session": "Disk", "card": "c1", "key": "steps", "delivered": True}) + "\n")
    assert [c["id"] for c in returns.waiting(again, True)] == ["c2"]                 # the owner answered a card of that tab


def test_an_answer_or_a_closed_tab_while_the_run_thinks_stops_the_return(live):
    def gives(prompt):
        live.today.facts["cards"] = [card("c1", "Run the tests.", sent={"key": "steps"}), card("c2", "Read the log.", session="Release")]
        live.today.open = [t for t in live.today.open if t["session"] != "Release"]
        return {**answer(), "returns": [{"card": "c1", "step": 1}, {"card": "c2", "step": 1}]}, 0.05, ""
    live.gives = gives
    start(live, card("c1", "Run the tests."), card("c2", "Read the log.", session="Release"))
    assert sent(live) == [] and live.of("direction") == [] and live.of("run")[0]["ok"]


@pytest.mark.planted("scripts/run_board/returns.py", "[ASK, *", '["Do this step yourself.", *')
@pytest.mark.parametrize("words", ["Read the log.", "Run all the tests again.", "Click Confirm.", "Delete the file.", pytest.param("Run the tests. " * 200, id="long")])
def test_no_return_tells_a_tab_to_do_the_step(words):
    one = card("x", "Count the files.", words)
    (_, body), = returns.orders({"returns": [{"card": "x", "step": s} for s in (1, 2, 9)]}, [one], [one])
    assert body.split("\n")[0] == returns.ASK and body.index("Count the files.") < body.index(words[:14]) and len(body) <= co.MAX_MESSAGE


def test_the_run_reads_each_card_whole(live):
    long = card("c1", "Run the tests. " * 40 + "END-OF-STEP", why=["A long reason. " * 100 + "END-OF-REASON"])
    names(live)
    start(live, long)
    assert "END-OF-STEP" in live.prompts[0] and "END-OF-REASON" in live.prompts[0] and "card-c1" in live.of("run")[0]["events"]


def test_a_card_that_does_not_fit_whole_is_not_reviewed(live):
    names(live, ("big", 1), ("c1", 1))
    start(live, card("big", "Run.", why=["x" * returns.WHOLE], session="Release"), card("c1", "Run the tests."))
    assert "card big" not in live.prompts[0] and "card-big" not in live.of("run")[0]["events"]
    assert [d["card"] for d in live.of("direction")] == ["c1"]
    live.tick()
    assert len(live.prompts) == 1                                   # and it starts no run


def test_an_answer_while_the_first_return_goes_out_stops_the_second(live):
    both = card("c1", "Run the tests."), card("c2", "Read the log.", session="Release")
    takes = live.takes

    def answers(*args):
        if args[0] == "orchestration":
            live.today.facts["cards"] = [both[0], {**both[1], "sent": {"key": "steps"}}]
        return takes(*args)
    live.takes = answers
    names(live, ("c1", 1), ("c2", 1))
    start(live, *both)
    assert [to for to, _ in sent(live)] == ["term_1"] and [d["card"] for d in live.of("direction")] == ["c1"]


def during_the_lookup(desk, *recs, reads=None):
    """The tab `Disk` gets these lines while the coordinator looks up its address. `reads`: the page has read its tabs again too, and shows this card."""
    takes = desk.takes

    def looks_up(*args):
        if args[0] == "worktree":
            writes(desk.today.home, "Disk", *recs)
            desk.today.facts["cards"] = [reads] if reads else desk.today.facts["cards"]
        return takes(*args)
    desk.takes = looks_up


@pytest.mark.planted("scripts/run_board/coordinator.py", " or not returns.still_asks(self.today.home, card)", "")
@pytest.mark.parametrize("words", ["yes, done", "No, stop", "I do not like this step"])
def test_an_answer_in_the_tab_during_the_lookup_of_its_address_stops_the_return(live, words):
    """The page did not read the tab again: its facts still show the question."""
    names(live, ("c1", 1))
    during_the_lookup(live, owner(ASKED + 60, words))
    start(live, card("c1", "Run the tests."))
    assert sent(live) == [] and live.of("direction") == [] and live.of("run")[0]["ok"]


@pytest.mark.planted("scripts/run_board/returns.py", ' and asked[0] == card["asked"]', "")
@pytest.mark.parametrize("again", [False, True])
def test_the_same_step_asked_again_after_a_no_is_another_question(live, again):
    """The new card has the id of the old one: only the time of the question tells them apart. `again`: the page read the new one already."""
    one = card("c1", "Run the tests.")
    names(live, ("c1", 1))
    during_the_lookup(live, owner(ASKED + 60, "No, stop"), asks(ASKED + 120), reads={**one, "asked": ASKED + 120} if again else None)
    start(live, one)
    assert sent(live) == [] and live.of("direction") == []


def test_the_words_of_the_agent_during_the_lookup_stop_nothing(live):
    names(live, ("c1", 1))
    during_the_lookup(live, said(ASKED + 60, "The build runs."), owner(ASKED + 90, "status"))
    start(live, card("c1", "Run the tests."))
    assert len(sent(live)) == 1


@pytest.mark.planted("scripts/run_board/returns.py", 'asked[0] == card["asked"] and', "bool(asked) and")
def test_a_real_card_of_the_page_holds_until_its_tab_gets_an_answer(view):
    def newest():
        view.read()
        return next(c for c in view.state()["cards"] if c["steps"])
    writes(view.home, "asks", asks())
    old = newest()
    assert returns.still_asks(view.home, old) and not returns.still_asks(view.home, {**old, "session": "gone"})
    writes(view.home, "asks", owner(ASKED + 60, "No, stop"))
    assert not returns.still_asks(view.home, old)
    writes(view.home, "asks", asks(ASKED + 120))
    new = newest()
    assert new["id"] == old["id"] and not returns.still_asks(view.home, old) and returns.still_asks(view.home, new)


def test_returns_count_in_the_limit_of_orders(live, monkeypatch):
    monkeypatch.setattr(co, "MAX_ORDERS", 1)
    names(live, ("c1", 1), ("c2", 1))
    start(live, card("c1", "Run the tests."), card("c2", "Read the log.", session="Release"))
    assert len(sent(live)) == 1 and "more than 1 orders" in live.of("direction")[-1]["why"]


def test_a_card_with_no_room_in_the_input_starts_a_later_run(live):
    many = [card("c%d" % n, *["x" * 700] * 5, session="Disk" if n < 2 else "Release") for n in range(4)]
    names(live)
    start(live, *many)
    first = set(live.of("run")[0]["events"])
    assert "card-c0" in first and "card-c3" not in first and "card c3 " not in live.prompts[0]
    live.tick()
    assert "card c3 " in live.prompts[1] and "card-c3" in live.of("run")[1]["events"]


def test_a_card_that_the_run_did_not_read_and_the_switch(live, monkeypatch):
    assert returns.orders({"returns": [{"card": "new", "step": 1}]}, [], [card("new", "Run.")]) == []
    monkeypatch.setattr(returns, "ON", False)
    live.today.facts["cards"] = [card("c1", "Run the tests.")]
    assert returns.waiting(live, True) == []


def test_a_card_pushed_out_by_new_parts_starts_a_later_run(live, monkeypatch):
    """When open items, plans and tabs leave less than 9,000 chars for tasks, a pushed-out card starts the next run."""
    monkeypatch.setattr(co, "MAX_INPUT", 18000)
    live.today.facts["plans"] = [{"name": "Plan %d" % n, "plan": "p%d" % n, "shows": "works", "tab": "Disk", "now": "working " * 20} for n in range(12)]
    live.items_records = [{"type": "items", "ts": ASKED, "open": [{"id": i, "kind": "wait", "tab": "Disk", "ends_by": "Release", "what": "Wait item %d " % i + "w" * 120,
                           "until": "Release finishes " + "u" * 60, "at": "", "sessions": {}, "ts": ASKED, "source": "run-0"} for i in range(1, 20)],
                           "close": [], "update": [], "reopen": [], "refused": [], "count": 19}]
    live.items, live.has_items = co.open_items.fold(live.items_records)[0], True
    both = [card("c0", *["s" * 500] * 4, session="Disk"), card("c1", *["t" * 500] * 4, session="Release")]
    names(live)
    start(live, *both)
    first = set(live.of("run")[0]["events"])
    assert "card-c0" in first and "card-c1" not in first and "card c1 " not in live.prompts[0]
    live.tick()
    assert "card c1 " in live.prompts[1] and "card-c1" in live.of("run")[1]["events"]
