"""proof_run scope tests: a case counts only from the claimed test file, and `.` is the whole repo as an area.

Helpers and fixtures come from test_proof_run (pass-through sandbox; the reports and verdict are real)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import proof_run as pr  # noqa: E402
import proof_verdict as pv  # noqa: E402
import test_proof_run as tpr  # noqa: E402
from test_proof_run import CMD, TEST, claim, make_target, setup_run, venv_read, verdict  # noqa: E402

home, passthrough = tpr.home, tpr.passthrough       # the shared fixtures, found by name
ONLY_DEFECT = TEST.replace('["a", " A"], ids=["control", "defect"]', '[" A"], ids=["defect"]')
BASELINE = 'import pytest\n\n@pytest.mark.parametrize("s", ["a"], ids=["control"])\ndef test_norm(s):\n    assert True\n'


@pytest.mark.parametrize("claimed,want", [(ONLY_DEFECT, "not_proven"), (TEST, "proven")], ids=["elsewhere", "claimed"])
def test_a_control_from_another_file_never_proves(tmp_path, home, passthrough, claimed, want):
    """The command also collects a baseline file beside the claimed one; its passing case has the control's name."""
    cmd = CMD.replace("{tests}", "{tests} {run}/tests/base/test_base.py")
    _, run = setup_run(tmp_path, test=claimed, cmd=cmd)
    (run / "tests" / "base").mkdir()
    (run / "tests" / "base" / "test_base.py").write_text(BASELINE)
    d = verdict(run)
    assert d["verdict"] == want, d["reason"]
    if want == "not_proven":
        assert "not in the claimed test file test_d1.py" in d["reason"], d["reason"]


def test_a_node_command_that_names_another_file_cannot_tell_a_cases_file(tmp_path):
    t = tmp_path / "a.test.mjs"
    t.write_text("")
    (tmp_path / "b.test.mjs").write_text("")
    for argv, want in ([["node", "--test", "--test-reporter=junit", str(t)], True],
                       [["node", "--test", str(t), "b.test.mjs"], None],
                       [["node", "--test", "--test-reporter", "junit", str(t)], None]):
        cases = [{"name": "control", "classname": "test", "outcome": "passed", "file": None}]
        pv.mark_test_file(cases, "node", argv, tmp_path, t)
        assert cases[0]["in_test_file"] is want, argv


def test_a_defect_under_the_whole_repo_area_is_proven_and_outside_an_area_is_refused(tmp_path, home, passthrough):
    repo = make_target(tmp_path)
    run = pr.prepare(repo, "all", ["."], test=CMD, read=venv_read(), kind="eval")
    (run / "tests" / "test_d1.py").write_text(TEST)
    (run / "claims.json").write_text(json.dumps({"invariants": [{"id": "INV-1", "text": "t", "intent": "docs/spec.md:1"}],
                                                 "suspects": 1, "defects": [claim()]}))
    assert verdict(run)["verdict"] == "proven"
    ctx = {"invariants": {"INV-1": "docs/spec.md:1"}, "copy": run / "copy", "paths": ["src"]}
    assert "outside the area's paths" in pv.claim_refusal(claim(at="docs/spec.md:1"), ctx)
    # './docs/' is 'docs': past the path rule, the claim fails on its next check
    assert pv.claim_refusal(claim(at="docs/spec.md:1"), {**ctx, "paths": ["./docs/"]}) == "the intent line is the defect line"


def test_every_argument_after_a_double_dash_is_a_file_so_a_second_one_refuses(tmp_path):
    """node reads `-x.mjs` after `--` as a file: its cases must never count as the claimed file's."""
    t = tmp_path / "claimed.mjs"
    t.write_text("")
    (tmp_path / "-x.mjs").write_text("")
    d = claim(defect_cases=["bad"], control_cases=["good"], test_file="claimed.mjs")
    for argv, want in ([["node", "--test", "--", "claimed.mjs"], None],
                       [["node", "--test", "--", "-x.mjs", "claimed.mjs"], "cannot tell which file"]):
        cases = [{"name": "bad", "classname": "t", "outcome": "assertion", "file": None},
                 {"name": "good", "classname": "t", "outcome": "passed", "file": None}]
        pv.mark_test_file(cases, "node", argv, tmp_path, t)
        problem = pv._run_problem(d, 1, {"status": "ended", "rc": pv.EXPECTED_FAIL_RC["node"], "form": "node",
                                         "cases": cases})
        if want is None:
            assert problem is None, (argv, problem)               # known positive: the claimed file alone proves
        else:
            assert want in problem and "nothing else after --" in problem, (argv, problem)


def test_prepare_prints_the_areas_uncommitted_files_and_run_records_each_attempt(tmp_path, home, passthrough,
                                                                                  capsys):
    repo = make_target(tmp_path)
    assert pr.main(["prepare", str(repo), "--area", "rules", "--paths", "src", "--test", CMD, "--kind", "eval",
                    "--read", ",".join(venv_read())]) == 0
    assert "uncommitted in the area: none" in capsys.readouterr().err        # known negative
    (repo / "src" / "rules.py").write_text("# being edited\n")
    (repo / "src" / "x\nfake line\x1b[2J.py").write_text("# a hostile name\n")
    assert pr.main(["prepare", str(repo), "--area", "rules", "--paths", "src", "--test", CMD, "--kind", "eval",
                    "--read", ",".join(venv_read())]) == 0
    out = capsys.readouterr()
    line = [ln for ln in out.err.splitlines() if ln.startswith("uncommitted in the area: ")]
    assert len(line) == 1 and '"src/rules.py"' in line[0] and "\x1b" not in out.err, out.err
    assert "fake line" not in out.err.replace(line[0], "") and Path(out.out.strip()).is_dir()
    _, run = setup_run(tmp_path / "b")
    assert [a["status"] for a in verdict(run)["attempts"]] == ["ended", "ended"]
