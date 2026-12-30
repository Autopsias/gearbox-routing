"""followup_actions.py: the Follow-ups page buttons write the ledger and the snapshot."""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "run_board"))

import fleet_pages  # noqa: E402  # ty: ignore[unresolved-import]
import followup  # noqa: E402
import followup_actions as fa  # noqa: E402
import render_pages as P  # noqa: E402


@pytest.fixture
def snap(tmp_path, monkeypatch):
    monkeypatch.setattr(followup, "LEDGER", tmp_path / "ledger.json")
    with followup.locked() as items:
        base = {"title": "re-count", "due": "2020-01-01", "check": "run x", "repo": "/r/g", "who": "agent",
                "source": "", "created": "", "closed": ""}
        items.append({**base, "id": "aaa111", "status": "needs-you", "result": "3 of 5.", "needs_you": "A1 keep; A2 drop"})
        items.append({**base, "id": "bbb222", "status": "open", "result": "", "needs_you": ""})
        items.append({**base, "id": "ccc333", "status": "done", "result": "ok", "needs_you": ""})
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"followups": [], "alerts": [{"source": "other", "text": "keep me"}]}))
    return path


def status(ident):
    return next(i for i in followup.load() if i["id"] == ident)


def test_an_answer_closes_the_item_keeps_the_runner_result_and_refreshes_the_snapshot(snap):
    code, out = fa.page_followup(snap, {"op": "answer", "id": "aaa111", "text": "A1"})
    assert code == 200
    assert status("aaa111")["status"] == "done" and status("aaa111")["result"] == "3 of 5. The operator chose: A1"
    s = json.loads(snap.read_text())
    assert {i["id"]: i["status"] for i in s["followups"]}["aaa111"] == "done"
    assert {"source": "other", "text": "keep me"} in s["alerts"]
    assert not [a for a in s["alerts"] if "aaa111" in a.get("text", "")]  # its act alert is gone


def test_move_and_drop_change_the_ledger(snap):
    assert fa.page_followup(snap, {"op": "move", "id": "bbb222", "text": "2999-01-02"})[0] == 200
    assert status("bbb222")["due"] == "2999-01-02"
    assert fa.page_followup(snap, {"op": "drop", "id": "bbb222", "text": "no longer needed"})[0] == 200
    assert status("bbb222")["status"] == "dropped"


@pytest.mark.parametrize("body,code", [
    ({"op": "run", "id": "bbb222", "text": "x"}, 400),           # no such button
    ({"op": "answer", "id": "../etc", "text": "x"}, 400),        # not a ledger id
    ({"op": "answer", "id": "bbb222", "text": "  "}, 400),       # nothing said
    ({"op": "answer", "id": "bbb222", "text": 5}, 400),
    ({"op": "move", "id": "bbb222", "text": "next week"}, 400),  # followup.py refuses the date
    ({"op": "answer", "id": "ccc333", "text": "x"}, 409),        # already closed
    ({"op": "answer", "id": "ddd444", "text": "x"}, 409),        # not in the ledger
])
def test_a_bad_click_changes_nothing(snap, body, code):
    before = followup.LEDGER.read_text()
    assert fa.page_followup(snap, body)[0] == code
    assert followup.LEDGER.read_text() == before


def test_the_board_takes_a_followup_click_and_the_page_carries_the_buttons(snap, tmp_path, monkeypatch):
    monkeypatch.setattr(fleet_pages, "SNAPSHOT", snap)
    monkeypatch.setattr(fleet_pages, "SITE", tmp_path / "site")     # the build fails on this small snapshot
    code, _ = fleet_pages.click({"op": "drop", "id": "bbb222", "text": "x", "seen": followup.mark(status("bbb222"))}, tmp_path / "picks.ndjson")
    assert code == 200 and status("bbb222")["status"] == "dropped"
    html = P.followup_row(status("aaa111"))
    assert "asked on Today" in html and 'data-op="move" data-id="aaa111"' in html and 'data-op="drop" data-id="aaa111"' in html
    assert 'data-op="answer"' not in html
    assert "fu-act" not in P.followup_row(status("ccc333"))  # a closed item has no buttons


def test_the_refresh_reads_the_snapshot_after_it_collects(tmp_path, monkeypatch):
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"alerts": []}), encoding="utf-8")

    def collect(_config):                       # the hourly job writes while the follow-ups are collected
        path.write_text(json.dumps({"alerts": [{"source": "hourly", "text": "new"}]}), encoding="utf-8")
        return {"followups": [], "alerts": []}

    monkeypatch.setattr(fa.collect_followups, "collect", collect)
    fa.refresh(path)
    assert json.loads(path.read_text(encoding="utf-8"))["alerts"] == [{"source": "hourly", "text": "new"}]
