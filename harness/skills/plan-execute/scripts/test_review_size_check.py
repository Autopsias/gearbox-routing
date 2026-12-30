"""RV-02 (session-review-two-rounds s03): the size check runs before any reviewer."""
import json

import llm_review_gate as g
import review_size_check as rsc
from test_llm_review_gate import _repo


def _run(tmp_path, monkeypatch, capsys, limit, enforce=True, accept=None, rerun=False):
    repo = _repo(tmp_path)  # one new file, 2 lines
    p = tmp_path / "_plans" / "p"
    vs = p / ("_verify" + "_state")
    vs.mkdir(parents=True, exist_ok=True)
    (p / "run.ndjson").write_text(
        '{"event": "dispatch_started", "session_ids": ["s01"], "ts": "2026-08-20T00:00:00+00:00"}\n')
    if accept:
        (vs / "s01.accepted.json").write_text(json.dumps({"accepted": [accept]}))
    monkeypatch.setattr(rsc, "LIMIT_LINES", limit)
    monkeypatch.setattr(rsc, "ENFORCE", enforce)
    started = []
    monkeypatch.setattr(g, "run_once", lambda prompt, cwd, timeout: (
        started.append(1) or {"result": "REVIEWED_FILES: 1\n```json\n[]\n```"}, ""))
    monkeypatch.setattr(g, "reviewed_count", lambda r: 1)
    argv = ["--level", "low", "--cwd", str(repo), "--plan-dir", str(p), "--session", "s01"]
    rc = g.main(argv)
    if rerun:
        rc = g.main(argv)
    led = "".join(f.read_text() for f in vs.glob("*.findings.ndjson"))
    return rc, capsys.readouterr(), led, len(started)


def test_I1_over_the_limit_no_acceptance_starts_no_reviewer(tmp_path, monkeypatch, capsys):
    rc, cap, _, started = _run(tmp_path, monkeypatch, capsys, limit=1)
    assert (rc, started) == (g.INDETERMINATE, 0)
    assert "limit 1" in cap.err and "split" in cap.err and "escalate" in cap.err


def test_I2_under_the_limit_the_gate_runs_as_today(tmp_path, monkeypatch, capsys):
    rc, _, _, started = _run(tmp_path, monkeypatch, capsys, limit=100)
    assert (rc, started) == (g.PASS, 1)


def test_I3_an_acceptance_lets_the_review_run_and_stays_in_the_ledger(tmp_path, monkeypatch, capsys):
    rc, _, led, started = _run(tmp_path, monkeypatch, capsys, limit=1,
                               accept={"size": True, "reason": "one cohesive module"})
    assert (rc, started) == (g.PASS, 1)
    assert '"kind": "size_accepted"' in led and "one cohesive module" in led


def test_I4_attempt_two_never_trips_the_check(tmp_path, monkeypatch, capsys):
    # attempt 1 passes under a high limit; attempt 2 re-runs the same tree over a tiny one
    _run(tmp_path, monkeypatch, capsys, limit=100)
    monkeypatch.setattr(rsc, "LIMIT_LINES", 1)
    (tmp_path / "brand_new.py").write_text("def f():\n    return 1\n")
    g.main(["--level", "low", "--cwd", str(tmp_path), "--plan-dir", str(tmp_path / "_plans" / "p"),
                 "--session", "s01"])
    assert "surface size" not in capsys.readouterr().err


def test_not_enforced_prints_and_runs(tmp_path, monkeypatch, capsys):
    rc, cap, _, started = _run(tmp_path, monkeypatch, capsys, limit=1, enforce=False)
    assert (rc, started) == (g.PASS, 1) and "printed only" in cap.out


def test_large_changed_list_avoids_argv_limit(tmp_path):
    """Passing thousands of deleted/changed paths must not hit OS ARG_MAX."""
    import subprocess
    repo = _repo(tmp_path)
    (repo / "tracked.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "tracked.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "track"], cwd=repo, check=True)
    (repo / "tracked.py").write_text("x = 1\ny = 2\nz = 3\n")
    huge_changed = ["tracked.py", *(f"archived/dir_{i}/file_{i}.md" for i in range(20_000))]
    assert rsc.changed_lines(str(repo), "HEAD", huge_changed, []) == 2


def test_changed_review_contract_does_not_inherit_prior_pass(tmp_path, monkeypatch, capsys):
    from test_llm_review_ledger import _one_gate_tree

    tree, plan = _one_gate_tree(tmp_path)
    (plan / "manifest.json").write_text(json.dumps({
        "sessions": [{"id": "s01", "items": ["a"]}],
        "items": [{"id": "a", "touches": "a.py"}],
    }))
    calls = []

    def review(*args, **kwargs):
        calls.append(True)
        return {"result": "REVIEWED_FILES: 1\n```json\n[]\n```"}, ""

    monkeypatch.setattr(g, "run_once", review)
    argv = ["--level", "low", "--cwd", str(tree), "--plan-dir", str(plan), "--session", "s01"]
    assert g.main(argv) == g.PASS
    assert g.main(argv) == g.PASS
    assert len(calls) == 1
    assert g.main([*argv, "--blocking-severity", "medium,high,critical"]) == g.PASS
    assert len(calls) == 2
    assert "actual_files=1" in capsys.readouterr().out
    import subprocess
    subprocess.run(["git", "commit", "-qm", "new dependency", "--allow-empty"], cwd=tree, check=True)
    assert g.main([*argv, "--blocking-severity", "medium,high,critical"]) == g.PASS
    assert len(calls) == 3
    original = (plan / "manifest.json").read_bytes()
    (plan / "manifest.json").write_text(json.dumps({"sessions": [{"id": "s02"}]}))
    for count in (4, 5):
        assert g.main(argv) == g.PASS
        assert len(calls) == count
    (plan / "manifest.json").write_bytes(original)
    monkeypatch.setattr(rsc.review_context, "head_sha", lambda _: None)
    for count in (6, 7):
        assert g.main(argv) == g.PASS
        assert len(calls) == count


def test_runner_reuses_only_its_attested_review_history(tmp_path, monkeypatch):
    from hashlib import sha256

    from test_llm_review_ledger import _one_gate_tree

    tree, plan = _one_gate_tree(tmp_path)
    (plan / "manifest.json").write_text(json.dumps({"sessions": [{"id": "s01"}]}))
    calls = []

    def review(*args, **kwargs):
        calls.append(True)
        return {"result": "REVIEWED_FILES: 1\n```json\n[]\n```"}, ""

    monkeypatch.setattr(g, "run_once", review)
    argv = ["--level", "low", "--cwd", str(tree), "--plan-dir", str(plan), "--session", "s01"]
    assert g.main(argv) == g.PASS
    log = rsc.ledger.ledger_path(plan, "s01.low.claude")
    state = log.parent / "s01.json"
    saved = sha256(log.read_bytes()).hexdigest()
    state.write_text(json.dumps({"_argv_ledger_sha": {"gate:llm-review-low": saved}}))
    assert g.main(argv) == g.PASS
    assert len(calls) == 1
    log.write_bytes(b" " + log.read_bytes())
    for count in (2, 3):
        assert g.main(argv) == g.PASS
        assert len(calls) == count
    state.write_text("{")
    assert g.main(argv) == g.PASS
    assert len(calls) == 4


def test_a_second_land_of_the_same_files_keeps_its_review_key(tmp_path):
    """Each land makes a new merge commit: its hash in the key ran an accepted review again."""
    import subprocess

    from test_llm_review_ledger import _one_gate_tree

    tree, _ = _one_gate_tree(tmp_path)

    def key(path, text):
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text(text)
        subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
        subprocess.run(["git", "commit", "-qm", "m", "--allow-empty"], cwd=tree, check=True)
        return rsc._land_tree(tree, tmp_path / "_plans" / "p")

    first = key("_plans/p/_auto_clock.json", "1")
    assert first and key("_plans/p/_auto_clock.json", "2") == first
    assert key("_plans/other/notes.md", "x") != first      # only this plan's own record is left out
    changed = key("b.py", "y = 1\n")
    assert changed != first and key("b.py", "y = 2\n") != changed
    assert rsc._land_tree(tmp_path, tmp_path / "_plans" / "p") is None   # no repo: the commit hash decides
