"""Orca can host the conversation in a different workspace from the shell."""
import shlex
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import open_plan_orca as plan  # noqa: E402


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "caller")
    page = tmp_path / "a plan" / "PLAN.html"
    page.parent.mkdir()
    page.touch()
    calls = []
    tabs = {"mako": [], "guitarfish": []}

    def cli(*args):
        calls.append(args)
        match args:
            case ("terminal", "show", "--terminal", "caller"):
                return {"terminal": {"worktreeId": "guitarfish"}}
            case ("worktree", "show", "--worktree", "current" | "name:mako"):
                return {"worktree": {"id": "mako"}}
            case ("tab", action, "--worktree", selector, *rest):
                here = tabs[selector.removeprefix("id:")]
                if action == "list":
                    return {"tabs": here}
                if action == "create":
                    assert rest[:2] == ["--url", page.as_uri()]
                    here.append(dict(title="Plan", url=rest[1], loaded=True,
                                     browserPageId="new", worktreeId=selector[3:]))
                    return {"browserPageId": "new"}
                assert action == "switch" and rest[:2] == ["--page", here[0]["browserPageId"]]
                return {}
        pytest.fail(str(args))

    monkeypatch.setattr(plan, "orca", cli)
    return page, tabs, calls


def test_cli_directory_works_from_a_different_workspace(workspace, monkeypatch, capsys):
    page, _, _ = workspace
    monkeypatch.setattr(sys, "argv", ["open_plan_orca.py", str(page.relative_to(Path.cwd()))])
    plan.main()
    tab, directory = capsys.readouterr().out.splitlines()
    assert tab == f"Plan | guitarfish | {page.as_uri()}"
    caller = Path.cwd() / "other workspace"
    caller.mkdir()
    monkeypatch.chdir(caller)
    command, folder = shlex.split("/plan-harden " + directory.removeprefix("Plan directory: "))
    assert command == "/plan-harden"
    assert Path(folder).is_absolute() and (Path(folder) / "PLAN.html").samefile(page)


def test_cli_omits_directory_when_tab_does_not_load(workspace, monkeypatch, capsys):
    page, tabs, _ = workspace
    plan.open_plan(page, None, False)
    tabs["guitarfish"][0]["loaded"] = False
    monkeypatch.setattr(plan.time, "sleep", lambda _: None)
    monkeypatch.setattr(sys, "argv", ["open_plan_orca.py", str(page)])
    with pytest.raises(SystemExit, match="Could not verify"):
        plan.main()
    assert capsys.readouterr().out == ""


def test_terminal_wins_and_reuses_only_its_own_tab(workspace):
    page, tabs, calls = workspace
    plan.open_plan(page, "name:mako", False)
    assert calls[0][0] == "worktree"
    assert plan.open_plan(page, None, True)["worktreeId"] == "guitarfish"
    tabs["guitarfish"][0]["url"] += "#s01"
    plan.open_plan(page, None, True)
    assert [len(v) for v in tabs.values()] == [1, 1]
    assert calls[-2] == ("tab", "switch", "--worktree", "id:guitarfish", "--page", "new", "--focus")


def test_no_terminal_uses_current_workspace(workspace, monkeypatch):
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE")
    assert plan.open_plan(workspace[0], None, False)["worktreeId"] == "mako"


@pytest.mark.parametrize("change", [{"worktreeId": "mako"}, {"loaded": False}, {"loadError": "failed"}])
def test_unverified_tab_never_reports_success(workspace, monkeypatch, change):
    page, tabs, _ = workspace
    plan.open_plan(page, None, False)
    tabs["guitarfish"][0].update(change)
    monkeypatch.setattr(plan.time, "sleep", lambda _: None)
    with pytest.raises(RuntimeError):
        plan.open_plan(page, None, False)
    assert len(tabs["guitarfish"]) == 1


def test_stale_handle_does_not_open_in_shell_workspace(workspace, monkeypatch):
    def missing_terminal(*args):
        assert args == ("terminal", "show", "--terminal", "caller")
        raise RuntimeError("terminal unavailable")

    monkeypatch.setattr(plan, "orca", missing_terminal)
    with pytest.raises(RuntimeError, match="terminal unavailable"):
        plan.open_plan(workspace[0], None, False)


@pytest.mark.parametrize("reply", ["{", "[]", '{"ok":true,"result":null}'])
def test_bad_cli_reply_is_not_an_empty_tab_list(monkeypatch, reply):
    monkeypatch.setattr(plan.subprocess, "check_output", lambda *a, **kw: reply)
    with pytest.raises(RuntimeError, match="Invalid Orca response"):
        plan.orca("tab", "list")


def test_the_build_names_the_open_command_only_in_an_orca_terminal(tmp_path, monkeypatch):
    from plan_files import open_hint
    page = tmp_path / "a b" / "PLAN.html"
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    assert open_hint(page) == ""
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_1")
    argv = shlex.split(open_hint(page).split("open it: ")[1])
    assert argv[0] == "python3" and Path(argv[1]).is_file() and argv[2] == str(page.resolve())
