"""Text that a person typed in a tab after its question takes the card out of the number, and the card stays."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import today  # noqa: E402
from test_page_order import CHROME, ask_page, card, state  # noqa: E402

ASKED = 1798500000.0                                        # fixed times: only their order counts
QUESTION = "**Decision A: do I merge it?**\n- **A1 (my pick):** yes.\n- **A2:** no.\n\nNeeds you: A1 or A2."
FREE = "I would prefer to go further first and decide after that."


class NoItems:
    followups, owner, snap = [], [], {}


def stamp(after):
    return datetime.fromtimestamp(ASKED + after, timezone.utc).isoformat()


def asks(after=0, text=QUESTION):
    return {"type": "assistant", "timestamp": stamp(after), "message": {"content": [{"type": "text", "text": text}]}}


def got(content, after=60, kind="human", **more):
    return {"type": "user", "timestamp": stamp(after), "origin": {"kind": kind}, "message": {"content": content}, **more}


def read(tmp_path, *records, ledger=None):
    """The state of the page for one tab whose transcript holds these records."""
    view = today.Today(home=tmp_path, picks=tmp_path / "picks", ledger=ledger or tmp_path / "none")
    data = "".join(json.dumps(r) + "\n" for r in records).encode()
    tab = {"name": "Health plan", "session": "s", "asks": data, "status": "idle", "changed": ASKED}
    cards = view.asked([tab], None, NoItems)
    view.facts = {**view.facts, "cards": [{**c, "options": [{**o, "risk": None} for o in c["options"]]} for c in cards], "tabs": [{"name": tab["name"], "session": "s", "does": "stopped", "changed": ASKED}]}
    return view.state()


@pytest.mark.parametrize("words", ['<pasted_content id="7">%s</pasted_content>' % FREE])
def test_pasted_words_take_the_card_out_of_the_number(tmp_path, words):
    shown = read(tmp_path, asks(), got(words))
    one, = shown["cards"]
    assert shown["waiting"] == 0 and one["typed"] == ASKED + 60 and not one["wrote"] and one["options"]
    assert shown["tabs"][0]["does"] == "stopped"


@pytest.mark.parametrize("record", [
    got("You have 1 orchestration message. Run `orca orchestration check`."),
    got("<task-notification>A job ended.</task-notification>"),
    got("<command-name>/login</command-name>"),
    got(FREE, kind="peer"),
    got(FREE, kind="task-notification"),
    got([{"type": "tool_result", "tool_use_id": "t", "content": FREE}], kind=None),
    got(FREE, after=-60),
    got("check"), got("Check and eta?"), got("retry"), got("continue."), got("check and update"),
    got('<pasted_content id="7">continue</pasted_content>'),
    {"type": "attachment", "timestamp": stamp(60), "attachment": {"type": "hook_additional_context", "content": [FREE]}},
])
def test_what_no_person_typed_after_the_question_keeps_it_in_the_number(tmp_path, record):
    shown = read(tmp_path, asks(), record)
    assert shown["waiting"] == 1 and shown["cards"][0]["typed"] is None and shown["tabs"][0]["does"] == "you"


def test_text_that_names_one_decision_leaves_the_other_in_the_number():
    from questions import typed_after  # noqa: PLC0415 - this file sets the import path first
    said = [(ASKED + 60, None, None, "A1, and keep the old name for now.", "")]
    assert typed_after(said, ASKED, "A") == ASKED + 60 and typed_after(said, ASKED, "B") is None and typed_after(said, ASKED) == ASKED + 60


def test_a_pick_does_not_answer_a_reminder_shown_as_a_task(tmp_path):
    again = asks(30, "Needs you: your two picks above.")
    two = QUESTION.replace("\n\nNeeds you: A1 or A2.", "\n\n**Decision B: do I delete it?**\n- **B1:** yes.\n- **B2:** no.\n\nNeeds you: A1 or A2, and B1 or B2.")
    assert read(tmp_path, asks(text=two), again, got("A1"))["waiting"] >= 1


@pytest.mark.parametrize("pick", ["a1", "B1, please"])
def test_a_pick_in_small_letters_leaves_the_other_decision_counted(tmp_path, pick):
    two = QUESTION.replace("\n\nNeeds you: A1 or A2.", "\n\n**Decision B: do I delete it?**\n- **B1 (my pick):** yes.\n- **B2:** no.\n\nNeeds you: decisions A and B above.")
    assert read(tmp_path, asks(text=two), got(pick))["waiting"] == 1


def test_the_answer_to_another_box_is_no_typed_text(tmp_path):
    box = {"type": "user", "timestamp": stamp(60), "toolUseResult": {"questions": [{"question": "Which one?"}], "answers": {"Which one?": "The first"}}}
    assert read(tmp_path, asks(), box)["cards"][0]["typed"] is None


def test_a_new_question_counts_again(tmp_path):
    assert read(tmp_path, asks(), got(FREE), asks(120))["waiting"] == 1


def test_a_card_from_no_tab_counts_whatever_was_typed(tmp_path):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps([{"id": "abc123", "status": "needs-you", "title": "Check the backup", "needs_you": "Plug in the disk."}]), encoding="utf-8")
    shown = read(tmp_path, asks(), got(FREE), ledger=ledger)
    assert shown["waiting"] == 1 and len(shown["cards"]) == 2


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
@pytest.mark.planted("scripts/run_board/today.js", "var open = state.waiting, n =", "var open = state.cards.filter(waiting).length, n =")
def test_the_page_keeps_the_card_says_why_and_counts_like_the_server(tmp_path):
    facts = {**state([card(1, "one", typed=ASKED), card(2, "two")]), "waiting": 1}
    seen = ask_page(tmp_path, facts, """
      return JSON.stringify({ head: d.getElementById("headline").textContent, open: d.querySelectorAll("#asks .ask").length,
        said: d.querySelector("#ccard1 .back").textContent, fields: d.querySelectorAll("#ccard1 input[type=radio]").length, other: d.querySelectorAll("#ccard2 .back").length });""")
    assert seen["head"] == "1\u00a0answer waits for you" and seen["open"] == 2 and seen["fields"] == 3 and seen["other"] == 0
    assert seen["said"].startswith("Somebody typed in this tab ") and seen["said"].endswith(", after this question.") and "at\u00a0" in seen["said"]


THREE = "".join("**Decision %s: do it?**\n- **%s1 (my pick):** yes.\n- **%s2:** no.\n\n" % (x, x, x) for x in "ABC")


@pytest.mark.parametrize("needs, words", [
    ("decisions A, then B and C.", "A1"),
    ("decisions A, B and C.", "A1, then B and C"),
    ("decisions A, B and C.", "A1, leave B and C open"),
])
def test_the_decisions_left_open_stay_on_the_page_and_in_the_number(tmp_path, needs, words):
    state = read(tmp_path, asks(text=THREE + "Needs you: " + needs), got(words))
    kept = {c["letter"] for c in state["cards"] if not c.get("wrote") and not c.get("typed")}
    assert {"B", "C"} <= kept and state["waiting"] >= 2


def test_a_typed_question_about_codes_closes_no_card(tmp_path):
    state = read(tmp_path, asks(text=THREE + "Needs you: decisions A, B and C."), got("Explain A1 and B1?"))
    assert state["waiting"] == 3 and not any(c.get("wrote") or c.get("typed") for c in state["cards"])
