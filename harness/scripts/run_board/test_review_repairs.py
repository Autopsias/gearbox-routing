"""The faults that the land review of 2026-12-30 found: in doubt a question stays open and counted."""
import http.client
import json
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / "fleet")]
import board_server  # noqa: E402
import coordinate_state as cs  # noqa: E402
import coordinator as co  # noqa: E402
import fleet_pages as fp  # noqa: E402
import followup  # noqa: E402
import followup_actions  # noqa: E402
import start_tab  # noqa: E402
import today  # noqa: E402

NOW = 1_800_000_000.0
CARDS = "\n\n".join("**Decision %s: which way for %s?**\n- **%s1:** one\n- **%s2:** two" % (x, x, x, x) for x in "ABC")


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def lines(*recs):
    return "".join(json.dumps(r) + "\n" for r in recs).encode()


def asked(at, text):
    return {"type": "assistant", "timestamp": stamp(at), "message": {"content": [{"type": "text", "text": text}]}}


def typed(at, words):
    return {"type": "user", "timestamp": stamp(at), "origin": {"kind": "human"}, "message": {"content": words}}


def pasted(words):
    return '<pasted_content id="1">%s</pasted_content id="1">' % words


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr("time.time", lambda: NOW)


def test_a_pick_of_one_of_three_listed_decisions_leaves_the_others_open():
    data = lines(asked(NOW, CARDS + "\n\nNeeds you: decisions A, B and C."), typed(NOW + 60, "A1"))
    assert cs.question(data)


def test_a_list_of_decisions_brings_back_each_earlier_card():
    data = lines(asked(NOW, CARDS + "\n\nNeeds you: your picks."), asked(NOW + 60, "Still open.\n\nNeeds you: decisions A, B and C."))
    _, cards = today.question_text(data, NOW + 60)
    assert [c["letter"] for c in cards] == ["A", "B", "C"]


def shown(tmp_path, *answers):
    data = lines(asked(NOW, CARDS + "\n\nNeeds you: decisions A and B."), *(typed(NOW + 60, w) for w in answers))
    seen = today.Today(home=tmp_path, picks=tmp_path / "picks.ndjson", ledger=tmp_path / "none.json")
    return seen.asked([{"name": "Disk", "session": "s", "asks": data}], None, SimpleNamespace(followups=[]))


def test_a_pasted_question_leaves_each_decision_open_and_counted(tmp_path):
    cards = shown(tmp_path, pasted("Explain A1 and B1?"))
    assert [c["letter"] for c in cards][:2] == ["A", "B"] and today.waiting(cards) == len(cards)


def test_a_short_pasted_pick_still_closes(tmp_path):
    assert shown(tmp_path, pasted("go with A2, B1")) == []


def desk(tmp_path, pressed):
    page = SimpleNamespace(home=tmp_path, picks=tmp_path / "picks.ndjson", open=[], passed=[], boss=None,
                           facts={"cards": [], "directions": [], "tabs": [], "coordinator": None, "read_at": NOW})
    page.state = lambda: page.facts
    fp.record(page.picks, "followup-aaa111", "done", "Drop the index", "Old index")
    return co.Coordinator(page, tmp_path / "coordinator.ndjson", pressed=lambda clicks: [pressed] * len(clicks))


@pytest.mark.parametrize("by_agent", [True, False])
def test_only_the_owners_followup_click_is_among_his_answers(tmp_path, clock, by_agent):
    text = desk(tmp_path, by_agent).prompt({}, "mark")[1]
    assert ("Drop the index" in text) is not by_agent


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(followup, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(fp, "SNAPSHOT", tmp_path / "snapshot.json")
    monkeypatch.setattr(fp, "build", lambda: None)
    followup.LEDGER.write_text(json.dumps([{"id": "bbb222", "status": "open", "title": "re-count", "result": "", "needs_you": "",
                                            "due": "2020-01-01", "who": "agent", "closed": ""}]), encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("module, name", [(followup_actions, "page_followup"), (followup_actions, "argv_for")])
def test_mark_done_keeps_a_question_that_the_runner_wrote_at_that_moment(ledger, monkeypatch, module, name):
    real, write = getattr(module, name), followup.main

    def late(*args, **more):
        write(["close", "bbb222", "--result", "3 of 5.", "--needs-you", "A1 keep; A2 drop"])
        return real(*args, **more)
    monkeypatch.setattr(module, name, late)
    code, _ = fp.click({"op": "answer", "id": "bbb222", "text": "done", "seen": followup.mark(followup.load()[0])}, ledger / "picks.ndjson")
    item = followup.load()[0]
    assert (item["status"], item["needs_you"]) == ("needs-you", "A1 keep; A2 drop")
    assert code != 200 and not (ledger / "picks.ndjson").exists()


def answered(tmp_path, ago, carried=None, agent=False):
    """The state of the page after an answer to a follow-up `ago` seconds old, which the ledger still says waits."""
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps([{"id": "aa11aa", "status": "needs-you", "title": "Old index", "needs_you": "A1 drop it; A2 keep it",
                                   "closed": stamp(NOW - 100_000)}]), encoding="utf-8")
    seen = today.Today(home=tmp_path, picks=tmp_path / "picks.ndjson", ledger=ledger)
    seen.facts["cards"] = seen.asked([], None, SimpleNamespace(followups=[]))
    card = seen.facts["cards"][0]
    today.append(seen.picks, {"id": "0123456789ab", "ts": NOW - ago, "card": card["id"], "key": "A1", "option": "Drop it"})
    boss = SimpleNamespace(of=lambda kind, since=0.0: [{"click": "0123456789ab", "agent": True}] if agent and kind == "checked" else [])
    starts = start_tab.Starts(seen, boss, path=tmp_path / "starts.ndjson")
    if carried is not None:
        starts.log.append({"job": "0123456789ab", "state": "carried", "ts": NOW - carried})
    return seen.state()


@pytest.mark.parametrize("ago, carried, agent, again", [
    (5 * 3600, None, False, True),          # hours later the ledger still waits
    (5 * 3600, 3600, False, False),         # a tab got the answer an hour ago
    (3600, None, False, False),
    (60, None, True, True),                 # a refused click opens its card at once
])
def test_an_answered_followup_that_still_waits_comes_back(tmp_path, clock, ago, carried, agent, again):
    state = answered(tmp_path, ago, carried, agent)
    assert (state["waiting"], [c["sent"] for c in state["cards"]] == [None]) == (int(again), again)


@pytest.mark.parametrize("path", ["/followup", "/pick"])
def test_a_copy_on_another_port_takes_no_answer(tmp_path, path):
    board = SimpleNamespace(starts=SimpleNamespace(launch=None, path=tmp_path / "starts", start=None), open_file=tmp_path / "open",
                            token="t", today=SimpleNamespace(picks=tmp_path / "picks", pick=lambda body: None, check=None, visit=None),
                            coordinator=SimpleNamespace(click=None), click=None, state=None, today_state=dict, count=lambda: None)
    board_server.only_the_real_page_starts(board, 8801)
    server = board_server.Server(("127.0.0.1", 0), board_server.Handler)
    server.board = board  # ty: ignore[invalid-assignment]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        link = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)
        host = "127.0.0.1:%d" % server.server_address[1]
        link.request("POST", path, "{}", {"Host": host, "Origin": "http://" + host, "Content-Type": "application/json", "X-Board-Token": "t"})
        assert link.getresponse().status == 409
    finally:
        server.shutdown()
        server.server_close()


def test_the_followup_texts_send_the_owner_to_today():
    mail = followup.summary([{"status": "needs-you", "closed": "", "due": "2020-01-01"}])
    guard = (HERE.parent.parent / "hooks" / "followup-guard.py").read_text(encoding="utf-8")
    skill = (HERE.parent.parent / "skills" / "followups" / "SKILL.md").read_text(encoding="utf-8")
    assert "Today" in mail and "First Mate" not in mail + skill
    assert "First Mate shows the result" not in guard
