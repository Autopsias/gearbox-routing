"""The specialists at land: what they read, when they run, and that they only ever ADD findings.

A stand-in `claude` on PATH answers, so the child process, its command line and the merge are real.
"""
import json
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import llm_review_gate as g
import specialist_review as sr

ROUND_ONE = SimpleNamespace(attempt=1)

STUB = """#!{python}
import json, re, sys
prompt = sys.stdin.read()
mode = open({mode!r}).read()
if mode == "down":
    sys.exit(1)
if "refutation verifier" in prompt:
    if mode == "refuter down":
        sys.exit(1)
    raised = json.loads(re.search(r"## Candidate findings\\n```json\\n(.*?)\\n```", prompt, re.S)[1])
    found = [dict(f, severity="high", **({{"rule": "1", "impact": "normal-use"}} if "BLOCKING RULE" in prompt else {{}}))
             for f in raised if "real" in f["summary"]]
elif "INPUT, PARSER" in prompt and "def bad" in prompt:
    found = [{{"file": "app.py", "line": 2, "severity": "medium", "summary": "a real defect"}},
             {{"file": "app.py", "line": 2, "severity": "medium", "summary": "a guess"}}]
else:
    found = []
print(json.dumps({{"result": "```json\\n" + json.dumps(found) + "\\n```", "total_cost_usd": 0.01}}))
"""


@pytest.fixture
def claude(tmp_path, monkeypatch):
    """Put the stand-in first on PATH; the returned function sets how it answers."""
    folder = tmp_path / "bin"
    folder.mkdir()
    mode = tmp_path / "mode"
    mode.write_text("up")
    exe = folder / "claude"
    exe.write_text(STUB.format(python=sys.executable, mode=str(mode)))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    return mode.write_text


def _file(path, body="x = 1", lines=1):
    return f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +{lines} @@\n" + f"+{body}\n" * lines


def _land(tmp_path, monkeypatch, general, *flags, session="land", rule="", ledger_rows=()):
    """The whole gate on a committed change, with a general reviewer that answers `general`."""
    repo, plan = tmp_path / "repo", tmp_path / "plan"
    for d in (repo, plan / "_verify_state"):
        d.mkdir(parents=True, exist_ok=True)
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],  # noqa: E731
                                    cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    (repo / "app.py").write_text("import os\ndef bad(): pass\n")
    git("add", "-A")
    git("commit", "-q", "-m", "change")
    if ledger_rows:
        (plan / "_verify_state" / f"{session}.high.claude.findings.ndjson").write_text(
            "".join(json.dumps(r) + "\n" for r in ledger_rows))
    monkeypatch.setattr(g, "run_once", lambda prompt, cwd, timeout, **k: (
        {"result": f"REVIEWED_FILES: 1\n```json\n{json.dumps(general)}\n```"}, ""))
    monkeypatch.delenv("PLAN_EXECUTE_HARNESS", raising=False)
    rc = g.main(["--level", "high", "--cwd", str(repo), "--base", base, "--plan-dir", str(plan),
                 "--session", session, "--blocking-rule", rule, *flags])
    rows = plan / "_verify_state" / f"{session}.high.claude.findings.ndjson"
    found = [json.loads(x) for x in rows.read_text().split("\n") if x] if rows.exists() else []
    return rc, [r for r in found if r.get("kind") == "finding"]


def test_a_specialist_finding_stops_a_land_that_the_general_review_passed(tmp_path, monkeypatch, capsys, claude):
    rc, rows = _land(tmp_path, monkeypatch, [], "--specialists")
    assert rc == g.FINDINGS
    assert [(r["summary"], r["status"], r["category"]) for r in rows] == [("a real defect", "open", "specialist")]
    assert "2 candidate(s), 1 kept after the refuter" in capsys.readouterr().out


def test_the_general_reviewers_own_finding_stays(tmp_path, monkeypatch, claude):
    own = {"file": "app.py", "line": 1, "severity": "high", "summary": "seen by the general review"}
    rc, rows = _land(tmp_path, monkeypatch, [own], "--specialists")
    assert rc == g.FINDINGS
    assert {r["summary"] for r in rows} == {"seen by the general review", "a real defect"}


@pytest.mark.parametrize("why", ["no flag", "a session, not land", "round 2"])
def test_they_run_only_at_land_in_round_one_with_the_flag(tmp_path, monkeypatch, capsys, claude, why):
    flags = [] if why == "no flag" else ["--specialists"]
    rows = [{"kind": "surface", "attempt": 1, "hashes": {"app.py": "old"}}] if why == "round 2" else ()
    rc, found = _land(tmp_path, monkeypatch, [], *flags, ledger_rows=rows,
                      session="s01" if why == "a session, not land" else "land")
    assert (rc, found) == (g.PASS, [])
    assert "[specialists]" not in capsys.readouterr().out


def test_when_they_cannot_run_the_general_review_decides_and_the_gate_says_so(tmp_path, monkeypatch, capsys, claude):
    claude("down")
    rc, rows = _land(tmp_path, monkeypatch, [], "--specialists")
    assert (rc, rows) == (g.PASS, [])
    assert "[specialists] INCOMPLETE" in capsys.readouterr().out
    event = json.loads((tmp_path / "plan" / "run.ndjson").read_text().strip().split("\n")[0])
    assert event["event"] == "specialist_review" and len(event["errors"]) == 3 and event["kept"] == 0


def test_an_unchecked_candidate_is_recorded_and_does_not_stop_the_plan(tmp_path, monkeypatch, claude):
    claude("refuter down")
    rc, rows = _land(tmp_path, monkeypatch, [], "--specialists", rule="1. data is lost")
    assert rc == g.PASS
    assert [(r["status"], r["severity"]) for r in rows] == [("noted", "info")] * 2
    assert all("rated medium, the refuter did not check this" in r["summary"] for r in rows)


def test_an_unchecked_candidate_stops_no_plan_with_a_lower_floor_either(tmp_path, monkeypatch, claude):
    claude("refuter down")
    rc, _ = _land(tmp_path, monkeypatch, [], "--specialists", "--blocking-severity", "high,medium")
    assert rc == g.PASS


def test_a_blocking_rule_reaches_the_refuter(tmp_path, monkeypatch, claude):
    rc, rows = _land(tmp_path, monkeypatch, [], "--specialists", rule="1. data is lost")
    assert rc == g.FINDINGS and rows[0]["rule"] == "1"


@pytest.mark.parametrize("approved, runs", [(True, True), (False, False)])
def test_a_plan_that_codex_built_obeys_the_claude_policy(tmp_path, monkeypatch, capsys, claude, approved, runs):
    monkeypatch.setattr("scoped_claude_review.approved", lambda ssot, cwd: approved)
    monkeypatch.setattr("egress._text_hit", lambda text, name: None)  # its scanner is not on this PATH
    diff = tmp_path / "d.diff"
    diff.write_text(_file("app.py", "def bad(): pass"))
    args = SimpleNamespace(specialists=True, session="land", plan_dir="", blocking_rule="", harness="codex", cwd=str(tmp_path))
    data = sr.add(args, ROUND_ONE, str(diff), {"result": "```json\n[]\n```"}, g.untagged_findings)
    assert bool(g.ledger.findings_array(data["result"])) is runs
    assert ("DID NOT RUN" in capsys.readouterr().out) is not runs


def test_parts_hold_code_first_and_name_what_they_leave_out(monkeypatch):
    monkeypatch.setattr(sr, "MAX_PARTS", 2)
    big = "y" * (sr.PART_BYTES - 200)
    diff = ("preamble\n" + _file("tests/test_a.py", big) + _file("notes.md") + _file("data.json") + _file("src/a.py", big)
            + _file("src/b.py", big) + _file("huge.py", "z" * sr.MAX_FILE_BYTES)
            + "diff --git a/old.py b/new.py\nsimilarity index 100%\nrename from old.py\nrename to new.py\n"
            + "\n=== DELETED FILES (1) ===\ngone.py\n")
    groups, left_out = sr.parts(diff)
    assert [[p for p, _ in group] for group in groups] == [["src/a.py"], ["src/b.py"]]
    assert left_out == ["huge.py (over 200 KB)", "tests/test_a.py (over 2 parts)"]


def test_small_files_share_a_part():
    groups, left_out = sr.parts(_file("a.py") + _file("b.sh") + _file("test_a.py"))
    assert [[p for p, _ in group] for group in groups] == [["a.py", "b.sh", "test_a.py"]] and not left_out


@pytest.mark.parametrize("answer, expected", [
    ("```json\n[]\n```", []),
    ("[]", []),
    ('text\n```json\n[{"file": "a", "line": 1, "severity": "high", "summary": "s"}]\n```',
     [{"file": "a", "line": 1, "severity": "high", "summary": "s"}]),
    ('```json\n[{"file": "a", "line": 1, "severity": "high", "summary": "the ```json fence is cut"}]\n```',
     [{"file": "a", "line": 1, "severity": "high", "summary": "the ```json fence is cut"}]),
    ('```python\nx = 1\n```\nso:\n```json\n[]\n```', []),
    ("no defect found", None),
    ('```json\n[{"file": "a", "severity": "grave", "summary": "s"}]\n```', None),
    ('```json\n["a.py:1 - s"]\n```', None),
    (None, None),
])
def test_only_the_asked_for_array_is_an_answer(answer, expected):
    assert sr.findings_in(answer) == expected


def _merged(tmp_path, answer):
    diff = tmp_path / "d.diff"
    diff.write_text(_file("app.py", "def bad(): pass"))
    args = SimpleNamespace(specialists=True, session="land", plan_dir=str(tmp_path / "plan"), blocking_rule="", harness=None)
    (tmp_path / "plan").mkdir(exist_ok=True)
    return sr.add(args, ROUND_ONE, str(diff), {"result": answer}, g.untagged_findings)["result"]


@pytest.mark.parametrize("answer, own", [
    ("app.py:9 - leaks a handle", "app.py:9 - leaks a handle"),
    ('```json\n["app.py:3 - wrong result"]\n```', "app.py:3 - wrong result"),
])
def test_an_untagged_answer_of_the_general_review_still_blocks_under_a_rule(tmp_path, claude, answer, own):
    before, after = answer, _merged(tmp_path, answer)
    assert after != before, "the specialists added nothing, so this test proves nothing"
    assert [f["summary"] for f in g.untagged_findings(after)] == [own] == [f["summary"] for f in g.untagged_findings(before)]


def test_the_merge_keeps_the_general_findings_letter_for_letter(tmp_path, claude):
    own = {"file": "a.py", "line": 1, "severity": "high", "summary": "a ```json fence, a ` and é", "prior_id": "abc"}
    after = _merged(tmp_path, "```json\n" + json.dumps([own]) + "\n```")
    assert g.ledger.findings_array(after)[0] == own


def test_a_specialist_cannot_claim_to_settle_an_old_finding():
    raw = {"file": "a", "line": "9", "severity": "high", "summary": "s", "prior_id": [], "prior": "fixed", "rule": 2}
    assert sr._added(raw) == {"file": "a", "line": None, "severity": "high", "summary": "s", "category": "specialist", "rule": "2"}


def test_a_missing_diff_and_a_full_disk_are_said_and_cost_no_verdict(tmp_path, monkeypatch, capsys, claude):
    def full_disk(*a, **k):
        raise OSError("No space left on device")
    monkeypatch.setattr("run_state_io.log_event", full_disk)
    args = SimpleNamespace(specialists=True, session="land", plan_dir="p", blocking_rule="", harness=None)
    data = {"result": "```json\n[]\n```"}
    assert sr.add(args, ROUND_ONE, None, data, g.untagged_findings) is data
    out = capsys.readouterr().out
    assert "DID NOT RUN" in out and "no diff file" in out and "the run record was not written" in out


@pytest.mark.parametrize("gate", ["reads the answer", "is gone"])
def test_helpers_of_a_cut_call_end_with_the_child(tmp_path, monkeypatch, gate):
    """`claude` is cut at CALL_S; a helper that it left behind must not outlive the review."""
    folder, pid = tmp_path / "bin", tmp_path / "pid"
    folder.mkdir()
    (folder / "claude").write_text(f"#!/bin/sh\n(exec 1>&- 2>&-; echo $$ > /dev/null; sleep 60 & echo $! > {pid}; wait) &\nsleep 60\n")
    (folder / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import specialist_review as s; s.CALL_S = 1; "
            "s.SPECIALISTS = {'one': 'x'}; sys.exit(s.main())")
    child = subprocess.Popen([sys.executable, "-c", code, str(Path(sr.__file__).parent)], text=True, start_new_session=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert child.stdin and child.stdout
    child.stdin.write(json.dumps({"diff": _file("a.py"), "seconds": 60}) + "\n")
    child.stdin.close()
    if gate == "is gone":
        child.stdout.close()                            # the answer meets a closed pipe
    else:
        assert "TimeoutExpired" in child.stdout.read()
    child.wait(timeout=60)
    helper = int(pid.read_text())
    for _ in range(50):
        ps = subprocess.run(["ps", "-p", str(helper), "-o", "stat="], capture_output=True, text=True)
        assert ps.returncode in (0, 1), ps.stderr  # 1: no such process
        alive = ps.stdout.strip()
        if not alive or alive.startswith("Z"):
            return
        time.sleep(0.1)
    raise AssertionError(f"helper {helper} still runs")
