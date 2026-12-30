"""The state rules, the numbers and the page of open_plans_page.py. Nothing here runs Orca or a plan."""
import datetime
import json
import subprocess

import pytest

import open_plans_page as o

BASE = {"dir": "/r/_plans/p", "slug": "p", "manifest": {"hardening": {"recommend_exit_now": True}}, "quiet": 5, "last": "gate_run"}


def plan(**k):
    status = {"sessions_by_status": {"DONE": ["s01"], "DOING": ["s02"]}, "next": {"action": "verify-pending", "sessions": ["s02"]}, "land": {"state": "pending"}, "halt": {"set": False}}
    return {**BASE, "status": {**status, **k}}


NEW = plan(sessions_by_status={"TODO": ["s01"]}, next={"action": "dispatch", "batch": [{"id": "s01"}]})


@pytest.mark.parametrize("p,proc,landed,level", [
    (plan(), None, (), "run"),
    ({**plan(), "quiet": 200}, None, (), "check"),
    ({**plan(), "quiet": 200}, (12, "verify-run s02"), (), "run"),
    (plan(), (300, "verify-run s02"), (), "check"),
    (plan(halt={"set": True, "reason": "x"}), None, (), "owner"),
    (plan(next={"action": "checkpoint"}), None, (), "owner"),
    (plan(land={"state": "parked", "park": {"kind": "gate-failed"}}), None, (), "owner"),
    (plan(land={"state": "parked", "park": {"kind": "sync-conflict"}}), (20, "land-resume"), (), "run"),
    (plan(land={"state": "landed"}), None, (), "done"),
    (NEW, None, (), "ready"),
    ({**NEW, "manifest": {}}, None, (), "harden"),
    ({**NEW, "after": [7]}, None, (), "wait"),
    ({**NEW, "after": [7]}, None, (7,), "ready"),
    ({**BASE, "status": None}, None, (), "check"),
])
def test_the_level_of_a_plan(p, proc, landed, level):
    assert o.classify(p, proc, set(landed))["level"] == level


def test_numbers_and_tab_names():
    rows = [{"n": 1}, {"n": 2, "after": [1]}, {"n": 3, "after": [2], "term": "t3", "label": "x"}, {"n": 4, "term": "t4", "label": "y"}]
    assert o.positions(rows, set()) == {1: 1, 2: 2, 3: 3, 4: 1}
    assert o.positions(rows, {1})[2] == 1, "a merged plan no longer holds the next one back"
    assert o.positions([{"n": 1, "clash": [2]}, {"n": 2}, {"n": 3}], set()) == {1: 1, 2: 2, 3: 1}
    assert o.tab_names(rows, set()) == {"t3": "3 · #3 x", "t4": "1 · #4 y"}
    assert o.tab_names(rows, {1, 2}) == {"t3": "1a · #3 x", "t4": "1b · #4 y"}
    assert o.tab_names(rows, {4})["t4"] == "done · #4 y"
    mixed = [{"n": 1, "term": "a", "label": "p"}, {"n": "s0", "term": "b", "label": "free"}, {"n": "s1", "term": "c", "label": "held", "after": [1]}]
    assert o.tab_names(mixed, set()) == {"a": "1a · #1 p", "b": "1b · free", "c": "2 · held"}, "a session with no plan gets a number too"


def test_times_and_coming_stops():
    assert round(o.etime_min("1-02:03:30"), 1) == 1563.5 and o.etime_min("07:30") == 7.5
    stop = {"sessions": [{"id": "s03", "title": "t", "dispatch": {"requires_human_checkpoint": True, "depends_on": ["s01"]}}]}
    assert o.upcoming({**plan(), "manifest": stop}, 2) == [("#2 s03 — t", True)]
    log = '{"ts": "2026-12-01T22:00:00+00:00", "event": "gate_run"}\n{"ts": "2026-12-01T22:30:00+00:00", "event": "lock_released"}'
    at = datetime.datetime(2026, 12, 1, 23, 0, tzinfo=datetime.timezone.utc).timestamp()
    assert o.last_work(log, 1, at) == (60.0, "gate_run"), "a lock event is not work"


def test_the_page_works_without_orca_and_without_a_readable_plan(tmp_path, monkeypatch, capsys):
    order, page = tmp_path / "order.json", tmp_path / "page.html"
    monkeypatch.setattr(o, "CFG", str(order))
    monkeypatch.setattr(o, "HERE", str(tmp_path))
    monkeypatch.setattr(o, "HOME", str(tmp_path))
    monkeypatch.setattr(o, "orca_path", lambda: None)
    with pytest.raises(SystemExit, match="--init"):
        o.main(str(page))
    order.write_text(json.dumps({"waves": [{"title": "Open plans", "plans": [{"n": 1, "dir": str(tmp_path / "_plans" / "gone"), "label": "<gone>"}]}]}))
    o.main(str(page))
    text = page.read_text()
    assert "gone" in text and "__CSS__" not in text and "NEEDS-OWNER" not in text
    assert "#1=check no Orca" in capsys.readouterr().out


def test_tabs_get_their_names_and_a_failed_rename_is_told(tmp_path, monkeypatch):
    def tab(title, handle):
        return {"title": title, "panes": [{"type": "terminal", "handle": handle}]}

    answers = {"terminal": {"visualLayouts": [tab("old", "t1"), tab("2 · #2 b", "t2"), tab("done · #3 c", "t3"), tab("mine", "t4")]},
               "worktree": {"worktrees": [{"agents": [{"address": "t3", "state": "working"}]}]},
               "tab": {"tabs": [{"browserPageId": "p1", "url": "file:///r/_plans/a/PLAN.html", "title": "x"}, {"browserPageId": "p2", "url": "https://example.com", "title": "y"}]}}
    calls = []

    def call(*a):
        calls.append(a)
        return subprocess.CompletedProcess(a, 1 if "t1" in a else 0)

    saved = tmp_path / "titles.json"
    saved.write_text('{"closed-page": "z"}')
    monkeypatch.setattr(o, "PERSISTED_TITLES", str(saved))
    monkeypatch.setattr(o, "orca_json", lambda *a: answers[a[0]])
    monkeypatch.setattr(o, "orca_call", call)
    assert o.sync_tabs({"t1": "1 · #1 a", "t2": "2 · #2 b"}, {"a": "1 · #1 a · plan"}) == "tabs renamed 3 (1 failed)"
    assert calls[:2] == [("terminal", "rename", "--terminal", "t1", "--title", "1 · #1 a"), ("terminal", "rename", "--terminal", "t3")]
    assert calls[2][:3] == ("eval", "--page", "p1") and len(calls) == 3, "a tab that nobody named keeps its title"
    assert json.loads(saved.read_text()) == {"p1": "1 · #1 a · plan"}


def test_an_orca_that_does_not_answer_gives_a_clear_message(monkeypatch):
    monkeypatch.setattr(o, "orca_path", lambda: "/no/such/orca")
    with pytest.raises(RuntimeError, match="orca worktree ps did not answer"):
        o.orca_json("worktree", "ps")


@pytest.mark.parametrize("code,text,want", [(1, '{"ok": false, "error": {"message": "Orca is closed"}}', "worktree ps failed: Orca is closed"), (2, "", "worktree ps failed: exit 2 bad flag")])
def test_a_refusal_of_orca_is_told_in_its_own_words(monkeypatch, code, text, want):
    monkeypatch.setattr(o, "orca_call", lambda *a, limit: subprocess.CompletedProcess(a, code, text, "bad flag\n"))
    with pytest.raises(RuntimeError, match=want):
        o.orca_json("worktree", "ps")
