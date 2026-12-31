"""coordinate_state finds the plans with real work, also in a linked worktree that no list names."""
import json
import os
import subprocess
import time
from datetime import datetime, timezone

import coordinate_state as cs
import pytest


def log(root, plan, *rows):
    folder = root / "_plans" / plan
    folder.mkdir(parents=True)
    lines = [json.dumps({"ts": datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat(), "event": event})
             for age, event in rows]
    (folder / "run.ndjson").write_bytes("\n".join(["not json", *lines]).encode() + b"\n\xff{bad byte")
    return folder


def test_plan_in_an_unlisted_linked_worktree_is_found(tmp_path):
    main, linked = tmp_path / "main", tmp_path / "linked"
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null"]
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    subprocess.run(["git", "-C", str(main), *ident, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(linked)], check=True)
    folder = log(linked, "hidden", (60, "gate_run"))
    found, unreadable = cs.plans_with_work(cs.checkouts([str(main)]), time.time() - 3600)
    assert found["hidden"][0].resolve() == folder.resolve() and not unreadable


def test_only_real_work_counts(tmp_path):
    log(tmp_path, "working", (60, "dispatch_started"))
    log(tmp_path, "cleaned", (7200, "mark_done"), (60, "sweep_lock_removed"))
    log(tmp_path, "finished", (120, "mark_done"), (60, "plan_finish"))
    log(tmp_path, "reopened", (120, "plan_finish"), (60, "dispatch_started"))
    found, _ = cs.plans_with_work([str(tmp_path)], time.time() - 3600)
    assert set(found) == {"working", "reopened"}


def test_newest_copy_of_a_plan_counts(tmp_path):
    old = log(tmp_path / "a", "same", (1800, "dispatch_started"))
    new = log(tmp_path / "b", "same", (60, "gate_run"))
    os.utime(old / "run.ndjson", (time.time() - 1800, time.time() - 1800))
    found, _ = cs.plans_with_work([str(tmp_path / "b"), str(tmp_path / "a")], time.time() - 3600)
    assert found["same"][0] == new


@pytest.mark.parametrize("ends, counts", [("plan_finish", None), ("gate_run", "work")], ids=["finished", "at-work"])
def test_a_clock_notice_in_the_main_folder_hides_no_other_copy(tmp_path, ends, counts):
    main, copy = log(tmp_path / "main", "register", (30, "plan_clock_notice")), log(tmp_path / "work", "register", (900, "dispatch_started"), (600, ends))
    with (main / "run.ndjson").open("ab") as f:
        f.write(b"\n" + json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "event": "auto_decision", "kind": "plan_clock_notice"}).encode())
    os.utime(copy / "run.ndjson", (time.time() - 600, time.time() - 600))
    found, _ = cs.plans_with_work([str(tmp_path / "main"), str(tmp_path / "work")], time.time() - 3600)
    assert {name: folder for name, (folder, _) in found.items()} == ({"register": copy} if counts else {})


def test_a_tab_is_reported_once_when_it_stops(tmp_path, monkeypatch):
    now = time.time()
    folder = tmp_path / ".claude" / "sessions"
    folder.mkdir(parents=True)
    rows = {"asks": ("idle", 200), "between turns": ("idle", 10), "own job": ("shell", 200), "works": ("busy", 9000),
            "job left behind": ("shell", 3700), "old stop": ("idle", 9000), "me": ("idle", 200), "closed": ("idle", 200)}
    for name, (state, age) in rows.items():
        (folder / f"{name}.json").write_text(json.dumps(
            {"sessionId": name, "name": name, "kind": "interactive", "status": state,
             "statusUpdatedAt": (now - age) * 1000}), encoding="utf-8")
    (folder / "half.json").write_text("{", encoding="utf-8")
    monkeypatch.setattr(cs, "runs", lambda rec: rec["name"] != "closed")
    assert [r[0] for r in cs.stopped(now - 300, now, tmp_path, "me")] == ["job left behind", "asks"]
    assert cs.stopped(now, now + 30, tmp_path, "me") == []


def said(kind, at, content, **more):
    stamp = datetime.fromtimestamp(at, timezone.utc).isoformat()
    return json.dumps({"type": kind, "timestamp": stamp, "message": {"content": content}, **more}).encode()


def test_a_question_counts_until_the_owner_answers():
    ask = said("assistant", 100, [{"type": "text", "text": "Pick.\n\nNext: merge. Needs you: I1 or I2."}])
    box = said("assistant", 100, [{"type": "tool_use", "id": "t", "name": "AskUserQuestion", "input": {"questions": []}}])
    works_on = said("assistant", 200, [{"type": "text", "text": "One test failed. I look for the cause."}])
    nothing_new = said("assistant", 200, [{"type": "text", "text": "Needs you: nothing new."}])
    notice = said("user", 200, "<task-notification>done</task-notification>")
    typed = said("user", 300, "I1", origin={"kind": "human"})
    closed = said("assistant", 300, [{"type": "text", "text": "**Needs you:** nothing."}])
    for later in (b"{half", works_on, nothing_new, notice):
        assert cs.question(b"\n".join([ask, later])) == (100, "I1 or I2.")
    assert cs.question(b"\n".join([box, works_on]))[1].startswith("question box")
    for end in (typed, closed):
        assert cs.question(b"\n".join([ask, works_on, end])) is None
    refused = said("user", 150, [{"type": "tool_result", "tool_use_id": "t", "is_error": True, "content": "Ask in text."}])
    assert cs.question(b"\n".join([box, refused])) is None and cs.question(b"\n".join([ask, box, refused])) == (100, "I1 or I2.")


@pytest.mark.parametrize("words, closes", [
    ("check and eta", False), ("Are we sure that the tests measure the right thing?", False), ("i1, and keep the branch", False), ("i1", True), ("Yes, merge", True),
    ("done", True), ("2", True), ("C", True), ("b, and book the rest", False)])
def test_only_an_answer_closes_a_question(words, closes):
    ask = said("assistant", 100, [{"type": "text", "text": "Next: the runs. Needs you: the sign-in above."}])
    wrote = said("user", 200, words, origin={"kind": "human"})
    nothing_new = said("assistant", 300, [{"type": "text", "text": "Needs you: nothing new."}])
    assert (cs.question(b"\n".join([ask, wrote, nothing_new])) is None) is closes


@pytest.mark.planted("scripts/coordinate_state.py", "PLAIN.fullmatch(", "PLAIN.match(")
def test_a_sentence_that_starts_with_a_is_not_the_answer_a():
    ask = said("assistant", 100, [{"type": "text", "text": "Needs you: A or B."}])
    assert cs.question(b"\n".join([ask, said("user", 200, "a new session?", origin={"kind": "human"})])) == (100, "A or B.")


def test_a_tab_that_asks_and_works_on_is_reported(tmp_path, monkeypatch):
    (tmp_path / ".claude" / "sessions").mkdir(parents=True)
    (tmp_path / ".claude" / "projects" / "p").mkdir(parents=True)
    for name in ("asks", "me", "closed"):
        (tmp_path / ".claude" / "sessions" / f"{name}.json").write_text(json.dumps(
            {"sessionId": name, "name": name, "kind": "interactive", "status": "busy", "statusUpdatedAt": 1}), encoding="utf-8")
        (tmp_path / ".claude" / "projects" / "p" / f"{name}.jsonl").write_bytes(
            said("assistant", 100, [{"type": "text", "text": "Needs you: decision D."}]))
    monkeypatch.setattr(cs, "runs", lambda rec: rec["name"] != "closed")
    assert cs.questions(tmp_path, "me") == [("asks", "busy", 100, "decision D.")]


def test_slow_work_ends_the_wait(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cs, "PICKS", tmp_path / "none")
    monkeypatch.setattr(cs, "ALIVE", tmp_path / "dispatch" / "coordinator-alive")
    monkeypatch.setattr(cs.alarm, "TOLD", tmp_path / "told")
    monkeypatch.setattr(cs, "stopped", lambda *a: [])
    monkeypatch.setattr(cs, "questions", lambda: [])
    monkeypatch.setattr(cs, "tabs", lambda: [{"sessionId": "s-1", "name": "Benchmark"}])
    monkeypatch.setattr(cs.alarm, "alarms", lambda now, names: {"queued-7": f"a job of {names['s-1']} waits"})
    cs.wait(time.time() - 60)
    assert "SLOW: a job of Benchmark waits" in capsys.readouterr().out


def test_a_question_that_a_tab_repeats_wakes_the_coordinator_once(tmp_path, monkeypatch, capsys):
    now, asked, slept = time.time(), [], []
    monkeypatch.setattr(cs, "PICKS", tmp_path / "none")
    monkeypatch.setattr(cs, "ALIVE", tmp_path / "dispatch" / "coordinator-alive")
    monkeypatch.setattr(cs.alarm, "TOLD", tmp_path / "told")
    monkeypatch.setattr(cs.alarm, "alarms", lambda *a: {})
    monkeypatch.setattr(cs, "stopped", lambda *a: [])
    monkeypatch.setattr(cs, "questions", lambda: asked)
    asked[:] = [("Films", "busy", now - 200, "decision A.")]
    cs.wait(now - 100)
    assert "ASKS THE OWNER: Films" in capsys.readouterr().out
    asked[:] = [("Films", "busy", now - 150, "decision A.")]                 # the same words in the next report
    monkeypatch.setattr(cs.time, "sleep", lambda s: (slept.append(s), asked.append(("Films", "busy", now - 140, "decision B."))))
    cs.wait(now - 60)
    out = capsys.readouterr().out
    assert slept and "decision B." in out and "decision A." not in out


def test_a_click_on_the_page_ends_the_wait(tmp_path, monkeypatch, capsys):
    now, kept = time.time(), tmp_path / "picks.ndjson"
    kept.write_text("".join(json.dumps({"id": i * 12, "ts": at, "key": "I1", "option": "Merge it", "title": "Do I merge?", "tab": "Health plan", "note": n}) + "\n"
                            for i, at, n in (("a", now - 900, ""), ("b", now - 5, "after lunch"))) + "{half", encoding="utf-8")
    monkeypatch.setattr(cs, "PICKS", kept)
    monkeypatch.setattr(cs, "ALIVE", tmp_path / "dispatch" / "coordinator-alive")
    monkeypatch.setattr(cs, "stopped", lambda *a: [])
    monkeypatch.setattr(cs, "questions", lambda: [])
    monkeypatch.setattr(cs.alarm, "TOLD", tmp_path / "told")
    monkeypatch.setattr(cs.alarm, "alarms", lambda *a: {})
    cs.wait(now - 60)
    assert cs.ALIVE.is_file()
    out = capsys.readouterr().out
    assert "I1 Merge it" in out and "after lunch" in out and 'owner_word.py "pick bbbbbbbbbbbb"' in out and "aaaaaaaaaaaa" not in out


def test_a_repository_that_cannot_be_read_is_named_and_the_others_still_listed(tmp_path, monkeypatch, capsys):
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null"]
    good, broken, linked = tmp_path / "good", tmp_path / "broken", tmp_path / "linked"
    for repo in (good, broken):
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), *ident, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(["git", "-C", str(good), "worktree", "add", "-q", str(linked)], check=True)
    log(linked, "seen", (60, "gate_run"))
    with (broken / ".git" / "config").open("a", encoding="utf-8") as f:
        f.write("[broken\n")
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps({"plans": [{"plan": p.name, "plan_dir": f"{p}/_plans/{p.name}"} for p in (broken, good)]}),
                        encoding="utf-8")
    monkeypatch.setattr(cs, "SNAPSHOT", snapshot)
    monkeypatch.setattr(cs, "PICKS", tmp_path / "none")
    monkeypatch.setattr(cs, "orca_worktrees", lambda: [])
    monkeypatch.setattr(cs, "questions", lambda: [])
    assert cs.main([]) == 0
    out = capsys.readouterr().out
    assert "PLAN seen" in out
    assert f"UNREADABLE: {broken}: " in out and f"UNREADABLE: {good}" not in out


def test_a_folder_that_is_no_repository_is_not_reported_as_unreadable(tmp_path):
    plain, unreadable = tmp_path / "plain", []
    plain.mkdir()
    roots = [str(plain), str(tmp_path / "gone")]
    assert cs.checkouts(roots, unreadable) == sorted(roots) and unreadable == []


def test_a_subfolder_of_a_repository_without_head_is_reported_as_unreadable(tmp_path):
    repo, unreadable = tmp_path / "broken", []
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    sub = repo / "app" / "web"
    sub.mkdir(parents=True)
    (repo / ".git" / "HEAD").unlink()
    assert cs.checkouts([str(sub)], unreadable) == [str(sub)]
    assert len(unreadable) == 1 and unreadable[0].startswith(f"{sub}: ")


def test_a_headless_run_is_no_tab(tmp_path):
    folder = tmp_path / ".claude" / "sessions"
    folder.mkdir(parents=True)
    for name, entry in (("tab", {"entrypoint": "cli"}), ("old", {}), ("run", {"entrypoint": "sdk-cli"})):       # `claude -p` writes "interactive" too
        (folder / f"{name}.json").write_text(json.dumps({"sessionId": name, "kind": "interactive", "status": "idle", "statusUpdatedAt": 1, **entry}), encoding="utf-8")
    assert {t["sessionId"] for t in cs.tabs(tmp_path, "-")} == {"tab", "old"}


def test_without_orca_the_open_sessions_come_from_claude_code(tmp_path, monkeypatch, capsys):
    (tmp_path / ".claude" / "sessions").mkdir(parents=True)
    (tmp_path / ".claude" / "projects" / "p").mkdir(parents=True)
    for name in ("shop", "me", "closed"):
        (tmp_path / ".claude" / "sessions" / f"{name}.json").write_text(json.dumps(
            {"sessionId": name, "name": name, "cwd": "/work/shop", "kind": "interactive", "status": "idle", "statusUpdatedAt": 1}), encoding="utf-8")
        (tmp_path / ".claude" / "projects" / "p" / f"{name}.jsonl").write_bytes(b"\n".join([
            said("assistant", 100, [{"type": "text", "text": "The first report."}]), said("assistant", 200, [{"type": "text", "text": "Session 3 is done."}]),
            said("assistant", 300, [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}])]))
    monkeypatch.setattr(cs, "runs", lambda rec: rec["name"] != "closed")
    trees = cs.claude_sessions(tmp_path, "me")
    assert [t["path"] for t in trees] == ["/work/shop"]
    cs.show_sessions(trees)
    shown = capsys.readouterr().out
    assert "- shop | idle | /work/shop" in shown and shown.rstrip().endswith("Session 3 is done.")
