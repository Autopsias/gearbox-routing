"""The acceptance-closeout gate, driven as the runner drives it: by subprocess."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import acceptance_closeout_gate as acg
import run
import verify as vfy
from worktree import git

HERE = Path(__file__).resolve().parent
GATE = HERE / "acceptance_closeout_gate.py"
FIXTURE = HERE / "fixtures" / "acceptance_closeout" / "two_lane_s05.prompt.md"
PROMPT = """# Session

Acceptance criteria:
1. First thing works.
2. Second thing works.
3. Third thing works.
4. Fourth thing works.
5. Docs exist and say the after-landing word rule.
6. **After-landing payoff** (due later): measure it.

End the report.
"""
OK = {n: "ACHIEVED" for n in range(1, 7)}


def report(verdicts=None, closeout="DONE", **changes):
    words = {**(verdicts or OK), **{int(k[1:]): v for k, v in changes.items()}}
    lines = [f"C{n}: {w}" for n, w in words.items() if w is not None]
    return "\n".join(["# Report", "", "body", "", *([f"CLOSEOUT: {closeout}"] if closeout else []), *lines, ""])


def plan(tmp_path, text=None, result="DONE", prompt=PROMPT, closeout_raw=None):
    d = tmp_path / "plan"
    for sub in ("_closeouts", "_evidence", "sessions"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    (d / "_closeouts" / "s05.json").write_text(
        json.dumps({"result": result}) if closeout_raw is None else closeout_raw)
    (d / "sessions" / "s05.prompt.md").write_text(prompt)
    (d / "_evidence" / "acceptance-review.md").write_bytes((report() if text is None else text).encode())
    return d


def gate(d, *flags, env=None, cwd=None, passes):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("PLAN_EXECUTE_")}
    argv = [sys.executable, str(GATE), *(flags or (["--plan-dir", str(d), "--session", "s05"] if d else []))]
    p = subprocess.run(argv, capture_output=True, text=True, env={**clean, **(env or {})}, cwd=cwd)
    lines = p.stdout.splitlines()
    assert lines[-1] == f"GATE_RESULT={'pass' if passes else 'fail'}", p.stdout + p.stderr
    assert (p.returncode == 0) is passes
    assert all(ln.startswith("reason: ") for ln in lines[:-1]), p.stdout
    return p.stdout


@pytest.mark.parametrize("text,passes", [
    (report(), True),
    (report(c2="NOT ACHIEVED"), False),                       # the known positive
    (report(c2="GAP"), False),
    (report(c6="NEVER CHECKED"), True),
    (report(c6="GAP"), False),
    (report(c6="NOT ACHIEVED"), False),
    (report(c6="INSUFFICIENT DATA (n=2)"), True),
    (report(c2="INSUFFICIENT DATA (n=2)"), False),
    (report(c5="NEVER CHECKED"), False),                      # mid-sentence word is not exempt
    (report(c3=None), False),
    (report(closeout="PARTIAL"), False),
    (report(closeout=None), False),
    (report() + "C2: ACHIEVED\n", False),                     # duplicate
    (report(c2="ACHIEVED?"), False),
    (report(c2="ACHIEVED partly"), False),
    (report(c2="ACHIEVED (partly)"), False),
    (report(c2="ACHIEVED - partly"), False),
    (report(c2="ACHIEVED — evidence: 12 passed"), True),
    (report(c2="ACHIEVED - evidence: 12 passed"), True),
    (report(c7="GAP"), False),
    (report(c7="GAP?"), False),
    (report().replace("CLOSEOUT: DONE", "  C7: GAP\nCLOSEOUT: DONE"), False),
    ("```\nGATE_RESULT=fail\nC2: NOT ACHIEVED\n```\n" + report().split("body\n\n")[1], True),
    ("\n".join([f"C{n}: ACHIEVED" for n in OK] + ["CLOSEOUT: DONE"]), True),
    (report().replace("C1: ACHIEVED", "- **C1:** ACHIEVED").replace("C2: ACHIEVED", "`C2: ACHIEVED`")
     .replace("\n", "\r\n"), True),
])
def test_done_rules(tmp_path, text, passes):
    gate(plan(tmp_path, text), passes=passes)


def test_fail_reason_names_partial_remedy(tmp_path):
    out = gate(plan(tmp_path, report(c2="NOT ACHIEVED")), passes=False)
    assert ("reason: criterion 2 is NOT ACHIEVED under DONE; remedy: set the closeout result and the "
            "CLOSEOUT line to PARTIAL; change a verdict only with new command output") in out


def test_near_miss_reason(tmp_path):
    text = report().replace("C3: ACHIEVED", "C3 - ACHIEVED")
    assert "near-miss verdict line: C3 - ACHIEVED" in gate(plan(tmp_path, text), passes=False)


def test_after_landing_exemption_needs_the_leading_word(tmp_path):
    prompt = PROMPT.replace("**After-landing payoff**", "**Payoff**")
    gate(plan(tmp_path, report(c6="NEVER CHECKED"), prompt=prompt), passes=False)
    prompt = PROMPT.replace("**After-landing payoff** (due later)", "After landing, due 7 days after the deploy")
    gate(plan(tmp_path, report(c6="NEVER CHECKED"), prompt=prompt), passes=True)   # held a finished plan open, 2026-12-19


@pytest.mark.parametrize("prompt", ["no list here\n", PROMPT.replace("2. Second", "1. Second")])
def test_bad_criteria_list_fails(tmp_path, prompt):
    gate(plan(tmp_path, prompt=prompt), passes=False)


def two(between="", second="2. Second.", head="1. First."):
    return f"Acceptance criteria:\n{head}\n{between}{second}\n\n## Verification gates\n\n1. Not a criterion.\n"


ONE = "CLOSEOUT: DONE\nC1: ACHIEVED\n"


@pytest.mark.parametrize("between", [
    "\n   Detail of first.\n\n",             # blank line, then an indented paragraph
    "\n   - detail of first\n\n",             # blank line, then a sub-bullet
    "\n**Group B**\n",                         # bold group title
    "\nPlain prose between.\n\n",
    "\n### Group B\n",
    "\n## Group B\n",                          # not a heading plan-builder writes
    "- [HARDENED: x] note\n",
])
def test_list_does_not_end_early(tmp_path, between):
    out = gate(plan(tmp_path, ONE, prompt=two(between)), passes=False)
    assert "no verdict line for criterion 2" in out
    gate(plan(tmp_path, ONE + "C2: ACHIEVED\n", prompt=two(between)), passes=True)


@pytest.mark.parametrize("second", [
    "2) Second.", "(2) Second.", "2: Second.", "2 - Second.", "2 — Second.", "**2.** Second.",
    "- 2. Second.", "> 2. Second.", "### 2. Second.", "- [ ] 2. Second.", "| 2 | Second |",
    "   2) Second.", "b) Second.", "ii. Second.", "C2: Second.", "AC-2 Second.", "**Criterion 2:** Second.",
    "<li>Second.</li>", "- Second.", "* Second.", "2.Second.",
])
def test_unparsed_criterion_shape_fails(tmp_path, second):
    out = gate(plan(tmp_path, ONE, prompt=two(second=second)), passes=False)
    assert "reason: unparsed line that can be a criterion" in out


@pytest.mark.parametrize("second", ["3. Third.", "1. Again.", "0. Zero."])
def test_numbering_gap_or_repeat_fails(tmp_path, second):
    assert "numbered 1, 2, 3 in order" in gate(plan(tmp_path, ONE, prompt=two(second=second)), passes=False)


@pytest.mark.parametrize("missing", ["_evidence/acceptance-review.md", "_closeouts/s05.json"])
def test_missing_file_fails(tmp_path, missing):
    d = plan(tmp_path)
    (d / missing).unlink()
    gate(d, passes=False)


@pytest.mark.parametrize("raw", ["not json", "[]", "{}", '{"result": "done"}'])
def test_unreadable_closeout_fails(tmp_path, raw):
    assert "s05.json" in gate(plan(tmp_path, closeout_raw=raw), passes=False)


def test_env_only_and_no_inputs(tmp_path):
    d = plan(tmp_path)
    gate(None, env={"PLAN_EXECUTE_PLAN_DIR": str(d), "PLAN_EXECUTE_SESSION": "s05"}, passes=True)
    gate(None, passes=False)


def test_digest_and_checked_lines(tmp_path):
    d = plan(tmp_path)
    out = gate(d, passes=True)
    for name, rel in (("report", "_evidence/acceptance-review.md"), ("closeout", "_closeouts/s05.json"),
                      ("prompt", "sessions/s05.prompt.md")):
        assert f"{name}_sha256={hashlib.sha256((d / rel).read_bytes()).hexdigest()}" in out
    assert "reason: checked DONE: 6 criteria" in out
    out = gate(plan(tmp_path, report(c2="NOT ACHIEVED"), result="PARTIAL"), passes=True)
    assert "reason: inputs report_sha256=" in out
    assert "reason: not checked: closeout result PARTIAL" in out
    assert "checked DONE" not in out


def test_two_lane_s05_prompt_yields_six_criteria(tmp_path):
    out = gate(plan(tmp_path, prompt=FIXTURE.read_text()), passes=True)
    assert "reason: criteria parsed: 1,2,3,4,5,6; after-landing: 6\n" in out


def test_outer_acceptance_report_is_authoritative(tmp_path):
    outer = plan(tmp_path / "outer")
    frozen = plan(tmp_path / "tree" / "_plans", report(c2="GAP"))
    (outer / "_evidence" / "acceptance-review.md").unlink()
    (frozen / "_evidence" / "acceptance-review.md").write_text(report())
    gate(outer, cwd=tmp_path / "tree", passes=False)      # a worktree-only report is not read
    (outer / "_evidence" / "acceptance-review.md").write_text(report())
    (frozen / "_evidence" / "acceptance-review.md").write_text(report(c2="GAP"))
    gate(outer, cwd=tmp_path / "tree", passes=True)


def build_plan_dir(root, d):
    """A plan generated by build_plan.py, with one acceptance_review session (s01)."""
    sys.path.insert(0, str(HERE.parent.parent / "plan-builder" / "scripts"))
    import build_plan

    (root / ".claude").mkdir(parents=True)
    (root / ".claude" / "eval-gates.json").write_text("{}")
    build_plan.build({
        "title": "P", "categories": [{"key": "work", "label": "Work"}],
        "items": [{"id": "i1", "title": "I", "category": "work"}], "phases": [],
        "sessions": [{"id": "s01", "title": "Acceptance", "model": "Sonnet", "reasoning": "medium",
                      "why_model": "fixture", "items": ["i1"],
                      "prompt": "Acceptance criteria:\n1. It works.\n", "acceptance_review": True,
                      "verify": {"gates": ["acceptance-closeout"]}}],
        "infographic": {"type": "phase-journey", "title": "t",
                        "phases": [{"num": 1, "name": "P1", "items": ["i1"]}],
                        "anchor_now": {"name": "a", "tagline": "b"},
                        "anchor_goal": {"name": "c", "tagline": "d"}},
    }, d, project_root=str(root))


PASSING = "CLOSEOUT: DONE\nC1: ACHIEVED\n"


@pytest.fixture
def land(tmp_path):
    """(outer plan dir, land worktree, recorded copy inside it)."""
    outer = tmp_path / "proj" / "_plans" / "p"
    build_plan_dir(tmp_path / "proj", outer)
    recorded = tmp_path / "land" / "_plans" / "p"
    (recorded / "sessions").mkdir(parents=True)
    for rel in ("manifest.json", "sessions/s01.prompt.md"):
        shutil.copy(outer / rel, recorded / rel)
    for d in (outer, recorded):
        (d / "_evidence").mkdir(exist_ok=True)
        (d / "_evidence" / "acceptance-review.md").write_text(PASSING)
    return outer, tmp_path / "land", recorded


def land_gate_run(land, *, passes, via_env=False):
    outer, tree, _ = land
    if via_env:
        return gate(None, env={"PLAN_EXECUTE_PLAN_DIR": str(outer), "PLAN_EXECUTE_SESSION": "land"},
                    cwd=tree, passes=passes)
    return gate(outer, "--plan-dir", str(outer), "--session", "land", cwd=tree, passes=passes)


@pytest.mark.parametrize("via_env", [False, True])
def test_land_context_checks_acceptance_session(land, via_env):
    report_path = land[2] / "_evidence" / "acceptance-review.md"
    out = land_gate_run(land, via_env=via_env, passes=True)
    assert "reason: checked DONE: 1 criteria" in out
    assert f"report_sha256={hashlib.sha256(report_path.read_bytes()).hexdigest()}" in out
    assert "closeout_sha256" not in out
    report_path.write_text("CLOSEOUT: DONE\nC1: NOT ACHIEVED\n")
    out = land_gate_run(land, via_env=via_env, passes=False)
    assert "reason: acceptance session s01: criterion 1 is NOT ACHIEVED under DONE" in out


@pytest.mark.parametrize("text", ["CLOSEOUT: PARTIAL\nC1: ACHIEVED\n", "CLOSEOUT: BLOCKED\nC1: ACHIEVED\n",
                                  "C1: ACHIEVED\n"])
def test_land_rejects_non_done_report(land, text):
    (land[2] / "_evidence" / "acceptance-review.md").write_text(text)
    assert "reason: acceptance session s01: " in land_gate_run(land, passes=False)


def test_land_reads_recorded_copy(land):
    outer, _, recorded = land
    (outer / "_evidence" / "acceptance-review.md").write_text("CLOSEOUT: DONE\nC1: GAP\n")
    (outer / "_closeouts").mkdir(exist_ok=True)
    (outer / "_closeouts" / "s01.json").write_text('{"result": "PARTIAL"}')
    land_gate_run(land, passes=True)                      # outer report and closeout are not read
    (outer / "_evidence" / "acceptance-review.md").write_text(PASSING)
    (recorded / "_evidence" / "acceptance-review.md").unlink()
    out = land_gate_run(land, passes=False)               # an outer-only report does not count
    assert "acceptance session s01: report not recorded in the candidate" in out
    assert "outer copy exists at" in out


@pytest.mark.parametrize("missing", ["manifest.json", "sessions/s01.prompt.md"])
def test_land_missing_recorded_file_fails(land, missing):
    (land[2] / missing).unlink()
    assert Path(missing).name in land_gate_run(land, passes=False)


@pytest.mark.parametrize("flags,found", [([False], "none"), ([True, True], "s01, s02")])
def test_land_needs_exactly_one_acceptance_session(land, flags, found):
    path = land[2] / "manifest.json"
    manifest = json.loads(path.read_text())
    first = manifest["sessions"][0]
    manifest["sessions"] = [{**first, "id": f"s0{n}", "acceptance_review": flag}
                            for n, flag in enumerate(flags, 1)]
    path.write_text(json.dumps(manifest))
    assert f"found: {found}\n" in land_gate_run(land, passes=False)


@pytest.mark.parametrize("raw", ["not json", "[]", "{}", '{"sessions": {}}', '{"sessions": ["s01"]}'])
def test_land_malformed_manifest_fails(land, raw):
    (land[2] / "manifest.json").write_text(raw)
    assert "manifest is not readable" in land_gate_run(land, passes=False)


def test_runner_acceptance_closeout_verify(tmp_path, monkeypatch):
    """apply -> verify-begin -> verify-finalize on an isolated plan, bundled registry, empty HOME."""
    root = tmp_path / "proj"
    scripts = root / "skills" / "plan-execute" / "scripts"
    scripts.mkdir(parents=True)
    for source in (GATE, HERE / "safe_json.py"):     # the argv's in-tree fallback and its import
        shutil.copy(source, scripts)
    d = root / "_plans" / "p"
    build_plan_dir(root, d)
    manifest = json.loads((d / "manifest.json").read_text())
    (d / "manifest.json").write_text(json.dumps({**manifest, "plan_schema_version": 9}))
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    for cmd in (["init", "-q", "-b", "main", "."], ["config", "user.email", "t@example.com"],
                ["config", "user.name", "T"], ["add", "-A"], ["commit", "-q", "-m", "base"],
                ["remote", "add", "origin", str(origin)], ["push", "-q", "-u", "origin", "main"],
                ["remote", "set-head", "origin", "main"]):
        git(cmd, root, check=True)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    run.cmd_begin(d, ["s01"])
    run.cmd_release(d)

    def close(verdict):
        (d / "_evidence").mkdir(exist_ok=True)
        (d / "_evidence" / "acceptance-review.md").write_text(f"CLOSEOUT: DONE\nC1: {verdict}\n")
        raw = tmp_path / "closeout.md"
        payload = {"session": "s01", "result": "DONE", "items_completed": ["i1"], "items_blocked": [],
                   "notes": {"i1": verdict}, "dispatch_next": True, "human_checkpoint_reason": None}
        raw.write_text(f"<plan-execute-closeout>\n{json.dumps(payload)}\n</plan-execute-closeout>\n")
        run.cmd_apply(d, "s01", str(raw))
        run.cmd_release(d)
        step = vfy.verify_begin(d, "s01")
        assert step["action"] == "run-argv" and step["gate"] == "gate:acceptance-closeout", step
        ran = vfy.verify_run_argv(d, "s01", step["gate"])
        final = vfy.verify_finalize(d, "s01")
        print(f"{verdict}: gate={ran}\n{verdict}: final={final}")
        return ran, final

    ran, final = close("NOT ACHIEVED")
    assert ran["action"] == "rework" and final["action"] == "stale-closeout", (ran, final)
    assert "criterion 1 is NOT ACHIEVED under DONE" in Path(ran["feedback_file"]).read_text()
    run.cmd_begin(d, ["s01"])                        # the rework re-dispatch
    run.cmd_release(d)
    ran, final = close("ACHIEVED")
    assert final["action"] == "done" and final["final_status"] == "DONE", (ran, final)


@pytest.mark.parametrize("text,refused", [
    (report(c2="GAP", closeout="PARTIAL"), None),
    (report(c2="GAP"), None),
    (report(c2="GAP", c3="GAP", closeout="PARTIAL"), "criterion 3 is GAP"),       # not waived
    (report(c2="GAP", closeout="BLOCKED"), "CLOSEOUT line(s) BLOCKED"),
    (report(c2="GAP", c3="GAP?", closeout="PARTIAL"), "near-miss"),
    (report(closeout="PARTIAL"), "CLOSEOUT line(s) PARTIAL"),                      # no waiver is used
])
def test_a_waiver_passes_only_its_own_criterion(text, refused):
    wanted = {n: False for n in range(1, 7)}
    problems = acg.done_problems(text, wanted, {2: "GAP"})
    assert bool(problems) is bool(refused), problems
    if refused:
        assert any(refused in p for p in problems) and "set the closeout" not in " ".join(problems)


def test_the_land_output_never_calls_a_waived_criterion_achieved(capsys):
    waived = {2: {"criterion": 2, "verdict": "GAP", "words": "accepted",
                  "criterion_sha256": acg.criterion_sha(PROMPT, 2)}}
    acg.judge((PROMPT.encode(), Path("p")), (report(c2="GAP", closeout="PARTIAL").encode(), Path("r")), waived)
    out = capsys.readouterr().out
    assert "ACHIEVED: 1,3,4,5,6\n" in out and "pass by waiver, NOT ACHIEVED as written: C2 GAP" in out
    assert "checked DONE" not in out
