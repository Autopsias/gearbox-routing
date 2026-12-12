"""proof_run tests: a planted defect is proven, its clean twin is not, and nothing else proves.

Tests that need the real `sandbox-exec` are listed under macos_host in the root conftest.py.
The others run the real test command with the sandbox wrapper swapped for a pass-through
(the sandbox is the system edge); the verdict logic, reports and processes are real.
"""
import json
import os
import re
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import proof_run as pr  # noqa: E402
import proof_sandbox as sb  # noqa: E402
import proof_verdict as pv  # noqa: E402

PY = sys.executable
CMD = (f"PYTHONPATH={{copy}}/src {PY} -m pytest -p no:cacheprovider -q -c /dev/null "
       "--rootdir {run} --confcutdir {run} --junitxml={junit} {tests}")
PLANTED = "def norm(s):\n    return s.lower()\n"
CLEAN = "def norm(s):\n    return s.strip().lower()\n"
TEST = textwrap.dedent('''
    import pytest
    from rules import norm

    @pytest.mark.parametrize("s", ["a", " A"], ids=["control", "defect"])
    def test_norm(s):
        assert norm(s) == "a"
''')
CASES = {"defect_cases": ["test_norm[defect]"], "control_cases": ["test_norm[control]"]}


def git(cwd, *a):
    p = subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout


def make_target(root, code=PLANTED, name="rules.py"):
    r = root / "repo"
    (r / "src").mkdir(parents=True)
    (r / "docs").mkdir()
    (r / "src" / name).write_text(code)
    (r / "docs" / "spec.md").write_text("norm must strip\n")
    (r / ".env").write_text("SECRET=1\n")
    git(r, "init", "-q")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return r


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


@pytest.fixture
def passthrough(monkeypatch):
    monkeypatch.setattr(sb, "sandbox_present", lambda: True)
    monkeypatch.setattr(sb, "wrap_argv", lambda prof, argv: argv)
    monkeypatch.setattr(sb, "run_canary", lambda *a: (True, ""))


def venv_read():
    return [] if sys.prefix == sys.base_prefix else [sys.prefix]


def claim(**kw):
    d = {"id": "D1", "root_cause": "norm-no-strip", "invariant": "INV-1", "at": "src/rules.py:2",
         "test_file": "test_d1.py", **CASES, "known": False}
    d.update(kw)
    return d


def setup_run(tmp_path, code=PLANTED, test=TEST, defect=None, cmd=CMD, read=None, claims_extra=None):
    repo = make_target(tmp_path, code)
    run = pr.prepare(repo, "rules", ["src"], test=cmd, read=venv_read() if read is None else read, kind="eval")
    (run / "tests" / "test_d1.py").write_text(test)
    claims = {"invariants": [{"id": "INV-1", "text": "norm strips", "intent": "docs/spec.md:1"}],
              "suspects": 1, "defects": [defect or claim()], **(claims_extra or {})}
    (run / "claims.json").write_text(json.dumps(claims))
    return repo, run


def verdict(run, **kw):
    return pr.run_all(run, **kw)["defects"][0]


# ---- planted gives proven, clean gives not_proven ----

def test_planted_defect_is_proven_and_clean_is_not(tmp_path, home, passthrough):
    _, run = setup_run(tmp_path / "a")
    assert verdict(run)["verdict"] == "proven"
    _, run2 = setup_run(tmp_path / "b", code=CLEAN)
    d = verdict(run2)
    assert d["verdict"] == "not_proven" and "exit status 0" in d["reason"], d["reason"]


def test_known_defect_keeps_its_verdict_and_is_labelled(tmp_path, home, passthrough):
    _, run = setup_run(tmp_path, defect=claim(known=True))
    d = verdict(run)
    assert d["verdict"] == "proven" and d["known"] is True
    assert {c["outcome"] for c in d["cases"]} == {"assertion", "passed"}


# ---- (a) nothing else proves ----

ERR_TEST = TEST.replace("assert norm(s) == \"a\"", "assert norm(s) == \"a\" if s == 'a' else None + 1")
FIXTURE_ERR = TEST.replace('def test_norm(s):', '@pytest.fixture\ndef bad():\n    raise RuntimeError("x")\n\n'
                           'def test_norm(s, bad):')
DUP = "class TestA:\n    def test_dup(self):\n        assert 1 == 2\n\nclass TestB:\n    def test_dup(self):\n        assert True\n"
FLAKY = textwrap.dedent('''
    import os, pytest
    from pathlib import Path
    from rules import norm

    @pytest.mark.parametrize("s", ["a", " A"], ids=["control", "defect"])
    def test_norm(s):
        f = Path(os.environ["HOME"]) / "flag"
        first = not f.exists()
        f.write_text("x")
        assert norm(s) == "a" if s == "a" else not first
''')
# A test file that runs `code` at import, with x = its own report path (from --junitxml), then ends the process
# before pytest writes the report: what a test can leave in out/ under the real pytest command.
JUNIT_OF = "next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--junitxml='))"


def own_report(code, **names):
    lets = "".join(f"{k} = {v!r}\n" for k, v in names.items())
    return f"import os, shutil, sys\nx = {JUNIT_OF}\n{lets}{code}\nos._exit(1)\n"


SLOW = TEST.replace("def test_norm(s):", "def test_norm(s):\n    import time\n    time.sleep(30)")
WRITER = TEST.replace("def test_norm(s):", "def test_norm(s):\n    open(__file__ + '.x', 'w').write('x')")
BAD_FORM = own_report("open(x, 'w').write('<testsuites><foo/></testsuites>')")
# inline: under the real sandbox a test cannot read the fixture folder
NODE_FORM = own_report("open(x, 'w').write(r)", r=(Path(__file__).parent / "proof_fixtures" / "node_describe.xml").read_text())
NO_XML = own_report("")

MATRIX = {
    "import_error": dict(test="import nonexistent_mod_xyz\n" + TEST, why="exit status|errored"),
    "fixture_error": dict(test=FIXTURE_ERR, why="exit status|errored"),
    "non_assertion_exception": dict(test=ERR_TEST, why="errored"),
    "timeout": dict(test=SLOW, why="timed out", timeout=2),
    "missing_xml": dict(test=NO_XML, why="no report"),
    "report_not_of_the_commands_form": dict(test=BAD_FORM, why="does not match the pytest form"),
    "node_report_under_a_pytest_command": dict(test=NODE_FORM, why="does not match the pytest form",
                                               defect=claim(defect_cases=["rules > norm::defect"])),
    "command_with_no_known_form": dict(cmd=f"{PY} {{tests}} {{junit}}", why="no known report form"),
    "missing_case": dict(defect=claim(defect_cases=["test_norm[nope]"]), why="missing"),
    "duplicate_case": dict(test=DUP, defect=claim(defect_cases=["test_dup"], control_cases=["test_dup"]),
                           why="duplicate"),
    "failing_control": dict(test=TEST.replace('["a", " A"]', '[" A", " A"]'), why="control_case"),
    "no_control": dict(defect=claim(control_cases=[]), why="no control"),
    "no_defect": dict(defect=claim(defect_cases=[]), why="no defect"),
    "intent_file_missing": dict(claims_extra={"invariants": [
        {"id": "INV-1", "text": "t", "intent": "docs/nope.md:1"}]}, why="intent"),
    "intent_line_past_end": dict(claims_extra={"invariants": [
        {"id": "INV-1", "text": "t", "intent": "docs/spec.md:99"}]}, why="past the end"),
    "intent_is_the_defect_line": dict(claims_extra={"invariants": [
        {"id": "INV-1", "text": "t", "intent": "src/rules.py:2"}]}, why="intent line is the defect line"),
    "intent_is_the_defect_line_spelled_02": dict(claims_extra={"invariants": [
        {"id": "INV-1", "text": "t", "intent": "src/rules.py:02"}]}, why="intent line is the defect line"),
    "intent_is_the_defect_line_spelled_dot": dict(claims_extra={"invariants": [
        {"id": "INV-1", "text": "t", "intent": "src/./rules.py:2"}]}, why="intent line is the defect line"),
    "invariant_unknown": dict(defect=claim(invariant="INV-9"), why="not in claims.json"),
    "at_outside_area": dict(defect=claim(at="docs/spec.md:1"), why="outside the area"),
    "runs_disagree": dict(test=FLAKY, why="exit status|defect_case"),
    "inputs_change_during_run": dict(test=WRITER, why="changed during the run"),
}


@pytest.mark.parametrize("name", MATRIX)
def test_nothing_but_a_clean_failing_case_proves(tmp_path, home, passthrough, name):
    m = dict(MATRIX[name])
    why, timeout = m.pop("why"), m.pop("timeout", 900)
    m = {"test": m.get("test", TEST), "defect": m.get("defect"), "cmd": m.get("cmd", CMD),
         "claims_extra": m.get("claims_extra")}
    if m["cmd"] != CMD:                 # a command with no known form is refused at prepare; here it was edited in later
        _, run = setup_run(tmp_path, **{**m, "cmd": CMD})
        meta = json.loads((run / "run.json").read_text())
        (run / "run.json").write_text(json.dumps({**meta, "test": m["cmd"]}))
    else:
        _, run = setup_run(tmp_path, **m)
    d = verdict(run, timeout=timeout)
    assert d["verdict"] == "not_proven" and re.search(str(why), d["reason"]), d["reason"]


@pytest.mark.parametrize("new_id,at", [("D1", "src/rules.py:2"), ("D9", "src/rules.py:02"), ("D9", "src/./rules.py:2")])
def test_refuted_claim_is_not_proven(tmp_path, home, passthrough, new_id, at):
    """A claim refuted at src/rules.py:2 stays refuted under another id and another spelling of that line."""
    _, run = setup_run(tmp_path, defect=claim(id=new_id, at=at))
    meta = json.loads((run / "run.json").read_text())
    meta["refuted"] = [{"id": "D1", "at": "src/rules.py:2"}]
    (run / "run.json").write_text(json.dumps(meta))
    d = verdict(run)
    assert d["verdict"] == "not_proven" and d["reason"] == "refuted earlier"


FAKE = own_report('flag = os.path.join(os.path.dirname(x), "flag")\n'
                  'if os.path.exists(flag): os._exit(1)\n'
                  'open(flag, "w").write("1")\n'
                  'open(x, "w").write(\'<testsuites><testsuite name="pytest"><testcase classname="t" name="d">'
                  '<failure message="assert 1 == 2">../tests/test_d1.py:1: in d</failure></testcase>'
                  '<testcase classname="t" name="c"/></testsuite></testsuites>\')')


def test_second_run_without_report_never_proves(tmp_path, home, passthrough):
    _, run = setup_run(tmp_path, test=FAKE, defect=claim(defect_cases=["d"], control_cases=["c"]))
    d = verdict(run)
    assert d["verdict"] == "not_proven" and "run 2" in d["reason"] and "no report" in d["reason"]


def bounded(fn, secs=60):
    """fn in a daemon thread: a parent that waits on a test's object fails this test, it does not hang the suite."""
    def call(*a, **kw):
        got = []
        def work():
            try:
                got.append((fn(*a, **kw), None))
            except (OSError, ValueError) as e:      # SandboxError and ReportError are ValueErrors
                got.append((None, e))
        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(secs)
        assert got, f"{fn.__name__} crashed or did not return in {secs}s"
        if got[0][1]:
            raise got[0][1]
        return got[0][0]
    return call


LEFT = {    # what a test leaves in out/ (x is its own report path) -> the reason
    "pipe": ("os.mkfifo(x)", "not a regular file"),
    "folder": ("os.mkdir(x)", "not a regular file"),
    "unreadable": ("open(x,'w').close(); os.chmod(x, 0)", "no report written"),
    "bad_encoding": ("open(x,'w').write('<?xml version=\"1.0\" encoding=\"foo\"?><a/>')", "not XML"),
    "folder_at_the_next_name": ("shutil.copy(good, x); os.mkdir(x.replace('run1','run2'))", "cannot be removed"),
    "full_folder_at_the_next_name": ("shutil.copy(good, x); os.makedirs(x.replace('run1','run2') + '/a')",
                                     "cannot be removed"),
    "control_pipe_at_the_next_name": ("shutil.copy(good, x); n=x.replace('run1','run2'); n==x or os.mkfifo(n)", None),
}


@pytest.mark.parametrize("kind", LEFT)
def test_any_object_left_in_out_is_a_named_refusal(tmp_path, home, passthrough, monkeypatch, kind):
    code, why = LEFT[kind]
    if kind == "unreadable" and os.geteuid() == 0:
        pytest.skip("root reads a file of mode 0")
    report = tmp_path / "good.xml"
    report.write_text('<testsuites><testsuite name="pytest"><testcase classname="t" name="d"><failure message="assert 0">'
                      '../tests/test_d1.py:1: in d</failure></testcase><testcase classname="t" name="c"/></testsuite></testsuites>')
    _, run = setup_run(tmp_path, test=own_report(code, good=str(report)), defect=claim(defect_cases=["d"], control_cases=["c"]))
    monkeypatch.setattr(pv, "parse_report", bounded(pv.parse_report))        # only the parent's own steps are timed
    monkeypatch.setattr(sb, "unlink_in_dir", bounded(sb.unlink_in_dir))
    pr.run_all(run)
    d = pr.read_results(run)["defects"][0]                                   # results.json is there and valid
    assert (d["verdict"] == "proven") if why is None else (d["verdict"] == "not_proven" and why in d["reason"]), d


def test_empty_defect_cases_never_prove(tmp_path, home, passthrough):
    _, run = setup_run(tmp_path, defect=claim(defect_cases=[]))
    assert verdict(run)["verdict"] == "not_proven"


def test_results_are_refused_when_inputs_change(tmp_path, home, passthrough):
    _, run = setup_run(tmp_path)
    pr.run_all(run)
    assert pr.read_results(run)["defects"][0]["verdict"] == "proven"
    (run / "tests" / "test_d1.py").write_text(TEST + "\n# edited\n")
    with pytest.raises(pr.ProofError, match="stale"):
        pr.read_results(run)


def test_log_is_never_written_through_a_link(tmp_path):
    victim = tmp_path / "victim.py"
    victim.write_text("keep\n")
    log = tmp_path / "logs" / "r.log"
    log.parent.mkdir()
    log.symlink_to(victim)
    rc, _ = sb.run_proc([PY, "-c", "print('hi')"], tmp_path, {"PATH": "/usr/bin:/bin"}, 30, log)
    assert rc == 0 and victim.read_text() == "keep\n" and "hi" in log.read_text()


def test_prefix_and_git_env_rules(tmp_path, home, monkeypatch):
    repo = make_target(tmp_path)
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "tool").write_text("#!/bin/sh\n")
    (home / ".local" / "bin" / "tool").chmod(0o755)
    assert sb.interpreter_prefix(str(home / ".local" / "bin" / "tool"), tmp_path / "run", repo) is None
    for bad in (repo, repo / "bin", home, home / ".ssh", Path("/")):
        with pytest.raises(sb.SandboxError):
            sb.check_prefix(bad, repo)
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", "/nonexistent")
    assert {k: v for k, v in sb.git_env().items() if k.startswith("GIT_")} == {
        "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_LAZY_FETCH": "1"}


def install(root, name="python3"):
    """A folder that looks like a real python installation, with a private file beside it."""
    (root / "bin").mkdir(parents=True)
    (root / "lib" / "python3.99").mkdir(parents=True)
    (root / "lib" / "python3.99" / "os.py").write_text("")
    (root / "private.txt").write_text("PLANTED-DOCUMENT")
    (root / "bin" / name).write_text("#!/bin/sh\n")
    (root / "bin" / name).chmod(0o755)
    return root.resolve()


def test_content_of_the_target_never_decides_a_read_prefix(tmp_path, home):
    repo, run = make_target(tmp_path).resolve(), (tmp_path / "run").resolve()
    good = install(tmp_path / "good")
    def prefix(argv0):
        return sb.interpreter_prefix(str(argv0), run, repo)
    for root in (run / "copy", repo):                                        # committed content, both places
        (root / "env" / "bin").mkdir(parents=True)
        (root / "env" / "pyvenv.cfg").write_text(f"home = {good}/bin\n")
        (root / "env" / "bin" / "runtests").write_text("#!/bin/sh\n")
        (root / "env" / "bin" / "runtests").chmod(0o755)
        (root / "env" / "bin" / "python3").symlink_to(good / "bin" / "python3")
        (root / "deps").symlink_to(good)
        (tmp_path / f"via-{root.name}").symlink_to(root / "env" / "bin")      # an outside link that leads back in
        for argv0 in (root / "env/bin/runtests", root / "env/bin/not-there", root / "env/bin/python3",
                      root / "deps/bin/python3", tmp_path / f"via-{root.name}" / "python3",
                      root / "src/../env/bin/python3", str(root).upper() + "/env/bin/python3"):
            assert prefix(argv0) is None, argv0
    git(repo, "add", "-Af")
    (repo / ".gitignore").write_text("env\nvenv\n")
    assert prefix("env/bin/python3") is None and prefix(good / "bin" / "python9") is None
    assert prefix(repo / "env" / "bin" / "python3") is None                  # ignored by name, yet tracked
    (repo / "venv" / "bin").mkdir(parents=True)                              # clean control: the owner's ignored venv
    (repo / "venv" / "bin" / "python3").symlink_to(good / "bin" / "python3")
    for argv0 in (repo / "venv/bin/python3", good / "bin/python3"):
        assert prefix(argv0) == good and sb.check_prefix(good, repo) == good
    shims = tmp_path / "shims-root"                                          # an existing `python3` is not enough
    (shims / "bin").mkdir(parents=True)
    (shims / "bin" / "python3").write_text("#!/bin/sh\n")
    (shims / "bin" / "python3").chmod(0o755)
    with pytest.raises(sb.SandboxError, match="not a python or node installation"):
        sb.check_prefix(prefix(shims / "bin" / "python3"), repo)


def test_read_folder_outside_the_target_must_be_a_dependency_folder(tmp_path, home):
    repo = make_target(tmp_path)
    for n in ("Documents", "node_modules", "venv"):
        (home / n).mkdir()
    (home / "venv" / "pyvenv.cfg").write_text("")
    (repo / "node_modules").symlink_to(home / "Documents")                   # the name of a link does not count
    for bad in (home / "Documents", repo / "node_modules"):
        with pytest.raises(sb.SandboxError, match="not a venv or node_modules"):
            sb.check_read_dir(bad, repo)
    for ok in ("node_modules", "venv"):
        assert sb.check_read_dir(home / ok, repo) == (home / ok).resolve()


def test_git_dir_in_the_environment_never_reaches_the_target(tmp_path, home, passthrough, monkeypatch):
    repo = make_target(tmp_path)
    head = git(repo, "symbolic-ref", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    pr.prepare(repo, "rules", ["src"], test=CMD, read=venv_read(), kind="eval")
    monkeypatch.delenv("GIT_DIR")
    assert git(repo, "symbolic-ref", "HEAD") == head


def test_get_sandbox_fills_placeholders_before_reading_the_interpreter(tmp_path, home, passthrough, monkeypatch):
    repo = make_target(tmp_path)
    run = pr.prepare(repo, "rules", ["src"], test="{repo}/.venv/bin/python -m pytest --junitxml={junit} {tests}",
                     read=[], kind="eval")
    seen = []
    monkeypatch.setattr(sb, "interpreter_prefix", lambda argv0, run, repo: seen.append(argv0))
    pr.get_sandbox(run, json.loads((run / "run.json").read_text()))
    assert seen == [str(repo.resolve() / ".venv/bin/python")]


# ---- (b) the target is untouched ----

def snap(repo):
    return [git(repo, *a) for a in (("status", "--porcelain", "-uall"), ("for-each-ref",), ("worktree", "list"),
                                    ("rev-parse", "HEAD"))]


def test_target_repo_is_unchanged_by_prepare_and_run(tmp_path, home, passthrough):
    repo = make_target(tmp_path)
    (repo / "src" / "dirty.py").write_text("x = 1\n")
    before = snap(repo)
    run = pr.prepare(repo, "rules", ["src"], test=CMD, read=venv_read())
    (run / "tests" / "test_d1.py").write_text(TEST)
    (run / "claims.json").write_text(json.dumps({"invariants": [{"id": "INV-1", "text": "t",
                                    "intent": "docs/spec.md:1"}], "suspects": 1, "defects": [claim()]}))
    pr.run_all(run)
    assert snap(repo) == before
    meta = json.loads((run / "run.json").read_text())
    assert meta["dirty"] == ["src/dirty.py"] and not (run / "copy" / "src" / "dirty.py").exists()
    assert meta["repo_key"] == git(repo, "rev-list", "--max-parents=0", "HEAD").strip()
    assert oct(run.stat().st_mode & 0o777) == "0o700" and runlog_name(repo) in str(run)


def test_target_git_config_cannot_start_a_program(tmp_path, home):
    """The target's own .git/config names an fsmonitor hook and a clean filter; prepare starts neither."""
    repo = make_target(tmp_path)
    marker = tmp_path / "ran.txt"
    for name, body in (("fsm", "echo fsmonitor"), ("clean", "echo filter")):
        (tmp_path / f"{name}.sh").write_text(f"#!/bin/sh\n{body} >> {marker}\ncat\n")
        (tmp_path / f"{name}.sh").chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(tmp_path / "fsm.sh"))
    git(repo, "config", "filter.mark.clean", str(tmp_path / "clean.sh"))
    (repo / "src" / ".gitattributes").write_text("*.py filter=mark\n")
    os.utime(repo / "src" / "rules.py", (1e9, 1e9))        # same bytes, new stat: status must check content
    (repo / "src" / "new.py").write_text("x = 1\n")
    run = pr.prepare(repo, "rules", ["src"], test=CMD, read=[])
    assert not marker.exists(), marker.read_text()
    assert json.loads((run / "run.json").read_text())["dirty"] == ["src/.gitattributes", "src/new.py"]
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    for argv, seen in ((["ls-files"], "fsmonitor"), (["-c", "core.fsmonitor=false", "status", "--porcelain"], "filter")):
        subprocess.run(["git", "-C", str(repo), *argv], capture_output=True, stdin=subprocess.DEVNULL, env=env, check=True)
        assert seen in marker.read_text()                   # control: without the guard, git starts it
        marker.unlink()


def runlog_name(repo):
    import runlog
    return runlog.runs_parent(repo).name


# ---- prepare refusals ----

def test_prepare_without_a_test_command_is_a_named_error(tmp_path, home):
    repo = make_target(tmp_path)
    with pytest.raises(pr.ProofError, match="no test command"):
        pr.prepare(repo, "rules", ["src"])
    for bad in ("echo {tests}", "echo {junit}"):
        with pytest.raises(pr.ProofError, match="must contain"):
            pr.prepare(repo, "rules", ["src"], test=bad)
    for bad in (f"{PY} {{tests}} {{junit}}", "node {tests} --test-reporter=junit --test-reporter-destination={junit}",
                "sh -c 'pytest --junitxml={junit} {tests}'", "pytest --junitxml={junit}.xml {tests}"):
        with pytest.raises(pr.ProofError, match="no known report form"):
            pr.prepare(repo, "rules", ["src"], test=bad)
    assert not (home / ".gearbox-state" / "repo-health-correctness").exists()


def test_test_line_in_the_invariants_file_is_used(tmp_path, home):
    repo = make_target(tmp_path)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "invariants.md").write_text(
        f"# x\ntest: {CMD}\n## rules\npaths: src\nlast-proof: 2026-12-01 abc\n- INV-1: norm strips (docs/spec.md:1)\n")
    cfg = pr.parse_invariants(repo)
    assert cfg["areas"]["rules"]["invariants"][0]["intent"] == "docs/spec.md:1" and cfg["test"] == CMD
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "inv")
    assert pr.prepare(repo, "rules", ["src"]).is_dir()


def test_missing_invariants_file_is_empty_and_malformed_is_an_error(tmp_path):
    assert pr.parse_invariants(tmp_path)["areas"] == {}
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "invariants.md").write_text("## a\npaths: src\nthis is not a line\n")
    with pytest.raises(pr.ProofError, match="invariants.md:3"):
        pr.parse_invariants(tmp_path)


def test_shallow_target_and_run_folder_inside_target_are_named_errors(tmp_path, home, monkeypatch):
    repo = make_target(tmp_path)
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)], check=True)
    with pytest.raises(pr.ProofError, match="shallow"):
        pr.prepare(shallow, "rules", ["src"], test=CMD)
    monkeypatch.setenv("HOME", str(repo / "src"))
    with pytest.raises(pr.ProofError, match="inside the target"):
        pr.prepare(repo, "rules", ["src"], test=CMD)
    assert not (repo / "src" / ".gearbox-state").exists()


# ---- (d) the environment, (e) paths, (f) the canary ----

def test_a_secret_in_the_callers_environment_does_not_reach_the_test(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "hunter2")
    (tmp_path / "out").mkdir()
    env = sb.build_env(tmp_path, "x")
    assert set(env) == {"PATH", "LANG", "HOME", "TMPDIR", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH"}
    log = tmp_path / "log"
    sb.run_proc([PY, "-c", "import os;print(sorted(os.environ))"], tmp_path, env, 60, log)
    assert "AWS_SECRET_ACCESS_KEY" not in log.read_text()


@pytest.mark.parametrize("name", ["/etc/passwd", "../x.py", "a/../../x.py", "", "a\x00b.py", "link/x.py", "flink.py"])
def test_test_paths_outside_tests_are_refused(tmp_path, name):
    (tmp_path / "tests" / "real").mkdir(parents=True)
    (tmp_path / "tests" / "real" / "x.py").write_text("")
    (tmp_path / "tests" / "link").symlink_to(tmp_path / "tests" / "real")
    (tmp_path / "tests" / "flink.py").symlink_to(tmp_path / "tests" / "real" / "x.py")
    with pytest.raises(pr.ProofError):
        pr.resolve_test(tmp_path, name)
    assert pr.resolve_test(tmp_path, "real/x.py").name == "x.py"


def test_a_canary_that_gets_through_gives_not_run(tmp_path, home, monkeypatch):
    monkeypatch.setattr(sb, "sandbox_present", lambda: True)
    monkeypatch.setattr(sb, "wrap_argv", lambda prof, argv: argv)       # no sandbox: everything gets through
    _, run = setup_run(tmp_path)
    out = pr.run_all(run)
    d = out["defects"][0]
    assert d["verdict"] == "not_run" and "got through" in d["reason"] and out["network_blocked"] is False


def test_no_sandbox_gives_not_run(tmp_path, home, monkeypatch):
    monkeypatch.setattr(sb, "sandbox_present", lambda: False)
    _, run = setup_run(tmp_path)
    assert verdict(run)["verdict"] == "not_run"


# ---- (c) the real sandbox ----

PROBE = textwrap.dedent('''
    import json, socket, sys
    a = json.loads(sys.argv[1]); r = {}
    for k, p in a["read"].items():
        try:
            open(p, "rb").read(); r[k] = "ok"
        except PermissionError:
            r[k] = "refused"
    try:
        open(a["write"], "w").write("x"); r["write"] = "ok"
    except OSError:
        r["write"] = "refused"
    try:
        socket.create_connection(("127.0.0.1", a["port"]), timeout=3); r["net"] = "ok"
    except PermissionError:
        r["net"] = "refused"
    except OSError as e:
        r["net"] = type(e).__name__
    try:
        b = socket.socket(); b.bind(("127.0.0.1", 0)); b.listen(1); r["bind"] = "ok"
    except PermissionError:
        r["bind"] = "refused"
    print(json.dumps(r))
''')


def real_run(tmp_path, **kw):
    repo, run = setup_run(tmp_path, **kw)
    return repo, run, pr.get_sandbox(run, json.loads((run / "run.json").read_text()))


def test_planted_defect_is_proven_and_clean_is_not_under_real_sandbox(tmp_path, home):
    _, run = setup_run(tmp_path / "a")
    out = pr.run_all(run)
    assert out["network_blocked"] is True and out["defects"][0]["verdict"] == "proven", out
    _, run2 = setup_run(tmp_path / "b", code=CLEAN)
    assert verdict(run2)["verdict"] == "not_proven"
    (run / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    assert pr.smoke(run, "test_ok.py")["ok"] is True


def test_sandbox_denies_network_env_home_and_copy_write(tmp_path, home):
    other = make_target(tmp_path / "elsewhere")
    (home / "token.txt").write_text("s")
    _, run, box = real_run(tmp_path)
    assert box.ok and box.network_blocked, box.reason
    import socket
    lst = socket.socket()
    lst.bind(("127.0.0.1", 0))
    lst.listen(1)
    args = {"read": {"copy": str(run / "copy/src/rules.py"), "env": str(run / "copy/.env"),
                     "home": str(home / "token.txt"), "outside": str(other / "src/rules.py"),
                     "git_objects": next(str(q) for q in (run / "copy/.git").rglob("*") if q.is_file())},
            "write": str(run / "copy/x"), "port": lst.getsockname()[1]}
    log = run / "out" / "probe.log"
    sb.run_proc(box.wrap([PY, "-I", "-c", PROBE, json.dumps(args)]), run / "copy", sb.build_env(run), 60, log)
    lst.close()
    assert json.loads(log.read_text().splitlines()[-1]) == {
        "copy": "ok", "env": "refused", "home": "refused", "outside": "refused", "git_objects": "refused",
        "write": "refused", "net": "refused", "bind": "refused"}


def test_sandbox_denies_checkout_outside_home(tmp_path, home):
    other = make_target(tmp_path / "elsewhere")
    repo, run, box = real_run(tmp_path)
    log = run / "out" / "probe.log"
    args = {"read": {"outside": str(other / "src/rules.py")}, "write": str(run / "out" / "w"), "port": 9}
    sb.run_proc(box.wrap([PY, "-I", "-c", PROBE, json.dumps(args)]), run / "copy", sb.build_env(run), 60, log)
    got = json.loads(log.read_text().splitlines()[-1])
    assert got["outside"] == "refused" and got["write"] == "ok"        # out/ is the one writable folder
    with pytest.raises(sb.SandboxError, match="tracked"):
        sb.check_read_dir(repo / "src", repo)                          # a source folder is refused
    (repo / "venv").mkdir()
    (repo / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    with pytest.raises(sb.SandboxError, match="not git-ignored"):
        sb.check_read_dir(repo / "venv", repo)                         # untracked, not ignored: refused
    (repo / ".gitignore").write_text("venv\n")
    assert sb.check_read_dir(repo / "venv", repo) == (repo / "venv").resolve()
    for bad in (repo, home, tmp_path, repo / ".git"):
        with pytest.raises(sb.SandboxError):
            sb.check_read_dir(bad, repo)


def test_committed_content_never_opens_a_private_folder(tmp_path, home):
    """End to end: a committed pyvenv.cfg, a committed link, and a link in an allowed venv open nothing."""
    private = install(tmp_path / "private")
    repo = make_target(tmp_path)
    (repo / "env" / "bin").mkdir(parents=True)
    (repo / "env" / "pyvenv.cfg").write_text(f"home = {private}/bin\n")
    (repo / "env" / "bin" / "python3").symlink_to(private / "bin" / "python3")
    (repo / "env" / "bin" / "runtests").write_text("#!/bin/sh\n")
    (repo / "env" / "bin" / "runtests").chmod(0o755)
    (repo / ".gitignore").write_text("venv\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "env")
    venv = repo / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(f"home = {private}/bin\n")
    (venv / "leak").symlink_to(private)
    (venv / "bin" / "python3").symlink_to(private / "bin" / "python3")
    def private_is(argv0, path):
        run = pr.prepare(repo, "rules", ["src"], test=CMD, read=[str(venv)], kind="eval")
        meta = {**json.loads((run / "run.json").read_text()), "test": f"{argv0} {{tests}} {{junit}}"}   # argv0 under test
        box = pr.get_sandbox(run, meta)
        assert box.ok, box.reason
        log = run / "logs" / "p.log"
        sb.run_proc(box.wrap(["/bin/cat", str(path)]), run / "copy", sb.build_env(run), 60, log)
        return log.read_text()
    for argv0 in ("env/bin/runtests", "{copy}/env/bin/python3", "{repo}/env/bin/python3", "env/bin/not-there"):
        for path in (private / "private.txt", venv / "leak" / "private.txt"):
            assert "not permitted" in private_is(argv0, path), (argv0, path)
    # control: the owner's ignored venv names this installation, so the probe can see an open folder
    assert private_is("{repo}/venv/bin/python3", private / "private.txt") == "PLANTED-DOCUMENT"


def test_canary_sees_a_profile_that_lets_bind_through(tmp_path, home):
    _, run, box = real_run(tmp_path)
    assert box.ok
    ok, why = sb.run_canary(run, box.profile.replace("(deny network-inbound)", ""), sb.wrap_argv)
    assert not ok and "bind=ok" in why
    assert "(deny network-inbound)" in sb.build_profile(run, [], [])


ENV_PROBE = textwrap.dedent('''
    import ctypes, ctypes.util, os, sys
    sys.path.insert(0, sys.argv[1])
    import proof_run as pr
    if sys.argv[2:] != ["norestart"]:
        pr.reexec_clean()
    libc = ctypes.CDLL(ctypes.util.find_library("c"))
    mib = (ctypes.c_int * 3)(1, 49, os.getpid())          # KERN_PROCARGS2 of this very process
    size = ctypes.c_size_t(0)
    libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0)
    buf = ctypes.create_string_buffer(size.value)
    libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0)
    print("SEEN" if b"proofmarker-4417" in buf.raw else "HIDDEN")
''')


def test_restart_hides_the_callers_environment_from_the_tools_own_process(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text(ENV_PROBE)
    env = {**os.environ, "PROOF_PLANTED_MARKER": "proofmarker-4417"}   # a planted marker, never a real variable
    env.pop(pr.CLEAN_MARK, None)
    def run(e, *extra):
        return subprocess.run([PY, str(probe), str(Path(pr.__file__).parent), *extra], env=e,
                              capture_output=True, text=True, timeout=60)
    control = run(env, "norestart")                        # no restart: the probe must see the marker
    assert control.returncode == 0 and control.stdout.strip() == "SEEN", control.stderr
    restarted = run(env)
    assert restarted.returncode == 0 and restarted.stdout.strip() == "HIDDEN", restarted.stderr
    for mark in ("1", "0", str(os.getpid())):              # a marker set by a caller never skips the restart
        inherited = run({**env, pr.CLEAN_MARK: mark})
        assert inherited.returncode == 0 and inherited.stdout.strip() == "HIDDEN", (mark, inherited.stderr)
    assert pr.clean_env({"PATH": "/x", "SECRET": "s", "HOME": "/h"}) == {"PATH": "/x", "HOME": "/h", pr.CLEAN_MARK: str(os.getpid())}


APP_PLIST = ('<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>CFBundleExecutable</key>'
             '<string>x</string><key>CFBundleIdentifier</key><string>local.proofprobe</string><key>CFBundleName</key>'
             '<string>x</string><key>CFBundlePackageType</key><string>APPL</string><key>LSBackgroundOnly</key><true/>'
             '</dict></plist>')


def _wait_for(path, secs):
    import time
    end = time.time() + secs
    while time.time() < end and not path.exists():
        time.sleep(0.25)
    return path.exists()


def test_sandbox_closes_launchservices_and_the_keychain(tmp_path, home):
    _, run, box = real_run(tmp_path)
    assert box.ok
    app, mark = run / "out" / "P.app", tmp_path / "MARK"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_text(APP_PLIST)
    exe = app / "Contents" / "MacOS" / "x"
    exe.write_text(f"#!/bin/sh\necho launched > {mark}\n")
    exe.chmod(0o755)
    launch = ["/usr/bin/open", "-g", "-j", "-n", str(app)]
    subprocess.run(launch, capture_output=True, timeout=30)             # control: unsandboxed, must launch it
    assert _wait_for(mark, 15), "control did not launch the app: the probe proves nothing"
    mark.unlink()
    sb.run_proc(box.wrap(launch), run / "copy", sb.build_env(run), 30, run / "logs" / "open.log")
    assert not _wait_for(mark, 4), "a sandboxed test launched an app through LaunchServices"
    kc = run / "out" / "k.keychain-db"                                   # a keychain of our own, never a real one
    find = ["/usr/bin/security", "find-generic-password", "-s", "proofsvc", "-w", str(kc)]
    try:
        for cmd in (["create-keychain", "-p", "x", str(kc)], ["unlock-keychain", "-p", "x", str(kc)],
                    ["add-generic-password", "-a", "a", "-s", "proofsvc", "-w", "PLANTED-ITEM", "-A", str(kc)]):
            assert subprocess.run(["/usr/bin/security", *cmd], capture_output=True, timeout=30).returncode == 0
        ctl = subprocess.run(find, capture_output=True, text=True, timeout=30)
        assert ctl.stdout.strip() == "PLANTED-ITEM"                      # control: unsandboxed reads it
        sb.run_proc(box.wrap(find), run / "copy", sb.build_env(run), 30, run / "logs" / "kc.log")
        assert "PLANTED-ITEM" not in (run / "logs" / "kc.log").read_text()
    finally:
        subprocess.run(["/usr/bin/security", "delete-keychain", str(kc)], capture_output=True, timeout=30)


def test_a_test_that_replaces_out_with_a_link_never_reaches_the_target(tmp_path, home, passthrough):
    """Parent side alone (no profile): out/ turned into a link is refused, not followed."""
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "run2-0.xml").write_text("keep\n")
    swap = textwrap.dedent(f'''
        import os, shutil
        out = os.environ["HOME"]
        shutil.rmtree(out)
        os.symlink({str(victim)!r}, out)
    ''') + TEST
    _, run = setup_run(tmp_path, test=swap)
    d = verdict(run)
    assert d["verdict"] == "not_proven"
    assert (victim / "run2-0.xml").read_text() == "keep\n"          # the parent never unlinked through the link
    with pytest.raises(sb.SandboxError, match="link"):
        sb.unlink_in_dir(run / "out", "run2-0.xml")
    with pytest.raises(pv.ReportError):
        pv.parse_report(run / "out" / "run1-0.xml", "pytest")


def test_out_cannot_be_replaced_by_a_link_in_the_real_sandbox(tmp_path, home):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "run2-0.xml").write_text("keep\n")
    _, run, box = real_run(tmp_path)
    log = run / "logs" / "swap.log"
    code = f"import os, shutil\nshutil.rmtree({str(run / 'out')!r})\nos.symlink({str(victim)!r}, {str(run / 'out')!r})\n"
    rc, _ = sb.run_proc(box.wrap([PY, "-I", "-c", code]), run / "copy", sb.build_env(run), 60, log)
    assert rc != 0 and (run / "out").is_dir() and not (run / "out").is_symlink()
    assert (victim / "run2-0.xml").read_text() == "keep\n"
    sb.run_proc(box.wrap([PY, "-I", "-c", "open(%r, 'w').write('x')" % str(run / "out" / "f")]), run / "copy",
                sb.build_env(run), 60, log)
    assert (run / "out" / "f").exists()                              # writing inside out/ still works


def test_sandbox_denies_preferences_and_unlisted_services_but_allows_user_lookup(tmp_path, home):
    _, run, box = real_run(tmp_path)
    assert box.ok and "(deny mach-lookup)" in box.profile and "(deny user-preference-write)" in box.profile
    domain = f"local.proofprobe-{os.getpid()}"                      # a planted test domain, never a real one
    plist = Path(pwd_home()) / "Library" / "Preferences" / f"{domain}.plist"
    read, write = ["/usr/bin/defaults", "read", domain, "k"], ["/usr/bin/defaults", "write", domain, "k", "CHANGED"]
    log = run / "logs" / "prefs.log"
    try:
        subprocess.run(["/usr/bin/defaults", "write", domain, "k", "PLANTED"], check=True, timeout=30)
        ctl = subprocess.run(read, capture_output=True, text=True, timeout=30)
        assert ctl.returncode == 0 and ctl.stdout.strip() == "PLANTED"                      # control: unsandboxed reads it
        sb.run_proc(box.wrap(read), run / "copy", sb.build_env(run), 30, log)
        assert "PLANTED" not in log.read_text()
        sb.run_proc(box.wrap(write), run / "copy", sb.build_env(run), 30, log)
        after = subprocess.run(read, capture_output=True, text=True, timeout=30)
        assert after.stdout.strip() == "PLANTED"                    # the sandboxed write changed nothing
    finally:
        subprocess.run(["/usr/bin/defaults", "delete", domain], capture_output=True, timeout=30)
        plist.unlink(missing_ok=True)
    who = "import os, pwd; print(pwd.getpwuid(os.getuid()).pw_name)"   # the one allowed service
    sb.run_proc(box.wrap([PY, "-I", "-c", who]), run / "copy", sb.build_env(run), 30, log)
    assert log.read_text().strip() == pwd_name()


def pwd_name():
    import pwd
    return pwd.getpwuid(os.getuid()).pw_name


def pwd_home():
    import pwd
    return pwd.getpwuid(os.getuid()).pw_dir

