"""Which findings of the hourly data job wait for the owner, which are jobs for an agent, and what each question is for."""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleet_items  # noqa: E402
import questions  # noqa: E402
import today  # noqa: E402
from test_today import LETTERED, lines, question, said, stamp, view  # noqa: E402, F401 — `view` is a fixture

NOW = 1_800_000_000.0


def alert(source, text, **more):
    return {"source": source, "severity": "act", "text": text, "fix_command": None, "first_seen": stamp(NOW - 7200), **more}


def plan(name, **more):
    return {"repo": "shop", "plan": name, "plan_dir": "/x/_plans/" + name, "title": None, "land": None, "next_action": "blocked", "blocked_sessions": ["s01"],
            "sessions_by_status": {"BLOCKED": ["s01"]}, "run_state_age_days": 5, **more}


@pytest.fixture
def snap(tmp_path, monkeypatch):
    """One alert of each kind. The repository `shop` exists, `gone` does not."""
    (tmp_path / "shop").mkdir()
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"repos": [{"name": "your-private-harness", "path": str(tmp_path)}]}), encoding="utf-8")
    monkeypatch.setattr(fleet_items, "CONFIG", config)
    return {"generated_at": stamp(NOW - 600), "repos": [{"name": "shop", "path": str(tmp_path / "shop")}, {"name": "gone", "path": str(tmp_path / "no")}],
            "plans": [plan("search-plan"), plan("quiet-plan")], "decisions": [], "alerts": [
                alert("plans", "search-plan: investigate blocked work (a BLOCKED session)", repo="shop", plan="search-plan"),
                alert("vision", "shop: the vision is due a review", repo="shop"),
                alert("followup", "The daily follow-up runner has not finished since May, and 3 checks are late.", fix_command="claude auth login && orca run"),
                alert("followup", "Follow-up aa11aa (Old index): Your call: A1", repo="shop"),
                alert("failed-job", "the scheduled job com.x failed on its last run (exit 4)"),
                alert("main-ci", "gone: CI is red on main: tests", repo="gone"),
                alert("govrun", "govrun slot second is blocked: HELD pid=41 queued=127.1s"),
                alert("collector", "collector collect_vision failed, so its sections are empty: KeyError: 'x'"),
                alert("moon-phase", "The moon is late: by 4 days", repo="shop"),
                {**alert("phoenix", "a note"), "severity": "info"}, {**alert("vision", "a wish"), "severity": "warn"}]}


def test_each_alert_is_a_card_or_a_job(snap):
    items = fleet_items.Items(snap, NOW)
    assert [j["kind"] for j in items.owner] == ["vision", "login"]
    assert [(j["kind"], j["repo"]) for j in items.jobs] == [("plan", "shop"), ("scheduled job", "your-private-harness"), ("main", "gone"), ("queue", "your-private-harness"),
                                                          ("collector", "your-private-harness"), ("other", "shop")]
    assert len(items.places) == 9 and [where for _, where, _ in items.places].count("card") == 3
    job = items.jobs[0]
    assert (job["title"], job["plan"], job["since"]) == ("Plan stopped on a blocked session: search-plan", "search-plan", NOW - 7200) and "nothing retries it" in job["text"]


def test_an_unknown_source_is_a_job_with_its_own_text(snap):
    assert fleet_items.Items(snap, NOW).jobs[-1]["text"] == "The moon is late: by 4 days"


@pytest.mark.parametrize("text", ["The disk is 91%s full", "%s and %s and %d fail"])
def test_the_words_of_an_alert_are_no_pattern(snap, text):
    snap["alerts"] = [alert("moon-phase", text, repo="shop")]
    assert [j["title"] for j in fleet_items.Items(snap, NOW).jobs] == [text]


def test_a_job_of_a_repository_that_does_not_exist_says_why(snap):
    jobs = fleet_items.Items(snap, NOW).jobs
    red = next(j for j in jobs if j["kind"] == "main")
    assert red["cannot"] == "The repository gone does not exist on this computer." and red["title"] == "The main branch of gone is red"
    assert [j["cannot"] for j in jobs if j is not red] == [None] * 5


def test_a_job_keeps_its_id_when_its_numbers_change(snap):
    before = [j["id"] for j in fleet_items.Items(snap, NOW).jobs]
    changed = json.loads(json.dumps(snap).replace("pid=41", "pid=97").replace("exit 4", "exit 1"))
    assert [j["id"] for j in fleet_items.Items(changed, NOW + 60).jobs] == before and all(len(i) == 12 for i in before) and len(set(before)) == 6


def test_two_alerts_with_one_cause_lose_no_words(snap):
    snap["alerts"].append(alert("govrun", "govrun slot second is blocked: a second text"))
    queue = [j for j in fleet_items.Items(snap, NOW).jobs if j["kind"] == "queue"]
    assert len(queue) == 1 and [a["text"][-13:] for a in queue[0]["alerts"]] == ["queued=127.1s", "a second text"]


@pytest.mark.parametrize("content, says", [(None, "missing or damaged"), ("[1", "missing or damaged"), (json.dumps({"generated_at": stamp(NOW - 4 * 3600)}), "It wrote its last data on")])
def test_a_data_job_that_does_not_run_is_one_job(snap, tmp_path, content, says):
    path = tmp_path / "snapshot.json"
    if content:
        path.write_text(content, encoding="utf-8")
    job, = fleet_items.Items(fleet_items.read(path), NOW).jobs
    assert (job["title"], job["repo"], job["cannot"]) == ("The hourly data job does not run", "your-private-harness", None) and says in job["text"]


def test_the_command_prints_one_job_and_says_that_it_is_no_order(snap, tmp_path, monkeypatch, capsys):
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snap), encoding="utf-8")
    monkeypatch.setattr(fleet_items.cs, "SNAPSHOT", path)
    monkeypatch.setattr(fleet_items.explain, "read_diagnosis", lambda a: {"likely_cause": "A dead lock.", "evidence": ["one"], "proposed_fix": ["two"], "age_days": 3, "folded": False})
    assert fleet_items.main([fleet_items.Items(snap, NOW).jobs[0]["id"]]) == 0
    out = capsys.readouterr().out
    assert "no order" in out.split("\n")[0] and "Likely cause: A dead lock." in out and "plan: search-plan" in out
    assert fleet_items.main(["000000000000"]) == 1


def test_a_plan_that_stands_still_with_no_alert_has_a_job_too(snap):
    items = fleet_items.Items(snap, NOW)
    job = items.still("shop", "quiet-plan")
    assert items.find(job["id"]) == job and items.still("shop", "unknown") is None


# --- on the page ---------------------------------------------------------------------

def put(view, snap):  # noqa: F811
    view.snapshot.write_text(json.dumps({**snap, "generated_at": stamp(time.time())}), encoding="utf-8")


def add(view, *recs):  # noqa: F811
    asks = view.home / ".claude" / "projects" / "p" / "asks.jsonl"
    asks.write_bytes(asks.read_bytes() + lines(*recs))
    view.read()
    return view.state()


def asked(name):
    return [{**question(name, "/x"), "plan_dir": "/x/_plans/" + name}]


def test_a_tab_that_only_names_a_plan_or_a_follow_up_hides_nothing(view, snap):  # noqa: F811
    put(view, {**snap, "decisions": asked("search-plan")})
    state = add(view, said(time.time() - 200, "I read about search-plan. " * 10 + "Follow-ups: aa11aa, bb22bb."))
    assert {"shop: search-plan", "Old index", "shop: the vision is due a review", "The follow-up runner needs a new login"} <= {c["title"] for c in state["cards"]}
    assert "search-plan" in [j["plan"] for j in state["jobs"]] and "alerts" not in state["jobs"][0]
    vision = next(c for c in state["cards"] if "vision" in c["title"])
    assert "No tab asks this" in view.pick({"card": vision["id"], "seen": vision["seen"]})


def both(snap):
    return {**snap, "decisions": asked("search-plan") + asked("quiet-plan"), "alerts": [alert("plans", n + ": blocked", repo="shop", plan=n) for n in ("search-plan", "quiet-plan")]}


@pytest.fixture
def runs(view, snap, tmp_path, monkeypatch):  # noqa: F811
    """runs(plan, tab, ...) writes down that this tab ran a step of the plan last, as /plan-execute does it."""
    folders = {}
    put(view, both(snap))
    monkeypatch.setattr(view, "find_plans", lambda tabs: folders)
    monkeypatch.setattr(today, "limits_left", lambda _: {})
    monkeypatch.setattr(today, "repo_of", lambda folder: folder.parent.parent.name)

    def write(name, at=0, repo="shop", **batch):
        folder = folders[name] = tmp_path / repo / "_plans" / name
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps({"title": name, "sessions": [{"id": "s01"}, {"id": "s02"}]}), encoding="utf-8")
        (folder / "run.ndjson").write_bytes(lines({"ts": stamp(NOW), "event": "status_changed", "article": "s01", "to": "DONE"}))
        (folder / "run_state.json").write_text(json.dumps({"last_batch": {"at": stamp(NOW + at), **batch}} if batch else {}), encoding="utf-8")

    return write


@pytest.fixture
def hidden(view, runs):  # noqa: F811
    """hidden() gives the plans whose question and job are not on the page: both go or both stay."""
    def look():
        view.read()
        state, every = view.state(), {"search-plan", "quiet-plan"}
        cards, jobs = {c["title"].removeprefix("shop: ") for c in state["cards"]} & every, {j["plan"] for j in state["jobs"]} & every
        assert cards == jobs and not [r for r in state["plans"] if r["repo"] == "shop" and r["shows"] == "still" and bool(r["job"]) != (r["plan"] in jobs)]
        return every - cards
    return look


def session(view, **facts):  # noqa: F811
    path = view.home / ".claude" / "sessions" / "asks.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **facts}), encoding="utf-8")


@pytest.mark.parametrize("status", ["idle", "busy"])
def test_the_recorded_tab_of_a_plan_that_asks_the_owner_hides_its_question_and_its_job(view, runs, hidden, status):  # noqa: F811
    session(view, status=status)
    runs("search-plan", orchestrator_session_id="asks")
    runs("quiet-plan", orchestrator_session_id="closed")
    assert hidden() == {"search-plan"}


@pytest.mark.parametrize("status", ["idle", "busy"])
def test_a_recorded_tab_that_does_not_ask_now_hides_nothing(view, runs, hidden, status):  # noqa: F811
    session(view, status=status)
    runs("search-plan", orchestrator_session_id="asks")
    add(view, said(time.time() - 100, "The tests run. Next: s02. Needs you: nothing."))
    assert hidden() == set()


def test_a_recorded_tab_that_got_its_answer_hides_nothing(view, runs, hidden):  # noqa: F811
    runs("search-plan", orchestrator_session_id="asks")
    assert hidden() == {"search-plan"}
    card = next(c for c in view.state()["cards"] if c["tab"] == "Health plan")
    assert view.pick({"card": card["id"], "seen": card["seen"], "key": "I1"}) is None and hidden() == set()                # on the page
    view.picks.unlink()
    assert hidden() == {"search-plan"}
    add(view, {"type": "user", "timestamp": stamp(time.time() - 100), "sessionId": "asks", "origin": {"kind": "human"}, "message": {"content": "I like the first one, but wait"}})
    assert hidden() == set()                                                                                               # in the tab


def test_a_tab_that_looks_like_the_tab_of_a_plan_hides_nothing(view, runs, hidden):  # noqa: F811
    """It asks the owner, names the plan, ran its commands and stands in its folder. The plan recorded no tab."""
    runs("search-plan")
    command = {"type": "tool_use", "name": "Bash", "input": {"command": "python3 skills/plan-execute/scripts/run.py status _plans/search-plan"}}
    session(view, cwd="/shop/.plan-worktrees/search-plan")
    add(view, *[{"type": "assistant", "timestamp": stamp(time.time() - 100), "message": {"content": [command]}}] * 9, said(time.time() - 90, LETTERED.replace("the health plan", "search-plan")))
    assert hidden() == set() and [r["tab"] for r in view.state()["plans"]] == ["Health plan"]


def test_a_recorded_tab_with_another_agent_hides_nothing(view, runs, hidden):  # noqa: F811
    """Its screen does not prove that it asks the owner."""
    view.agents = lambda: [{"session": "term_1", "name": "Other", "status": "idle", "changed": 1.0, "said_at": 1.0, "cwd": "/shop/.plan-worktrees/search-plan", "now": "Which one?",
                            "data": b"> /plan-execute _plans/search-plan --auto\nNeeds you: A1 or A2."}]
    runs("search-plan", orchestrator_terminal="term_1", orchestrator_session_id=None)
    assert hidden() == set() and [r["tab"] for r in view.state()["plans"]] == ["Other"]


def test_a_tab_hides_only_the_last_plan_that_it_ran_and_only_in_its_repository(view, runs, hidden):  # noqa: F811
    runs("search-plan", at=0, orchestrator_session_id="asks")
    runs("quiet-plan", at=60, orchestrator_session_id="asks")
    assert hidden() == {"quiet-plan"}
    runs("search-plan", at=90, repo="bakery", orchestrator_session_id="asks")
    assert hidden() == set()


def test_the_coordinator_tab_hides_no_plan(view, runs, hidden):  # noqa: F811
    runs("search-plan", orchestrator_session_id="boss")
    assert hidden() == set()


@pytest.mark.planted("scripts/run_board/today.py", 'if item.get("status") == "needs-you" and item["id"] not in labels', 'if item.get("status") != "needs-you" or item["id"] in labels')
@pytest.mark.parametrize("ledger, needs, shows", [
    ([], "", True), ([{"id": "aa11aa", "status": "done", "title": "Old index"}], "", False), ([], "The commit is 99aa11aa42.", True), ([], "This is follow-up aa11aa.", True), ([], "**Decision K: Follow-up aa11aa: which index goes?**\n- **K1:** the new\n- **K2:** the old\n", False)])
def test_the_alert_of_a_follow_up_has_its_card(view, snap, ledger, needs, shows):  # noqa: F811
    """With a ledger that lost it. When the ledger says that it is done, or a tab asks it, the alert is old."""
    view.ledger.write_text(json.dumps(ledger), encoding="utf-8")
    put(view, {**snap, "followups": [{"id": "aa11aa", "status": "needs-you", "title": "Old index", "needs_you": "A1 delete it; A2 keep it"}]})
    cards = add(view, *[said(time.time() - 100, LETTERED.replace("is not back yet.", "is not back yet. " + needs))] * bool(needs))["cards"]
    assert [[o["key"] for o in c["options"]] for c in cards if c["title"] == "Old index"] == [["A1", "A2"]] * shows


@pytest.mark.parametrize("old, new", [
    ("The review of", "This is like follow-up aa11aa (follow-up aa11aa). The review of"), ("The pull request stays open.", "Then follow-up aa11aa waits (follow-up aa11aa)."),
    ("Needs you: decision I.", "Needs you: decision I, before follow-up aa11aa."), ("Needs you: decision I.", "Needs you: decision I (follow-up aa11aa)."),
    ("the health plan?**", "the health plan?** (follow-up aa11aa)"), ("the health plan?**", "the health plan before follow-up aa11aa: yes or no?**"),
    ("do I merge the health plan?**", "Follow-up aa11aa waits, do I merge the health plan?**")])
def test_a_question_that_only_mentions_a_follow_up_hides_none(view, old, new):  # noqa: F811
    assert old in LETTERED
    assert "Old index" in [c["title"] for c in add(view, said(time.time() - 100, LETTERED.replace(old, new)))["cards"]]


def test_the_alert_of_a_follow_up_has_a_card_with_no_row_at_all(view, snap):  # noqa: F811
    view.ledger.unlink()
    put(view, snap)
    view.read()
    assert next(c for c in view.state()["cards"] if c["source"] == "Follow-up aa11aa")["title"] == "Follow-up aa11aa"


HOUR = 3600
DONE, OPEN = {"event": "status_changed", "article": "s01", "to": "DONE"}, {"event": "status_changed", "article": "s01", "to": "BLOCKED"}


@pytest.mark.parametrize("merged, read, events, shows", [
    (12, 0, [(9, DONE)], False), (None, 0, [(9, DONE)], True),
    (12, 0, [(9, DONE), (8, OPEN)], True),                                                             # open again, and the data job missed it
    (12, 1, [(9, DONE), (0.5, OPEN)], True), (12, 1, [(9, DONE), (0.5, OPEN), (0.4, DONE)], True),    # work since the data job ran, also when it is done
    (12, 1, [(9, DONE), (0.5, {"event": "lock_released"})], False),                                    # a clean-up is no work
    (12, 4, [(9, DONE)], True)])                                                                       # the data job does not run
def test_a_merged_plan_has_no_row_until_something_changes(view, snap, tmp_path, monkeypatch, merged, read, events, shows):  # noqa: F811
    """`read` and the events are in hours before now. A plan that stands still has the id of its job."""
    now, folder = time.time(), tmp_path / "shop" / "_plans" / "search-plan"
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"title": "Search", "sessions": [{"id": "s01"}]}), encoding="utf-8")
    (folder / "run.ndjson").write_bytes(lines(*[{"ts": stamp(now - at * HOUR), **e} for at, e in [(10, {**DONE, "to": "DOING"}), *events]]))
    snap["plans"][0]["merged_pull_request"] = merged
    view.snapshot.write_text(json.dumps({**snap, "generated_at": stamp(now - read * HOUR)}), encoding="utf-8")
    monkeypatch.setattr(view, "find_plans", lambda tabs: {"search-plan": folder})
    monkeypatch.setattr(today, "limits_left", lambda folders: {})
    monkeypatch.setattr(today, "repo_of", lambda folder: "shop")
    view.read()
    job = fleet_items.Items(snap, NOW).jobs[0]["id"]
    assert [r["job"] for r in view.state()["plans"] if r["shows"] == "still"] == [job] * shows and len(view.state()["plans"]) == shows


LONG = "Please make the search page faster, it takes nine seconds now."


@pytest.mark.parametrize("newest, found", [
    ("go on", LONG), ("/plan-execute the search plan with all its sessions, please", LONG), ("You have 3 orchestration messages waiting in the inbox of this tab.", LONG),
    ("<cross-session-message from=\"x\">Do this and that and all the rest</cross-session-message>", LONG), (LONG + " Also on the phone.", LONG + " Also on the phone.")])
def test_a_question_has_the_last_request_of_its_tab(view, newest, found):  # noqa: F811
    typed = [{"type": "user", "timestamp": stamp(time.time() - 1000 + i), "sessionId": "asks", "origin": {"kind": "human"}, "message": {"content": text}} for i, text in enumerate((LONG, newest))]
    cards = add(view, *typed, said(time.time() - 100, LETTERED))["cards"]
    assert next(c for c in cards if c["tab"] == "Health plan")["request"] == found
    assert next(c for c in cards if c["title"] == "Old index")["request"] is None


def test_the_answer_to_a_box_is_no_request():
    assert questions.request([(1.0, "s", "", LONG, '[{"question": "Which one?"}]')]) is None


def test_one_number_counts_the_open_questions(view):  # noqa: F811
    assert view.state()["waiting"] == 3 and questions.waiting([{"sent": None, "wrote": None}, {"sent": {}}, {"sent": {"key": "A1"}}, {"wrote": {"text": "x"}}]) == 2
