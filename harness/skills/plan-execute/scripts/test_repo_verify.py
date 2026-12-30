"""Project verification follows the executor through build, amendment, dispatch and apply."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from codex_helpers import _CLOSEOUT, _begin, make_plan, rsi, run  # noqa: E402

AGENTS = ".agents/skills/verify/SKILL.md"
CLAUDE = ".claude/skills/verify/SKILL.md"


def _build(tmp_path, skills, model="Sonnet"):
    for path in skills:
        skill = tmp_path / "proj" / path
        skill.parent.mkdir(parents=True)
        skill.write_text("Run " + ("pytest" if path == AGENTS else "npm test"))
    return make_plan(tmp_path, [{"id": "s01", "title": "S1", "model": model,
                                 "items": ["i1"], "prompt": "work", "task_class": "agentic_build"}])


def _dispatch(plan, capsys, harness, **kwargs):
    members, _ = _begin(plan, ["s01"], capsys, harness=harness, **kwargs)
    rsi.release_lock(plan)
    events = [json.loads(line) for line in (plan / "run.ndjson").read_text().splitlines()]
    event = next(e for e in reversed(events) if e["event"] == "dispatch_started")
    member = members["s01"]
    text = Path(member["prompt_file"]).read_text() if member["backend"] == "codex" else member["prompt_text"]
    return text, event.get("verify_skills", {}).get("s01", {}).get("path")


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_dispatch_refreshes_only_the_old_generated_rework_rule(tmp_path, capsys, ssot, egress_root, harness):
    import repo_verify

    ssot("anthropic", openai_status="lane_scoped")
    plan = _build(tmp_path, [])
    path = plan / "sessions/s01.prompt.md"
    old = ("- If a gate (or the evidence check) fails, you are re-dispatched with the "
           "failure attached (up to 2 rework attempts), then the session halts.")
    verify = repo_verify.sb.gen_verify_section({"gates": ["check"], "on_fail": "rework", "max_rework": 2})
    assert "automatic mode" in verify and "2 rework attempts" in verify
    expected = next(line for line in verify.splitlines() if "automatic mode" in line)
    original = path.read_text().replace("## Implementation notes", old + "\n" + verify.replace(expected, old) + "\n## Implementation notes")
    path.write_text(original)
    text, receipt = _dispatch(plan, capsys, harness)
    assert receipt is None
    assert text.count(old) == 1 and text.count(expected) == 1
    assert path.read_text() == original
    halt = repo_verify.sb.gen_verify_section({"gates": ["check"], "on_fail": "halt"})
    assert "halts immediately" in halt and "automatic mode" not in halt


@pytest.mark.parametrize("skills,preferred", [
    ([], None), ([AGENTS], AGENTS), ([CLAUDE], CLAUDE), ([CLAUDE, AGENTS], AGENTS),
])
def test_build_amend_dispatch(tmp_path, capsys, ssot, egress_root, monkeypatch, skills, preferred):
    ssot("anthropic", openai_status="lane_scoped")
    monkeypatch.setenv("CODEX_THREAD_ID", "builder")
    plan = _build(tmp_path, skills)
    source = plan / "sessions/s01.prompt.md"
    built = source.read_text()
    run.pm.amend_session(plan, "s01", prompt="revised work")
    amended = source.read_text()
    assert "revised work" in amended
    text, path = _dispatch(plan, capsys, "codex")
    assert path == preferred
    for prompt in (built, amended, text):
        assert [p for p in (CLAUDE, AGENTS) if p in prompt] == ([preferred] if preferred else [])


@pytest.mark.parametrize("builder,executor,expected", [
    ("claude", "codex", AGENTS), ("codex", "claude", CLAUDE),
])
def test_cross_client_resume(tmp_path, capsys, ssot, egress_root, monkeypatch, builder, executor, expected):
    ssot("anthropic", openai_status="lane_scoped")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID" if builder == "claude" else "CODEX_THREAD_ID", "builder")
    plan = _build(tmp_path, [AGENTS, CLAUDE])
    original = plan / "sessions/s01.prompt.md"
    before = original.read_text()
    previous = CLAUDE if builder == "claude" else AGENTS
    assert previous in before and expected not in before
    first, first_path = _dispatch(plan, capsys, builder)
    assert previous in first and first_path == previous
    run.ab.apply_mutation(run._html_path(plan), "s01", status="PARTIAL", note="resume")
    text, path = _dispatch(plan, capsys, executor, resume=True)
    assert path == expected
    assert text.count("## Repo verify skill") == 1
    assert expected in text and previous not in text
    assert before == original.read_text()


def _validate(plan, **fields):
    start, body, end = _CLOSEOUT.splitlines()
    raw = start + json.dumps({**json.loads(body), **fields}) + end
    return run.cp.run_pipeline(raw, "s01", ["i1"], plan_dir=plan)


def test_dispatched_check_cannot_silently_disappear(tmp_path, capsys, ssot, egress_root):
    ssot("anthropic", openai_status="lane_scoped")
    plan = _build(tmp_path, [AGENTS])
    root = plan.parent.parent
    assert _validate(plan)["status"] == "ok"  # legacy closeout without a dispatch
    _dispatch(plan, capsys, "codex")
    (root / AGENTS).unlink()
    (root / "worker.py").write_text("print(1)")
    assert _validate(plan)["status"] == "semantic_error"
    assert _validate(plan, verify_skill={"result": "not_run"})["status"] == "semantic_error"
    assert _validate(plan, verify_skill={"result": "not_run", "reason": "owner deferred"})["status"] == "ok"
    assert _validate(plan, verify_skill={"result": "pass"})["status"] == "ok"
    failed = {"result": "fail", "reason": "import failed"}
    assert _validate(plan, verify_skill=failed)["status"] == "semantic_error"
    assert _validate(plan, verify_skill={**failed, "waiver": "same error on base abc"})["status"] == "ok"


def test_docs_and_tests_only_then_committed_code(tmp_path, capsys, ssot):
    ssot("anthropic")
    plan = _build(tmp_path, [AGENTS])
    root = plan.parent.parent

    def git(*args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org", *args],
                       cwd=root, check=True, timeout=30)

    git("init", "-q")
    git("add", ".claude", ".agents", ".gitignore")
    git("commit", "-qm", "base")
    _dispatch(plan, capsys, "claude", isolate=False)
    (root / "README.md").write_text("docs")
    (root / "test_unit.py").write_text("assert 1")
    assert _validate(plan)["status"] == "ok"
    (root / "worker.py").write_text("print(1)")
    assert _validate(plan)["status"] == "semantic_error"
    git("add", "worker.py")
    git("commit", "-qm", "code")
    assert _validate(plan)["status"] == "semantic_error"


def test_claude_wrapper_uses_codex_check_in_actual_stdin(tmp_path, capsys, ssot, egress_root, monkeypatch):
    ssot("anthropic")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "builder")
    plan = _build(tmp_path, [CLAUDE, AGENTS], model="gpt-6.2-sol")
    batch, _ = _begin(plan, ["s01"], capsys)
    rsi.release_lock(plan)
    member = batch["s01"]
    prompt = member["prompt_file"]
    assert prompt in member["codex_cmd"]
    assert AGENTS in Path(prompt).read_text()
    assert CLAUDE not in Path(prompt).read_text()


@pytest.mark.parametrize("report", [False, True])
def test_actual_codex_apply_blocks_missing_result(tmp_path, capsys, ssot, egress_root, report):
    ssot("anthropic", openai_status="lane_scoped")
    plan = _build(tmp_path, [])
    skill = plan.parent.parent / AGENTS  # installed after the plan was built
    skill.parent.mkdir(parents=True)
    skill.write_text("Run pytest")
    members, _ = _begin(plan, ["s01"], capsys, harness="codex")
    member = members["s01"]
    assert AGENTS in Path(member["prompt_file"]).read_text()
    (plan.parent.parent / "worker.py").write_text("print(1)")
    message = Path(member["last_message_file"])
    passed = _CLOSEOUT.replace('"notes":{}', '"notes":{}, "verify_skill":{"result":"pass"}')
    message.write_text(passed if report else _CLOSEOUT)
    if report:
        run.cmd_apply(plan, "s01", message)
        assert json.loads(capsys.readouterr().out)["applied"]
        assert run._statuses(plan)["s01"] == "DONE"
    else:
        with pytest.raises(SystemExit):
            run.cmd_apply(plan, "s01", message)
        result = json.loads(capsys.readouterr().out)
        assert result["failure"] == "semantic_error"
        assert "verify_skill" in result["reason"]
        assert run._statuses(plan)["s01"] == "BLOCKED"
    rsi.release_lock(plan)


def test_isolated_worker_uses_its_own_tree_for_discovery_and_diff(tmp_path, capsys, monkeypatch):
    from test_codex_worktree import _git, _make_plan, _write_ssot

    _write_ssot(tmp_path, monkeypatch)
    monkeypatch.delenv(run._CODEX_SANDBOX_ENV, raising=False)
    plan = _make_plan(tmp_path)
    root = plan.parent.parent
    for path in (AGENTS, CLAUDE):
        skill = root / path
        skill.parent.mkdir(parents=True)
        skill.write_text("Run the project checks")
    _git(root, "add", CLAUDE)
    _git(root, "commit", "-qm", "only Claude's skill is available in the worktree")
    members, _ = _begin(plan, ["s01"], capsys, harness="codex")
    rsi.release_lock(plan)
    tree = Path(members["s01"]["worktree"])
    prompt = Path(members["s01"]["prompt_file"]).read_text()
    assert CLAUDE in prompt and AGENTS not in prompt
    (tree / "README.md").write_text("docs")
    assert _validate(plan)["status"] == "ok"
    (tree / "src/alpha.py").write_text("VALUE = 2")
    assert _validate(plan)["status"] == "semantic_error"


_CHANGE = {"result": "pass", "coverage": "change_exercised", "journey_ids": ["j1"],
           "tested_config": "flag=on", "evidence": ["run.txt"]}
_SMOKE = {"result": "pass", "coverage": "smoke_only", "blind_spot": "the new path"}


@pytest.mark.parametrize("claim", [
    {"result": "pass"}, {"result": "pass", "coverage": None}, {"result": "pass", "evidence": "ran"},
    _CHANGE, {**_CHANGE, "tested_config": "defaults", "evidence": "3 passed"}, _SMOKE,
    {**_SMOKE, "result": "not_run", "reason": "no runner"},
    {"result": "pass", "tested_config": ""}, {"result": "pass", "coverage": ""}, {**_SMOKE, "tested_config": ""},
])
def test_coverage_accepted(claim):
    assert run.cp.verify_skill_violations({"verify_skill": claim}) == []


@pytest.mark.parametrize("claim", [
    {**_SMOKE, "blind_spot": " "}, {"result": "pass", "coverage": "smoke_only"}, {**_SMOKE, "blind_spot": 1},
    {**_CHANGE, "result": "not_run", "reason": "skipped"}, {**_CHANGE, "result": "fail", "waiver": "base abc"},
    {**_CHANGE, "journey_ids": []}, {**_CHANGE, "journey_ids": "j1"}, {**_CHANGE, "journey_ids": [""]},
    {**_CHANGE, "tested_config": ""}, {**_CHANGE, "tested_config": " "}, {**_CHANGE, "tested_config": 3},
    {**_CHANGE, "tested_config": {"flag": True}}, {**_CHANGE, "evidence": {"a": 1}},
    {**_CHANGE, "coverage": "full"}, {**_CHANGE, "coverage": ["smoke_only"]},
])
def test_coverage_refused(claim):
    assert run.cp.verify_skill_violations({"verify_skill": claim})


@pytest.mark.parametrize("detail", [{"journey_ids": "j1"}, {"tested_config": 3}, {"tested_config": {}},
                                    {"tested_config": {"result": "fail"}}, {"blind_spot": []}])
def test_malformed_details_without_coverage_refused(detail):
    assert run.cp.verify_skill_violations({"verify_skill": {"result": "pass", **detail}})


def test_scalar_closeout_evidence_is_not_execution_evidence():
    claim = {k: v for k, v in _CHANGE.items() if k != "evidence"}
    assert run.cp.verify_skill_violations({"verify_skill": claim, "evidence": "run.txt"})
