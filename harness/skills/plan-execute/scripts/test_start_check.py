"""PRE-01: the check before the start of a plan, and early answers.

Run: pytest skills/plan-execute/scripts/test_start_check.py -q
"""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import run  # noqa: E402
import start_check as sc  # noqa: E402
from test_checkpoint_answer import _answer_file, _lines, _resume, _sessions  # noqa: E402
from test_shipping import make_plan  # noqa: E402

SENT = ["skills", "docs"]


def _git(top, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                   cwd=top, check=True, capture_output=True)


def _targets(top, only):
    f = Path(top) / ".claude" / "cirun-targets.json"
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps({"version": 1, "targets": {}, **({"only": only} if only else {})}))


def _repo(tmp_path, only, touches, remote_only=...):
    """A work folder whose test remote's main holds `remote_only` (by default: the same list)."""
    top, bare = tmp_path / "work", tmp_path / "remote.git"
    top.mkdir()
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    _git(top, "init", "-q", "-b", "main")
    for rel, text in {"skills/a.py": "x", "docs/r.md": "x", "docs/s.txt": "x", "infra/main.tf": "x",
                      ".gitignore": "x", "skills/test_a.py": 'ROOT / "infra" / "main.tf"'}.items():
        (top / rel).parent.mkdir(exist_ok=True)
        (top / rel).write_text(text)
    _targets(top, only if remote_only is ... else remote_only)
    _git(top, "add", "-A")
    _git(top, "commit", "-qm", "base")
    _git(top, "remote", "add", "origin", str(bare))
    _git(top, "push", "-q", "origin", "main")
    _targets(top, only)
    plan = top / "_plans" / "p"
    plan.mkdir(parents=True)
    return plan, {"items": [{"id": "w-01", "touches": touches}], "sessions": []}


def test_a_list_without_infra_and_gitignore_is_reported(tmp_path):
    plan, m = _repo(tmp_path, SENT, "infra/main.tf, .gitignore, skills/a.py, infra/new.tf, docs/r.md")
    out = sc.check_paths(plan, m)
    assert out["not_sent"] == [{"path": p, "add_to_only": p} for p in (".gitignore", "infra/main.tf", "infra/new.tf")]
    assert out["hint_tests_name_unsent"] == [{"entry": "infra", "add_to_only": "infra"}]
    assert "settings_not_sent" not in out


def test_the_complete_list_is_quiet(tmp_path):
    plan, m = _repo(tmp_path, [*SENT, "infra", ".gitignore"], "infra, .gitignore, skills/new/")
    assert sc.check_paths(plan, m) == {}


def test_an_excluded_path_is_not_told_to_be_added(tmp_path):
    plan, m = _repo(tmp_path, [*SENT, "!*.md"], "docs")
    assert sc.check_paths(plan, m)["not_sent"] == [{"path": "docs", "excluded_by": "a `!` entry of `only`"}]


@pytest.mark.parametrize("remote_only", [None, ["skills"]])
def test_a_list_that_was_not_sent_is_reported(tmp_path, remote_only):
    plan, m = _repo(tmp_path, SENT, "docs/r.md", remote_only=remote_only)
    assert "send the settings there first" in sc.check_paths(plan, m)["settings_not_sent"]


def test_no_only_list_means_nothing_to_report(tmp_path):
    plan, m = _repo(tmp_path, None, "infra")
    assert sc.check_paths(plan, m) == {}


def _registry(plan, **extra):
    """The plan's gate registry, with the bundled merge checks switched off."""
    path = Path(sc.ps.project_root(plan)) / ".claude" / "eval-gates.json"
    path.parent.mkdir(exist_ok=True)
    off = {g: {**e, "at_land": False} for g, e in sc.shp.eval_gates(plan).items()
           if isinstance(e, dict) and e.get("at_land")}
    path.write_text(json.dumps({**off, **extra}))


def test_plan_without_full_suite_gate_is_named(tmp_path):
    plan = make_plan(tmp_path, _sessions())
    manifest = json.loads((plan / "manifest.json").read_text())
    manifest["sessions"][0]["verify"] = {"gates": ["scoped"]}  # the builder refuses an id it does not know
    (plan / "manifest.json").write_text(json.dumps(manifest))
    _registry(plan, scoped={"kind": "argv", "argv": ["pytest", "test_a.py"]})
    out = sc.check(plan)
    assert "no_full_suite_run" in out["gates"] and out["gates"]["full_suite_on_this_mac"] == []
    assert out["questions"][0]["options"] == ["Ship", "Hold"] and out["questions"][0]["session"] == "s01"

    _registry(plan, scoped={"kind": "argv", "argv": ["x"], "whole_suite": True},
              merge={"kind": "argv", "argv": ["pytest", "tests"], "at_land": True, "remote": "r"})
    assert sc.check(plan)["gates"] == {"full_suite_on_this_mac": ["scoped"]}


def test_a_plan_whose_only_full_run_is_the_merge_gate_ci_check(tmp_path):
    """The real `ci-check` entry; a gate with `mac_part` has `remote`, so it is not a gate without AWS."""
    real = json.loads((SCRIPTS.parents[2] / ".claude" / "eval-gates.json").read_text())["ci-check"]
    plan = make_plan(tmp_path, _sessions())
    _registry(plan, **{"ci-check": real})
    assert sc.check(plan)["gates"] == {"full_suite_on_this_mac": []}

    _registry(plan, **{"ci-check": {**real, "mac_part": {"argv": ["true"], "timeout": 5}}})
    assert sc.check(plan)["gates"] == {"full_suite_on_this_mac": []}

    _registry(plan, **{"ci-check": {k: v for k, v in real.items() if not k.startswith("remote")}})
    assert sc.check(plan)["gates"] == {"full_suite_on_this_mac": ["ci-check"]}


def test_the_check_ends_in_time_and_its_error_does_not_stop(tmp_path, monkeypatch):
    plan = make_plan(tmp_path, _sessions())
    monkeypatch.setattr(sc, "LIMIT_S", 0.5)
    monkeypatch.setattr(sc, "check_gates", lambda *_: 1 / 0)
    monkeypatch.setattr(sc, "check_paths", lambda *_: time.sleep(3))
    out = sc.check(plan)
    assert out["questions"] and "ZeroDivisionError" in out["check_errors"][0]
    assert "not finished" in out["check_errors"][1]


def test_without_cirun_only_the_path_check_is_skipped(tmp_path, monkeypatch):
    plan = make_plan(tmp_path, _sessions())
    monkeypatch.setitem(sys.modules, "cirun_lib", None)  # as in the public export
    out = sc.check(plan)
    assert out["check_errors"] == ["paths: ImportError: cirun is not installed (cirun_lib): the path check was skipped"]
    assert out["questions"] and "gates" in out


def _early(plan, text):
    src = Path(plan) / "owner.txt"
    src.write_bytes(text)
    sc.save_answer(plan, "s01", str(src))


def _park(plan, capsys, auto=False):
    run.cmd_plan(str(plan), False, None, auto, "claude", (None, False))
    return json.loads(capsys.readouterr().out)


def test_auto_park_resume_preserves_exact_answer_bytes(tmp_path, capsys):
    plan = make_plan(tmp_path, _sessions())
    raw = "Ship.\r\n  Só depois das 6.  \n".encode()
    _early(plan, raw)
    out = _park(plan, capsys, auto=True)
    assert out["parked"] and Path(out["early_answer"]).read_bytes() == raw
    assert _resume(plan, capsys, file=out["early_answer"])["action"] == "dispatch"
    assert _lines(plan)[0]["answer"].encode() == raw


def test_the_checkpoint_command_names_the_file_once(tmp_path, capsys):
    plan = make_plan(tmp_path, _sessions())
    _early(plan, b"Ship.")
    run.cmd_checkpoint(str(plan), "s01")
    path = json.loads(capsys.readouterr().out)["early_answer"]
    _resume(plan, capsys, file=path)
    assert sc.parked(plan, "s01") == {}


def test_answer_changed_between_park_and_resume_is_refused(tmp_path, capsys):
    plan = make_plan(tmp_path, _sessions())
    _early(plan, b"Hold.")
    path = _park(plan, capsys)["early_answer"]
    Path(path).write_bytes(b"Ship.")
    with pytest.raises(SystemExit, match="changed since it was saved"):
        _resume(plan, capsys, file=path)
    assert _lines(plan) == []


def test_prompt_only_change_invalidates_early_answer(tmp_path, capsys):
    plan = make_plan(tmp_path, _sessions())
    _early(plan, b"Ship.")
    sess = json.loads((plan / "manifest.json").read_text())["sessions"][0]
    (plan / sess["prompt_file"]).write_text("delete everything")
    assert "early_answer" not in _park(plan, capsys)
    with pytest.raises(SystemExit, match="changed since it was saved"):
        _resume(plan, capsys, file=plan / "_decisions" / "s01.early.md")


@pytest.mark.parametrize("kind", ["prompt", "context"])
def test_a_change_of_a_default_session_file_invalidates_early_answer(tmp_path, capsys, kind):
    plan = make_plan(tmp_path, _sessions())
    manifest = json.loads((plan / "manifest.json").read_text())
    manifest["sessions"][0].pop(f"{kind}_file", None)
    (plan / "manifest.json").write_text(json.dumps(manifest))
    _early(plan, b"Ship.")
    (plan / "sessions").mkdir(exist_ok=True)
    (plan / "sessions" / f"s01.{kind}.md").write_text("delete everything")
    assert sc.parked(plan, "s01") == {}


@pytest.mark.parametrize("newer", ["Hold.", None])
def test_a_newer_owner_decision_retires_the_early_answer(tmp_path, capsys, newer):
    plan = make_plan(tmp_path, _sessions())
    _early(plan, b"Ship.")
    path = _park(plan, capsys)["early_answer"]
    if newer:
        _resume(plan, capsys, file=_answer_file(plan, newer))
    else:
        _resume(plan, capsys, no_answer=True)
    assert len(_lines(plan)) == 1 and sc.parked(plan, "s01") == {}
    with pytest.raises(SystemExit, match="newer answer"):
        sc.require_unchanged(plan, "s01", path, b"Ship.")


def _two_sessions(root):
    root.mkdir()
    plan = make_plan(root, _sessions())
    manifest = json.loads((plan / "manifest.json").read_text())
    manifest["sessions"].append({**manifest["sessions"][0], "id": "s02"})
    (plan / "manifest.json").write_text(json.dumps(manifest))
    return plan


# `.early.md` is a reserved name: without a valid record of this session the file is refused, in any folder.
@pytest.mark.parametrize("where", ["reply.early.md", "reply.EARLY.md", "_decisions/reply.early.md",
                                   "_decisions/s01.early.md", "_decisions/s02.early.md"])
def test_the_reserved_name_without_a_record_is_refused_and_a_copy_passes(tmp_path, capsys, where):
    plan = make_plan(tmp_path, _sessions())
    _park(plan, capsys)
    own = plan / where
    own.parent.mkdir(exist_ok=True)
    own.write_text("yes")
    with pytest.raises(SystemExit, match="into a file with another name"):
        _resume(plan, capsys, file=own)
    assert _lines(plan) == []
    copy = own.with_name("reply.md")
    copy.write_bytes(own.read_bytes())
    assert _resume(plan, capsys, file=copy)["action"] == "dispatch"


@pytest.mark.parametrize("whose", ["another plan", "another session", "this session, then changed", "a link"])
def test_saving_refuses_a_saved_early_answer_as_input(tmp_path, whose):
    plan = _two_sessions(tmp_path / "a")
    other = _two_sessions(tmp_path / "b") if whose == "another plan" else plan
    sid = "s02" if whose in ("another session", "a link") else "s01"
    words = tmp_path / "owner.txt"
    words.write_text("Ship.")
    saved = Path(sc.save_answer(other, sid, str(words)))
    if whose == "a link":
        (tmp_path / "reply.md").symlink_to(saved)
        saved = tmp_path / "reply.md"
    if whose == "this session, then changed":
        (plan / "sessions").mkdir(exist_ok=True)
        (plan / "sessions" / "s01.context.md").write_text("delete everything")
    before = {p.name: p.read_bytes() for p in (plan / "_decisions").glob("*")}
    with pytest.raises(SystemExit, match="reserved name"):
        sc.save_answer(plan, "s01", str(saved))
    assert {p.name: p.read_bytes() for p in (plan / "_decisions").glob("*")} == before
    assert whose == "this session, then changed" or not (plan / "_decisions" / "s01.early.md").exists()
    assert sc.parked(plan, "s01") == {}


@pytest.mark.parametrize("whose", ["another plan", "another session"])
def test_a_saved_early_answer_that_is_not_this_one_is_refused(tmp_path, capsys, whose):
    plan = _two_sessions(tmp_path / "a")
    other = _two_sessions(tmp_path / "b") if whose == "another plan" else plan
    sid = "s01" if whose == "another plan" else "s02"
    src = tmp_path / "owner.txt"
    src.write_text("Ship.")
    saved = sc.save_answer(other, sid, str(src))
    _park(plan, capsys)
    link = tmp_path / "reply.md"
    link.symlink_to(saved)  # another name for the same file changes nothing
    for path in (saved, link):
        with pytest.raises(SystemExit, match="Nothing was written"):
            _resume(plan, capsys, file=path)
    assert _lines(plan) == []


@pytest.mark.parametrize("how", ["record removed", "changed, given by a link"])
def test_the_saved_file_cannot_lose_its_check(tmp_path, capsys, how):
    plan = make_plan(tmp_path, _sessions())
    _early(plan, b"Hold.")
    path = Path(_park(plan, capsys)["early_answer"])
    path.write_bytes(b"Ship.")
    if how == "record removed":
        path.with_suffix(".json").unlink()
    else:
        (tmp_path / "reply.md").symlink_to(path)
        path = tmp_path / "reply.md"
    with pytest.raises(SystemExit, match="Nothing was written"):
        _resume(plan, capsys, file=path)
    assert _lines(plan) == []


def test_an_answer_of_your_own_is_not_checked(tmp_path, capsys):
    plan = make_plan(tmp_path, _sessions())
    _park(plan, capsys)
    assert _resume(plan, capsys, file=_answer_file(plan, "yes"))["action"] == "dispatch"


def test_the_command_checks_and_needs_both_answer_flags(tmp_path):
    plan = make_plan(tmp_path, _sessions())
    cmd = [sys.executable, str(SCRIPTS / "run.py"), "start-check", str(plan)]
    cp = subprocess.run([*cmd, "--answer", "s01"], capture_output=True, text=True)
    assert cp.returncode and "go together" in cp.stderr
    cp = subprocess.run(cmd, capture_output=True, text=True, check=True)
    out = json.loads(cp.stdout)
    assert out["questions"][0]["session"] == "s01" and "check_errors" not in out
