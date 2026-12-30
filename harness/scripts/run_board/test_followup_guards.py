"""A follow-up click records the owner's word only for a confirmed change, and a replaced question takes no answer."""
import json
import time

import followup
import today
import pytest
from test_fleet_pages import ask, home, port, records  # noqa: F401 — the fixtures are imported by name


def test_an_unconfirmed_change_records_nothing(port, home, monkeypatch):  # noqa: F811
    def breaks(*_):
        followup.LEDGER.write_text(followup.LEDGER.read_text(encoding="utf-8") + " ", encoding="utf-8")     # someone else writes
        raise OSError("disk full")
    monkeypatch.setattr(followup, "main", breaks)
    code, out, _ = ask(port, "/followup", {"op": "drop", "id": "bbb222", "text": "x"})
    assert (code, records(home)) == (500, []) and "Not sure" in json.loads(out)["error"]


@pytest.mark.parametrize("changed", ["title", "result", "needs_you"])
def test_a_replaced_followup_question_takes_no_answer(tmp_path, changed):
    old = {"title": "Backups", "result": "Delete backup A?", "needs_you": "A1 yes; A2 no"}
    page = today.Today.__new__(today.Today)
    page.ledger = tmp_path / "ledger.json"
    page.ledger.write_text(json.dumps([{**old, changed: "another", "id": "bbb222", "status": "needs-you"}]), encoding="utf-8")
    page.facts = {"read_at": time.time(), "cards": [{"id": "c", "source": "Follow-up bbb222", "words": list(old.values())}]}
    assert "follow-up changed" in page.pick({"card": "c"})
