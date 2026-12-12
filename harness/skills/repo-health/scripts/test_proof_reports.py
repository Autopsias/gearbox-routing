"""proof_verdict report tests: the test command sets the report form, saved real JUnit reports, and which
failures count as assertions."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import proof_verdict as pv  # noqa: E402

FIX = Path(__file__).parent / "proof_fixtures"
# saved real pytest reports and the name their source had; the source is saved beside them as <report>.py.txt
SOURCES = {"pytest_forged.xml": "test_forged.py", "pytest_failed.xml": "test_a.py", "pytest_whole.xml": "test_whole.py",
           "pytest_hooks.xml": "test_hooks.py"}


def read(report, form, where):
    """parse_report of a saved report; for pytest, its source is put back under its own name in `where`, the
    folder the report was made in, so the reader can check the file an assertion came from."""
    if form != "pytest":
        return pv.parse_report(FIX / report, form)
    src = where / SOURCES[report]
    src.write_text((FIX / report.replace(".xml", ".py.txt")).read_text())
    return pv.parse_report(FIX / report, form, body=(where, src))


def claim(**kw):
    return {"id": "D1", "root_cause": "norm-no-strip", "invariant": "INV-1", "at": "src/rules.py:2",
            "test_file": "test_d1.py", "defect_cases": [], "control_cases": [], "known": False, **kw}


def test_node_junit_assertion_is_proven_and_type_error_is_not():
    out = {c["name"]: c["outcome"] for c in pv.parse_report(FIX / "node_failed.xml", "node")}
    assert out == {"ok": "passed", "assertion": "assertion", "typeerr": "error", "typeerr_msg": "error"}
    assert "ERR_ASSERTION" in (FIX / "node_failed.xml").read_text().split('name="typeerr_msg"')[1].split("<failure")[1][:120]


# Saved real reports (node 22.23, pytest 9) of tests that throw a non-assertion whose message copies the
# text of an assertion report. Only real assertions may count, and only they may prove.
FORGED = [("node_forged.xml", "real_assert", "proven"), ("node_forged.xml", "real_multiline", "proven"),
          ("node_forged.xml", "fake", "not_proven"), ("node_forged.xml", "fake_indented", "not_proven"),
          ("node_forged.xml", "fake_whole_tail", "not_proven"), ("node_forged.xml", "fake_code_prop", "not_proven"),
          ("pytest_forged.xml", "test_real", "proven"), ("pytest_forged.xml", "test_raise_ae", "proven"),
          ("pytest_forged.xml", "test_type_msg", "not_proven"), ("pytest_forged.xml", "test_type_ae", "not_proven"),
          ("pytest_forged.xml", "test_ae_nl", "not_proven"), ("pytest_forged.xml", "test_fake_frame", "not_proven"),
          ("pytest_forged.xml", "test_fail_pytrace", "not_proven")]


# A case is read whole, and only an assertion raised by the test body counts. pytest_whole.xml (pytest 9.1.1, run
# with the runner's -p no:unittest): subtests write one <failure> per failed subtest plus a summary, in any order;
# the unittest case whose setUp asserts is not collected.
FORGED += [("pytest_whole.xml", "test_sub_assert_then_type", "not_proven"),
           ("pytest_whole.xml", "test_sub_one_assert", "not_proven"), ("pytest_whole.xml", "test_assert", "proven"),
           ("pytest_whole.xml", "test_body", "not_proven"), ("pytest_whole.xml", "TestSetUp::test_body", "not_proven")]

# pytest_hooks.xml (pytest 9.1.1, --tb=short): code around the body fails inside the test call. A conftest.py
# hook asserts before the body runs, a hook turns the body's RuntimeError into an AssertionError, and a
# pytest_pyfunc_call hook asserts instead of calling the test. Only failures that start at the test function prove.
FORGED += [("pytest_hooks.xml", "test_before[defect]", "not_proven"), ("pytest_hooks.xml", "test_after", "not_proven"),
           ("pytest_hooks.xml", "test_pyfunc", "not_proven"), ("pytest_hooks.xml", "test_body_assert", "proven"),
           ("pytest_hooks.xml", "test_helper_elsewhere", "proven"), ("pytest_hooks.xml", "test_chain_in_body", "proven")]


@pytest.mark.parametrize("report,case,want", FORGED)
def test_forged_assertion_text_in_a_message_never_proves(tmp_path, report, case, want):
    form = report.split("_")[0]                                   # in a run, the test command sets it
    cases = read(report, form, tmp_path)
    picked = [c for c in cases if case in (c["name"], f"{c['classname']}::{c['name']}")] + [{"name": "ctl", "classname": "t", "outcome": "passed"}]
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "rules.py").write_text("x\ny\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "spec.md").write_text("rule\n")
    run = {"status": "ended", "rc": 1, "form": form, "cases": picked}
    ctx = {"invariants": {"INV-1": "docs/spec.md:1"}, "copy": tmp_path, "paths": ["src"], "refuted": [],
           "changed": False, "runs": [run, run]}
    verdict_, reason, _ = pv.judge(claim(defect_cases=[case], control_cases=["ctl"]), ctx)
    assert verdict_ == want, reason


def test_node_failed_hook_and_symlinked_report_are_not_assertions(tmp_path):
    xml = (FIX / "node_failed.xml").read_text().replace("failureType: 'testCodeFailure'", "failureType: 'hookFailed'")
    (tmp_path / "hook.xml").write_text(xml)
    out = {c["name"]: c["outcome"] for c in pv.parse_report(tmp_path / "hook.xml", "node")}
    assert out["assertion"] == "error"                      # an assert in a hook never ran the test body
    (tmp_path / "link.xml").symlink_to(FIX / "node_failed.xml")
    with pytest.raises(pv.ReportError):
        pv.parse_report(tmp_path / "link.xml", "node")


def test_the_report_never_chooses_its_own_form():
    """Each saved report read as the other form: nothing proves, and a nested report is no pytest report."""
    with pytest.raises(pv.ReportError, match="totals are missing"):    # pytest writes none of node's totals
        pv.parse_report(FIX / "pytest_failed.xml", "node")
    for f in ("node_describe.xml", "node_failed.xml"):
        with pytest.raises(pv.ReportError, match="does not match the pytest form"):
            pv.parse_report(FIX / f, "pytest")
    with pytest.raises(pv.ReportError, match="unknown report form"):
        pv.parse_report(FIX / "node_failed.xml", "junit")


J = "/run/out/run1-0.xml"
COMMANDS = [   # (argv, form): only the command decides the form
    (["/v/bin/python3.12", "-m", "pytest", "-q", f"--junitxml={J}", "t.py"], "pytest"),
    (["python", "-m", "pytest", "--junit-xml", J, "t.py"], "pytest"),
    (["/v/bin/pytest", f"--junitxml={J}", "t.py"], "pytest"),
    (["py.test", "--junitxml", J, "t.py"], "pytest"),
    (["node", "--test", "--test-reporter=junit", f"--test-reporter-destination={J}", "t.mjs"], "node"),
    (["/n/bin/node", "--test", "--test-reporter=spec", "--test-reporter-destination=stdout",
      "--test-reporter", "junit", "--test-reporter-destination", J, "t.mjs"], "node"),
    (["node", "--test", "--test-reporter=spec", f"--test-reporter-destination={J}",
      "--test-reporter=junit", "--test-reporter-destination=stdout", "t.mjs"], None),   # J gets the spec text
    (["node", "--test-reporter=junit", f"--test-reporter-destination={J}", "t.mjs"], None),   # no --test
    (["node", "--test", "--test-reporter=junit", "t.mjs"], None),
    (["python3", "-c", "pass", J, "t.py"], None),
    (["python3", "-m", "pytestx", f"--junitxml={J}"], None),
    (["python3", "-I", "-m", "pytest", f"--junitxml={J}"], None),
    (["pytest", f"--junitxml={J}.x", "t.py"], None),
    (["sh", "-c", f"pytest --junitxml={J} t.py"], None),
    (["npx", "pytest", f"--junitxml={J}"], None),
    ([], None),
]


@pytest.mark.parametrize("argv,form", COMMANDS)
def test_the_test_command_sets_the_report_form(argv, form):
    assert pv.report_form(argv, J) == form


@pytest.mark.parametrize("spec,same", [("src/rules.py:02", True), ("src/./rules.py:2", True), ("src//rules.py:2", True),
                                       ("src/rules.py:3", False), ("src/other.py:2", False), ("src/rules.py:٢", False)])
def test_a_location_is_compared_by_what_it_points_at(tmp_path, spec, same):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "rules.py").write_text("x\ny\nz\n")
    (tmp_path / "src" / "other.py").write_text("x\ny\n")
    assert (pv.loc_key(tmp_path, spec) == pv.loc_key(tmp_path, "src/rules.py:2")) is same



def test_pytest_report_forms_and_exit_status(tmp_path):
    out = {c["name"]: c["outcome"] for c in read("pytest_failed.xml", "pytest", tmp_path)}
    assert out["test_assert"] == "assertion" and out["test_msg"] == "assertion"
    assert out["test_type"] == "error" and out["test_fixt"] == "error" and out["test_skip"] == "skipped"
    for f, form in (("pytest_failed", "pytest"), ("node_failed", "node"), ("node_describe", "node"),
                    ("pytest_whole", "pytest"), ("pytest_forged", "pytest"), ("pytest_hooks", "pytest"), ("node_outside", "node"), ("node_hidden", "node"), ("node_suite_body", "node"),
                    ("node_empty_suite", "node"), ("node_cancel", "node")):
        assert int((FIX / f"{f}.xml.exit").read_text()) == pv.EXPECTED_FAIL_RC[form]


@pytest.mark.parametrize("form", ["pytest", "node"])
@pytest.mark.parametrize("xml", ["<testsuites><x/></testsuites>", "<other/>", "not xml",
                                 '<!DOCTYPE a [<!ENTITY b "c">]><testsuites/>',
                                 "<testsuites><testsuite><testsuite/></testsuite><x/></testsuites>",
                                 "<testsuites><failure/></testsuites>"])
def test_other_report_shapes_never_prove(tmp_path, xml, form):
    p = tmp_path / "r.xml"
    p.write_text(xml)
    with pytest.raises(pv.ReportError):
        pv.parse_report(p, form)


NODE_TOTALS = "<!-- tests 1 --><!-- suites 0 --><!-- pass 1 --><!-- fail 0 --><!-- cancelled 0 -->"


@pytest.mark.parametrize("xml", [
    f'<testsuites><testsuite name="s"><testcase name="c" classname="test"/></testsuite>{NODE_TOTALS}</testsuites>',
    f'<testsuites><testcase name="c" classname="test"/>{NODE_TOTALS.replace("suites 0", "suites 1")}</testsuites>'])
def test_a_node_suite_or_a_counted_suite_refuses_the_report(tmp_path, xml):
    p = tmp_path / "r.xml"
    p.write_text(xml)
    with pytest.raises(pv.ReportError, match="describe"):
        pv.parse_report(p, "node")


# Real node 22.23.4 reports with a describe() or a test with subtests, each refused whole. node_cancel.xml: a
# passing test with a subtest beside an empty describe('control'); every count matches, so before this rule
# the control that never ran a test read as passed. node_empty_suite.xml: an empty describe('control') alone.
# node_hidden.xml: a parent test that throws is written nowhere. node_suite_body.xml and node_outside.xml: a
# failed describe() body is written as a case. node_describe.xml: describe() blocks nested two deep.
@pytest.mark.parametrize("report", ["node_cancel.xml", "node_empty_suite.xml", "node_hidden.xml",
                                    "node_suite_body.xml", "node_outside.xml", "node_describe.xml"])
def test_a_node_report_with_a_suite_or_subtests_never_proves(report):
    with pytest.raises(pv.ReportError, match="describe"):
        pv.parse_report(FIX / report, "node")


@pytest.mark.parametrize("form,xml", [
    ("node", '<testsuites><testcase name="c"/></testsuites>'),                                  # no totals
    ("node", f'<testsuites><testcase name="c"/>{NODE_TOTALS}<!-- fail 1 --></testsuites>'),      # totals twice
    ("node", f'<testsuites><testcase name="c"/>{NODE_TOTALS}<!-- fail of 1 --></testsuites>'),   # not a total
    ("node", f'<testsuites><testcase name="c"><x/></testcase>{NODE_TOTALS}</testsuites>'),
    ("pytest", '<testsuites><testsuite><testcase name="c"><x/></testcase></testsuite></testsuites>')])
def test_node_totals_and_every_child_of_a_case_are_read(tmp_path, form, xml):
    p = tmp_path / "r.xml"
    p.write_text(xml)
    with pytest.raises(pv.ReportError):
        pv.parse_report(p, form)


A1 = '<failure message="assert 1">t.py:1: in c</failure>'          # an assertion raised in test c of t.py


@pytest.mark.parametrize("kids,want", [("", "passed"), (A1, "assertion"), (f'{A1}<error message="teardown"/>', "error"),
                                       (f'<error message="x"/>{A1}', "error"), (A1 * 2, "error"),
                                       (f"<skipped/>{A1}", "error"), ("<skipped/>", "skipped")])
def test_a_pytest_case_with_more_than_one_result_is_an_error(tmp_path, kids, want):
    p = tmp_path / "r.xml"
    p.write_text(f'<testsuites><testsuite><testcase name="c">{kids}<system-out/></testcase></testsuite></testsuites>')
    (tmp_path / "t.py").write_text("")
    assert pv.parse_report(p, "pytest", body=(tmp_path, tmp_path / "t.py"))[0]["outcome"] == want


def test_a_pytest_assertion_counts_only_from_the_claimed_test_file(tmp_path):
    """One real report: test_assert's assertion counts with the file it came from, compared by file identity,
    and never with another file of the same name or with no test file at all."""
    src = tmp_path / "test_a.py"
    read("pytest_failed.xml", "pytest", tmp_path)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "test_a.py").write_text(src.read_text())

    def outcome(body):
        return {c["name"]: c["outcome"] for c in pv.parse_report(FIX / "pytest_failed.xml", "pytest", body=body)}["test_assert"]
    assert outcome((tmp_path, src)) == "assertion"
    assert outcome((tmp_path / "other", src)) == "error"            # the frame names other/test_a.py
    assert outcome((tmp_path, tmp_path / "other" / "test_a.py")) == "error"
    assert outcome(None) == "error"
    alias = Path(str(tmp_path).swapcase())
    if alias.exists():                                               # a case-insensitive disk: the same file
        assert outcome((alias, src)) == "assertion"
