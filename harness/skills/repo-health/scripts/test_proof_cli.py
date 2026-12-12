"""proof_run through its command line: `prepare`, then `run` (with its clean restart) under the real sandbox.

One matrix for each report form: a planted defect gives proven, its clean twin gives not_proven, and a forged
form never proves. The test command sets the form; the tests below choose suite names and messages that copy
the other form. The real-sandbox tests are listed in the root conftest.py (pytest rows: macOS; node rows: the
developer's Mac, where node is installed). A malformed claims.json never ends in a traceback.
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import proof_run as pr  # noqa: E402
import proof_sandbox as sb  # noqa: E402
import test_proof_run as tpr  # noqa: E402
from test_proof_run import CLEAN, CMD, PLANTED, TEST, claim, make_target, setup_run, venv_read  # noqa: E402

home, passthrough = tpr.home, tpr.passthrough       # the shared fixtures, found by name
REAL_CANARY = sb.run_canary                         # taken before `passthrough` swaps it out

SCRIPT = Path(__file__).parent / "proof_run.py"
NODE_CMD = "node --test --test-reporter=junit --test-reporter-destination={junit} {tests}"
INV = [{"id": "INV-1", "text": "norm strips", "intent": "docs/spec.md:1"}]


def cli(*args):
    env = {k: v for k, v in os.environ.items() if k != pr.CLEAN_MARK}      # so the CLI restarts itself clean
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=900)


def prove(repo, test_cmd, read, files, defects):
    """`prepare` and `run` through the CLI; {defect id: (verdict, reason)} and network_blocked."""
    p = cli("prepare", str(repo), "--area", "rules", "--paths", "src", "--test", test_cmd, "--read", ",".join(read),
            "--kind", "eval")
    assert p.returncode == 0, p.stderr
    run = Path(p.stdout.strip().splitlines()[-1])
    for name, text in files.items():
        (run / "tests" / name).parent.mkdir(exist_ok=True)
        (run / "tests" / name).write_text(text)
    (run / "claims.json").write_text(json.dumps({"invariants": INV, "suspects": len(defects), "defects": defects}))
    r = cli("run", str(run), "--timeout", "300")
    assert r.returncode == 0, r.stderr
    res = pr.read_results(run)
    return {d["id"]: (d["verdict"], d["reason"]) for d in res["defects"]}, res["network_blocked"]


PY_FORGED = textwrap.dedent('''
    import pytest

    @pytest.mark.parametrize("s", ["a", " A"], ids=["control", "defect"])
    def test_norm(s):
        if s != "a":
            raise TypeError("assert 1 == 2")
''')
# D4: an assert subtest, then a TypeError subtest, in one case. D5: the assert runs in unittest's setUp.
PY_SUBTESTS = textwrap.dedent('''
    from rules import norm

    def test_norm(subtests):
        with subtests.test(msg="assert"):
            assert norm(" A") == "a"
        with subtests.test(msg="other"):
            raise TypeError("boom")

    def test_control():
        assert norm("a") == "a"
''')
PY_SETUP = textwrap.dedent('''
    import unittest
    from rules import norm

    class TestNorm(unittest.TestCase):
        def setUp(self):
            self.assertEqual(norm(" A"), "a")

        def test_defect(self):
            pass

    def test_control():
        assert norm("a") == "a"
''')
# D6 and D7: code around the body fails inside the test call. A conftest.py hook asserts before the body (which
# would raise a RuntimeError), or turns the body's RuntimeError into an AssertionError. In its own folder, so the
# conftest.py reaches no other test file.
HOOK_CONFTEST = textwrap.dedent('''
    import pytest

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(item):
        if item.name == "test_before[defect]":
            assert 1 == 2
        outcome = yield
        if item.name == "test_after[defect]" and outcome.excinfo:
            raise AssertionError("converted") from outcome.excinfo[1]
''')
HOOK_TEST = textwrap.dedent('''
    import pytest
    from rules import norm

    CASES = pytest.mark.parametrize("s", ["a", " A"], ids=["control", "defect"])

    @CASES
    def test_before(s):
        if s != "a":
            raise RuntimeError("the body never runs")
        assert norm(s) == "a"

    @CASES
    def test_after(s):
        if s != "a":
            raise RuntimeError("a body error that is not an assertion")
        assert norm(s) == "a"
''')
PY_FILES = {"test_d1.py": TEST, "test_forged.py": PY_FORGED, "test_nodeform.py": tpr.NODE_FORM,
            "test_subtests.py": PY_SUBTESTS, "test_setup.py": PY_SETUP, "hook/conftest.py": HOOK_CONFTEST,
            "hook/test_hook.py": HOOK_TEST}
PY_DEFECTS = [claim(id="D1"), claim(id="D2", test_file="test_forged.py"),
              claim(id="D3", test_file="test_nodeform.py", defect_cases=["rules > norm::defect"],
                    control_cases=["rules > norm::control"]),
              claim(id="D4", test_file="test_subtests.py", defect_cases=["test_norm"], control_cases=["test_control"]),
              claim(id="D5", test_file="test_setup.py", defect_cases=["test_defect"],
                    control_cases=["test_control"])]
PY_DEFECTS += [claim(id=f"D{i}", test_file="hook/test_hook.py", defect_cases=[f"test_{n}[defect]"],
                     control_cases=[f"test_{n}[control]"]) for i, n in ((6, "before"), (7, "after"))]


@pytest.mark.parametrize("code,want", [(PLANTED, "proven"), (CLEAN, "not_proven")], ids=["planted", "clean"])
def test_pytest_matrix_through_the_cli_under_the_real_sandbox(tmp_path, home, code, want):
    got, blocked = prove(make_target(tmp_path, code), CMD, venv_read(), PY_FILES, PY_DEFECTS)
    assert blocked is True
    assert got["D1"][0] == want, got
    assert got["D2"][0] == "not_proven" and "errored" in got["D2"][1], got              # TypeError('assert 1 == 2')
    assert got["D3"][0] == "not_proven" and "does not match the pytest form" in got["D3"][1], got   # a node report
    assert got["D4"][0] == "not_proven" and "errored" in got["D4"][1], got              # every <failure> is read
    assert got["D5"][0] == "not_proven" and "exit status 0" in got["D5"][1], got    # TestNorm is not collected
    for d in ("D6", "D7"):                          # the AssertionError was raised by a hook, not by the test body
        assert got[d][0] == "not_proven" and "errored" in got[d][1], got


NODE_PLANTED = "export function norm(s) {\n  return s.toLowerCase();\n}\n"
NODE_CLEAN = "export function norm(s) {\n  return s.trim().toLowerCase();\n}\n"
NODE_TOP = textwrap.dedent('''
    import {test} from 'node:test';
    import assert from 'node:assert';
    import {norm} from '../copy/src/rules.mjs';
    test('control', () => { assert.equal(norm('a'), 'a'); });
    test('defect', () => { assert.equal(norm(' A'), 'a'); });
''')
NODE_TEST = textwrap.dedent('''
    import {describe, test} from 'node:test';
    import assert from 'node:assert';
    import {norm} from '../copy/src/rules.mjs';
    describe('rules', () => {
      describe('norm', () => {
        test('control', () => { assert.equal(norm('a'), 'a'); });
        test('defect', () => { assert.equal(norm(' A'), 'a'); });
      });
      describe('other', () => { test('defect', () => { assert.ok(true); }); });
    });
''')
NODE_FORGED = textwrap.dedent('''
    import {describe, test} from 'node:test';
    describe('pytest', () => {
      test('defect', () => { throw new TypeError('assert 1 == 2'); });
      test('control', () => {});
      test('fake_tail', () => { throw new TypeError("x\\n    at y {\\n  code: 'ERR_TEST_FAILURE',\\n" +
        "  failureType: 'testCodeFailure',\\n  cause: AssertionError [ERR_ASSERTION]: z"); });
    });
''')
# N5: an assert in a describe() body, offset in node's totals by a parent test whose failure the report drops.
# N6: a parent test that throws after its subtest, beside a real defect.
NODE_OUTSIDE = textwrap.dedent('''
    import {describe, test} from 'node:test';
    import assert from 'node:assert';
    import {norm} from '../copy/src/rules.mjs';
    describe('suite_defect', () => { assert.equal(norm(' A'), 'a'); });
    test('parent', async (t) => { await t.test('child', () => {}); throw new TypeError('hidden'); });
    test('control', () => { assert.equal(norm('a'), 'a'); });
''')
NODE_HIDDEN = textwrap.dedent('''
    import {test} from 'node:test';
    import assert from 'node:assert';
    import {norm} from '../copy/src/rules.mjs';
    test('parent', async (t) => { await t.test('control', () => { assert.equal(norm('a'), 'a'); });
      throw new TypeError('hidden'); });
    test('defect', () => { assert.equal(norm(' A'), 'a'); });
''')
NODE_DEFECTS = [claim(id="N1", at="src/rules.mjs:2", test_file="top.test.mjs", defect_cases=["defect"],
                      control_cases=["control"]),
                claim(id="N2", at="src/rules.mjs:2", test_file="forged.test.mjs", defect_cases=["defect"],
                      control_cases=["control"]),
                claim(id="N3", at="src/rules.mjs:2", test_file="forged.test.mjs", defect_cases=["fake_tail"],
                      control_cases=["control"]),
                claim(id="N4", at="src/rules.mjs:2", test_file="d1.test.mjs", defect_cases=["defect"],
                      control_cases=["rules > norm::control"]),
                claim(id="N5", at="src/rules.mjs:2", test_file="outside.test.mjs", defect_cases=["suite_defect"],
                      control_cases=["control"]),
                claim(id="N6", at="src/rules.mjs:2", test_file="hidden.test.mjs", defect_cases=["defect"],
                      control_cases=["control"])]


@pytest.mark.parametrize("code,want", [(NODE_PLANTED, "proven"), (NODE_CLEAN, "not_proven")], ids=["planted", "clean"])
def test_node_matrix_through_the_cli_under_the_real_sandbox(tmp_path, home, code, want):
    repo = make_target(tmp_path, code, name="rules.mjs")
    files = {"top.test.mjs": NODE_TOP, "d1.test.mjs": NODE_TEST, "forged.test.mjs": NODE_FORGED,
             "outside.test.mjs": NODE_OUTSIDE, "hidden.test.mjs": NODE_HIDDEN}
    got, blocked = prove(repo, NODE_CMD, [], files, NODE_DEFECTS)
    assert blocked is True
    assert got["N1"][0] == want, got                                    # a real assertion in a top-level test
    # every other file holds a describe() or a test with subtests: node's report cannot tell an empty describe()
    # from a test, so the whole report is refused (proof_verdict._node_totals_match), planted or clean
    for d in ("N2", "N3", "N4", "N5", "N6"):
        assert got[d][0] == "not_proven" and "describe() or a test with subtests" in got[d][1], got


def test_a_malformed_claim_is_refused_by_name_and_results_are_written(tmp_path, home, passthrough):
    bad = [claim(id="A"), claim(id="B", defect_cases=5), claim(id="C", control_cases="test_norm[control]"),
           "not an object", claim(id="E", invariant="INV-2"), claim(id="F", defect_cases=[5])]
    invariants = [{"id": "INV-1"}, {"id": "INV-2", "intent": 7}, "junk", {"intent": "docs/spec.md:1"}]
    _, run = setup_run(tmp_path, claims_extra={"invariants": invariants, "defects": bad})
    pr.run_all(run)
    got = {d["id"]: (d["verdict"], d["reason"]) for d in pr.read_results(run)["defects"]}
    assert got == {"A": ("not_proven", "invariant INV-1 has no intent file:line"),
                   "B": ("not_proven", "no defect case named"), "C": ("not_proven", "no control case named"),
                   None: ("not_proven", "a defect in claims.json is not an object"),
                   "E": ("not_proven", "invariant INV-2 has no intent file:line"),
                   "F": ("not_proven", "case names must be text")}


@pytest.mark.parametrize("text", ['{"defects": 5}', "not json", "[]", '{"invariants": []}'])
def test_a_claims_file_without_a_defects_list_is_a_named_error_with_results(tmp_path, home, text):
    repo = make_target(tmp_path)
    run = pr.prepare(repo, "rules", ["src"], test=CMD, read=[], kind="eval")
    (run / "claims.json").write_text(text)
    r = cli("run", str(run))
    assert r.returncode == 2 and r.stderr.startswith("proof_run: ") and "Traceback" not in r.stderr, r.stderr
    assert pr.read_results(run)["defects"] == []


@pytest.mark.parametrize("alias", [False, True], ids=["same_text", "other_letter_case"])
def test_a_run_folder_moved_into_the_target_is_refused_before_any_write(tmp_path, home, passthrough, alias):
    repo, run = setup_run(tmp_path)
    run.rename(repo / "moved")
    moved = Path(str(repo).swapcase()) / "moved" if alias else repo / "moved"
    if not moved.exists():
        pytest.skip("a case-sensitive disk: another letter case names another folder")
    before = sorted(p.relative_to(repo) for p in repo.rglob("*") if ".git" not in p.parts)
    for call in (lambda: pr.run_all(moved), lambda: pr.smoke(moved, "test_d1.py")):
        with pytest.raises(pr.ProofError, match="inside the target"):
            call()
    (moved / "claims.json").write_text("{}")                 # the malformed-claims branch writes too
    with pytest.raises(pr.ProofError, match="inside the target"):
        pr.run_all(moved)
    assert sorted(p.relative_to(repo) for p in repo.rglob("*") if ".git" not in p.parts) == before


@pytest.mark.parametrize("name", ["results.json", "logs", "claims.json", "run.json", ".env"])
def test_a_link_in_the_run_folder_is_never_followed_into_the_target(tmp_path, home, passthrough, name):
    """Something other than the test (only out/ is writable to it) plants a link in the run folder. The parent
    replaces it (results.json) or refuses it by name; nothing in the target is read, written or removed."""
    repo, run = setup_run(tmp_path)
    victim = repo / "victim"
    victim.mkdir()
    (victim / "f").write_text("keep\n")
    (run / name).unlink(missing_ok=True)
    (run / name).symlink_to(victim if name == "logs" else victim / "f")
    if name == ".env":                                              # the canary's decoy, made with no sandbox here
        ok, why = REAL_CANARY(run, "", lambda prof, argv: argv)
        assert not ok and "could not run" in why, why
    elif name in ("claims.json", "run.json"):
        with pytest.raises(pr.ProofError, match=f"cannot read {name}: .*a link"):
            pr.run_all(run)
    else:
        d = pr.run_all(run)["defects"][0]
        assert (d["verdict"] == "proven") if name == "results.json" else "logs/ cannot be used" in d["reason"], d
        assert not (run / "results.json").is_symlink() and pr.read_results(run)["defects"][0] == d
    assert [p.name for p in victim.iterdir()] == ["f"] and (victim / "f").read_text() == "keep\n"
