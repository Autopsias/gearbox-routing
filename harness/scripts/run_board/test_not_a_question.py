"""A list of faults is no question, and a pasted pick closes its question (S10, criterion 2)."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import today  # noqa: E402

FAULTS = """**The reviewers gave 39 findings. I proved these faults.**

| Fault | What happens |
|---|---|
| O1 | A blank row enters the list |
| O2 | One bad line stops the load |

**Decision A: do I repair them now?**
- **A1 (my pick):** yes.
- **A2:** later.

**Decision B: do I merge?**
- **B1:** yes.
- **B2:** no.

Next: I wait. Needs you: decisions A and B above."""


def letters(text):
    return [c["letter"] for c in today.cards(text)]


def test_a_table_of_faults_is_no_card_when_the_line_names_other_decisions():
    assert letters(FAULTS) == ["A", "B"]
    kept = ["O", "A", "B"]
    assert letters(FAULTS.replace("A and B above", "A, B and O above")) == kept
    assert letters(FAULTS.replace("A and B above", "A and C above")) == kept          # C is not here: the line can mean the table
    assert letters(FAULTS.replace("A and B above.", "A above, and the actions 1 to 2.")) == kept
    assert letters(FAULTS.replace("| Fault |", "**Decision O: which one first?**\n\n| Fault |")) == kept
    assert letters(FAULTS.replace("One bad line stops the load", "One bad line stops the load (my pick)")) == kept


def closes(words, letter="A"):
    at = 1_900_000_000.0
    rec = {"type": "user", "origin": {"kind": "human"}, "timestamp": datetime.fromtimestamp(at + 60, timezone.utc).isoformat(),
           "message": {"content": words}}
    return today.wrote((json.dumps(rec) + "\n").encode(), at, letter)


def pasted(text):
    return '<pasted_content id="7">\n%s\n</pasted_content id="7">' % text


def test_only_a_pasted_pick_of_this_card_closes_it():
    assert (closes(pasted("A1")) or {}).get("text") == "A1"
    assert closes(pasted("go with A2, B1."))
    for words in (pasted("B1"), pasted("not A1"), pasted("A1?"), pasted("Explain this to me in simple words."),
                  pasted("$ grep A1 notes.md\nA1: done"), "<task-notification>A1</task-notification>",
                  "<system-reminder>A1</system-reminder>"):
        assert closes(words) is None, words
    assert closes(pasted("A1"), letter="") is None
