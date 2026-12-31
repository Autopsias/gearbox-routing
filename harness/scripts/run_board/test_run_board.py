"""Run Board: what it reads from processes, from govrun and from GitHub, and what its server refuses."""
import http.client
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_server  # noqa: E402
import ci_runs  # noqa: E402
import local_runs  # noqa: E402
import queue_line  # noqa: E402
from history import History, usual_of  # noqa: E402

BORN = "Sat Dec 26 17:00:00 2026"


def proc(command, ppid=1, born=BORN, gb=0.5, cores=1.0):
    """One row of the process table."""
    return ppid, born, command, gb, cores


T0 = time.mktime(time.strptime(BORN, "%a %b %d %H:%M:%S %Y"))


# --- processes ---------------------------------------------------------------------

@pytest.mark.parametrize("command, tool", [
    ("/usr/bin/python3 -m pytest -q tests", "pytest"),
    ("/x/bin/python3.14 -I /x/.venv/bin/pytest tests/test_a.py", "pytest"),
    ("uv run pytest tests", "pytest"),
    ("scripts/pytest-m -q tests", "pytest"),
    ("node (vitest 1)", "vitest"),
    ("cargo test --all", "cargo test"),
    ("claude -p run pytest on the tests folder", None),
    ("tail -f pytest.log", None),
    ("node /x/node_modules/.bin/playwright install", None),
])
def test_tool_of_names_only_a_process_that_is_a_test_tool(command, tool):
    assert local_runs.tool_of(command) == tool


@pytest.mark.parametrize("command, words", [
    ("python3 -m pytest -q scripts/fleet/test_schedule.py::test_a", "test_schedule.py"),
    ("python3 -m pytest a/test_a.py b/test_b.py", "2 test files"),
    ("python3 -m pytest -q tests/", "all of tests/"),
    ("python3 -m pytest", "the whole suite"),
    ("python3 -m pytest -q -m not slow", "the whole suite"),
    ("python3 -m pytest -q -m deployed_harness or macos_host", "only the tests marked deployed_harness or macos_host"),
    ("/r/scripts/pytest-m -m macos_host -q", "only the tests marked macos_host"),
])
def test_what_of(command, words):
    assert local_runs.what_of(command) == words


def test_title_of_a_queue_job_names_what_govrun_starts():
    wrap = "/x/Python /u/scripts/govrun.py --class ci --max-wait 0 "
    assert local_runs.title_of(wrap + "-- python3 /u/skills/run.py verify-run /p/_plans/a-1") == "run.py verify-run"
    assert local_runs.title_of(wrap + "/v/bin/python -m pytest -n 4 tests/test_a.py") == "pytest: test_a.py"
    assert local_runs.title_of("/x/Python /u/govrun.py -- bash /u/_plans/a/gate.sh /p/x") == "gate.sh"
    # `--remote-ok` takes no value, so the word after it is the next option, not its value.
    assert local_runs.inner("/x/Python /u/govrun.py --remote-ok --max-wait 0 uv run pytest -q") == "uv run pytest -q"
    assert local_runs.inner("/x/Python /u/govrun.py --max-wait=0 --remote-ok uv run pytest -q") == "uv run pytest -q"


def test_space_of_names_the_orca_space_before_the_plan_folder():
    assert local_runs.space_of("/u/orca/workspaces/gearbox/workspace-a/.plan-worktrees/p-1") == "workspace-a"
    assert local_runs.space_of("/u/gearbox/.plan-worktrees/p-1/tests") == "p-1"
    assert local_runs.space_of("/u/gearbox") is None


def test_repo_of_a_worktree_without_a_remote_is_the_main_folder(tmp_path):
    main, tree = tmp_path / "brain", tmp_path / "copy-1"
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    subprocess.run(["git", "-C", str(main), *who, "commit", "-q", "--allow-empty", "--no-verify", "-m", "x"], check=True)
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(tree)], check=True)
    assert local_runs.repo_of(str(tree)) == "brain"


# --- output ------------------------------------------------------------------------

def test_read_output_reads_the_percentage_the_failures_and_the_result():
    going = local_runs.read_output(Named(b"........F.......... [ 45%]\n.....E............. [ 62%]\n"))
    assert (going["percent"], going["failed"], local_runs.outcome(going)) == (62, 2, "ended")
    good = local_runs.read_output(Named(b"................... [100%]\n12 passed in 3.21s\n"))
    assert (good["percent"], local_runs.outcome(good)) == (100, "passed")
    bad = local_runs.read_output(Named(b"=== 1 failed, 11 passed in 3.21s ===\n"))
    assert local_runs.outcome(bad) == "failed"


class Named(io.BytesIO):
    """A file object whose size `os.fstat` can read."""

    def __init__(self, data):
        super().__init__(data)
        self.file = tempfile.TemporaryFile()
        self.file.write(data)
        self.file.flush()

    def fileno(self):
        return self.file.fileno()


# --- the queue and the usual times ---------------------------------------------------

@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A machine with an empty govrun, no sessions and no open files."""
    (tmp_path / "jobs").mkdir()
    monkeypatch.setattr(local_runs, "STATE", tmp_path)
    for name, value in {"GOVRUN_STATE_DIR": tmp_path, "GOVRUN_FREE_GB": 9, "GOVRUN_CPU_BUSY": 0.5}.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(local_runs, "SESSION_GLOBS", [])
    monkeypatch.setattr(local_runs, "open_files", lambda pids: {p: ("/work/repo-%d" % p, None) for p in pids})
    monkeypatch.setattr(local_runs, "repo_of", lambda folder: "me/" + folder.rsplit("/", 1)[-1])
    return tmp_path


def job(folder, pid, state, **more):
    (folder / "jobs" / ("%d.json" % pid)).write_text(json.dumps(
        {"pid": pid, "pid_start": BORN, "started_ns": pid, "state": state, "argv_hash": "h%d" % pid, **more}))


def line_of(machine, *waiting, free=9):
    """A board with one run that works (it ends at T0 + 700) and these waiting ones, as (pid, usual seconds, facts)."""
    job(machine, 11, "running", deadline=T0 + 3700, max_run=3600, cores=4, gb=3.0)
    for pid, _, facts in waiting:
        job(machine, pid, "queued", **{"cores": 4, "gb": 3.0, "waits_for": "turn", **facts})
    table = {pid: proc("python3 -m pytest tests") for pid in (11, *(w[0] for w in waiting))}
    board = local_runs.LocalRuns(History(None, {"h11": [600], **{"h%d" % pid: [usual] for pid, usual, _ in waiting if usual}}))
    return board, lambda: {r["id"].split("-")[1]: r for r in board.scan(T0 + 200, table)}


def test_the_line_says_who_is_next_why_it_waits_and_when_it_starts(machine, monkeypatch):
    monkeypatch.setenv("GOVRUN_FREE_GB", "4")
    _, scan = line_of(machine, (12, 300, {"waits_for": "memory", "gb": 2.3}), (13, 100, {}), (14, None, {}), (15, 50, {}))
    runs = scan()
    assert (runs["11"]["started_at"], runs["11"]["eta"], runs["11"]["used_gb"]) == (T0 + 100, T0 + 700, 0.5)
    assert [runs[p]["position"] for p in ("12", "13", "14", "15")] == [1, 2, 3, 4]
    assert runs["12"]["waits_for"] == "It needs 2.3 GB of memory, and 2.0 GB is free for tests."
    assert (runs["12"]["starts_at"], runs["12"]["eta"]) == (T0 + 700, T0 + 1000)           # the end of 11 gives its 0.5 GB back
    assert (runs["13"]["starts_at"], runs["13"]["eta"]) == (T0 + 1000, T0 + 1100)
    assert (runs["14"]["starts_at"], runs["14"]["eta"]) == (T0 + 1100, None)               # never seen before: no invented end
    assert runs["15"]["starts_at"] is None                                                 # no memory while 14 runs, for a time nobody knows


def test_a_run_that_fits_and_still_waits_says_why(machine, monkeypatch):
    monkeypatch.setenv("GOVRUN_FREE_GB", "4")
    _, scan = line_of(machine, (12, 300, {"waits_for": "memory", "gb": 2.3}), (13, 100, {"gb": 1.0}), (14, 100, {}))
    runs = scan()
    assert runs["13"]["waits_for"] == "It needs 1.0 GB of memory. It cannot pass the runs before it any more."
    assert runs["14"]["waits_for"] == "It needs 3.0 GB of memory."


def test_two_places_are_used_at_once_and_no_third(machine, monkeypatch):
    monkeypatch.setenv("GOVRUN_FREE_GB", "90")
    _, scan = line_of(machine, (12, 300, {}), (13, 100, {}))
    runs = scan()
    assert [runs[p]["starts_at"] for p in ("12", "13")] == [T0 + 200, T0 + 500]


def test_a_run_without_a_slot_waits_for_cores_only(machine, monkeypatch):
    monkeypatch.setenv("GOVRUN_FREE_GB", "90")
    _, scan = line_of(machine, (12, 300, {"slot": False, "cores": 1, "waits_for": "place"}))
    assert scan()["12"]["waits_for"] == "It starts when 1 processor cores are free."


def test_a_run_that_started_keeps_nothing_of_its_wait(machine):
    _, scan = line_of(machine, (12, 300, {"waits_for": "cpu"}))
    waited = scan()["12"]
    assert (waited["position"], waited["waits_for"]) == (1, "It waits for a calmer processor, but not longer than 5 minutes.")
    job(machine, 12, "running", deadline=T0 + 3800, max_run=3600, cores=4, gb=3.0, waits_for=None)
    started = scan()["12"]
    assert [started[k] for k in ("state", "position", "waits_for", "starts_at", "eta")] == ["running", None, None, None, T0 + 500]


def test_a_click_changes_the_order_and_a_wrong_one_changes_nothing(machine):
    board, scan = line_of(machine, (12, 300, {}), (13, 100, {"aws": True}), (14, 100, {}))
    (machine / "jobs" / "15.json").write_text(json.dumps({"pid": 15, "pid_start": BORN, "started_ns": 15, "state": "queued", "argv_hash": "old"}))
    table = {p: proc("python3 -m pytest tests") for p in (11, 12, 13, 14, 15)}
    runs = {r["id"].split("-")[1]: r for r in board.scan(T0 + 200, table)}

    def click(action, pid):
        problem = queue_line.click(action, runs[pid]["ticket"], list(runs.values()))
        return problem, {p: r["position"] for p, r in ((r["id"].split("-")[1], r) for r in board.scan(T0 + 200, table)) if r["state"] == "queued"}
    assert click("first", "14") == (None, {"14": 1, "12": 2, "13": 3, "15": 4})
    assert click("first", "13") == (None, {"13": 1, "14": 2, "12": 3, "15": 4})            # the last click wins
    assert click("hold", "13") == (None, {"13": None, "14": 1, "12": 2, "15": 3})
    assert click("release", "13") == (None, {"14": 1, "12": 2, "13": 3, "15": 4})
    assert (machine / "order.json").stat().st_mode & 0o077 == 0
    before = (machine / "order.json").read_text()
    for action, pid in (("aws", "12"), ("first", "11"), ("first", "15"), ("kill", "12")):   # no AWS, it runs, an old govrun, no such action
        problem, _ = click(action, pid)
        assert problem and (machine / "order.json").read_text() == before
    assert queue_line.click("first", "../../x", list(runs.values())) and queue_line.click("first", None, []) and queue_line.click(None, None, [])
    assert click("aws", "13")[0] is None and json.loads((machine / "order.json").read_text())["aws"] == [runs["13"]["ticket"]]


def test_a_run_that_has_its_place_is_first_and_offers_no_choice(machine):
    board, scan = line_of(machine, (12, 300, {}), (13, 100, {"placed": True, "waits_for": "place"}))
    runs = scan()
    ticket = runs["13"]["ticket"]
    (machine / "order.json").write_text(json.dumps({"first": [runs["12"]["ticket"]], "aws": [ticket], "hold": {ticket: time.time() + 60}}))
    runs = scan()
    assert [(runs[p]["position"], runs[p]["steerable"]) for p in ("13", "12")] == [(1, False), (2, True)]
    assert (runs["13"]["hold_until"], runs["13"]["to_aws"]) == (None, False)
    assert runs["13"]["waits_for"] == "It has its place. It starts when 4 processor cores are free."
    assert queue_line.click("hold", ticket, list(runs.values())) == "This run has its place already."


def test_the_memory_a_job_really_used_is_kept_for_its_next_run(machine):
    board, _ = line_of(machine)
    job(machine, 11, "running", deadline=T0 + 3700, max_run=3600, cores=4, gb=3.0, size_key="s11")
    for gb in (0.5, 2.5, 1.0):                # the worker below the job counts too
        board.scan(T0 + 200, {11: proc("python3 -m pytest tests"), 12: proc("python3 -m pytest worker", ppid=11, gb=gb)})
    board.scan(T0 + 400, {1: proc("launchd", ppid=0)})
    assert json.loads((machine / "usual.json").read_text()) == {"s11": {"gb": 3.0, "seen": [3.0]}}
    (machine / "usual.json").write_text("[broken")
    local_runs.remember_size("h11", 1)
    assert json.loads((machine / "usual.json").read_text())["h11"]["gb"] == 1


def test_who_uses_this_mac(machine):
    app = "/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Helper.app/Contents/MacOS/Helper --type=x"
    board, _ = line_of(machine)
    board.scan(T0 + 200, {11: proc("python3 -m pytest tests"), 12: proc("node (vitest 1)", gb=1.5, cores=2.0), 13: proc(app, gb=4.0), 14: proc(app, gb=2.0, ppid=13), 15: proc("claude -p x")})
    assert board.used == {"queue": [0.5, 1.0], "tests": [1.5, 2.0], "rest": [6.5, 3.0]}
    assert board.apps == [{"name": "Google Chrome", "gb": 6.0}, {"name": "claude", "gb": 0.5}]


def test_a_record_of_a_dead_process_is_not_a_run(machine):
    job(machine, 11, "running")
    assert local_runs.LocalRuns(History(None)).scan(T0 + 60, {11: proc("vim", born="Sat Dec 26 17:30:00 2026")}) == []


def test_an_ended_run_teaches_its_duration_and_a_failed_ps_ends_nothing(machine):
    past = History(None)
    board = local_runs.LocalRuns(past)
    table = {21: proc("python3 -m pytest tests"), 22: proc("python3 -m pytest worker", ppid=21)}
    (run,) = board.scan(T0 + 60, table)
    assert run["id"] == "mac-21-%d" % T0      # the child belongs to its parent
    with pytest.raises(OSError, match="ps gave no process list"):
        board.scan(T0 + 70, {})
    assert len(board.runs()) == 1
    assert board.scan(T0 + 90, {1: proc("launchd", ppid=0)}) == []
    ended = past.recent(T0 + 100)[0]
    assert (ended["state"], ended["finished_at"]) == ("ended", T0 + 90)
    assert past.usual(run)["typical"] == 90


@pytest.mark.parametrize("words", ["--api-key hunter2", "--db-password=hunter2", "MY_TOKEN=hunter2", "--url https://me:hunter2@host/x"])
def test_a_secret_in_a_command_is_neither_shown_nor_stored(machine, tmp_path, words):
    store = tmp_path / "h.json"
    board = local_runs.LocalRuns(History(store))
    (run,) = board.scan(T0 + 60, {21: proc("python3 -m pytest %s tests/test_a.py" % words)})
    assert "hunter2" not in json.dumps({k: v for k, v in run.items() if k[0] != "_"}) and "tests/test_a.py" in run["command"]
    board.scan(T0 + 90, {1: proc("launchd", ppid=0)})
    assert "test_a.py" in store.read_text() and "hunter2" not in store.read_text()


def test_the_percentage_beats_the_usual_time():
    run = {"key": "k", "started_at": 1000, "output": {"percent": 50}}
    past = History(None, {"k": [10]})
    past.estimate(run, 1100)
    assert (run["eta"], run["eta_from"]) == (1200, "output")
    run["output"] = {}
    past.estimate(run, 1100)
    assert (run["eta"], run["eta_from"]) == (1010, "usual")


def test_history_survives_a_restart_and_a_damaged_file(tmp_path):
    store = tmp_path / "h.json"
    run = {"key": "k", "state": "passed", "finished_at": time.time(), "_handle": object()}
    History(store).add(run, 40)
    again = History(store)
    assert again.usual(run)["count"] == 1 and store.stat().st_mode & 0o077 == 0 and "_handle" not in again.recent()[0]
    store.write_text("{broken")
    assert History(store).recent() == []


def test_usual_of():
    assert usual_of([]) is None
    assert usual_of([10, 20, 30, 1000]) == {"typical": 25, "low": 20, "high": 30, "count": 4}


# --- GitHub ------------------------------------------------------------------------

def ci_job(name, state="running", queued=0, start=10, end=None, place="aws"):
    return {"name": name, "state": state, "place": place, "machine": None, "url": None, "steps": [],
            "queued_at": queued, "started_at": start, "finished_at": end}


def test_place_and_state_of_a_job():
    assert ci_runs.place_of({"labels": ["runs-on=1/runner=2cpu"]}) == "aws"
    assert ci_runs.place_of({"labels": ["self-hosted", "macOS"]}) == "mac"
    assert ci_runs.size_of({"labels": ["runs-on=1/cpu=8/ram=32/family=m8a+m8i"]}) == {"cores": 8, "gb": 32}
    assert ci_runs.size_of({"labels": ["runs-on=1/runner=2cpu"]}) is None and ci_runs.size_of({"labels": ["ubuntu-latest"]}) is None
    assert ci_runs.place_of({"labels": ["ubuntu-latest"]}) == "github"
    assert ci_runs.state_of({"status": "completed", "conclusion": "timed_out"}) == "failed"
    assert ci_runs.state_of({"status": "completed", "conclusion": "anything new"}) == "cancelled"
    assert ci_runs.state_of({"status": "in_progress"}) == "running"


def test_a_live_run_gets_its_end_and_the_jobs_still_to_come():
    good = [ci_job("tests", "passed", 500, 510, 610), ci_job("report", "passed", 610, 615, 620)]
    shape = {"runs": [120, 130, 140], "jobs": ci_runs.learn([(500, good), (500, good)])}
    run = {"queued_at": 1000, "state": "queued", "jobs": [ci_job("tests", "running", 1000, 1020), ci_job("lint", "skipped", 1000, 1000, 1000)]}
    ci_runs.estimate(run, shape, 1050)
    tests, _, report = run["jobs"]
    assert (run["state"], run["started_at"], run["eta"]) == ("running", 1020, 1130)
    assert tests["eta"] == 1120
    assert (report["state"], report["starts_at"], report["eta"]) == ("to come", 1115, 1120)


def test_a_queued_run_has_no_start_time_even_with_skipped_jobs():
    shape = {"runs": [120], "jobs": ci_runs.learn([(500, [ci_job("tests", "passed", 500, 510, 610)])])}
    run = {"queued_at": 1000, "state": "queued", "jobs": [ci_job("tests", "queued", 1000, None), ci_job("lint", "skipped", 1000, 1000, 1000)]}
    ci_runs.estimate(run, shape, 1005)
    assert (run["state"], run["started_at"]) == ("queued", None)
    assert (run["jobs"][0]["starts_at"], run["jobs"][0]["eta"]) == (1010, 1110)


def test_a_run_with_no_active_job_waits_and_a_mac_job_has_no_invented_start():
    shape = {"runs": [120], "jobs": ci_runs.learn([(500, [ci_job("mac build", "passed", 500, 510, 610, place="mac")])])}
    run = {"queued_at": 1000, "state": "running", "jobs": [ci_job("lint", "passed", 1000, 1010, 1040), ci_job("mac build", "queued", 1000, None, place="mac")]}
    ci_runs.estimate(run, shape, 1100)
    assert (run["state"], run["started_at"], run["idle_since"], run["eta"]) == ("queued", 1010, 1040, None)
    assert run["jobs"][1]["eta"] is None


def test_why_a_job_waits():
    waiting = ci_job("build", "queued", place="mac")
    run = {"repo": "me/a", "title": "ci", "jobs": [waiting]}
    busy = {"repo": "me/a", "title": "nightly", "branch": "main", "jobs": [{**ci_job("scan", place="mac"), "machine": "runner-1"}]}
    assert ci_runs.why_waiting(ci_job("x"), run, [run], {}) == "AWS starts a machine for it."
    assert ci_runs.why_waiting(waiting, run, [run, busy], {}) == "The Mac runner runner-1 is busy with scan of nightly (branch main)."
    assert "offline" in ci_runs.why_waiting(waiting, run, [run], {"runner-1": False})
    assert ci_runs.why_waiting(waiting, run, [run], {"runner-1": True}) == "It waits for a free Mac runner."


def answer(code, head, body=""):
    return subprocess.CompletedProcess([], code, head + "\r\n\r\n" + body, "gh: HTTP 502" if code else "")


def test_github_keeps_the_last_good_answer(monkeypatch):
    replies = [answer(0, 'HTTP/2.0 200 OK\r\nEtag: "a"\r\nX-Ratelimit-Remaining: 40', '{"n": 1}'),
               answer(1, "HTTP/2.0 304 Not Modified"), answer(1, "HTTP/2.0 502 Bad Gateway")]
    asked = []
    monkeypatch.setattr(ci_runs.subprocess, "run", lambda cmd, **_: asked.append(cmd) or replies.pop(0))
    api = ci_runs.GitHub()
    assert api.get("p") == {"n": 1} and api.left == 40
    assert api.get("p") == {"n": 1} and not api.errors and 'If-None-Match: "a"' in asked[1]
    assert api.get("p") == {"n": 1} and api.errors == {"p": "gh: HTTP 502"}


def test_a_live_run_shows_before_the_slow_facts_and_a_busy_repo_is_asked_first(monkeypatch):
    now, reads = time.time(), []
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 60))

    def raw(n, status):
        return {"id": n, "name": "ci", "workflow_id": 1, "event": "push", "status": status, "conclusion": "success" if status == "completed" else None,
                "created_at": stamp, "run_started_at": stamp, "updated_at": stamp, "run_attempt": 1}

    def get(path):
        reads.append((path, [r["id"] for r in board.runs.get("me/a", [])]))
        return {"workflow_runs": [raw(1, "completed"), raw(2, "in_progress")] if "runs?per_page" in path else [], "jobs": []}
    board = ci_runs.CiRuns(History(None))
    monkeypatch.setattr(board.api, "get", get)
    board._guarded("me/a")
    ended = next(shown for path, shown in reads if "/runs/1/jobs" in path)
    assert len(ended) == 1 and len(board.runs["me/a"]) == 2          # the live run was on the page before this question
    assert len(board.snapshot()[0]) == 1 and board.asked == set()
    order = []
    monkeypatch.setattr(board.pool, "submit", lambda work, *repo: order.extend(repo))
    board.repos, board.repos_at, board.due = [("me/quiet", 1), ("me/new", now), ("me/a", now - 9)], now, {}
    board.tick(now)
    assert order == ["me/a", "me/new", "me/quiet"]
    board.tick(now)
    assert len(order) == 3 and board.health()["waits"] == 2          # nobody asks twice, and two repos have no answer yet


# --- the server --------------------------------------------------------------------

def test_model_trials_of_one_session_are_one_run():
    def trial(n, **more):
        return {"id": str(n), "repo": board_server.EVALUATIONS, "session": "s", "title": "t%d" % n, "state": "running", "place": "mac",
                "queued_at": n, "started_at": n, "eta": None, **more}
    other = {"id": "o", "repo": "me/a", "session": "s"}
    kept, group = board_server.group_evaluations([trial(2), other, trial(1)])
    assert kept is other and group["title"] == "2 tests of model trials" and group["started_at"] == 1
    assert group["finished_at"] is None
    assert board_server.group_evaluations([trial(1, finished_at=5), trial(2, finished_at=4)])[0]["finished_at"] == 5


def test_a_repeated_test_is_one_ended_row():
    def ended(n, state="ended", place="mac"):
        return {"id": str(n), "place": place, "repo": "me/a", "title": "t", "session": "s", "state": state, "finished_at": n}
    rows = board_server.fold_repeats([ended(9), ended(8), ended(7, "failed"), ended(6), ended(5, place="aws"), ended(4, place="aws")])
    assert [(r["finished_at"], r["times"]) for r in rows] == [(9, 3), (7, 1), (5, 1), (4, 1)]


def test_an_old_github_answer_does_not_show_a_live_run(tmp_path, monkeypatch):
    monkeypatch.setattr(local_runs, "past_queue_durations", dict)
    board = board_server.Board(tmp_path / "h.json", tmp_path / "c.ndjson")
    run = {"id": "ci-1", "run_id": 1, "kind": "ci", "repo": "me/a", "workflow": 1, "event": "push", "branch": "main", "state": "running",
           "queued_at": 1, "finished_at": None, "held": None, "jobs": [ci_job("tests")]}
    board.ci.runs = {"me/a": [run]}
    board.ci.read_at["me/a"] = time.time() - 5
    assert [r["id"] for r in board.state()["runs"]] == ["ci-1"]
    board.ci.read_at["me/a"] = time.time() - 300
    state = board.state()
    assert state["runs"] == [] and state["github"]["old"]


def test_a_queue_job_that_aws_runs_is_one_row_on_aws(machine, tmp_path, monkeypatch):
    monkeypatch.setattr(local_runs, "past_queue_durations", dict)
    monkeypatch.setattr(local_runs, "remote_index", lambda: {1: {"pid": 12, "session_id": None, "branch": "b", "target": "pytest", "folder": ""}})
    board = board_server.Board(tmp_path / "h.json", tmp_path / "c.ndjson")
    job(machine, 12, "queued", waits_for="aws")
    monkeypatch.setattr(local_runs, "processes", lambda: {12: proc("scripts/pytest-m -q tests")})
    board.scan_mac()
    run = {"id": "ci-1", "run_id": 1, "place": "aws", "kind": "ci", "repo": "me/a", "workflow": 1, "event": "workflow_dispatch", "branch": "x", "state": "running",
           "queued_at": 1, "finished_at": None, "held": None, "jobs": [ci_job("tests")]}
    assert [r["why"] for r in board.state()["runs"]] == ["aws"]                    # GitHub does not show it yet
    board.ci.runs, board.ci.read_at["me/a"] = {"me/a": [run]}, time.time() - 5
    assert [(r["id"], r["target"]) for r in board.state()["runs"]] == [("ci-1", "pytest: all of tests/")]
    job(machine, 12, "queued", waits_for="memory")                                 # AWS gave no result, so it waits here
    board.scan_mac()
    assert {r["id"].split("-")[0] for r in board.state()["runs"]} == {"mac", "ci"}


def test_a_test_inside_a_ci_job_is_listed_once():
    live = [{"jobs": [{"machine": "mac-1", "state": "running"}]}]
    mine, ci = {"ci_runner": None}, {"ci_runner": "mac-1"}
    assert board_server.join_ci([mine, ci], live) == [mine]
    assert board_server.join_ci([mine, ci], []) == [mine, ci]


class StillBoard(board_server.Board):
    def __init__(self):
        """Read nothing."""
        self.token, self.clicks, self.today, self.coordinator = "t0ken", [], self, self
        self.starts = SimpleNamespace(start=self.pick)
        self.projects = SimpleNamespace(page=lambda path: ("A project", "<h1>A</h1>", 1.0) if path == "/projects/a" else None, open=lambda body: None if body.get("file") == 0 else "gone")

    def pick(self, body):
        return "closed" if body.get("card") == "gone" else None

    visit = pick

    def check(self, body):
        self.clicks.append("check")

    def today_state(self):
        return {"cards": []}

    def count(self):
        pass

    reread = count

    def click(self, body):
        self.clicks.append(body)
        return "no" if "bad" in (body.get("action"), body.get("do")) else None

    def state(self):
        return {"now": 1}


@pytest.fixture
def port():
    server = board_server.Server(("127.0.0.1", 0), board_server.Handler)
    server.board = StillBoard()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def ask(port, method, path, host=None):
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    link.request(method, path, headers={"Host": host or "127.0.0.1:%d" % port})
    reply = link.getresponse()
    return reply.status, reply.read(), reply.headers


def test_the_server_serves_the_page_and_nothing_else(port):
    assert ask(port, "GET", "/state.json")[1] == b'{"now": 1}'
    for path in board_server.FILES:
        status, body, headers = ask(port, "GET", path)
        assert status == 200 and body and "script-src 'self'" in headers["Content-Security-Policy"]
        assert headers["X-Frame-Options"] == "DENY" and "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert ask(port, "GET", "/../board_server.py")[0] == 404
    assert ask(port, "GET", "/state.json", host="evil.example:%d" % port)[0] == 403
    assert ask(port, "GET", "/today.json")[1] == b'{"cards": []}'
    assert all(b'content="t0ken"' in ask(port, "GET", path)[1] for path in ("/", "/runs", "/projects/a"))


def test_only_this_page_can_click(port):
    own = {"Host": "127.0.0.1:%d" % port, "Origin": "http://127.0.0.1:%d" % port, "Content-Type": "application/json", "X-Board-Token": "t0ken"}

    def post(body='{"action": "first"}', path="/order", **change):
        link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        link.request("POST", path, body, {k: v for k, v in {**own, **{k.replace("_", "-"): v for k, v in change.items()}}.items() if v})
        return link.getresponse().status
    assert [post(), post('{"action": "bad"}')] == [200, 409]
    assert [post('{"card": "c"}', "/pick"), post('{"card": "gone"}', "/pick"), post('{"card": "c"}', "/pick", X_Board_Token="x")] == [200, 409, 403]
    assert [post("{}", "/check"), post("{}", "/check", X_Board_Token="x")] == [200, 403]
    assert [post('{"card": "c"}', "/visit"), post('{"card": "gone"}', "/visit"), post('{"card": "c"}', "/visit", X_Board_Token="x")] == [200, 409, 403]
    assert [post('{"file": 0}', "/open"), post('{"file": 7}', "/open"), post('{"file": 0}', "/open", X_Board_Token="x"), post('{"file": 0}', "/open", Origin="http://evil.example")] == [200, 409, 403, 403]
    order = json.dumps({"do": "order", "text": "é" * 2000}, ensure_ascii=False).encode()
    assert [post(order, "/coordinator"), post('{"do": "bad"}', "/coordinator"), post(order, "/coordinator", X_Board_Token="x"), post(order, "/coordinator", Origin=None),
            post(order, "/coordinator", Host="evil.example")] == [200, 409, 403, 403, 403]
    assert [post(Origin="http://evil.example"), post(Origin=None), post(X_Board_Token="x"), post(X_Board_Token=None), post(Content_Type="text/plain"),
            post(Host="evil.example")] == [403] * 6
    assert [post("["), post("[1]"), post('{"a": "%s"}' % ("x" * board_server.MAX_BODY)), post(path="/x")] == [400, 400, 400, 404]


@pytest.mark.parametrize("html, script", [("/", "/today.js"), ("/runs", "/board.js")])
def test_the_page_has_nothing_inline_that_its_own_policy_blocks(html, script):
    page = board_server.FILES[html][0].read_text(encoding="utf-8") + board_server.FILES[script][0].read_text(encoding="utf-8")
    assert "{{token}}" in page and "style=" not in page and "onclick" not in page and "<script>" not in page


PLUGIN = "scripts/run_board/orca/main.mjs"
NO_NEW_TAB = pytest.mark.planted(PLUGIN, "  await run('create', '--url', PAGE, ...here, '--focus')\n", "")


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
@pytest.mark.parametrize("workspace, tabs, dead, calls", [
    pytest.param("identity:wt2:local:w", [], False, ["list", "create"], id="no-tab", marks=pytest.mark.planted(PLUGIN, "workspace.startsWith('identity:') ? workspace : ", "")),
    pytest.param("r::/w", ["https://example.com/", "{page}#plans-part"], False, ["list", "switch p1"], id="open-tab", marks=pytest.mark.planted(PLUGIN, "    if (shown) return\n", "")),
    pytest.param("r::/w", ["{page}"], True, ["list", "switch p0", "create"], id="closed-tab", marks=NO_NEW_TAB),       # Orca still lists a tab that just closed
    pytest.param("", [], False, [], id="no-workspace", marks=pytest.mark.planted(PLUGIN, "  if (!workspace) return", "  if (false) return"))])
def test_the_shortcut_in_orca_shows_the_page_in_the_workspace_on_the_screen(workspace, tabs, dead, calls):
    page = "http://127.0.0.1:%d/" % board_server.PORT
    given = json.dumps({"workspace": workspace, "dead": dead, "tabs": [{"browserPageId": "p%d" % i, "url": t.replace("{page}", page)} for i, t in enumerate(tabs)]})
    script = """
        const { show } = await import(process.argv[1]), given = JSON.parse(process.argv[2]), calls = []
        const said = await show(given.workspace, async (...a) => {
          calls.push(a)
          if (a[0] === 'switch' && given.dead) throw new Error('no answer')
          return { tabs: given.tabs }
        })
        console.log(JSON.stringify({ said, calls }))"""
    out = json.loads(subprocess.run(["node", "--input-type=module", "-e", script, "--", str(Path(__file__).with_name("orca") / "main.mjs"), given],
                                    capture_output=True, text=True, check=True, timeout=30).stdout)
    here = ["--worktree", "identity:wt2:local:w" if workspace.startswith("identity:") else "id:r::/w"]      # the two names that `orca browser tab` accepts
    full = {"list": ["list", *here], "create": ["create", "--url", page, *here, "--focus"], **{"switch p%d" % i: ["switch", "--page", "p%d" % i, *here, "--focus"] for i in range(2)}}
    assert out["calls"] == [full[c] for c in calls] and bool(out.get("said")) is (not workspace)
