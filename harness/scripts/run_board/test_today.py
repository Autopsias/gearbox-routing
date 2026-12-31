"""The Today view: which questions it shows, what a click may answer, and what each plan row says."""
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import today  # noqa: E402
from other_agents import agents, last_said  # noqa: E402

LETTERED = """The tests pass.

**Decision I: do I merge the health plan?**
The review of the last commit is not back yet.
- **I1 (my pick):** yes, when all checks are green.
- **I2. No.** The pull request stays open.
- **If you do nothing:** the Monday run measures the old code.

Next: I wait. Needs you: decision I."""
NUMBERED = """**Decision: what may go to GitHub**
1. **Only the code (recommended).** The documents stay here.
2. **Everything.** This includes the history.

Needs you: 1 or 2."""


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def said(at, text, **more):
    return {"type": "assistant", "timestamp": stamp(at), "message": {"content": [{"type": "text", "text": text}]}, **more}


def lines(*recs):
    return "".join(json.dumps(r) + "\n" for r in recs).encode()


# --- reading a question --------------------------------------------------------------

def test_a_card_with_letters():
    card, = today.cards(LETTERED)
    assert (card["letter"], card["title"], card["pick"]) == ("I", "Do I merge the health plan?", "I1")
    assert card["options"] == [{"key": "I1", "text": "Yes, when all checks are green", "detail": ""},
                               {"key": "I2", "text": "No", "detail": "The pull request stays open."}]
    assert card["why"] == ["The review of the last commit is not back yet."] and card["idle"] == "the Monday run measures the old code."


def test_a_card_with_numbers_and_two_cards_in_one_message():
    card, = today.cards(NUMBERED)
    assert [o["key"] for o in card["options"]] == ["1", "2"] and card["pick"] == "1" and card["title"] == "What may go to GitHub"
    assert [c["letter"] for c in today.cards(LETTERED + "\n" + LETTERED.replace("I", "J"))] == ["I", "J"]
    again, = today.cards(LETTERED.replace("**Decision I: do", "**Still open, decision I:** do").replace("plan?**", "plan?"))
    assert again["title"] == "Do I merge the health plan?"


def test_a_sentence_that_starts_with_the_letter_is_no_title():
    card, = today.cards(LETTERED.replace("The review of the last commit is not back yet.", "I read the log. It is clean."))
    assert card["title"] == "Do I merge the health plan?" and card["why"] == ["I read the log. It is clean."]


def test_a_question_that_stands_only_in_the_needs_you_line_is_the_title():
    text = ("Its writer runs. Did it stop?\n\nNext: I check each test. Needs you: decision D, may I repair the faults in today's code?\n"
            "- **D1. Yes, one small pull request each. My pick: D1.**\n- **D2. Only your-vault**, where a file can be lost.\n- **D3. No.** The faults stay.")
    card, = today.cards(text)
    assert (card["title"], card["pick"], len(card["options"])) == ("May I repair the faults in today's code?", "D1", 3)
    assert card["raw"].startswith("Next: I check") and card["why"] == []
    card, = today.cards(text.replace("code?", "code? It deletes the old branches.\nThe tests ran."))
    assert card["why"] == ["It deletes the old branches.", "The tests ran."] and "deletes" in today.option_risk(card, card["options"][0])


def test_a_card_in_a_table():
    text = ("**Decision A: do you want space back?**\n\n| Option | What it does | Gain | Trade-off |\n|---|---|---|---|\n"
            "| A1 | Trim the `disk` | about 5 GB | Deletes nothing |\n| **A2** | Clear the cache | 10 GB | |\n\nMy pick is A1: it is enough.")
    card, = today.cards(text)
    assert (card["title"], card["pick"]) == ("Do you want space back?", "A1") and card["why"] == []
    assert card["options"] == [{"key": "A1", "text": "Trim the disk", "detail": "Gain: about 5 GB. Trade-off: Deletes nothing."},
                               {"key": "A2", "text": "Clear the cache", "detail": "Gain: 10 GB."}]


def test_such_a_title_needs_no_question_mark():
    text = ("**Waiting for you: decision F, how wide the comparison shall be.** The tests are ready.\n- **F1. Lean, my pick:** 180 runs.\n"
            "- **F2. Wide:** 250 runs.\n\nNeeds you: decision F, how wide the comparison shall be (F1 lean, F2 wide; my pick: F1).")
    card, = today.cards(text)
    assert (card["title"], card["why"], card["pick"]) == ("How wide the comparison shall be", ["The tests are ready."], "F1")
    assert card["options"][0]["text"] == "Lean"
    asks = "Open: decision F, more later.\nOpen: decision F, may I delete the old index?\nOpen: decision F, the short form.\n"
    card, = today.cards(asks + "- **F1:** yes\n- **F2:** no")
    assert card["title"] == "May I delete the old index?" and len(card["why"]) == 1
    assert today.option_risk(card, card["options"][0]) == "It deletes something for good"


@pytest.mark.parametrize("before, title", [
    ("The checks pass.\n\n**Decision: merge the pull request?**\n", "Merge the pull request?"), ("I found one gap. Do I close it?\nIt is small.\n", "I found one gap. Do I close it?"),
    ("The checks pass.\n\nHow to go on:\n", "How to go on")])
def test_a_card_with_options_always_has_a_title(before, title):
    card, = today.cards(before + "- **A1 (my pick): merge it.** I close the plan.\n- **A2: leave it open.**\n\nNeeds you: A1 or A2.")
    assert (card["title"], card["letter"], card["pick"]) == (title, "A", "A1")


@pytest.mark.planted("scripts/run_board/questions.py", '[a for a in asks if a[1].endswith("?")][:1] or ', "")
def test_the_line_that_asks_wins_over_a_heading_with_no_letter():
    card, = today.cards("Open: decision A, may I delete the old index?\n\n**Decision log**\n- **A1:** yes\n- **A2:** no")
    assert card["title"] == "May I delete the old index?" and today.option_risk(card, card["options"][0]) == "It deletes something for good"
    card, = today.cards("**Decision: delete the old index**\nOpen: decision A, may I go on?\n- **A1:** yes\n- **A2:** no")
    assert card["title"] == "May I go on?" and today.option_risk(card, card["options"][0]) == "It deletes something for good"


def test_a_table_with_plain_numbers_is_a_choice_only_under_a_question():
    table = "| Option | What you get | Cost |\n|---|---|---|\n| **1 (my pick)** | One short repair. | One more run. |\n| **2** | You accept both. | No work. |\n"
    card, = today.cards("**Decision: what happens before the release?** Two gaps are open.\n\n" + table + "\nIf you do nothing, nothing is released.\n\nNeeds you: the card above (1 or 2).")
    assert (card["title"], card["pick"], card["idle"]) == ("What happens before the release?", "1", "nothing is released.")
    assert card["options"][0] == {"key": "1", "text": "One short repair", "detail": "Cost: One more run."} and card["options"][1]["key"] == "2"
    assert today.cards("The runs of today:\n\n" + table) == []


def test_options_with_no_bold_are_options():
    text = ("**C. The next upgrade.** Newer versions exist.\n- C1: a session tests it.\n- C2 (short): wait.\n- My pick: C1.\n\n"
            "**D. May the job merge?** It can only open requests.\n- D1: prove the check, then allow it.\n- D2: no.\n\nNeeds you: decisions C and D above.")
    first, second = today.cards(text)
    assert [o["key"] for o in first["options"]] == ["C1", "C2"] and first["pick"] == "C1" and first["title"].startswith("The next upgrade")
    assert (second["title"], second["why"]) == ("May the job merge?", ["It can only open requests"]) and second["options"][1]["text"] == "No"


def test_an_option_in_a_table_keeps_the_name_beside_its_key():
    text = ("**Decision F: how wide shall the comparison be?**\n\n| Option | Runs | Price |\n|---|---|---|\n"
            "| **F1. Lean (my pick)** | about 20 | about $30 |\n| **F2. Wide** | about 40 | about $60 |")
    card, = today.cards(text)
    assert card["pick"] == "F1" and card["options"] == [
        {"key": "F1", "text": "Lean", "detail": "Runs: about 20. Price: about $30."},
        {"key": "F2", "text": "Wide", "detail": "Runs: about 40. Price: about $60."}]


@pytest.mark.parametrize("text", ["1. Open the page.\n2. Press the button.\n\nNeeds you: steps 1 and 2.", "- **A1:** the only option", ""])
def test_a_list_that_is_no_choice_is_no_card(text):
    assert today.cards(text) == []


def test_a_short_question_points_to_the_card_of_an_earlier_message():
    data = lines(said(100, LETTERED), said(200, "The checks are green.\n\nNeeds you: I1 or I2."))
    text, found = today.question_text(data, 200)
    assert text == LETTERED and [c["letter"] for c in found] == ["I"]
    assert today.question_text(data + lines(said(300, "Needs you: the sign-in.")), 300) == ("Needs you: the sign-in.", [])


def test_a_short_form_with_its_options_in_brackets_points_back_too():
    data = lines(said(100, LETTERED), said(200, "One fact is new.\n\nNeeds you: I (1 = merge it, my pick; 2 = wait)."))
    assert [c["letter"] for c in today.question_text(data, 200)[1]] == ["I"]


EXPLAINED = """**Decision A: may the merge check change?** This check runs before each merge. The change has two parts:

1. **It checks more.** It also runs the new-test check.
2. **It gets more time:** 50 minutes at most.

- **A1 (my pick):** yes, merge with this change.
- **A2:** merge without the new-test check.

Needs you: decision A above. "A1" is enough."""


def test_a_numbered_explanation_is_no_second_question_and_no_task():
    card, = today.cards(EXPLAINED)
    assert (card["title"], card["why"][0], card["pick"], [o["key"] for o in card["options"]]) == (
        "May the merge check change?", "This check runs before each merge. The change has two parts", "A1", ["A1", "A2"])
    card, = today.cards("**Decision E: as text?**\n- **E1 (my pick: E1):** yes, today.\n- **E2:** no.\n\nNeeds you: E1 or E2.")
    assert (card["pick"], [o["text"] for o in card["options"]]) == ("E1", ["Yes, today", "No"])
    both = "**Decision J: how do I go on?**\n\n1. **J1: turn it off.** You lose the scan.\n2. **J2: wait.**\n\nNeeds you: J1 or J2."
    assert [[o["key"] for o in c["options"]] for c in today.cards(both)] == [["J1", "J2"]]
    first, second = today.cards(NUMBERED + "\n\n" + EXPLAINED)
    assert (len(first["options"]), second["title"], [o["key"] for o in second["options"]]) == (2, "May the merge check change?", ["A1", "A2"])
    assert today.steps(EXPLAINED, 'decision A above. "A1" is enough.', ["A1", "A2"]) == []


FOLDER = """The plan is closed. What do I do with its work folder?

- **A. Delete it and repair the close step (my pick).** You get 2.1 GB back.
- **B. Delete it only.** It can occur again.
- **C. Keep it.** Nothing changes.

Needs you: A, B or C for the work folder."""


def test_plain_letters_are_options_only_when_the_last_line_says_or():
    card, = today.cards(FOLDER)
    assert (card["title"], card["pick"], [(o["key"], o["text"]) for o in card["options"]]) == ("The plan is closed. What do I do with its work folder?", "A", [
        ("A", "Delete it and repair the close step"), ("B", "Delete it only"), ("C", "Keep it")])
    plain, = today.cards("Which one?\n- A: Run it.\n- B: Skip it.\n\nNeeds you: pick A or B. My pick: B.")
    assert (plain["pick"], [o["text"] for o in plain["options"]]) == ("B", ["Run it", "Skip it"])
    named, = today.cards("I delete the 3 old branches.\n\nMay I go on?\n- A: Yes.\n- B: No.\n\nNeeds you: A or B.")
    assert named["title"] == "May I go on?" and today.option_risk(named, named["options"][0]) == "It deletes something for good"
    assert today.cards(FOLDER.replace("A, B or C", "decisions A, B and C")) == []                  # three decisions: no card may make them one choice


FAULTS = """I did not merge the repair.

**The choice**

| Option | What happens | Trade-off |
|---|---|---|
| **A (my pick)** | One more round repairs the faults. | About 1 hour. |
| B | I merge it as it is. | Fault 4 can stop all imports. |
| C | I leave it out. | The old gap stays. |

Needs you: A, B or C (my pick: A)."""


def test_plain_letters_in_a_table_are_options_too():
    found = today.cards(FAULTS)
    assert [(c["title"], c["why"], c["pick"]) for c in found] == [("The choice", ["I did not merge the repair."], "A")]
    assert found[0]["options"][:2] == [{"key": "A", "text": "One more round repairs the faults", "detail": "Trade-off: About 1 hour."},
                                       {"key": "B", "text": "I merge it as it is", "detail": "Trade-off: Fault 4 can stop all imports."}]
    assert today.cards(FAULTS.replace("A, B or C (my pick: A)", "nothing")) == []                 # a table that asks nothing


def test_a_later_line_with_plain_letters_points_to_the_newest_question_only():
    short = said(200, "The tests run again.\n\nNeeds you: A, B or C for the faults.")
    assert [o["key"] for c in today.question_text(lines(said(100, FAULTS), short), 200)[1] for o in c["options"]] == ["A", "B", "C"]
    assert today.question_text(lines(said(100, FAULTS), said(150, LETTERED), short), 200)[1] == []                    # another question came after it
    assert today.question_text(lines(said(100, FAULTS), said(200, "Two ways.\n\nNeeds you: A or B.")), 200)[1] == []    # not the same options


@pytest.mark.parametrize("asks, title, why", [
    ("Two changes from today. (1) One check first. (2) No repeat. Apply them?", "Two changes from today", ["(1) One check first. (2) No repeat. Apply them?"]),
    ("Which colour", "Which colour", []), ("Merge it?", "Merge it?", [])])
def test_a_box_gets_a_short_title(asks, title, why):
    card, = today.box_cards('question box: {"questions": [{"question": "%s", "options": [{"label": "Yes"}]}]}' % asks)
    assert (card["title"], card["why"]) == (title, why)


def test_the_steps_that_a_question_only_points_to():
    text = "1. A finding.\n\nNeeds you: step 1 below.\n1. Open [the page](https://example.com/a) and **save**.\n2. Write done."
    assert today.steps(text, "step 1 below.") == ["Open the page (https://example.com/a) and save.", "Write done."]
    assert today.steps("1. Answer C1 or C2.\n2. Type `/plan`.", "decision C, then action 2.", ["C1", "C2"]) == ["Type `/plan`."]
    assert today.steps(text, "the name of the project.") == []


@pytest.mark.parametrize("words, warns", [
    ("Remove all 79 files", True), ("Which finished worktrees do I remove?", True), ("Clean up the old folders", True), ("force_delete the branch", True),
    ("It prunes the branches", True), ("[Remove](https://x.example) all old files", True), ("Pay for the bigger plan", True), ("Add it to the allowlist", True),
    ("Publish version 2", True), ("Rotate the key", True), ("No check is removed", False), ("Merge the pull request when the checks are green", False),
    ("Sign in to AWS again", False), ("Change nothing", False),
    ("Read and write, with no delete right", False), ("No, delete it", True), ("No delete right on A, but delete B", True), ("No Delete the old branch.", True)])
def test_what_asks_for_a_second_click(words, warns):
    assert bool(today.risk(words)) is warns


# --- the whole view ------------------------------------------------------------------

@pytest.fixture
def view(tmp_path, monkeypatch):
    """Two open tabs: the coordinator, and one that asks."""
    now = time.time()
    (tmp_path / ".claude" / "sessions").mkdir(parents=True)
    (tmp_path / ".claude" / "projects" / "p").mkdir(parents=True)
    texts = {"boss": [{"type": "user", "timestamp": stamp(now - 900), "sessionId": "boss", "origin": {"kind": "human"}, "message": {"content": today.ow.COORDINATE}},
                      {"type": "assistant", "timestamp": stamp(now - 600), "message": {"content": [
                          {"type": "tool_use", "name": "SendMessage", "input": {"to": "Health plan [ab12]", "message": "Wait for pull request 5.\nReason: order."}}]}},
                      {"type": "user", "timestamp": stamp(now - 500), "message": {"content": [{"type": "text", "text":
                          '<cross-session-message from="uds:/x" from-name="Health plan" from-mode="bypass">\nStarted: I wait.\n</cross-session-message>'}]}},
                      said(now - 400, "**Decision G: may the disk tab clean up?**\n- **G1:** yes\n- **G2:** no\n\n" + LETTERED.replace(
                   "is not back yet.", "is not back yet. The tab \"Health plan\" asks this.").replace("decision I.", "decisions G and I."))],
             "asks": [said(now - 300, LETTERED)]}
    for name, recs in texts.items():
        (tmp_path / ".claude" / "sessions" / (name + ".json")).write_text(json.dumps(
            {"sessionId": name, "name": {"asks": "Health plan"}.get(name, name), "kind": "interactive", "status": "idle", "cwd": "",
             "statusUpdatedAt": (now - 300) * 1000}), encoding="utf-8")
        (tmp_path / ".claude" / "projects" / "p" / (name + ".jsonl")).write_bytes(lines(*recs))
    monkeypatch.setattr(today.ow, "runs", lambda rec: True)
    monkeypatch.setattr(today.cs, "checkouts", lambda roots: [])
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps([
        {"id": "aa11aa", "status": "needs-you", "title": "Old index", "needs_you": "A1 delete the index; A2 keep it; my pick: A2", "closed": stamp(now)},
        {"id": "bb22bb", "status": "open", "title": "Later"}]), encoding="utf-8")
    seen = today.Today(home=tmp_path, picks=tmp_path / "run-board" / "picks.ndjson", ledger=ledger, snapshot=tmp_path / "none.json", deliver=lambda rec, tab: False, agents=lambda: [])
    seen.read()
    return seen


def test_the_view_shows_each_question_once(view):
    state = view.state()
    assert [(c["tab"], c["title"], [bool(o["risk"]) for o in c["options"]]) for c in state["cards"]] == [
        (None, "Old index", [True, False]), ("Health plan", "Do I merge the health plan?", [False, False]), ("boss", "May the disk tab clean up?", [True, False])]
    assert state["coordinator"]["session"] == "boss" and 0 < time.time() - state["coordinator"]["since"] < 86400 and {t["name"]: t["does"] for t in state["tabs"]} == {"boss": "you", "Health plan": "you"} and "raw" not in state["cards"][0]
    assert [(d["to"], d["text"], d["word"]) for d in state["directions"]] == [("Health plan", "Wait for pull request 5.", "Started")]


@pytest.mark.parametrize("words, counts, typed", [
    ("Decision I, I like it, but the old one looks better.", True, True), ("let's look deeper at the failures first", True, True),
    ("Decision B, I like it.", False, False), ("retry", False, False), ("check and eta", False, False), ("/login", False, False),
    ("You have 1 orchestration message. Run `orca orchestration check --terminal term_1`.", False, False)])
def test_the_owners_words_in_the_tab_show_on_its_question(view, words, counts, typed):
    path = view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    path.write_bytes(path.read_bytes() + lines({"type": "user", "timestamp": stamp(time.time() - 100), "origin": {"kind": "human"}, "message": {"content": words}}))
    assert view.check({}) is None
    state = view.state()
    card, = [c for c in state["cards"] if c["tab"] == "Health plan"]
    assert (card["wrote"] or {}).get("text") == (words if counts else None) and card["sent"] is None and card["options"]
    assert (state["cards"][-1] is card) is counts and {t["name"]: t["does"] for t in state["tabs"]} == {"boss": "you", "Health plan": "stopped" if typed else "you"}
    assert bool(card["typed"]) is typed and state["waiting"] == sum(not (c.get("wrote") or c.get("typed")) for c in state["cards"])


def test_an_open_question_stays_when_the_tab_writes_much_after_it(view, monkeypatch):
    monkeypatch.setattr(today.cs, "TAIL", 300)
    path = view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    path.write_bytes(path.read_bytes() + lines(said(time.time() - 100, "I read a long file. " * 50)))
    view.read()
    assert card_of(view, "health plan")["options"]


@pytest.mark.parametrize("message, answered", [
    ("Take I1: merge it.", True), ('The owner answered: I1.\nProof: owner_word.py "pick 1"', True), ("Wait until the owner answers I1 or I2.", False), ("Take B1.", False)])
def test_a_direction_that_names_an_option_answers_the_question(view, message, answered):
    boss = view.home / ".claude" / "projects" / "p" / "boss.jsonl"
    boss.write_bytes(boss.read_bytes() + lines({"type": "assistant", "timestamp": stamp(time.time() - 5), "message": {"content": [
        {"type": "tool_use", "name": "SendMessage", "input": {"to": "Health plan", "message": message}}]}}))
    view.read()
    wrote = card_of(view, "health plan")["wrote"]
    assert (wrote or {}).get("by") == ("coordinator" if answered else None)


def test_the_coordinators_own_question_stays_when_its_message_names_a_tab_later(view):
    boss = view.home / ".claude" / "projects" / "p" / "boss.jsonl"
    boss.write_bytes(boss.read_bytes() + lines(said(time.time() - 50, "**Decision D: how far do I go with the old key?**\n- **D1:** only the copy\n- **D2:** the server too\n\n"
                                                    "The tab \"Health plan\" works.\n\nNeeds you: decision D.")))
    view.read()
    assert "How far do I go with the old key?" in [c["title"] for c in view.state()["cards"]]


SCREEN = ["● Ran 2 commands (ctrl+o to expand)", "  The Mac is busy.", "  s02 is done. Building the reader (s03) now.", "  Waiting for the worker", "  to finish.", "────", ">",
          "  ● [18:50:06] python3 - running", "? for shortcuts"]


def test_a_tab_with_another_agent_says_what_it_does():
    assert last_said(SCREEN) == ("Building the reader (s03) now. Waiting for the worker to finish.", "")
    assert last_said([*SCREEN[:5], "", "⚠ There was a network issue connecting to the server, please try again.", "Error ID: 1", "> internet is back"])[1].startswith("There was a network issue")
    answers = {"ps": {"worktrees": [{"path": "/r", "agents": [
        {"agentType": "claude", "address": "t1"}, {"agentType": "antigravity", "address": "t2", "conversationName": "Plan 3", "state": "working", "mainAgent": {"state": "done"}, "updatedAt": 2000}]}]},
        "read": {"terminal": {"tail": SCREEN}}}
    one, = agents(lambda *args: answers[args[1]])
    assert (one["name"], one["status"], one["cwd"], one["said_at"]) == ("Plan 3", "shell", "/r", 2.0) and one["now"].endswith("to finish.")
    assert agents(lambda *args: None) == []


def test_a_plan_belongs_to_the_agent_that_runs_it_in_its_own_checkout(view, tmp_path, monkeypatch):
    folder = tmp_path / "repo" / "_plans" / "read-and-find"
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"title": "Plan 3", "sessions": [{"id": "s01"}, {"id": "s02"}]}), encoding="utf-8")
    (folder / "run.ndjson").write_text(json.dumps({"ts": stamp(time.time() - 60), "event": "status_changed", "article": "s01", "to": "DONE"}) + "\n", encoding="utf-8")
    asks = view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    asks.write_bytes(asks.read_bytes() + lines(said(time.time() - 10, "read-and-find " * 40)))          # a Claude tab that talks about it
    here = {"cwd": str(tmp_path / "repo"), "status": "shell", "changed": time.time(), "said_at": 1.0}
    view.agents = lambda: [{**here, "session": "t2", "name": "Runs it", "now": "Builds s02.", "data": b"read-and-find s02 " * 9},
                           {**here, "session": "t3", "name": "Wrote it", "now": "Commits.", "data": b"read-and-find " * 9}]
    monkeypatch.setattr(view, "find_plans", lambda tabs: {"read-and-find": folder})
    monkeypatch.setattr(today, "limits_left", lambda folders: {})
    view.read()
    state = view.state()
    assert [(p["tab"], p["now"]) for p in state["plans"]] == [("Runs it", "Builds s02.")]
    assert {t["name"]: t["does"] for t in state["tabs"]} == {"Runs it": "works", "Wrote it": "works", "boss": "you", "Health plan": "you"}
    for text, name in ((b"> /plan-execute file:///repo/_plans/read-and-find/PLAN.html --auto\n", "Runs it"), (b"I read _plans/read-and-find/PLAN.html\n", None)):
        view.agents = lambda text=text: [{**here, "cwd": "/other", "session": "t2", "name": "Runs it", "now": "Builds s02.", "data": text}]          # in a folder of another project
        view.read()
        assert [p["tab"] for p in view.state()["plans"]] == [name]


def test_a_plan_finds_its_tab_in_its_own_record(view, tmp_path, monkeypatch):
    """On 2026-12-29 the typed command had left the screen: the page said that no open tab worked on a plan that ran."""
    def write(name, title, at, **batch):
        folder = tmp_path / "gearbox" / "_plans" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.json").write_text(json.dumps({"title": title, "sessions": [{"id": "s01"}, {"id": "s02"}]}), encoding="utf-8")
        (folder / "run.ndjson").write_text(json.dumps({"ts": stamp(time.time() - 60), "event": "status_changed", "article": "s01", "to": "DONE"}) + "\n", encoding="utf-8")
        (folder / "run_state.json").write_text(json.dumps({"last_batch": {"at": stamp(at), **batch}}), encoding="utf-8")
        plans[name] = folder

    def rows():
        view.read()
        return {p["name"]: (p["tab"], p["shows"], p["now"]) for p in view.state()["plans"]}
    now, plans, aws = time.time(), {}, "The repositories test on AWS"
    tab = {"cwd": "/another-project", "session": "term_b8fc", "name": "Execute AWS repositories test plan", "status": "shell", "changed": now, "said_at": 1.0, "now": "Waiting for s02 to finish.", "data": b"Waiting for s02 to finish.\n"}
    stands = (None, "still", "No open tab works on it")
    monkeypatch.setattr(view, "find_plans", lambda tabs: plans)
    monkeypatch.setattr(today, "limits_left", lambda folders: {})
    view.agents = lambda: [tab]
    write("the-repositories-test-on-aws", aws, now - 50, orchestrator_terminal="term_b8fc", orchestrator_session_id=None)
    assert rows() == {aws: (tab["name"], "works", "Waiting for s02 to finish.")}
    view.agents = lambda: [{**tab, "session": "term_other"}]          # the recorded tab is closed
    assert rows() == {aws: stands}
    view.agents = lambda: [tab]          # it is open, and it runs a later plan now
    write("a-later-plan", "A later plan", now - 40, orchestrator_terminal="term_b8fc")
    assert rows() == {aws: stands, "A later plan": (tab["name"], "works", "Waiting for s02 to finish.")}
    write("a-later-plan", "A later plan", now - 40, orchestrator_terminal="term_closed", orchestrator_session_id="asks")          # a Claude tab
    assert rows()["A later plan"][0] == "Health plan"


def ran(at, command):
    return {"type": "assistant", "timestamp": stamp(at), "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": command}}]}}


def test_a_plan_names_a_tab_only_when_that_tab_runs_it(view, tmp_path, monkeypatch):
    """On 2026-12-29 the page named a tab that only talked about the plan, and the owner searched there."""
    folder = tmp_path / "repo" / "_plans" / "read-and-find"
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"title": "Plan 3", "sessions": [{"id": "s01"}, {"id": "s02"}]}), encoding="utf-8")
    (folder / "run.ndjson").write_text(json.dumps({"ts": stamp(time.time() - 60), "event": "status_changed", "article": "s01", "to": "DONE"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(view, "find_plans", lambda tabs: {"read-and-find": folder})
    monkeypatch.setattr(today, "limits_left", lambda folders: {})
    asks, session = view.home / ".claude" / "projects" / "p" / "asks.jsonl", view.home / ".claude" / "sessions" / "asks.json"
    before, run = asks.read_bytes(), "python3 ~/.claude/skills/plan-execute/scripts/plan_ops.py begin _plans/read-and-find"

    def named(*recs):
        asks.write_bytes(before + lines(*recs))
        view.runs.known.clear()
        view.read()
        return view.state()["plans"][0]["tab"]
    now = time.time()
    assert named(said(now - 10, "read-and-find " * 40), *[ran(now - 9, "cat _plans/read-and-find/PLAN.html")] * 9) is None
    assert view.state()["plans"][0]["now"] == "No open tab works on it"
    assert named(*[ran(now - 9, run)] * 5) == "Health plan" and named(*[ran(now - 2 * today.DAY_S, run)] * 5) is None
    session.write_text(json.dumps({**json.loads(session.read_text(encoding="utf-8")), "cwd": str(tmp_path / "repo" / ".plan-worktrees" / "read-and-find")}), encoding="utf-8")
    assert named() == "Health plan"


def test_what_a_coordinator_tab_settled_stays_settled_when_it_closes(view):
    boss = view.home / ".claude" / "projects" / "p" / "boss.jsonl"
    boss.write_bytes(boss.read_bytes() + lines({"type": "assistant", "timestamp": stamp(time.time() - 100), "message": {"content": [
        {"type": "tool_use", "name": "SendMessage", "input": {"to": "Health plan", "message": "Take I1: merge it."}}]}}))
    (view.home / ".claude" / "sessions" / "boss.json").unlink()
    view.read()
    state = view.state()
    assert state["coordinator"] is None and [d["text"] for d in state["directions"]] == ["Take I1: merge it.", "Wait for pull request 5."]
    assert [c["wrote"]["by"] for c in state["cards"] if c["tab"] == "Health plan"] == ["coordinator"] and len(view.passed) == 2


@pytest.mark.parametrize("said, shows", [
    ("The run goes on. Your answer G1 still applies:\n- no stop", "The run goes on. Your answer G1 still applies …"),
    ("The tab that led this plan run stopped, and the run goes on. Your answer G1 still applies:\n- no stop", "The tab that led this plan run stopped, and the run goes on."),
    ("I found two faults:\n1. a\n2. b", "I found two faults …"), ("The tests run.", "The tests run."),
    ("The first part of this line is long enough to stand on its own: " + "word " * 40, "The first part of this line is long enough to stand on its own …")])
def test_a_line_never_ends_where_it_announces_more(said, shows):
    assert today.sentences(said) == shows


@pytest.mark.parametrize("status, said, does", [
    ("busy", "I wait for the tab “Health plan”.", ("works", None)), ("shell", "The tests run.", ("works", None)),
    ("idle", "Five repairs are ready. I wait for the merge of \"Health plan\".", ("tab", "Health plan")), ("shell", "It waits until Health plan is merged.", ("tab", "Health plan")),
    ("idle", "I no longer wait for “Health plan”.", ("stopped", None)), ("idle", "I wait for the tests.", ("stopped", None)), ("idle", "I wait for the tab “tests”.", ("tab", "tests")),
    ("idle", "All is merged.\n\n**Next: nothing. Needs you: nothing.** Improve: not run.", ("finished", None)), ("idle", "Next: nothing.\nNeeds you: nothing", ("finished", None)),
    ("idle", "Next: nothing new until Monday. Needs you: nothing.", ("stopped", None)), ("idle", "Next: I deploy. Needs you: nothing.", ("stopped", None)),
    ("idle", "Next: nothing. Needs you: nothing.\n\nThen the server failed.", ("stopped", None))])
def test_each_tab_has_one_state(status, said, does):
    assert today.tab_state({"name": "Me", "status": status, "said": said}, ["Me", "tests", "Health plan"]) == does


def test_a_direction_of_the_page_shows_the_answer_of_its_tab_and_settles_the_question(view):
    asks, now = view.home / ".claude" / "projects" / "p" / "asks.jsonl", time.time()
    sent = {"at": now - 200, "to": "Health plan", "text": "Take I1: merge it.", "keys": ["I1"], "word": "Sent", "reply": None}
    view.ordered = lambda: [sent, {**sent, "keys": [], "at": now - 5}, {**sent, "keys": [], "at": now - 100, "word": "Proposed, not sent"}]
    asks.write_bytes(asks.read_bytes() + lines(said(now - 250, "Done: an old one."), said(now - 150, "Started: I merge it."), said(now - 90, "The checks run.")))
    view.read()
    assert [d["word"] for d in view.state()["directions"]] == ["Sent", "Proposed, not sent", "Started", "Started"] and sent["word"] == "Sent"        # the last one is of the /coordinate tab
    assert card_of(view, "health plan")["wrote"]["by"] == "coordinator"


def test_one_reply_answers_only_the_last_direction_before_it(view):
    asks, now = view.home / ".claude" / "projects" / "p" / "asks.jsonl", time.time()
    view.ordered = lambda: [{"at": now - ago, "to": "Health plan", "text": "x", "keys": [], "word": word, "reply": None} for ago, word in ((200, "Sent"), (150, "Refused, not sent"), (100, "Sent"))]
    asks.write_bytes(asks.read_bytes() + lines(said(now - 50, "Done: it is merged.")))
    view.read()
    assert [d["word"] for d in view.state()["directions"] if d["at"] > now - 300 and d["text"] == "x"] == ["Done", "Refused, not sent", "Sent"]


def test_a_message_to_an_address_shows_the_name_of_the_tab():
    names = {"uds:/tmp/1.sock": "Health plan"}
    assert [today.tab_name(to, names) for to in ("uds:/tmp/1.sock", "uds:/tmp/2.sock", "Disk [ab12]")] == ["Health plan", "A tab that is closed now", "Disk"]


def card_of(view, title):
    return next(c for c in view.state()["cards"] if title in c["title"])


def test_a_followup_that_left_the_ledger_state_takes_no_answer(view):
    card = card_of(view, "Old index")
    click = {"card": card["id"], "seen": card["seen"], "key": "A2", "confirmed": True}
    view.ledger.write_text(json.dumps([{"id": "aa11aa", "status": "dropped", "title": "Old index"}]), encoding="utf-8")
    assert view.pick(click) and not today.ow.picks(view.picks)


def test_an_answer_is_recorded_and_shown(view):
    card = card_of(view, "health plan")
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "I2", "note": " why not? "}) is None
    kept, = today.ow.picks(view.picks)
    assert (kept["key"], kept["option"], kept["note"], kept["session"], kept["title"]) == ("I2", "No. The pull request stays open.", "why not?", "asks", card["title"])
    assert "**Decision I: do I merge the health plan?**" in kept["question"]
    assert [c["sent"] and c["sent"]["key"] for c in view.state()["cards"]] == [None, "I2", None]        # it stays in its place: a double click must not reach the next card


@pytest.mark.planted("scripts/run_board/today.py", 'card["options"] + [OWN] * bool(', 'card["options"] + [OWN] * 0 * bool(')
def test_the_owners_own_words_are_an_answer_and_no_option_goes_with_them(view):
    given = []
    view.deliver = lambda rec, tab: given.append((rec["key"], rec["option"], rec["note"])) or True
    card = card_of(view, "health plan")
    click = {"card": card["id"], "seen": card["seen"], "key": "own"}
    assert view.pick({**click, "note": "  "}) and not today.ow.picks(view.picks)            # no words: no answer
    assert view.pick({**click, "note": " Wait for the audit. "}) is None
    assert given == [("own", "words, none of the options.", "Wait for the audit.")] and card_of(view, "health plan")["sent"]["key"] == "own"


def test_a_click_goes_to_the_tab_at_once(view):
    given = []
    view.deliver = lambda rec, tab: given.append((rec["session"], tab["said"])) or True
    card = card_of(view, "health plan")
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "I1"}) is None and given == [("asks", LETTERED)]
    assert today.ow.picks(view.picks)[0]["delivered"] is True and card_of(view, "health plan")["sent"]["delivered"] is True


@pytest.mark.parametrize("name, facts, to", [
    ("Disk", {}, "term_1"), ("Twin", {}, None), ("Twin", {"said": "The second one waits for your answer now."}, "term_3"), ("Closed", {}, None), (None, {}, None),
    ("Its first words", {"prompt": "G1, H1", "cwd": "/repo"}, "term_4"), ("Its first words", {"prompt": "G1, H1", "cwd": "/other"}, None), ("Its first words", {"prompt": "continue", "cwd": "/repo"}, None),
    ("Its first words", {"prompt": "", "cwd": "/repo"}, None), ("Its first words", {"session": "term_7"}, "term_7")])
def test_an_answer_reaches_only_the_tab_that_asked(name, facts, to):
    calls, agents = [], [{"conversationName": "Disk", "address": "term_1"}, {"conversationName": "Twin", "address": "term_2", "lastAssistantMessage": "The first one works."},
                         {"conversationName": "Twin", "address": "term_3", "lastAssistantMessage": "The second one waits for your answer"}, {"conversationName": "Daily job 21", "address": "term_4", "prompt": "G1, H1"},
                         *({"conversationName": "Job %d" % n, "address": "term_%d" % n, "prompt": "continue"} for n in (5, 6)), {"conversationName": "Job 7", "address": "term_7", "prompt": ""}]

    def ask(*args):
        calls.append(args)
        return {"worktrees": [{"path": "/repo", "agents": agents}]} if args[0] == "worktree" else {}
    rec = {"id": "ab12", "ts": time.time(), "tab": name, "title": "Do I merge?", "key": "I1", "option": "Yes.", "note": "", "session": "s-1"}
    assert today.deliver(rec, facts, ask) is bool(to)
    sent = [c for c in calls if c[0] == "orchestration"]
    assert [c[c.index("--to") + 1] for c in sent] == [to] * bool(to) and all('Answer: I1 Yes.' in c[-1] and '"pick ab12"' in c[-1] and "only for session s-1." in c[-1] for c in sent)
    assert today.deliver(rec, facts, lambda *a: None) is False                      # Orca is closed: the coordinator carries it


def test_a_busy_orca_gets_a_second_question_and_the_answer_goes_out_once():
    answers = [None, {"worktrees": [{"agents": [{"conversationName": "Disk", "address": "term_1"}]}]}, {}]
    rec = {"id": "ab12", "ts": time.time(), "tab": "Disk", "title": "Do I merge?", "key": "I1", "option": "Yes.", "note": "", "session": "s-1"}
    assert today.deliver(rec, {}, lambda *a: answers.pop(0)) is True and answers == []


def test_the_button_shows_the_tab_that_asks(view):
    shown = []
    view.show = lambda tab: shown.append(tab["session"])
    assert view.visit({"card": card_of(view, "health plan")["id"]}) is None and shown == ["asks"]
    no_tab = [view.visit({"card": ident}) for ident in (card_of(view, "Old index")["id"], "gone", None)]
    view.open = []                                                  # closed after the last read
    assert [*no_tab, view.visit({"card": card_of(view, "health plan")["id"]})] == ["This tab is closed."] * 4 and shown == ["asks"]


@pytest.mark.parametrize("name, navigated, front, says", [
    ("Disk", True, "true", None), ("Closed", True, "true", "no such tab"), ("Disk", False, "true", "did not show"), ("Disk", True, "false", "to the front")])
def test_the_button_types_nothing_and_says_what_it_did_not_do(name, navigated, front, says, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")                  # only there a command brings the app to the front
    calls = []

    def ask(*args):
        calls.append(args)
        return {"worktrees": [{"agents": [{"conversationName": "Disk", "address": "term_1"}]}]} if args[0] == "worktree" else {"focus": {"navigated": navigated}}
    problem = today.show({"name": name}, ask, (front,))
    assert (problem is None if says is None else says in problem) and {c for c in calls if c[0] != "worktree"} <= {("terminal", "switch", "--terminal", "term_1")}
    assert today.show({"name": name}, lambda *a: None, (front,))    # Orca is closed


def test_a_delete_needs_a_second_click(view):
    card = card_of(view, "Old index")
    assert "deletes something for good. Confirm" in view.pick({"card": card["id"], "seen": card["seen"], "key": "A1"}) and not view.picks.exists()
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "A1", "confirmed": True}) is None
    assert today.ow.picks(view.picks)[0]["risk"] == "It deletes something for good"
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "A2"}) is None


def test_a_click_never_answers_changed_words(view):
    card, asks = card_of(view, "health plan"), view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    asks.write_bytes(asks.read_bytes() + lines(said(time.time() - 200, LETTERED.replace("is not back yet.", "failed. The merge deletes the branch."))))
    view.read()
    changed = card_of(view, "health plan")
    assert changed["id"] == card["id"] and "changed" in view.pick({"card": card["id"], "seen": card["seen"], "key": "I1"}) and not view.picks.exists()
    assert "deletes something for good" in view.pick({"card": card["id"], "seen": changed["seen"], "key": "I1"})     # "yes" to words that name a delete
    asks.write_bytes(asks.read_bytes() + lines(said(time.time() - 100, LETTERED.replace("The tests pass.", "The tests fail.").replace("is not back yet.", "failed. The merge deletes the branch."))))
    view.read()
    assert "changed" in view.pick({"card": card["id"], "seen": changed["seen"], "key": "I1", "confirmed": True})     # also words above the question


def test_a_task_gets_an_answer_for_each_step(view):
    asks = view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    asks.write_bytes(lines(said(time.time() - 300, "1. Run `claude auth login`.\n2. Delete the old key.\n\nNeeds you: steps 1 and 2 above.")))
    view.read()
    card = card_of(view, "To do for “Health plan”")
    assert [s["text"] for s in card["steps"]] == ["Run `claude auth login`.", "Delete the old key."] and card["options"] == [] and card["why"] == []
    for wrong in (None, ["do"], ["do", "x"], ["do", 1], "do"):
        assert "could not read" in view.pick({"card": card["id"], "seen": card["seen"], "steps": wrong})
    assert "Confirm" in view.pick({"card": card["id"], "seen": card["seen"], "steps": ["done", "do"]})
    assert view.pick({"card": card["id"], "seen": card["seen"], "steps": ["do", "done"], "note": "use my account"}) is None
    kept, = today.ow.picks(view.picks)
    assert kept["option"] == "1. Do it for me: Run `claude auth login`.\n2. I did it: Delete the old key." and kept["risk"] is None


def test_a_task_shows_what_the_tab_needs_and_never_its_own_next_step(view):
    asks, boss = (view.home / ".claude" / "projects" / "p" / (n + ".jsonl") for n in ("asks", "boss"))
    asks.write_bytes(lines(said(time.time() - 300, "Next: I load the emails. Needs you: the sign-in in your browser.")))
    boss.write_bytes(boss.read_bytes() + lines(said(time.time() - 200, "Next: I deploy pull request 942. Needs you: the open box in the disk tab.")))
    view.read()
    card = card_of(view, "To do for “Health plan”")
    assert ([s["text"] for s in card["steps"]], card["why"]) == (["The sign-in in your browser."], ["Next: I load the emails."])
    assert "boss" not in [c["tab"] for c in view.state()["cards"]]


def test_an_answered_card_of_the_coordinator_never_comes_back(view):
    boss = view.home / ".claude" / "projects" / "p" / "boss.jsonl"
    card = card_of(view, "disk tab")
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "G2"}) is None
    boss.write_bytes(boss.read_bytes() + lines(said(time.time() - 50, "Needs you: the question of the disk tab (its pick: G1).")))
    view.read()
    assert [c["title"] for c in view.state()["cards"] if c["tab"] == "boss"] == []


def test_an_answered_card_leaves_the_page_after_a_while(view, monkeypatch):
    card = card_of(view, "Old index")
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "A2"}) is None and card_of(view, "Old index")["sent"]
    monkeypatch.setattr(today, "SHOW_SENT_S", -1)
    assert [c["title"] for c in view.state()["cards"]] == ["Do I merge the health plan?", "May the disk tab clean up?"]


def test_a_pick_inside_the_option_is_marked_and_a_short_lead_keeps_its_delete():
    card, = today.cards("**Decision A: how do we go on?**\n- **A1.** Settle all tests first. My pick: A1.\n- **A2.** Stop.\n\nNeeds you: A1 or A2.")
    assert (card["pick"], [o["text"] for o in card["options"]]) == ("A1", ["Settle all tests first", "Stop"])
    short, = today.cards("**Decision B, delete the folders: go on?**\n- **B1:** yes\n- **B2:** no\n\nNeeds you: B1 or B2.")
    assert today.option_risk(short, short["options"][0]) == "It deletes something for good"


@pytest.mark.parametrize("ends, shown", [
    ([("plan_land_complete", "landed")], False), ([("plan_land_complete", "parked")], True), ([("plan_land_complete", "parked"), ("plan_finish", None)], False),
    ([("plan_land_complete", "landed"), ("plan_land_complete", "parked")], True)])
def test_a_finished_plan_leaves_the_page(tmp_path, ends, shown):
    (tmp_path / "manifest.json").write_text(json.dumps({"title": "Old plan", "sessions": [{"id": "s01"}]}), encoding="utf-8")
    log = [{"ts": stamp(time.time() - 90), "event": "status_changed", "article": "s01", "to": "DONE"}]
    log += [{"ts": stamp(time.time() - 60), "event": event, "outcome": outcome} for event, outcome in ends]
    (tmp_path / "run.ndjson").write_bytes(lines(*log))
    row = today.plan_row("old", tmp_path, "repo", None, None)
    assert (row or {}).get("shows") == ("still" if shown else None)


def test_the_name_of_a_tab_before_the_question_is_no_title():
    card, = today.cards("**Decision A, from the tab \"Plan 2: the register\": may it load the emails?**\n- **A1:** yes\n- **A2:** no\n\nNeeds you: A1 or A2.")
    assert card["title"] == "May it load the emails?"
    risky, = today.cards("**Decision A, delete the 14 old branches and their folders: go on?**\n- **A1:** yes\n- **A2:** no\n\nNeeds you: A1 or A2.")
    assert today.option_risk(risky, risky["options"][0]) == "It deletes something for good"


def test_an_open_question_box_shows_its_question_and_takes_no_click(view):
    asks = view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    asked = {"questions": [{"question": "Apply the two changes? Nothing changes without a yes.", "header": "Changes", "options": [
        {"label": "Both (Recommended)", "description": "I edit the two rules."}, {"label": "None", "description": ""}]}]}
    asks.write_bytes(asks.read_bytes() + lines({"type": "assistant", "timestamp": stamp(time.time() - 100), "message": {"content": [
        {"type": "tool_use", "id": "t", "name": "AskUserQuestion", "input": asked}]}}))
    view.read()
    card, = [c for c in view.state()["cards"] if c["tab"] == "Health plan"]
    assert (card["title"], card["why"], card["pick"], card["box"]) == ("Apply the two changes?", ["Nothing changes without a yes."], "1", True)
    assert [(o["key"], o["text"], o["detail"]) for o in card["options"]] == [("1", "Both", "I edit the two rules."), ("2", "None", "")]
    assert "open box" in view.pick({"card": card["id"], "seen": card["seen"], "key": "1"}) and not view.picks.exists()


def test_a_repeated_question_stays_answered_and_a_later_one_does_not(view):
    card, asks = card_of(view, "health plan"), view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "I1"}) is None
    for later, sent in ((60, True), (today.SENT_S + 60, False)):
        asks.write_bytes(asks.read_bytes() + lines(said(time.time() + later, LETTERED)))
        view.read()
        assert bool(card_of(view, "health plan")["sent"]) is sent


def test_a_follow_up_leaves_the_page_only_when_a_tab_asks_it(view):
    asks, boss = (view.home / ".claude" / "projects" / "p" / (n + ".jsonl") for n in ("asks", "boss"))
    asks.write_bytes(asks.read_bytes() + lines(said(time.time() - 200, "I work on aa11aa.")))
    view.read()
    assert "Old index" in [c["title"] for c in view.state()["cards"]]                    # the tab names it and asks something else
    asks.write_bytes(asks.read_bytes() + lines(said(time.time() - 150, "**Decision K: Follow-up aa11aa: which index goes?**\n- **K1:** the new\n- **K2:** the old\n\nNeeds you: K.")))
    view.read()
    assert "Old index" not in [c["title"] for c in view.state()["cards"]]
    boss.write_bytes(boss.read_bytes() + lines(said(time.time() - 100, "**Decision H: which index stays?** (follow-up aa11aa)\n- **H1:** the new\n- **H2:** the old\n\nNeeds you: H.")))
    view.read()
    assert "Which index stays?" in [c["title"] for c in view.state()["cards"]]


@pytest.mark.parametrize("text, count", [
    (LETTERED, 1), (LETTERED + "\n" + LETTERED.replace("the health plan", "the other plan"), 2),
    (LETTERED + "\n**This decision also does this:**\n1. Deletes the branch.", 1),                       # a heading that opens no question
    ("The folder is deleted for good.\n\n- **B1:** yes\n- **B2:** no\n\nNeeds you: B1 or B2.", 1)])
def test_no_word_of_a_question_is_lost(text, count):
    found = today.cards(text)
    assert len(found) == count and "\n".join(c["raw"] for c in found) in text and found[-1]["raw"].endswith(text[-30:])


def test_an_answer_that_does_not_fit_is_refused(view):
    card = card_of(view, "health plan")
    assert "could not read" in view.pick({"card": card["id"], "seen": card["seen"], "key": "I9"})
    assert "closed" in view.pick({"card": "gone", "key": "I1"}) and "closed" in view.pick({})
    view.facts["read_at"] -= 90
    assert "Try again" in view.pick({"card": card["id"], "seen": card["seen"], "key": "I1"})
    view.facts.update(read_at=time.time(), coordinator=None)
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "I1"}) is None                                        # it waits for the next coordinator


def question(plan, command, kind="pre_dispatch"):
    return {"repo": "shop", "plan": plan, "session": "s01", "kind": kind, "age_days": 2, "resolve_command": command,
            "brief": {"decision": "**which** tier?", "reason": "it costs more."}}


def test_a_plan_question_with_no_open_tab_needs_a_tab_first(view):
    view.snapshot.write_text(json.dumps({"generated_at": stamp(10 * today.DAY_S), "decisions": [
        question("search-plan", "/plan-execute /x --resume"), question("mail-plan", "python3 run.py ack-checkpoint /y", "post_session"),
        question("held-plan", "/plan-execute /z --resume")]}), encoding="utf-8")
    asks = view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    asks.write_bytes(asks.read_bytes() + lines(said(time.time() - 200, "I run held-plan now. " * 5 + "Then comes mail-plan.")))
    view.read()
    one, two, held = (c for c in view.state()["cards"] if c["source"] == "A plan with no open tab")       # five mentions in a tab hide nothing
    assert (one["title"], one["why"], one["asked"]) == ("shop: search-plan", ["Which tier?", "It costs more."], 8 * today.DAY_S)
    assert held["title"] == "shop: held-plan" and one["steps"] == one["options"] == [] and len({one["job"], two["job"], held["job"]}) == 3
    assert "No tab asks this question yet" in view.pick({"card": one["id"], "seen": one["seen"], "key": "A1"}) and not view.picks.exists()


# --- plans ---------------------------------------------------------------------------

def plan(tmp_path, *events, state=None):
    folder = tmp_path / "_plans" / "a-plan"
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"title": "A plan", "sessions": [{"id": "s01"}, {"id": "s02"}]}), encoding="utf-8")
    (folder / "run.ndjson").write_bytes(lines(*({"ts": stamp(100 + i), **e} for i, e in enumerate(events))))
    if state:
        (folder / "run_state.json").write_text(json.dumps(state), encoding="utf-8")
    return folder


def moved(session, to):
    return {"event": "status_changed", "article": session, "to": to}


@pytest.mark.parametrize("events, status, shows, squares, merge", [
    ([], None, "waits", ["", ""], ""),
    ([moved("s01", "DONE"), moved("s02", "DOING")], "busy", "works", ["done", "run"], ""),
    ([moved("s01", "DONE"), moved("s02", "BLOCKED")], "idle", "still", ["done", "stop"], ""),
    ([moved("s01", "DONE"), moved("s02", "DONE"), {"event": "plan_land_parked"}], "idle", "still", ["done", "done"], "stop"),
    ([moved("s01", "DONE"), moved("s02", "WONTFIX")], "busy", "works", ["done"], "run"),
])
def test_a_plan_row(tmp_path, events, status, shows, squares, merge):
    tab = status and {"name": "Tab", "status": status, "changed": time.time() - 600, "now": "It works on s02.", "said_at": 5.0}
    row = today.plan_row("a-plan", plan(tmp_path, *events), "repo", tab, 3600)
    assert (row["shows"], row["squares"], row["merge"]) == (shows, squares, merge)


def test_a_plan_that_stopped_says_why(tmp_path):
    folder = plan(tmp_path, moved("s01", "DOING"), state={"halt": {"set": True, "reason": "The sign-in ended."}})
    row = today.plan_row("a-plan", folder, "repo", None, None)
    assert (row["shows"], row["now"], row["tab"]) == ("still", "The sign-in ended.", None)


@pytest.mark.parametrize("subject, shows", [
    ("merge plan/a-plan: the import list", ("waits", "Merged by hand, not closed", "done")), ("plan(a-plan): merge PR #7", ("waits", "Merged by hand, not closed", "done")),
    ("merge plan/a-plan-2: another one", ("still", "No open tab works on it", "stop")), ("docs: a-plan is ready", ("still", "No open tab works on it", "stop"))])
def test_a_parked_plan_that_is_in_main_does_not_stand_still(tmp_path, subject, shows):
    folder = plan(tmp_path, moved("s01", "DONE"), moved("s02", "DONE"), {"event": "plan_land_parked"})
    here = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*here, "init", "-q", "-b", "master"], check=True)
    subprocess.run([*here, "commit", "-q", "--no-verify", "--allow-empty", "-m", subject], check=True)
    today.in_main.cache_clear()
    row = today.plan_row("a-plan", folder, "repo", None, None)
    assert (row["shows"], row["now"], row["merge"]) == shows


def test_a_growing_file_is_read_once_and_a_new_file_from_its_start(tmp_path):
    path, kept = tmp_path / "a.jsonl", today.cs.Kept(b"yes")
    path.write_bytes(b"yes 1\nno\nyes 2")
    assert kept.lines(path) == b"yes 1\nyes 2"                    # the last line can still grow
    with path.open("r+b") as f:
        f.write(b"XXX")                                          # old bytes are not read again
        f.seek(0, 2)
        f.write(b"3\nno\nyes 4\n")
    assert kept.lines(path) == b"yes 1\nyes 23\nyes 4\n" == kept.lines(path)
    path.write_bytes(b"yes 5\n")
    assert kept.lines(path) == b"yes 5\n"
