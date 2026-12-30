"""A blocking rule that asks for a record must let the reviewer SEE the record.

2026-12-24, plan repo-health-full-remediation, s17: the rule "No recorded full-suite pass"
blocked the session, because the record sat in the plan's `_evidence/`, outside the diff.
"""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import llm_review_gate as gate  # noqa: E402
import llm_review_payload as payload  # noqa: E402

RULE = "1. A test fails. 2. No recorded full-suite pass on the new lock."


@pytest.fixture
def plan(tmp_path):
    repo, plan_dir = tmp_path / "repo", tmp_path / "plan"
    repo.mkdir()
    for sub in ("_closeouts", "_evidence"):
        (plan_dir / sub).mkdir(parents=True)

    def declare(evidence):
        (plan_dir / "_closeouts" / "s17.json").write_text(
            json.dumps({"session": "s17", "result": "DONE", "evidence": evidence}))
    return SimpleNamespace(repo=repo, dir=plan_dir, declare=declare)


def _block(plan, rule=RULE):
    return payload.records_block(str(plan.dir), "s17", rule)


def _gate(plan, monkeypatch, answers):
    """Run the real gate with a stub reviewer; returns (exit code, prompts it was sent)."""
    prompts = []

    def reviewer(prompt, cwd, timeout):
        prompts.append(prompt)
        return {"result": "REVIEWED_FILES: 1\n```json\n" + json.dumps(answers.pop(0)) + "\n```"}, ""
    monkeypatch.setattr(gate, "_pick_reviewer", lambda *a: reviewer)
    rc = gate.main(["--level", "low", "--reviewer", "claude", "--cwd", str(plan.repo), "--plan-dir",
                    str(plan.dir), "--session", "s17", "--blocking-rule", RULE, "--base", "HEAD"])
    return rc, prompts


MISSING = {"file": "a.py", "line": 1, "severity": "high", "rule": "2", "impact": "normal-use",
           "summary": "no recorded full-suite pass"}


@pytest.fixture
def repo(plan):
    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=plan.repo,
                       check=True, capture_output=True)
    git("init", "-q")
    (plan.repo / "a.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    (plan.repo / "a.py").write_text("x = 2\n")
    plan.declare(["_evidence/suite.txt"])
    (plan.dir / "manifest.json").write_text(json.dumps({"sessions": [{"id": "s17"}]}))
    return plan


def test_a_new_record_gets_a_real_review_although_no_code_changed(repo, monkeypatch):
    record = repo.dir / "_evidence" / "suite.txt"
    record.write_text("8 failed\n")
    rc, prompts = _gate(repo, monkeypatch, [[MISSING]])
    assert rc == gate.FINDINGS and "8 failed" in prompts[0]
    rc, prompts = _gate(repo, monkeypatch, [])   # same record: the verdict stands, no reviewer
    assert rc == gate.FINDINGS and prompts == []
    record.write_text("9491 passed\n")
    fid = json.loads(next((repo.dir / "_verify_state").glob("*findings*")).read_text().split("\n")[0])["fid"]
    rc, prompts = _gate(repo, monkeypatch, [[{"prior_id": fid, "prior": "fixed", "summary": "the record shows a pass"}]])
    assert "9491 passed" in prompts[0] and rc == gate.PASS


def test_a_new_record_does_not_clear_a_finding_the_reviewer_keeps_open(repo, monkeypatch):
    record = repo.dir / "_evidence" / "suite.txt"
    record.write_text("8 failed\n")
    _gate(repo, monkeypatch, [[MISSING]])
    record.write_text("7 failed\n")
    rc, prompts = _gate(repo, monkeypatch, [[MISSING]])
    assert rc == gate.FINDINGS and len(prompts) == 1


def test_a_rule_that_asks_for_no_record_adds_nothing(plan):
    (plan.dir / "_evidence" / "suite.txt").write_text("9491 passed\n")
    plan.declare(["_evidence/suite.txt"])
    assert _block(plan, "1. A test fails.") == ""
    assert _block(plan, "") == ""


def test_a_long_record_keeps_its_first_and_last_lines_only(plan):
    (plan.dir / "_evidence" / "suite.txt").write_text(
        "FIRST\n" + "x" * 50_000 + "\nLAST 1 failed\n")
    plan.declare(["_evidence/suite.txt"])
    block = _block(plan)
    assert "FIRST" in block and "LAST 1 failed" in block and len(block) < 4_000


def test_short_records_fit_whole_inside_shared_budget(plan):
    """Regression: s08 aws-proofs.txt (3,284 chars) was cut mid-word at 700+900 chars."""
    aws = "1. plan\n" + ("no-op\n" * 180) + "2. Apply complete\n3. optOut\n"
    inv = "1. ocr\n" + ("word 99.9\n" * 350) + "5. dropped cleanly\n"
    assert len(aws) + len(inv) < payload._RECORDS_MAX
    (plan.dir / "_evidence" / "aws-proofs.txt").write_text(aws)
    (plan.dir / "_evidence" / "invented-ocr.txt").write_text(inv)
    plan.declare(["_evidence/aws-proofs.txt", "_evidence/invented-ocr.txt"])
    block = _block(plan)
    assert "2. Apply complete" in block and "3. optOut" in block
    assert "5. dropped cleanly" in block and "[... cut ...]" not in block


@pytest.mark.parametrize("name", ["outside.txt", "link"])
def test_a_file_outside_the_plan_and_the_checkout_never_leaves(plan, tmp_path, name):
    secret = tmp_path / "outside.txt"
    secret.write_text("PRIVATE")
    (plan.dir / "_evidence" / "link").symlink_to(secret)
    plan.declare([str(secret) if name == "outside.txt" else "_evidence/link"])
    assert _block(plan) == ""


@pytest.mark.parametrize("name", [".env.local", ".ENV", ".env.d/prod", ".git/config"])
def test_an_env_or_git_file_never_leaves(plan, name):
    path = plan.dir / "_evidence" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("PRIVATE")
    plan.declare(["_evidence/" + name])
    assert _block(plan) == ""


def test_a_file_in_the_checkout_is_not_quoted(plan):
    (plan.repo / "ignored.txt").write_text("PRIVATE")
    plan.declare([str(plan.repo / "ignored.txt"), "ignored.txt"])
    assert _block(plan) == ""


def test_a_secret_in_the_part_that_is_cut_keeps_the_whole_file_out(plan, monkeypatch):
    import egress
    seen = []
    monkeypatch.setattr(egress, "_text_hit", lambda t, n: seen.append(t) or ("hit" if "SECRET" in t else None))
    (plan.dir / "_evidence" / "suite.txt").write_text("FIRST\n" + "x" * 5_000 + "SECRET" + "y" * 5_000)
    plan.declare(["_evidence/suite.txt"])
    block = _block(plan)
    assert "secret scan refused" in block and "FIRST" not in block and "SECRET" in seen[0]


def test_odd_input_is_skipped_and_never_stops_the_review(plan):
    (plan.dir / "_evidence" / "shot.png").write_bytes(b"\x89PNG\0\0")
    plan.declare(["_evidence/missing.txt", 7, "", "_evidence/shot.png"])
    assert "not text" in _block(plan)
    (plan.dir / "_closeouts" / "s17.json").write_text("{broken")
    assert _block(plan) == ""
