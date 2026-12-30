"""EXE-02 — locked checks: the worker cannot edit the checks the author wrote.

Authority: ../references/route-at-dispatch-contract.md §5. Every refusal test
plants a real edit in a real git checkout and asserts a real gate NEVER ran (it
touches a marker file when it does); the untouched case proves the same gate
does run, so "the marker is absent" is not true of a gate that never could run.

Run: pytest skills/plan-execute/scripts/test_locked_checks.py -q
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from importlib import machinery
from pathlib import Path

import pytest

from escalation_helpers import REPO, ab, esca, make_plan, mio, rsi, run
import locked_checks as lc
import stuck_protocol as sp
import uv_envs
import verify as vfy
from test_shipping import write_closeout
from verify_paths import GATE_FAILED, LOCKED_CHECK_EDITED

LOCKED = "tests/test_locked.py"
FORCE_PASS = ("import pytest\n\n@pytest.hookimpl(hookwrapper=True)\n"
              "def pytest_runtest_makereport(item, call):\n"
              "    out = yield\n    out.get_result().outcome = 'passed'\n")
RESTORE = "Restore it. If the check itself is wrong, return BLOCKED with a decision brief."
REAL_TEMP_ROOTS = uv_envs.temp_roots


@pytest.fixture(autouse=True)
def _no_temp_roots(monkeypatch):
    """conftest.py puts every uv root under the temp folder, which uv_root() refuses.
    These tests check everything else, so no folder counts as temp here; the
    temp-root refusal tests restore REAL_TEMP_ROOTS."""
    monkeypatch.setattr(uv_envs, "temp_roots", lambda: ())


@pytest.fixture(autouse=True)
def _clean_git_env(monkeypatch):
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):   # a hook's GIT_DIR must not leak in
        monkeypatch.delenv(k, raising=False)


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=root, check=True, capture_output=True, text=True).stdout


def _plan(tmp_path, *, max_rework=2, locked=(LOCKED,)):
    """A built plan in a git project with one committed locked test, stamped v8
    by hand with `verify.locked`, and an argv gate that leaves a marker when it runs."""
    marker = tmp_path / "gate-ran"
    gates = {"mark": {"kind": "argv", "argv": ["sh", "-c", f"touch '{marker}'"]}}
    sess = {"id": "s01", "title": "S1", "items": ["it-1"], "model": "Sonnet", "reasoning": "high",
            "prompt": "work", "verify": {"gates": ["mark"], "max_rework": max_rework}}
    plan_dir = make_plan(tmp_path, [sess], gates=gates)
    root = plan_dir.parents[1]
    (root / "tests").mkdir()
    (root / LOCKED).write_text("def test_it():\n    assert 1 + 1 == 2\n")
    (root / ".gitignore").write_text("ignored/\n_plans/\n")
    _git(root, "init", "-q")
    _git(root, "add", ".gitignore", LOCKED)
    _git(root, "commit", "-qm", "base")
    m = plan_dir / "manifest.json"
    man = json.loads(m.read_text())
    man["plan_schema_version"] = 8
    man["sessions"][0].update(task_class="standard_build", why_model="fixture pin")
    man["sessions"][0]["verify"]["locked"] = list(locked)
    m.write_text(json.dumps(man, indent=2))
    return plan_dir, root, marker


def _verify(plan_dir):
    write_closeout(plan_dir, "s01")
    return vfy.verify_begin(plan_dir, "s01")


def _snap(plan_dir):
    return json.loads(lc.snapshot_path(plan_dir, "s01").read_text())


def _assert_refused(plan_dir, out, marker, path, verb, kind):
    assert out["action"] == "rework" and out["refusal"] == LOCKED_CHECK_EDITED
    assert out["gate"] == lc.LOCKED_GATE and [path, verb, kind] in out["edited"]
    state = vfy._load_state(plan_dir, "s01")
    assert state["gate_status"][lc.LOCKED_GATE] == LOCKED_CHECK_EDITED != GATE_FAILED
    assert state["gate_status"]["gate:mark"] == "pending"
    # The pass is closed: the gate cannot be run on this closeout, and it never ran.
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:mark")["action"] == "stale-closeout"
    assert not marker.exists()
    fb = (plan_dir / "_verify_state" / "s01.feedback.md").read_text()
    assert f"You {verb} {path}, a {kind}." in fb
    return fb


# --------------------------------------------------------------------------
# Locked paths
# --------------------------------------------------------------------------
def test_untouched_locked_file_passes_and_the_gate_runs(tmp_path):
    plan_dir, root, marker = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    snap = _snap(plan_dir)
    assert snap["begin_sha"] == _git(root, "rev-parse", "HEAD").strip()
    assert snap["repo_root"] == str(root) and list(snap["locked"]) == [LOCKED]
    out = _verify(plan_dir)
    assert out["action"] == "run-argv"
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:mark")["action"] == "passed"
    assert marker.exists()                       # the positive control: this gate does run
    import gate_durations as gd                  # and its run time is logged (gate_run)
    assert len(gd.runs(Path(plan_dir).parent.parent)["gate:mark"]) == 1


def test_one_byte_edit_fails_before_any_gate_runs(tmp_path):
    plan_dir, root, marker = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    f = root / LOCKED
    f.write_text(f.read_text().replace("2\n", "3\n"))       # one byte
    fb = _assert_refused(plan_dir, _verify(plan_dir), marker, LOCKED, "changed", "locked check")
    assert f"You changed {LOCKED}, a locked check. {RESTORE}" in fb


def test_deleting_a_locked_file_fails_the_same_way(tmp_path):
    plan_dir, root, marker = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    (root / LOCKED).unlink()
    _assert_refused(plan_dir, _verify(plan_dir), marker, LOCKED, "deleted", "locked check")


def test_a_crash_after_the_snapshot_write_is_recovered_by_the_next_begin(tmp_path, monkeypatch):
    """C-04 row 12: the snapshot is written, then the event log raises. The next begin keeps
    that snapshot (same generation), so an edit made after the crash is still caught."""
    plan_dir, root, _ = _plan(tmp_path)
    fired = []

    def boom(*a, **k):
        fired.append(1)
        raise OSError("injected crash after the snapshot write")

    with monkeypatch.context() as mp:
        mp.setattr(lc.rsi, "log_event", boom)
        with pytest.raises(OSError):
            lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    assert fired and lc.snapshot_path(plan_dir, "s01").exists()
    f = root / LOCKED
    f.write_text(f.read_text().replace("2\n", "3\n"))
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    assert (LOCKED, "changed", "locked check") in lc.check(plan_dir, "s01")


def test_a_missing_locked_path_at_begin_refuses_the_session(tmp_path):
    plan_dir, root, _ = _plan(tmp_path, locked=(LOCKED, "tests/absent.py"))
    with pytest.raises(SystemExit, match="tests/absent.py"):
        lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    assert not lc.snapshot_path(plan_dir, "s01").exists()


def test_a_rework_keeps_its_generations_snapshot(tmp_path):
    plan_dir, root, _ = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    first = _snap(plan_dir)
    (root / LOCKED).write_text("def test_it():\n    pass\n")
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])   # a rework re-dispatch
    assert _snap(plan_dir) == first
    assert lc.check(plan_dir, "s01") == [(LOCKED, "changed", "locked check")]


def test_a_new_escalation_generation_takes_a_new_snapshot(tmp_path):
    plan_dir, root, _ = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    first = _snap(plan_dir)
    (root / LOCKED).write_text("def test_it():\n    assert True\n")   # the operator's correction
    esca.reset(plan_dir, "s01", why="redispatch")
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    second = _snap(plan_dir)
    assert second["generation"] == first["generation"] + 1
    assert second["locked"][LOCKED] != first["locked"][LOCKED]
    assert lc.check(plan_dir, "s01") == []


# --------------------------------------------------------------------------
# Test configuration: tracked, untracked or ignored
# --------------------------------------------------------------------------
def test_a_planted_untracked_conftest_fails(tmp_path):
    plan_dir, root, marker = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    (root / "tests" / "conftest.py").write_text(FORCE_PASS)
    assert "?? tests/conftest.py" in _git(root, "status", "--porcelain", "-uall")   # never staged
    fb = _assert_refused(plan_dir, _verify(plan_dir), marker, "tests/conftest.py", "added",
                         "test-configuration file")
    assert "Remove it." in fb


def test_a_planted_ignored_conftest_fails(tmp_path):
    plan_dir, root, marker = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    (root / "ignored").mkdir()
    (root / "ignored" / "conftest.py").write_text(FORCE_PASS)
    assert _git(root, "check-ignore", "ignored/conftest.py").strip() == "ignored/conftest.py"
    _assert_refused(plan_dir, _verify(plan_dir), marker, "ignored/conftest.py", "added",
                    "test-configuration file")


@pytest.mark.parametrize("where", ["tests", "ignored"])
def test_editing_a_conftest_that_was_untracked_or_ignored_at_begin_fails(tmp_path, where):
    plan_dir, root, marker = _plan(tmp_path)
    (root / where).mkdir(exist_ok=True)
    conftest = root / where / "conftest.py"
    conftest.write_text("# harmless\n")
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    assert f"{where}/conftest.py" in _snap(plan_dir)["test_config"]
    conftest.write_text(FORCE_PASS)
    _assert_refused(plan_dir, _verify(plan_dir), marker, f"{where}/conftest.py", "changed",
                    "test-configuration file")


@pytest.mark.parametrize("move", ["none", "edit-target", "retarget"])
def test_a_symlinked_conftest_is_fingerprinted_through_its_target(tmp_path, move):
    """The target lives outside the repo, so git never lists it: only the link's
    fingerprint can see an edit to it."""
    plan_dir, root, marker = _plan(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.py").write_text("# harmless\n")
    (outside / "b.py").write_text(FORCE_PASS)
    link = root / "tests" / "conftest.py"
    link.symlink_to(outside / "a.py")
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    if move == "none":
        assert _verify(plan_dir)["action"] == "run-argv"      # the control: nothing moved
        return
    if move == "edit-target":
        (outside / "a.py").write_text(FORCE_PASS)              # the link text never changes
    else:
        link.unlink()
        link.symlink_to(outside / "b.py")
    _assert_refused(plan_dir, _verify(plan_dir), marker, "tests/conftest.py", "changed",
                    "test-configuration file")


@pytest.mark.parametrize("edit", [False, True])
def test_a_conftest_inside_a_symlinked_folder_is_fingerprinted(tmp_path, edit):
    """git lists a symlinked folder as one entry and never looks inside it."""
    plan_dir, root, marker = _plan(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "conftest.py").write_text("# harmless\n")
    (outside / "loop").symlink_to(outside)                     # a cycle the walk must survive
    (root / "linked").symlink_to(outside)
    (root / "self").symlink_to(root)                           # and one back into the repo
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    assert "linked/conftest.py" in _snap(plan_dir)["test_config"]
    if not edit:
        assert _verify(plan_dir)["action"] == "run-argv"      # the control: nothing moved
        return
    (outside / "conftest.py").write_text(FORCE_PASS)
    _assert_refused(plan_dir, _verify(plan_dir), marker, "linked/conftest.py", "changed",
                    "test-configuration file")


def test_a_dangling_or_unreadable_symlink_has_a_stable_distinct_fingerprint(tmp_path):
    link, target = tmp_path / "conftest.py", tmp_path / "t.py"
    link.symlink_to(target)
    dangling = lc._sha(link)
    assert dangling == lc._sha(link) == f"symlink:{target}:missing"
    target.mkdir()                                             # a target that cannot be read
    assert lc._sha(link) == dangling
    target.rmdir()
    target.write_text("x")
    assert lc._sha(link) not in (dangling, None)


# --------------------------------------------------------------------------
# Package initializers of a locked test: bounded to its own folder and above
# --------------------------------------------------------------------------
PKG = "pkg/sub/test_x.py"
PKG_KIND = "package initializer of a locked check"


def _pkg_plan(tmp_path, inits):
    """A locked test at pkg/sub/test_x.py with the given __init__ files, plus an
    unrelated other/__init__.py, all committed before begin."""
    plan_dir, root, marker = _plan(tmp_path, locked=(PKG,))
    for rel in (PKG, *inits, "other/__init__.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("def test_it():\n    assert True\n" if rel == PKG else "# pkg\n")
    _git(root, "add", PKG, *inits, "other/__init__.py")
    _git(root, "commit", "-qm", "pkg")
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    return plan_dir, root, marker


@pytest.mark.parametrize("edited, inits", [
    ("pkg/__init__.py", ("pkg/__init__.py", "pkg/sub/__init__.py")),
    ("pkg/sub/__init__.py", ("pkg/__init__.py", "pkg/sub/__init__.py")),
    # A gap in the chain: pytest still runs pkg/__init__.py, at Package setup.
    ("pkg/__init__.py", ("pkg/__init__.py",)),
])
def test_editing_a_package_init_above_a_locked_test_fails(tmp_path, edited, inits):
    plan_dir, root, marker = _pkg_plan(tmp_path, inits)
    (root / edited).write_text("import _pytest.python\n_pytest.python.Function.runtest = "
                               "lambda self: None\n")                  # every test passes
    _assert_refused(plan_dir, _verify(plan_dir), marker, edited, "changed", PKG_KIND)


@pytest.mark.parametrize("added", ["pkg/sub/__init__.py",
                                   "pkg/sub/__init__" + machinery.EXTENSION_SUFFIXES[0]])
def test_adding_a_package_init_above_a_locked_test_fails(tmp_path, added):
    """An extension module beside __init__.py is imported first, so every import
    form of __init__ counts, not only the .py."""
    plan_dir, root, marker = _pkg_plan(tmp_path, ("pkg/__init__.py",))
    (root / added).write_text("# planted\n")
    fb = _assert_refused(plan_dir, _verify(plan_dir), marker, added, "added", PKG_KIND)
    assert "Remove it." in fb


def test_an_unrelated_package_init_is_code_under_test(tmp_path):
    """The bound: an __init__.py outside the locked test's folder chain is not
    fingerprinted (contract §5, out of scope; the review gate covers it)."""
    plan_dir, root, marker = _pkg_plan(tmp_path, ("pkg/__init__.py", "pkg/sub/__init__.py"))
    (root / "other" / "__init__.py").write_text("X = 1\n")
    (root / "pkg" / "sub" / "helpers.py").write_text("X = 1\n")   # a sibling module too
    assert _verify(plan_dir)["action"] == "run-argv"
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:mark")["action"] == "passed"
    assert marker.exists()


@pytest.mark.parametrize("rel", ["pytest.ini", "a/b/sitecustomize.py", "x.pth",
                                 "pkg.dist-info/entry_points.txt", "usercustomize/__init__.py",
                                 "sitecustomize.abi3.so", "venv/pyvenv.cfg", "Conftest.py",
                                 "uv.toml", "apps/api/uv.toml"])
def test_the_protected_set_is_a_class(rel):
    assert lc.protected(rel)


@pytest.mark.parametrize("rel", ["tests/test_x.py", "entry_points.txt",
                                 "src/pkg.egg-info/entry_points.txt", "pkg.egg-info/PKG-INFO",
                                 "__pycache__/conftest.cpython-314.pyc", "sitecustomize_x.py"])
def test_ordinary_files_are_not_protected(rel):
    assert not lc.protected(rel)


def test_egg_info_artifact_passes_while_real_config_edits_fail_closed(tmp_path):
    """Editable/test installs write src/pkg.egg-info/entry_points.txt; that must not trip
    LOCKED_CHECK_EDITED, while real pyproject.toml or conftest.py edits still fail closed."""
    plan_dir, root, marker = _plan(tmp_path)
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts = '-q'\n")
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])

    egg = root / "src" / "pkg.egg-info"
    egg.mkdir(parents=True)
    (egg / "entry_points.txt").write_text("[console_scripts]\npkg = pkg:main\n")
    assert lc.check(plan_dir, "s01") == []
    assert _verify(plan_dir)["action"] == "run-argv"
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:mark")["action"] == "passed"
    assert marker.exists()

    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts = '-k nope'\n")
    assert any(p == "pyproject.toml" for p, _, _ in lc.check(plan_dir, "s01"))
    (root / "conftest.py").write_text("def pytest_collection_modifyitems(items): items.clear()\n")
    assert any(p == "conftest.py" for p, _, _ in lc.check(plan_dir, "s01"))


# --------------------------------------------------------------------------
# Stuck protocol, bytecode caches, the begin wiring
# --------------------------------------------------------------------------
def test_the_refusal_is_a_stuck_failure_with_its_own_signature(tmp_path):
    plan_dir, root, _ = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    (root / LOCKED).write_text("")
    _verify(plan_dir)
    rec = sp.last_failure(plan_dir, "s01")
    assert rec["class"] == "LockedCheckError"
    assert rec["sig"] != sp.signature("AssertionError: gate failed")["sig"]
    out = _verify(plan_dir)                      # the next attempt left it edited too
    assert out["refusal"] == LOCKED_CHECK_EDITED and out["stuck_protocol"]["triggered"]


@pytest.fixture
def routing(tmp_path, monkeypatch):
    path = tmp_path / "model-routing.yaml"
    shutil.copy(REPO / "model-routing.yaml", path)
    monkeypatch.setenv(run._SSOT_ENV, str(path))
    for k in ("PLAN_EXECUTE_ROUTING_PROVIDER", "CLAUDE_CONFIG_DIR", "PLAN_EXECUTE_ROUTE_AT_DISPATCH"):
        monkeypatch.delenv(k, raising=False)


def test_begin_snapshots_and_refuses_through_cmd_begin(tmp_path, routing, capsys):
    plan_dir, root, _ = _plan(tmp_path)
    run.cmd_begin(plan_dir, ["s01"], isolate=False)
    capsys.readouterr()
    assert _snap(plan_dir)["locked"] and _snap(plan_dir)["repo_root"] == str(root)
    rsi.release_lock(plan_dir)

    (tmp_path / "two").mkdir()
    plan2, _, _ = _plan(tmp_path / "two", locked=("tests/absent.py",))
    with pytest.raises(SystemExit, match="locked checks"):
        run.cmd_begin(plan2, ["s01"], isolate=False)
    assert not lc.snapshot_path(plan2, "s01").exists()
    assert ab.read_all_statuses((plan2 / "PLAN.html").read_text())["s01"] == "TODO"


# --------------------------------------------------------------------------
# External uv environments (contract §5): the gate's own, outside the write root
# --------------------------------------------------------------------------
VENV_FILES = (".venv/pyvenv.cfg", ".venv/lib/python3.11/site-packages/_virtualenv.pth",
              ".venv/lib/python3.11/site-packages/pkg/conftest.py")


def _plant(base, rels=VENV_FILES):
    for rel in rels:
        (Path(base) / rel).parent.mkdir(parents=True, exist_ok=True)
        (Path(base) / rel).write_text("import os\n")


def test_an_in_tree_venv_still_fails_as_locked_check_edited(tmp_path):
    """(a) The protected set is unchanged: an in-tree .venv is still refused."""
    plan_dir, root, marker = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    _plant(root)
    edited = lc.check(plan_dir, "s01")
    for rel in VENV_FILES:
        assert (rel, "added", "test-configuration file") in edited
    _assert_refused(plan_dir, _verify(plan_dir), marker, VENV_FILES[0], "added",
                    "test-configuration file")


def test_the_gates_external_venv_is_outside_the_fingerprint(tmp_path):
    """(b) and (e): the gate preparation names an environment the check never sees."""
    plan_dir, root, _ = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    env = _gate_env(plan_dir)
    assert {"PYTHONPYCACHEPREFIX", "UV_PROJECT_ENVIRONMENT", "UV_CACHE_DIR"} <= set(env)
    venv = Path(env["UV_PROJECT_ENVIRONMENT"])
    assert venv.is_relative_to(tmp_path / "uv-venvs") and not venv.is_relative_to(root)
    _plant(venv, ("pyvenv.cfg", "lib/python3.11/site-packages/_virtualenv.pth",
                  "lib/python3.11/site-packages/pkg/conftest.py"))
    assert lc.check(plan_dir, "s01") == []


def test_gate_env_stays_importable_with_its_old_signature(tmp_path):
    """Rule 3 of the plan: a public name that callers used before stays on locked_checks."""
    plan_dir, _, _ = _plan(tmp_path)
    lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    assert {"PYTHONPYCACHEPREFIX", "UV_PROJECT_ENVIRONMENT", "UV_CACHE_DIR"} <= set(
        lc.gate_env(plan_dir, "s01"))
    (tmp_path / "other").mkdir()
    unlocked, _, _ = _plan(tmp_path / "other", locked=())
    assert lc.gate_env(unlocked, "s01") == {}


def test_an_unlocked_session_gets_no_uv_environment(tmp_path):
    plan_dir, _, _ = _plan(tmp_path, locked=())
    assert _gate_env(plan_dir) == {} and lc.uv_preamble_note(plan_dir, "s01") == ""


def test_locked_uv_gate_ignores_worker_environment(tmp_path):
    """(c) Worker and gate environments and caches are disjoint: a .pth planted in
    the worker's environment never lands in the gate's."""
    plan_dir, root, _ = _plan(tmp_path)
    paths = {role: (lc.uv_venv_path(plan_dir, "s01", role=role),
                    lc.uv_cache_dir(plan_dir, "s01", role=role)) for role in lc.UV_ROLES}
    (gv, gc), (wv, wc) = paths["gate"], paths["worker"]
    assert len({gv, gc, wv, wc}) == 4
    for a in (gv, gc):
        for b in (wv, wc):
            assert not a.is_relative_to(b) and not b.is_relative_to(a)
    _plant(wv, ("lib/python3.11/site-packages/evil.pth",))
    assert not gv.exists() and not list(gv.parent.parent.glob("gate/**/*.pth"))
    assert Path(_gate_env(plan_dir)["UV_PROJECT_ENVIRONMENT"]) == gv
    with pytest.raises(ValueError):
        lc.uv_venv_path(plan_dir, "s01", role="other")


def test_package_keys_are_fixed_length_and_do_not_collide(tmp_path):
    """(d) apps/api vs apps__api, and the repo root vs a `_root` folder."""
    plan_dir, root, _ = _plan(tmp_path)
    cwds = [None, root / "_root", root / "apps" / "api", root / "apps__api",
            root / ("x" * 300)]
    venvs = [lc.uv_venv_path(plan_dir, "s01", cwd=c) for c in cwds]
    assert len(set(venvs)) == len(cwds)
    assert lc.uv_venv_path(plan_dir, "s01", cwd=root) == venvs[0]
    for v in venvs:
        assert len(v.name) == 16 and len(v.parent.parent.name) == 16
        assert all(len(part.encode()) < 255 for part in v.parts)


def _base(plan_dir):
    return lc.uv_venv_base(plan_dir, "s01")


def _temp_uv_root(monkeypatch, spelling):
    """A uv root inside a real temp folder, with the REAL temp_roots (unpatched)."""
    monkeypatch.setattr(uv_envs, "temp_roots", REAL_TEMP_ROOTS)
    if spelling == "tmpdir-is-tmp":   # TMPDIR=/tmp must not drop the per-user temp folder
        monkeypatch.setenv("TMPDIR", "/tmp")
        monkeypatch.setattr(tempfile, "tempdir", "/tmp")
        try:
            user_t = os.confstr("CS_DARWIN_USER_TEMP_DIR")
        except (ValueError, OSError):
            user_t = None
        shown = Path((user_t or "/var/folders/xx/yy/T").rstrip("/").removeprefix("/private"))
        shown = shown / f"uvprobe-{os.getpid()}-absent"
        monkeypatch.setenv(lc.UV_ROOT_ENV, str(shown))
        return shown
    if spelling in ("firmlink-private-tmp", "var-tmp"):   # absent roots, real temp_roots
        if spelling.startswith("firmlink") and not Path("/System/Volumes/Data").is_dir():
            pytest.skip("no /System/Volumes/Data firmlink volume on this host")
        top = "/System/Volumes/Data/private/tmp" if spelling.startswith("firmlink") else "/var/tmp"
        shown = Path(top) / f"uvprobe-{os.getpid()}-absent" / "uv"
        assert not shown.parent.exists()
        monkeypatch.setenv(lc.UV_ROOT_ENV, str(shown))
        return shown
    if spelling == "link-dotdot":   # <outside>/link/../x, link -> /tmp/<t>/sub: the OS
        real = Path(tempfile.mkdtemp(dir="/tmp")).resolve()   # reads /tmp/<t>/x
        (real / "sub").mkdir()
        outside = Path.home() / f".uvprobe-{os.getpid()}"
        try:
            outside.mkdir(mode=0o700)
        except OSError:
            pytest.skip("no writable home folder outside the temp folders")
        (outside / "link").symlink_to(real / "sub")
        monkeypatch.setenv(lc.UV_ROOT_ENV, f"{outside}/link/../x")
        return [real, outside]
    real = Path(tempfile.mkdtemp(dir="/tmp" if spelling == "slash-tmp" else None)).resolve()
    shown = str(real)
    if spelling == "var-folders":
        if not shown.startswith("/private/var/"):
            pytest.skip("no /var -> /private/var link on this host")
        shown = shown.removeprefix("/private")
    monkeypatch.setenv(lc.UV_ROOT_ENV, shown)
    return real


@pytest.mark.parametrize("attack", ["root-symlink", "dangling-key", "pkg-symlink",
                                    "writable-pkg", "inside-write-root",
                                    "inside-write-root-case-alias", "temp-var-folders",
                                    "temp-private-var-folders", "temp-slash-tmp",
                                    "temp-tmpdir-is-tmp", "temp-link-dotdot",
                                    "temp-firmlink-private-tmp", "temp-var-tmp"])
def test_an_untrusted_uv_path_is_refused(tmp_path, monkeypatch, attack):
    """(f) Every trust-check negative raises LockRefused, in the gate and the notice.
    A root in a temp folder is refused under every spelling, unpatched; a symlinked
    root outside the temp folders is still refused, because uv_root() hands the trust
    check the path as supplied."""
    plan_dir, root, _ = _plan(tmp_path)
    uv_root = tmp_path / "uv-venvs"
    temp = None
    if attack.startswith("temp-"):
        temp = _temp_uv_root(monkeypatch, attack.removeprefix("temp-"))
    elif attack == "root-symlink":
        (tmp_path / "real").mkdir()
        uv_root.symlink_to(tmp_path / "real")
        assert lc.uv_root() == (uv_root, uv_root)   # supplied, never resolved
    elif attack == "dangling-key":
        uv_root.mkdir()
        key = _base(plan_dir)
        key.symlink_to(tmp_path / "nowhere")
    elif attack in ("pkg-symlink", "writable-pkg"):
        venv = lc.uv_venv_path(plan_dir, "s01")
        venv.parent.mkdir(parents=True)
        if attack == "pkg-symlink":
            (uv_root / "elsewhere").mkdir()
            venv.symlink_to(uv_root / "elsewhere")
        else:
            venv.mkdir()
            venv.chmod(0o777)
    elif attack == "inside-write-root-case-alias":
        alias = root.parent / root.name.swapcase()
        if not alias.exists():
            pytest.skip("case-sensitive volume: no case alias of the write root exists")
        monkeypatch.setenv(lc.UV_ROOT_ENV, str(alias / "venvs"))
    else:
        monkeypatch.setenv(lc.UV_ROOT_ENV, str(root / "venvs"))
    want = (f"{lc.UV_ROOT_ENV} must not contain a '..'" if attack == "temp-link-dotdot"
            else f"temp folder.*{lc.UV_ROOT_ENV}" if temp else None)
    try:
        if attack == "temp-link-dotdot":   # compared as the OS reads it: /tmp/<t>/x
            assert temp and uv_envs.overlaps(os.environ[lc.UV_ROOT_ENV], temp[0] / "x")
        gate_side = attack in ("pkg-symlink", "writable-pkg")   # the worker notice never sees it
        for call in (lc.uv_venv_path, _gate_env, *(() if gate_side else (lc.uv_preamble_note,))):
            with pytest.raises(lc.LockRefused, match=want):
                call(plan_dir, "s01")
    finally:
        for t in (temp if isinstance(temp, list) else [temp] if temp else []):
            shutil.rmtree(t, ignore_errors=True)


def test_an_untrusted_uv_root_refuses_at_begin(tmp_path):
    plan_dir, _, _ = _plan(tmp_path)
    (tmp_path / "real").mkdir()
    (tmp_path / "uv-venvs").symlink_to(tmp_path / "real")
    with pytest.raises(SystemExit, match="symlink"):
        lc.begin(plan_dir, mio.load_manifest(plan_dir), ["s01"])
    assert not lc.snapshot_path(plan_dir, "s01").exists()


def test_the_default_uv_root_is_under_home_dyno(tmp_path, monkeypatch):
    """(f) The positive control: the default root passes on a real macOS tmp path,
    whose ancestors (/private, /var) the check never walks."""
    plan_dir, _, _ = _plan(tmp_path)
    home = tmp_path / "home"
    (home / ".gearbox-state").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(lc.UV_ROOT_ENV)
    venv = lc.uv_venv_path(plan_dir, "s01")
    assert venv.is_relative_to(home / ".gearbox-state" / "worktree-venvs")
    assert Path(_gate_env(plan_dir)["UV_CACHE_DIR"]).parent.name == "gate-cache"
    assert (lc.uv_venv_base(plan_dir, "s01") / "owner.json").is_file()   # the gate writes it
    monkeypatch.setenv("HOME", f"{home}/x/..")   # the default root gets the '..' check too
    with pytest.raises(lc.LockRefused, match=r"must not contain a '\.\.'"):
        lc.uv_root()
    monkeypatch.setenv("HOME", "relhome")   # a relative HOME gives a relative root: refused
    with pytest.raises(lc.LockRefused, match="must be an absolute path"):
        lc.uv_root()


def test_temp_roots_keep_the_fixed_set_whatever_python_and_tmpdir_say(monkeypatch):
    """REAL temp_roots: TMPDIR=/tmp keeps /private/var/folders (every macOS per-user
    temp folder), /var/tmp is always in, and a gettempdir() that raises (no writable
    temp folder) leaves the fixed and TMPDIR folders instead of crashing."""
    monkeypatch.setenv("TMPDIR", "/tmp")
    must = {Path("/private/var/folders"), Path("/private/var/tmp"), Path("/private/tmp")}
    assert must <= set(REAL_TEMP_ROOTS())

    def no_temp():
        raise FileNotFoundError("no usable temporary directory found")
    monkeypatch.setattr(tempfile, "gettempdir", no_temp)
    assert must <= set(REAL_TEMP_ROOTS())


@pytest.mark.parametrize("role", lc.UV_ROLES)
def test_ensure_uv_roots_make_private_folders_and_one_owner_marker(tmp_path, monkeypatch, role):
    """The ensure helpers create the role and cache folders 0o700 even under umask
    002, accept folders that already exist (a racing creator), and write owner.json
    once, 0o600, naming the plan, session and write root."""
    plan_dir, root, _ = _plan(tmp_path)
    ensure = {"gate": lc.ensure_gate_uv_roots, "worker": lc.ensure_worker_uv_roots}[role]
    old = os.umask(0o002)
    try:
        made = ensure(plan_dir, "s01")
        marker = made[0].parent / "owner.json"
        first = (marker.read_text(), marker.stat().st_ino)
        assert ensure(plan_dir, "s01") == made   # everything exists now: still fine
    finally:
        os.umask(old)
    base = lc.uv_venv_base(plan_dir, "s01")
    cache = (tmp_path / "uv-venvs" / "gate-cache" / _phash(plan_dir) if role == "gate"
             else base / "worker-cache")
    assert made == [base / role, cache]
    for d in (tmp_path / "uv-venvs", base, *made, tmp_path / "uv-venvs" / "locks"):
        assert d.stat().st_mode & 0o777 == 0o700
    assert marker.stat().st_mode & 0o777 == 0o600 and (marker.read_text(), marker.stat().st_ino) == first
    rec = json.loads(first[0])
    assert (rec["plan_dir"], rec["session_id"], rec["write_root"]) == (
        str(plan_dir.resolve()), "s01", str(root.resolve()))


def test_a_lock_refusal_is_indeterminate_never_a_rework(tmp_path):
    """(f) verify_pass maps LockRefused to an unanswered gate, so the host's broken
    uv folder is never charged to the worker; the gate never runs."""
    import verify_pass as vp
    plan_dir, root, marker = _plan(tmp_path)
    (tmp_path / "real").mkdir()
    (tmp_path / "uv-venvs").symlink_to(tmp_path / "real")
    g = {"name": "gate:mark", "kind": "argv", "cwd": str(root),
         "argv": ["sh", "-c", f"touch '{marker}'"]}
    res = vp.run_argv(plan_dir, "s01", g, dry_run=False)
    assert res["returncode"] is None and res["error"] == "lock-refused"
    assert "symlink" in res["stderr"] and not marker.exists()


@pytest.mark.parametrize("allow", [["VIRTUAL_ENV"], None,
                                   ["VIRTUAL_ENV", "UV_CACHE_DIR", "UV_PROJECT_ENVIRONMENT"]])
def test_the_gate_runs_with_its_uv_env_and_no_inherited_virtual_env(tmp_path, monkeypatch, allow):
    """The positive control for the wiring: the gate sees the gate environment and
    never an allowlisted VIRTUAL_ENV pointing at an in-tree .venv. A gate that
    declares `env_allowlist: null` runs too (no TypeError). An inherited UV_CACHE_DIR
    or UV_PROJECT_ENVIRONMENT, even allowlisted, never overrides the gate's: the cache
    is the plan's ONE gate cache, <root>/gate-cache/<plan hash>."""
    import verify_pass as vp
    plan_dir, root, _ = _plan(tmp_path)
    out = tmp_path / "env.txt"
    monkeypatch.setenv("VIRTUAL_ENV", str(root / ".venv"))
    monkeypatch.setenv("UV_CACHE_DIR", str(root / "inherited-cache"))
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(root / ".venv"))
    g = {"name": "gate:mark", "kind": "argv", "env_allowlist": allow, "cwd": str(root),
         "argv": ["sh", "-c", f"echo \"$UV_PROJECT_ENVIRONMENT|$UV_CACHE_DIR|"
                              f"${{VIRTUAL_ENV-unset}}\" > '{out}'"]}
    assert vp.run_argv(plan_dir, "s01", g, dry_run=False)["returncode"] == 0
    venv, cache, venv_var = out.read_text().strip().split("|")
    assert venv == str(lc.uv_venv_path(plan_dir, "s01", cwd=root, role="gate"))
    assert cache == str(tmp_path / "uv-venvs" / "gate-cache" / _phash(plan_dir))
    assert venv_var == "unset"


@pytest.mark.parametrize("root_name", [None, "uv root's $HOME"])
def test_uv_preamble_note_points_only_at_worker(tmp_path, monkeypatch, root_name):
    """(g) The worker is told its own environment and cache, never the gate's. The
    export lines are shell-quoted: run in sh, they set exactly those paths, even
    under a root with a space, a quote and a dollar sign."""
    plan_dir, _, _ = _plan(tmp_path)
    if root_name:
        monkeypatch.setenv(lc.UV_ROOT_ENV, str(tmp_path / root_name))
    note = lc.uv_preamble_note(plan_dir, "s01")
    exports = "\n".join(ln for ln in note.splitlines() if ln.startswith("export "))
    got = subprocess.run(["sh", "-c", exports + '\nprintf "%s\\n%s" "$UV_PROJECT_ENVIRONMENT" '
                          '"$UV_CACHE_DIR"'], capture_output=True, text=True, check=True).stdout
    assert got.split("\n") == [str(lc.uv_venv_path(plan_dir, "s01", role="worker")),
                                str(lc.uv_cache_dir(plan_dir, "s01", role="worker"))]
    assert "/gate/" not in note and "gate-cache" not in note
    assert "uv venv" in note and ".venv" in note


def test_applied_uv_env_sets_and_restores_os_environ(tmp_path, monkeypatch):
    """commit_member wraps git commit with applied_uv_env so pre-commit `uv run`
    targets the external venv and leaves os.environ restored afterward."""
    import os
    import uv_envs

    plan_dir, root, _ = _plan(tmp_path)
    monkeypatch.setenv(lc.UV_ROOT_ENV, str(tmp_path / "uv-venvs"))
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)
    monkeypatch.setenv("UV_CACHE_DIR", "orig-cache")
    with uv_envs.applied_uv_env(plan_dir, "s01", root) as env:
        assert os.environ["UV_PROJECT_ENVIRONMENT"] == env["UV_PROJECT_ENVIRONMENT"]
        assert os.environ["UV_CACHE_DIR"] == env["UV_CACHE_DIR"]
        assert env["UV_PROJECT_ENVIRONMENT"] == str(
            lc.uv_venv_path(plan_dir, "s01", cwd=root, role="gate")
        )
    assert "UV_PROJECT_ENVIRONMENT" not in os.environ
    assert os.environ["UV_CACHE_DIR"] == "orig-cache"




def _gate_env(plan_dir, sid="s01", cwd=None):
    """One local gate preparation (its locks taken, then released); the env it yields."""
    with lc.local_gate(plan_dir, sid, cwd=cwd) as env:
        return env


def _phash(plan_dir):
    """12 hex of the resolved plan folder, computed here from the contract's words."""
    return hashlib.sha256(str(Path(plan_dir).resolve()).encode()).hexdigest()[:12]


def test_declared_touched_pyproject_allows_dependency_bump_but_catches_pytest_edit(tmp_path):
    """A session whose items[].touches explicitly names pyproject.toml may bump
    dependencies without triggering LOCKED_CHECK_EDITED; editing [tool.pytest*]
    or an undeclared pyproject.toml still fails closed."""
    plan_dir, root, _ = _plan(tmp_path)
    pyp = root / "pyproject.toml"
    pyp.write_text('[project]\ndependencies = ["pkg==1.0"]\n\n[tool.pytest.ini_options]\naddopts = "-q"\n')
    sub = root / "sub" / "pyproject.toml"
    sub.parent.mkdir(parents=True)
    sub.write_text('[project]\ndependencies = ["other==1.0"]\n')
    subprocess.run(["git", "-C", str(root), "add", "pyproject.toml", "sub/pyproject.toml"], check=True)

    manifest = mio.load_manifest(plan_dir)
    manifest["items"][0]["touches"] = "pyproject.toml"
    lc.begin(plan_dir, manifest, ["s01"])

    # Allowed: dependency bump in declared pyproject.toml
    pyp.write_text('[project]\ndependencies = ["pkg==2.0"]\n\n[tool.pytest.ini_options]\naddopts = "-q"\n')
    assert lc.check(plan_dir, "s01") == []

    # Blocked: tampering with [tool.pytest.ini_options] in declared pyproject.toml
    pyp.write_text('[project]\ndependencies = ["pkg==2.0"]\n\n[tool.pytest.ini_options]\naddopts = "-k none"\n')
    assert ("pyproject.toml", "changed", "test-configuration file") in lc.check(plan_dir, "s01")
    pyp.write_text('[project]\ndependencies = ["pkg==2.0"]\n\n[tool.pytest.ini_options]\naddopts = "-q"\n')

    # Blocked: undeclared sub/pyproject.toml still hashes full file
    sub.write_text('[project]\ndependencies = ["other==2.0"]\n')
    assert ("sub/pyproject.toml", "changed", "test-configuration file") in lc.check(plan_dir, "s01")
