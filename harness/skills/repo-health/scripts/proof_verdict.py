"""Report parsing and the proven / not_proven decision (used by proof_run.py).

The verdict comes from JUnit XML, never from an exit code alone. The TEST COMMAND decides how the report
is read (`report_form`), never the report itself: a test chooses its suite names, messages and case names,
so nothing it writes may pick the reader. A command with no known form never runs; a report that does not
have the shape of its command's form is refused, which can never prove a defect.

Every case is read whole: a case with more than one result (pytest subtests, a failure plus a teardown
error) is an error, and an assertion counts only when it was raised by the test body. Code around the body
can fail inside the test call too (a conftest.py or plugin hook such as pytest_runtest_call or
pytest_pyfunc_call, unittest's setUp and tearDown), and pytest writes that as a test failure. So pytest runs
with `-p no:unittest --tb=short` (PYTEST_EXTRA): a TestCase class is not collected and its cases are missing,
and a pytest assertion counts only when the last exception of the failure starts at the claimed test function
in the claimed test file (`_from_body`). A pytest command that adds --fulltrace never proves. Node's junit
report writes no failure for a test that has subtests and cannot tell a describe() from a test, so the
report must hold exactly as many failed cases as node's own totals count, and a node assertion counts only
when its first context frame is a TestContext (a describe() body runs in a SuiteContext). Since 2026-12-06 a node report
with any describe() or t.test() subtest is refused whole: node's report cannot tell an empty describe() from a
test, so only top-level tests can prove. A describe() after() hook that throws is lost by node itself
(exit status 0, fail 0); the cases it follows did run.

Known limit: a test written to deceive can still fake an assertion from inside its own process (write the
report file itself, set Error.prepareStackTrace, or throw an object named AssertionError with code
ERR_ASSERTION). The verdict stops accidental non-assertion failures and stops report content from choosing
the reader; a deliberate forgery is visible in the test file, which the main session and the owner read.
"""
import os
import re
import stat
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

from proof_paths import check_location, in_paths, loc_key, split_at  # noqa: F401  (pv.* callers)

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
# pytest writes `message` as `<exception type>: <text>`, or `assert ...` only for an AssertionError, so the
# text a test raises cannot start it: probed, TypeError("assert 1 == 2") gives "TypeError: ...".
PYTEST_ASSERT = re.compile(r"^(AssertionError\b|assert\b)")
# node 22 writes the failure body as util.inspect of its wrapper error, the message, then node's own text.
# Two shapes, probed on node 22.23.4: `[HEAD<message>] {` for a wrapper with no stack frames
# (most top-level tests), and `HEAD<message>` + `    at ...` frame lines, the last ending ` {`, inside a
# describe() block. Only the text after the message is node's own; the message is test text.
NODE_HEAD = "Error [ERR_TEST_FAILURE]: "
NODE_FRAMES = re.compile(r"\n+(?:    at [^\n]*\n)*    at [^\n]* \{\n")
NODE_TAIL = ("  code: 'ERR_TEST_FAILURE',\n  failureType: 'testCodeFailure',\n"   # testCodeFailure: not a hook
             "  cause: AssertionError [ERR_ASSERTION]: ")
# the first context frame of a node cause stack: TestContext for a test body, SuiteContext for a describe() body
NODE_CONTEXT = re.compile(r"\n\s+at (?:async )?(Test|Suite)Context\.")
# node's own totals, written as root comments after the last case: `<!-- fail 3 -->`
NODE_TOTAL = re.compile(r"^ ([a-z_]+) (\d+(?:\.\d+)?) $")
# appended last to a pytest command, so nothing in it wins. junit_family=xunit1 writes each case's `file` (relative
# to pytest's rootdir), which mark_test_file reads; a later -o wins over an earlier one (probed, pytest 9.1.1).
PYTEST_EXTRA = ("-p", "no:unittest", "--tb=short", "-o", "junit_family=xunit1")
# With --tb=short every line pytest writes at column 0 of a failure is its own: a frame `path:line: in name` or a
# chain separator; source lines are indented and exception text follows `E   `. Probed, pytest 9.1.1.
# pytest starts an exception at the test function when that function's frame is on its traceback; an assert in
# a hook before the body, or a hook that turns the body's error into an AssertionError, starts in the hook.
PYTEST_FRAME = re.compile(r"^(.+):\d+: in (\S+)$")
PYTEST_CHAIN = ("The above exception was the direct cause of the following exception:",
                "During handling of the above exception, another exception occurred:")
RESULTS = ("failure", "error", "skipped")
EXPECTED_FAIL_RC = {"pytest": 1, "node": 1}     # exit status of a run with failed tests
MAX_REPORT = 20 * 1024 * 1024
PYTHON_EXE = re.compile(r"^python[0-9.]*$")
# children of a suite that hold no case; anything else in a report is a shape this reader does not know
SUITE_EXTRA = ("properties", "system-out", "system-err")


def _values(args, name):
    """The values given to option `name`, as `name=v` or `name v`, in order."""
    out = []
    for i, a in enumerate(args):
        k, eq, v = a.partition("=")
        if k == name:
            out.append(v if eq else (args[i + 1] if i + 1 < len(args) else None))
    return out


def report_form(argv, junit):
    """'pytest' or 'node' from the test command alone, or None.

    pytest: argv0 is `pytest` or `py.test`, or a python interpreter followed by `-m pytest`, and
    `--junitxml` (or `--junit-xml`) is `junit`. node: argv0 is `node`, `--test` is given, and a
    `--test-reporter=junit` is paired (in order) with `--test-reporter-destination` `junit`."""
    if not argv:
        return None
    exe, args = os.path.basename(argv[0]), list(argv[1:])
    if PYTHON_EXE.match(exe) and args[:2] == ["-m", "pytest"]:
        exe, args = "pytest", args[2:]
    if exe in ("pytest", "py.test"):
        return "pytest" if junit in _values(args, "--junitxml") + _values(args, "--junit-xml") else None
    if exe == "node" and "--test" in args:
        pairs = zip(_values(args, "--test-reporter"), _values(args, "--test-reporter-destination"))
        return "node" if ("junit", junit) in pairs else None
    return None


class ReportError(ValueError):
    pass


def _read_nofollow(p):
    """The bytes of p (at most MAX_REPORT + 1), read through its folder's fd.

    A test can leave any object at p: a link (as the folder or the file), a named pipe, a folder or a device
    is refused, and O_NONBLOCK keeps the open itself from waiting on a pipe."""
    try:
        dfd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise ReportError("no report written: the report folder is missing or a link") from None
    try:
        fd = os.open(p.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError:
        raise ReportError("no report written") from None
    finally:
        os.close(dfd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ReportError("no report written: the report is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(MAX_REPORT + 1)
    except OSError as e:
        raise ReportError(f"the report cannot be read: {e.strerror}") from None
    finally:
        os.close(fd)


def parse_report(path, form, body=None):
    """The cases of the report at `path`, read as `form` (from the test command); each {name, classname,
    outcome}. ReportError when the report is missing or does not have the shape of `form`.

    body: (working folder, test file) of the run; a pytest assertion must come from that file. None: no
    pytest case is an assertion."""
    if form not in EXPECTED_FAIL_RC:
        raise ReportError(f"unknown report form {form!r}")
    raw = _read_nofollow(Path(path))
    if len(raw) > MAX_REPORT or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ReportError(f"report does not match the {form} form")      # no DTD: a test could write a bomb here
    try:
        root = ET.fromstring(raw, ET.XMLParser(target=ET.TreeBuilder(insert_comments=form == "node")))
    except (ET.ParseError, LookupError, ValueError) as e:      # the last two: an encoding that expat refuses
        raise ReportError(f"report is not XML: {e}") from None
    if root.tag != "testsuites":
        raise ReportError(f"report does not match the {form} form")
    if form == "pytest":
        return _pytest_cases(root, body)
    cases = _node_cases(root, [])
    _node_totals_match(root)
    return cases


def _node_totals_match(root):
    """ReportError unless the report holds top-level tests only (node counts no suite and the report has no
    <testsuite>), and node's own counts of failed and cancelled tests, and of passed tests, equal the failed
    cases and the passed cases in the report.

    Node's junit report cannot tell a test from a describe(): an empty describe() is written as a passed
    <testcase>, and a test with subtests as a <testsuite> that node counts as a passed test. Probed on node
    22.23.4 (proof_fixtures/node_cancel.xml): one of each cancels out in every count, so a control that never
    ran a test looked passed. No attribute tells them apart, so a node report with any describe() or subtest
    is refused as a whole; TEST_FORMS in proof_agent.py tells the agent so."""
    totals = {}
    for k in root:
        if k.tag is ET.Comment:
            m = NODE_TOTAL.match(k.text or "")
            if not m or m[1] in totals:
                raise ReportError(f"report does not match the node form: comment {(k.text or '')[:40]!r}")
            totals[m[1]] = int(float(m[2]))
    if any(k not in totals for k in ("fail", "cancelled", "pass", "suites")):
        raise ReportError("report does not match the node form: node's totals are missing")
    if totals["suites"] or any(True for _ in root.iter("testsuite")):
        raise ReportError("node report has a describe() or a test with subtests: only top-level tests can prove, "
                          "because node's report cannot tell an empty describe() from a test")
    want = totals["fail"] + totals["cancelled"]
    got = sum(c.find("failure") is not None for c in root.iter("testcase"))
    if got != want:
        raise ReportError(f"node counts {want} failed tests but the report holds {got} failed cases: a failure "
                          "outside a test case (a describe() body, or a test with subtests) is not shown")
    passed = sum(not any(k.tag in RESULTS for k in c) for c in root.iter("testcase"))
    if passed != totals["pass"]:
        raise ReportError(f"node counts {totals['pass']} passed tests but the report holds {passed} passed cases: "
                          "an empty describe() is written as a passed case, and a test with subtests has none")


def _mismatch(form, el):
    return ReportError(f"report does not match the {form} form: <{el.tag}> where it cannot be")


def _pytest_cases(root, body):
    """pytest: <testsuites> holds <testsuite> elements, each holding <testcase> elements; no nesting."""
    cases = []
    for s in root:
        if s.tag != "testsuite":
            raise _mismatch("pytest", s)
        for c in s:
            if c.tag == "testcase":
                cases.append(_case("pytest", c, c.get("classname", ""), body))
            elif c.tag not in SUITE_EXTRA:
                raise _mismatch("pytest", c)
    return cases


def _node_cases(el, path):
    """node: <testcase> and <testsuite> (one per describe() block, nested to any depth) under <testsuites>.

    A nested case gets the describe path as its classname (`outer > inner`), so `outer > inner::name` names
    it when its name alone is not unique. A failure, error or skip on a suite itself is an error case."""
    cases = []
    for c in el:
        if c.tag == "testcase":
            cases.append(_case("node", c, " > ".join(path) or c.get("classname", "")))
        elif c.tag == "testsuite":
            cases += _node_cases(c, [*path, c.get("name", "")])
        elif c.tag is ET.Comment:
            continue                                    # a diagnostic; node's totals are read by _node_totals_match
        elif path and c.tag in ("failure", "error", "skipped"):
            cases.append({"name": f"suite {' > '.join(path)}", "classname": " > ".join(path), "outcome": "error"})
        elif not (path and c.tag in SUITE_EXTRA):
            raise _mismatch("node", c)
    return cases


def _case(form, c, classname, body=None):
    return {"name": c.get("name", ""), "classname": classname, "outcome": _outcome(form, c, body), "file": c.get("file")}


def _outcome(form, c, body):
    """The one result of case c. Every child is read: more than one result is an error, never the first."""
    kids = [k for k in c if k.tag is not ET.Comment]
    for k in kids:
        if k.tag not in RESULTS + SUITE_EXTRA:
            raise _mismatch(form, k)
    res = [k for k in kids if k.tag in RESULTS]
    if not res:
        return "passed"
    f = res[0]
    if len(res) > 1 or f.tag == "error":
        return "error"
    if f.tag == "skipped":
        return "skipped"
    if form == "pytest":
        good = PYTEST_ASSERT.match(f.get("message", "")) and _from_body(f.text, c.get("name", ""), body)
        return "assertion" if good else "error"
    return "assertion" if _node_assertion(f.text or "", f.get("message"), f.get("type")) else "error"


def _from_body(text, name, body):
    """True when the last exception of a --tb=short failure starts at test function `name` (its case name
    without `[params]`) in the test file of `body` (working folder, test file), compared by file identity."""
    lines = (text or "").split("\n")
    last = max((i + 1 for i, s in enumerate(lines) if s in PYTEST_CHAIN), default=0)
    m = PYTEST_FRAME.match(lines[last]) if last < len(lines) else None
    if body is None or not m or m[2] != name.split("[", 1)[0]:
        return False
    try:
        return os.path.samefile(Path(body[0]) / m[1], body[1])
    except (OSError, ValueError):
        return False


def _node_assertion(body, message, ftype):
    """True only when node itself wrote an AssertionError cause right after the message, and the first
    context frame of that cause is a TestContext (the test body), not a SuiteContext (a describe() body).

    The `message` attribute is the same message with its newlines removed, so it marks where the
    message ends in the body. Anything that does not line up exactly is not an assertion.
    Known limit (see the module docstring): a forged error object or stack text still counts;
    assert.fail() counts too."""
    body = body.lstrip("\n")
    bracket = body.startswith("[")
    if ftype != "testCodeFailure" or message is None or not body.startswith(NODE_HEAD, bracket):
        return False
    i = bracket + len(NODE_HEAD)
    for ch in message:
        while body[i:i + 1] == "\n":
            i += 1
        if body[i:i + 1] != ch:
            return False
        i += 1
    if bracket:                                    # `]`, after any trailing newline, then ` {`
        while body[i:i + 1] == "\n":
            i += 1
        if not body.startswith("] {\n", i):
            return False
        i += 4
    else:                                          # node's own stack frames, the last line ending ` {`
        m = NODE_FRAMES.match(body, i)
        if not m:
            return False
        i = m.end()
    if not body.startswith(NODE_TAIL, i):
        return False
    ctx = NODE_CONTEXT.search(body, i + len(NODE_TAIL))
    return ctx is not None and ctx[1] == "Test"


def mark_test_file(cases, form, argv, cwd, test_file):
    """Set each case's `in_test_file`: True when it came from the claimed test file, False when from another
    file, None when the report cannot tell. A command can collect more than {tests} (a baseline file beside it),
    and a passing case of the same name there must never stand in for a control of the claimed file.

    pytest writes `file` relative to its rootdir, which the report does not give; an assertion comes from the
    claimed file (_from_body), so the one file of the assertions is the claimed file's name in this report. A
    report with a case that has no `file` was not written by our pytest command (PYTEST_EXTRA asks for it), so
    its cases are compared by classname, which holds the module path: never equal across two files, though
    a case in a class of the claimed file is then refused.
    node writes no file, so its cases count only when the command names the claimed file and no other bare
    argument (an option written `--name value` adds one, so it refuses). Every argument after `--` is a file,
    even one named `-x.mjs`, so `--` followed by anything but the claimed file alone refuses too."""
    if form == "node":
        args = argv[1:]
        sep = args.index("--") if "--" in args else len(args)
        bare = [a for a in args[:sep] if not a.startswith("-")] + args[sep + 1:]
        one = len(bare) == 1 and _same(Path(cwd) / bare[0], test_file)
        for c in cases:
            c["in_test_file"] = True if one else None
        return
    key = "file" if all(c["file"] for c in cases) else "classname"
    anchor = {c[key] for c in cases if c["outcome"] == "assertion"}
    f = anchor.pop() if len(anchor) == 1 else None
    for c in cases:
        c["in_test_file"] = None if f is None else c[key] == f


def _same(a, b):
    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):
        return False


def find_case(cases, name):
    """(case, problem): exactly one match on `name` or `classname::name`, among the cases of the claimed test
    file when mark_test_file knows them; a name found only in another file is the problem `elsewhere`."""
    def hits(cs):
        return [c for c in cs if name in (c["name"], f"{c['classname']}::{c['name']}")]
    mine = hits(c for c in cases if c.get("in_test_file", True) is not False)  # only the runner marks cases
    if not mine:
        return None, "elsewhere" if hits(cases) else "missing"
    return (mine[0], None) if len(mine) == 1 else (None, "duplicate")


def judge(defect, ctx):
    """(verdict, reason, cases) for one claimed defect.

    ctx: invariants {id: intent}, copy, paths, refuted [{id, at}], runs [run1, run2] for the
    defect's test file (each {status, rc, form, cases, reason}), changed (inputs changed)."""
    bad = claim_problem(defect)
    if bad:
        return "not_proven", bad, []
    shown = []
    for k in ("defect_cases", "control_cases"):
        for n in defect[k]:
            for i, r in enumerate(ctx["runs"], 1):
                c, bad = find_case(r.get("cases") or [], n) if r else (None, "missing")
                shown.append({"name": n, "run": i, "outcome": "missing" if bad in ("missing", "elsewhere") else
                              "error" if bad or c is None else c["outcome"]})
    reason = _reason(defect, ctx)
    return ("proven", "proven", shown) if reason is None else ("not_proven", reason, shown)


def claim_problem(d):
    """None when one claimed defect has the shape a verdict needs, else the problem (see claim_refusal)."""
    if not isinstance(d, dict):
        return "a defect in claims.json is not an object"
    ids = [d.get("id"), d.get("root_cause"), d.get("invariant"), d.get("at"), d.get("test_file")]
    if not all(isinstance(x, str) and x for x in ids) or not SLUG.fullmatch(d["root_cause"]):
        return "claim is missing a field or the root cause is not a slug"
    tf = PurePosixPath(d["test_file"])
    if tf.is_absolute() or ".." in tf.parts or tf.as_posix() != d["test_file"]:
        return f"unsafe test path {d['test_file'][:80]!r}: write test_file as a plain path under tests/"
    if not split_at(d["at"]):
        return f"bad location {d['at'][:80]!r}: write at as file:line"
    if not isinstance(d.get("defect_cases"), list) or not d["defect_cases"]:
        return "no defect case named"
    if not isinstance(d.get("control_cases"), list) or not d["control_cases"]:
        return "no control case named"
    if any(not isinstance(n, str) for n in d["defect_cases"] + d["control_cases"]):
        return "case names must be text"
    if not all(d["defect_cases"] + d["control_cases"]):
        return "a case name is empty"
    if set(d["defect_cases"]) & set(d["control_cases"]):
        return "a duplicate case: one name is both a defect and a control case, so it cannot fail and pass"
    return None


def file_problem(claims):
    """None when claims.json as a whole has the frozen shape, else the problem. start refuses such a file and
    the runner proves nothing from it, so the two cannot differ (claim_problem judges each defect)."""
    inv, sus, defs = claims.get("invariants"), claims.get("suspects"), claims.get("defects")
    if not isinstance(inv, list) or not all(
            isinstance(i, dict) and all(isinstance(i.get(k), str) for k in ("id", "text", "intent"))
            and split_at(i["intent"]) for i in inv):
        return "claims.json: invariants must be a list of {id, text, intent}, the intent written file:line"
    if type(sus) is not int or sus < 0:
        return "claims.json: suspects must be a whole number"
    if not isinstance(defs, list):
        return "claims.json: defects must be a list"
    objs = [d for d in defs if isinstance(d, dict)]
    if any(not isinstance(d.get("known"), bool) for d in objs):
        return "claims.json: known must be true or false"
    if len({repr(d.get("id")) for d in objs}) != len(objs):
        return "claims.json: two defects share an id"
    return None


def claim_refusal(d, ctx):
    """The verdict's claim-level refusal of one defect, with no test run: its shape (claim_problem), then its
    location, invariant and intent (_where). ctx: invariants {id: intent}, copy, paths. proof_agent asks this
    after the agent call, so it never keeps its own copy of these rules."""
    return claim_problem(d) or _where(d, ctx)


def _where(d, ctx):
    at = split_at(d["at"])
    if not at or not in_paths(at[0], ctx["paths"]):
        return f"{d['at']} is outside the area's paths"
    bad = check_location(ctx["copy"], d["at"])
    if bad:
        return bad
    if d["invariant"] not in ctx["invariants"]:
        return f"invariant {d['invariant']} is not in claims.json"
    intent = ctx["invariants"][d["invariant"]]
    if not isinstance(intent, str) or not intent:
        return f"invariant {d['invariant']} has no intent file:line"
    bad = check_location(ctx["copy"], intent)
    if bad:
        return f"intent: {bad}"
    return "the intent line is the defect line" if loc_key(ctx["copy"], intent) == loc_key(ctx["copy"], d["at"]) else None


def _run_problem(d, i, r):
    if not r or r["status"] != "ended":
        return f"run {i}: {(r or {}).get('reason', 'did not run')}"
    if r["rc"] != EXPECTED_FAIL_RC[r["form"]]:
        return f"run {i}: exit status {r['rc']}, expected {EXPECTED_FAIL_RC[r['form']]} for failed tests"
    if any(c["outcome"] in ("error", "skipped") for c in r["cases"]):
        return f"run {i}: a case errored or was skipped"
    for k, want in (("defect_cases", "assertion"), ("control_cases", "passed")):
        for n in d[k]:
            c, bad = find_case(r["cases"], n)
            if bad == "elsewhere":
                return f"run {i}: {k[:-1]} {n!r} is not in the claimed test file {d['test_file']}"
            if bad:
                return f"run {i}: case {n!r} is {bad}"
            if c["outcome"] != want:
                return f"run {i}: {k[:-1]} {n!r} is {c['outcome']}, expected {want}"
            if c.get("in_test_file", True) is None:
                return (f"run {i}: the {r['form']} report cannot tell which file {k[:-1]} {n!r} came from" +
                        (": a node command must name {tests} as its only file, every option written --name=value, nothing else after --"
                         if r["form"] == "node" else ""))
    return None


def _reason(d, ctx):
    at = loc_key(ctx["copy"], d["at"])
    if any(r.get("id") == d["id"] or (at is not None and loc_key(ctx["copy"], r.get("at")) == at)
           for r in ctx["refuted"]):
        return "refuted earlier"
    if ctx["changed"]:
        return "copy, tests or claims changed during the run"
    bad = _where(d, ctx)
    if bad:
        return bad
    for i, r in enumerate(ctx["runs"], 1):
        bad = _run_problem(d, i, r)
        if bad:
            return bad
    a, b = ({(c["classname"], c["name"]): c["outcome"] for c in r["cases"]} for r in ctx["runs"])
    return None if a == b else "the two runs disagree"
