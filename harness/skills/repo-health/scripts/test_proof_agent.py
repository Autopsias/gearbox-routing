"""proof_agent tests: a fake `claude` program on PATH stands in for the paid CLI (the process edge).

The run folder, run.json, the real test run (proof_run.run_all with the sandbox swapped for a pass-through)
and the verdicts are real; only the agent's answers are scripted.
"""
import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import proof_agent as pa  # noqa: E402
import proof_run as pr  # noqa: E402
import test_proof_run as tpr  # noqa: E402
from test_proof_run import claim, setup_run  # noqa: E402

home, passthrough = tpr.home, tpr.passthrough

FAKE = textwrap.dedent('''\
    #!{py}
    import json, os, sys
    from pathlib import Path
    if "--help" in sys.argv:
        print("  --print" + ("" if os.environ.get("FAKE_NO_RESTRICTED") else "\\n  --restricted  Restricted mode"))
        sys.exit(0)
    plan = Path(os.environ["FAKE_PLAN"])
    steps = json.loads(plan.read_text())
    step = steps.pop(0)
    plan.write_text(json.dumps(steps))
    a = sys.argv
    settings = json.loads(Path(a[a.index("--settings") + 1]).read_text())
    with open(os.environ["FAKE_CALLS"], "a") as fh:
        fh.write(json.dumps({{"argv": a[1:], "cwd": os.getcwd(), "settings": settings}}) + "\\n")
    for name, text in step.get("write", {{}}).items():
        Path(name).parent.mkdir(parents=True, exist_ok=True)
        Path(name).write_text(text)
    if "sleep" in step:
        import time
        time.sleep(step["sleep"])
    if "raw" in step:
        print(step["raw"])
        sys.exit(step.get("rc", 0))
    sub = step.get("subtype", "success")
    print(json.dumps({{"type": "result", "subtype": sub, "is_error": sub != "success",
                      "total_cost_usd": step.get("cost", 0.01), "session_id": "sess-1", "result": "done",
                      "modelUsage": {{"claude-haiku-5-5": {{"costUSD": step.get("cost", 0.01)}}}},
                      "permission_denials": step.get("denials", [])}}))
    sys.exit(step.get("rc", 0 if sub == "success" else 1))
''')

CLAIMS = {"invariants": [{"id": "INV-1", "text": "norm strips", "intent": "docs/spec.md:1"}], "suspects": 0,
          "defects": []}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """fake(*steps) scripts the next calls; fake.calls() reads what each call received."""
    b = tmp_path / "bin"
    b.mkdir()
    exe = b / "claude"
    exe.write_text(FAKE.format(py=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_PLAN", str(tmp_path / "plan.json"))
    monkeypatch.setenv("FAKE_CALLS", str(tmp_path / "calls.ndjson"))

    class F:
        def __call__(self, *steps):
            (tmp_path / "plan.json").write_text(json.dumps(list(steps)))

        def calls(self):
            p = tmp_path / "calls.ndjson"
            return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
    return F()


def meta(run):
    return json.loads((run / "run.json").read_text())


def started(tmp_path, fake, claims=None, max_usd=10.0, cost=0.01, files=None, **kw):
    """A prepared run with a prompt, started once; the agent writes claims.json and tests/<files>.
    (run, exit status)."""
    _, run = setup_run(tmp_path, **kw)
    (run / "claims.json").unlink()
    (run / "prompt.md").write_text("Find defects in src/.")
    write = {"claims.json": json.dumps(claims or CLAIMS), **{f"tests/{k}": v for k, v in (files or {}).items()}}
    fake({"cost": cost, "write": write,
          "denials": [{"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}}]})
    return run, pa.start(run, "haiku", "low", max_usd)


def test_start_runs_confined_and_records_the_cost(tmp_path, home, fake):
    run, rc = started(tmp_path, fake)
    assert rc == 0
    (c,) = fake.calls()
    a = c["argv"]
    for flag in ("-p", "--restricted", "--strict-mcp-config"):
        assert flag in a
    assert a[a.index("--tools") + 1] == "Read,Grep,Glob,Write,Edit"
    assert (a[a.index("--model") + 1], a[a.index("--effort") + 1], a[a.index("--max-budget-usd") + 1]) == \
        ("haiku", "low", "10.00")
    assert "acceptEdits" not in " ".join(a) and "--permission-mode" not in a
    assert a[-2] == "--" and a[-1].startswith("Find defects in src/.") and pa.TEST_FORMS in a[-1]
    assert Path(c["cwd"]).resolve() == run
    assert not Path(a[a.index("--settings") + 1]).resolve().is_relative_to(run)
    assert c["settings"]["permissions"]["deny"][:2] == ["Read(**/.env*)", "Edit(copy/**)"]
    assert c["settings"]["permissions"]["allow"] == ["Edit(tests/**)", "Edit(proof.md)", "Edit(claims.json)"]
    m = meta(run)
    assert (m["agent_status"], m["model_served"], m["usd"], m["max_usd"], m["session_id"]) == \
        ("ok", "claude-haiku-5-5", 0.01, 10.0, "sess-1")
    assert m["denials"] == [{"tool": "Read", "input": '{"file_path": "/etc/hosts"}'}]
    assert "agent_pending" not in m and isinstance(m["minutes"], float) and m["repo_roots"]
    with pytest.raises(pa.AgentError, match="already started"):
        pa.start(run, "haiku", "low")


def test_a_claims_file_from_before_the_call_never_passes_as_its_output(tmp_path, home, fake):
    _, run = setup_run(tmp_path)                   # claims.json is already there
    (run / "prompt.md").write_text("p")
    fake({"write": {}})
    with pytest.raises(pa.AgentError, match="claims.json already exists"):
        pa.start(run, "haiku", "low")
    assert fake.calls() == [] and "max_usd" not in meta(run)


@pytest.mark.parametrize("step,why", [
    ({"subtype": "error_during_execution"}, "agent error"),
    ({"subtype": "error_max_budget_usd", "cost": 0.02}, "budget stop"),
    ({"write": {}}, "claims.json: it is missing"),
    ({"write": {"claims.json": "{\"defects\": []}"}}, "invariants"),
    ({"write": {"claims.json": json.dumps({**CLAIMS, "defects": [{"id": "D1", "known": False}]})}}, "lacks"),
    ({"write": {"claims.json": json.dumps({**CLAIMS, "defects": [{**claim(), "invariant": ["INV-1"]}]})}}, "lacks"),
    ({"write": {"claims.json": json.dumps({**CLAIMS, "defects": [{**claim(), "control_cases": "c"}]})}}, "lacks"),
    ({"write": {"claims.json": json.dumps({**CLAIMS, "defects": [{**claim(), "known": "no"}]})}}, "known must"),
    # the one strict decoder: a repeated key (here a second, empty defects list after a bad one), NaN, Infinity
    ({"write": {"claims.json": json.dumps(CLAIMS)[:-1] + ', "defects": [{"id": "x"}], "defects": []}'}},
     "repeats a key"),
    ({"write": {"claims.json": json.dumps({**CLAIMS, "suspects": 0})[:-1] + ', "x": [{"y": NaN}]}'}}, "not JSON"),
    ({"write": {"claims.json": json.dumps(CLAIMS)[:-1] + ', "x": -Infinity}'}}, "not JSON"),
    ({"write": {"claims.json": json.dumps(CLAIMS)[:-1] + ', "x": 1e999}'}}, "out of range"),
    ({"write": {"claims.json": json.dumps({**CLAIMS, "defects": [claim(), claim()]})}}, "share an id"),
    ({"cost": None, "write": {"claims.json": json.dumps(CLAIMS)}}, "no valid total_cost_usd"),
    ({"raw": "not json", "write": {"claims.json": json.dumps(CLAIMS)}}, "no JSON answer")])
def test_an_agent_error_is_an_error_never_no_defects(tmp_path, home, fake, step, why, capsys):
    _, run = setup_run(tmp_path)
    (run / "claims.json").unlink()
    (run / "prompt.md").write_text("p")
    fake(step)
    assert pa.start(run, "haiku", "low") == 1
    m = meta(run)
    assert m["agent_status"] == "error" and why in m["agent_error"] and why in capsys.readouterr().err
    if why in ("repeats a key", "not JSON", "out of range"):        # the runner reads it with the same decoder
        with pytest.raises(pr.ProofError, match=why):
            pr.run_all(run)
    if "raw" in step or "cost" in step and step["cost"] is None:   # no cost read: it stays pending
        assert m["agent_pending"]["kind"] == "start"
        with pytest.raises(pa.AgentError, match="pending"):
            pa.paid_call(run, "x", "start")
        assert len(fake.calls()) == 1


def test_a_process_that_never_started_leaves_no_pending_mark(tmp_path, home, fake):
    """A prompt past the argument limit (E2BIG): no process runs, so nothing was paid and nothing stays pending."""
    _, run = setup_run(tmp_path)
    (run / "claims.json").unlink()
    (run / "prompt.md").write_text("x" * 4_000_000 + "\0")
    fake({})
    assert pa.start(run, "haiku", "low") == 1
    m = meta(run)
    assert "never started" in m["agent_error"] and "agent_pending" not in m and fake.calls() == []


def test_no_restricted_flag_or_a_linked_prompt_never_starts_an_agent(tmp_path, home, fake, monkeypatch):
    _, run = setup_run(tmp_path)
    (tmp_path / "elsewhere.md").write_text("p")
    (run / "prompt.md").symlink_to(tmp_path / "elsewhere.md")
    fake({})
    with pytest.raises(pa.AgentError, match="prompt.md refused"):
        pa.start(run, "haiku", "low")
    monkeypatch.setenv("FAKE_NO_RESTRICTED", "1")
    with pytest.raises(pa.AgentError, match="no --restricted flag"):
        pa.start(run, "haiku", "low")
    assert fake.calls() == [] and "max_usd" not in meta(run)


def test_a_refusal_after_the_start_mark_ends_as_an_error_with_its_reason(tmp_path, home, fake):
    """An allowance that rounds to $0.00 is refused inside the paid call, after agent_status is running."""
    _, run = setup_run(tmp_path)
    (run / "claims.json").unlink()
    (run / "prompt.md").write_text("p")
    fake({})
    assert pa.start(run, "haiku", "low", 0.001) == 1
    m = meta(run)
    assert m["agent_status"] == "error" and "no allowance left" in m["agent_error"] and fake.calls() == []


def test_a_second_call_gets_only_the_remaining_allowance(tmp_path, home, fake):
    run, rc = started(tmp_path, fake, max_usd=1.0, cost=0.7)
    assert rc == 0 and meta(run)["rounds"] == 0
    fake({"cost": 0.35})
    assert pa.paid_call(run, "x", "start") is None
    a = fake.calls()[-1]["argv"]
    assert a[a.index("--max-budget-usd") + 1] == "0.30" and "--resume" not in a
    m = meta(run)
    assert (m["usd"], m["budget_overrun"]) == (1.05, 0.05)             # it cost 0.35, over its 0.30 stop
    with pytest.raises(pa.AgentError, match="no allowance left"):
        pa.paid_call(run, "x", "start")
    assert len(fake.calls()) == 2


def test_the_cli_has_no_repair_step(tmp_path, home, fake, capsys):
    with pytest.raises(SystemExit):
        pa.main(["repair", str(tmp_path)])
    assert "invalid choice" in capsys.readouterr().err and fake.calls() == []


D1_TEST = "from rules import norm\n\ndef test_defect():\n    assert norm('A') == 'a'\n\n" \
          "def test_control():\n    assert norm('a') == 'a'\n"
BROKEN = "from rules import nope\n" + tpr.TEST           # does not load: no test in it runs


def test_finish_reports_a_test_file_that_did_not_load_as_could_not_test(tmp_path, home, passthrough, fake, capsys):
    """D1 loads and its defect case passes (refuted, not could-not-test); D2's file does not load; D3 is proven.
    Only D2 is could not test, with the reason from results.json, and no second paid call goes out."""
    d1 = claim(id="D1", at="src/rules.py:1", test_file="test_d1.py", root_cause="upper",
               defect_cases=["test_defect"], control_cases=["test_control"])
    d2, d3 = claim(id="D2", test_file="test_d2.py"), claim(id="D3", test_file="test_d3.py", root_cause="strip")
    run, rc = started(tmp_path, fake, {**CLAIMS, "suspects": 3, "defects": [d1, d2, d3]},
                      files={"test_d1.py": D1_TEST, "test_d2.py": BROKEN, "test_d3.py": tpr.TEST})
    assert rc == 0
    res = {d["id"]: d for d in pr.run_all(run)["defects"]}
    assert res["D3"]["verdict"] == "proven" and res["D1"]["verdict"] != "proven", res
    assert {c["outcome"] for c in res["D2"]["cases"]} <= set(pa.NOT_RUN), res["D2"]
    assert pa.main(["finish", str(run)]) == 0
    m = meta(run)
    assert m["could_not_test"] == {"D2": res["D2"]["reason"]} and m["rounds"] == 0
    assert "could not test D2" in capsys.readouterr().err and len(fake.calls()) == 1


def test_finish_needs_current_results_with_cases(tmp_path, home, passthrough, fake, capsys):
    run, rc = started(tmp_path, fake, {**CLAIMS, "suspects": 1, "defects": [claim(id="D2", test_file="test_d2.py")]},
                      files={"test_d2.py": BROKEN})
    assert pa.main(["finish", str(run)]) == 2 and "results.json" in capsys.readouterr().err      # not run yet
    pr.run_all(run)
    res = json.loads((run / "results.json").read_text())
    del res["defects"][0]["cases"]
    (run / "results.json").write_text(json.dumps(res))
    assert pa.main(["finish", str(run)]) == 2 and "no list of cases" in capsys.readouterr().err
    pr.run_all(run)
    (run / "tests" / "test_d2.py").write_text(tpr.TEST)
    assert pa.main(["finish", str(run)]) == 2 and "stale" in capsys.readouterr().err
    assert "could_not_test" not in meta(run)


INV = CLAIMS["invariants"][0]


@pytest.mark.parametrize("defects,invariants", [
    ([claim()], None),                                            # the one claim both accept: proven
    ([claim(defect_cases=[])], None),
    ([claim(control_cases=[])], None),
    ([claim(root_cause="missing trim")], None),
    ([claim(root_cause="norm-no-strip\n")], None),
    ([claim(at="src/rules.py")], None),
    (["not an object"], None),
    ([claim(invariant="INV-9")], None),
    ([claim()], [{**INV, "intent": "src/rules.py:2"}]),           # intent is the defect line
    ([claim()], [{**INV, "intent": "docs/spec.md"}]),             # intent is not file:line
    ([claim(test_file="TESTS_ABS")], None),
    ([claim(test_file="../tests/test_d1.py")], None),
    ([claim(test_file="./test_d1.py")], None),
    ([claim(test_file="sub//test_d1.py")], None),
    ([claim(test_file="nope.py")], None),                         # a test file the agent never wrote
    ([claim(at="docs/spec.md:1")], None),                         # outside the area's paths
    ([claim(at="/etc/hosts:1")], None),
    ([claim(at="src/rules.py:9999")], None),                      # past the end of the file
    ([claim(at="src/rules.py:" + "9" * 5000)], None),             # no ValueError: a bad location
    ([claim(control_cases=["test_norm[defect]"])], None),         # a case that must fail and pass
    ([claim(control_cases=["test_norm[control]", ""])], None),    # an empty case name
    ([claim()], [INV, {"id": "INV-2", "text": "t", "intent": "docs/spec.md"}]),   # unused, yet not file:line
    ([claim(known="no")], None),
    ([claim(test_file="TEST_D1.py")], None)])                     # another letter case than on disk
def test_start_and_the_verdict_agree_on_every_claim(tmp_path, home, passthrough, fake, defects, invariants):
    """The guard against drift: the same claims go to start and to the real runner and verdict. start ends ok
    exactly when the verdict proves the claim, and finish refuses a run whose start ended in error, so a claim
    start refuses is never could not test."""
    _, other = setup_run(tmp_path)                 # TESTS_ABS: a real test file, by absolute path, in another run
    defects = [{**d, "test_file": str(other / "tests" / "test_d1.py")} if isinstance(d, dict) and
               d["test_file"] == "TESTS_ABS" else d for d in defects]
    claims = {**CLAIMS, "invariants": invariants or CLAIMS["invariants"], "suspects": 1, "defects": defects}
    run, rc = started(tmp_path / "s", fake, claims, files={"sub/test_d1.py": tpr.TEST})
    m = meta(run)
    verdict = pr.run_all(run)["defects"][0]["verdict"]
    assert (rc == 0, m["agent_status"] == "ok") == (verdict == "proven",) * 2, (m["agent_error"], verdict)
    if verdict != "proven":
        assert pa.main(["finish", str(run)]) == 2 and "could_not_test" not in meta(run)
        return
    assert pa.main(["finish", str(run)]) == 0
    m = meta(run)
    assert m["could_not_test"] == {} and m["claim_refused"] == {}, m


def test_a_missing_control_case_is_could_not_test():
    """pytest -x: the defect case failed, the control never ran. Could not test; a control that ran is not."""
    d = claim(id="D1", defect_cases=["bad"], control_cases=["good"])
    rows = [{"id": "D1", "verdict": "not_proven", "reason": "control good is missing",
             "cases": [{"name": "bad", "outcome": "assertion"}, {"name": "good", "outcome": "missing"}]}]
    assert pa.could_not_test({"defects": [d]}, {"defects": rows}, lambda _: None)[0] == {
        "D1": "control good is missing"}
    rows[0]["cases"][1]["outcome"] = "passed"
    assert pa.could_not_test({"defects": [d]}, {"defects": rows}, lambda _: None)[0] == {}
