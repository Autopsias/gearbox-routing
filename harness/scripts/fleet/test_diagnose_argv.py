"""I1 — the locked-down command line, and the child environment it runs in.

The fourth group to move out of test_diagnose.py at its 800-line bound, along the
seam the code already draws: build_argv() and child_env() take no ledger, no
snapshot and no clock, so nothing here needs the `box` sandbox except the one test
that proves an alert's own fix command is never executed.

Stands on diagnose_fakes.py like its three siblings — see test_diagnose.py's
docstring for why `box` is loaded as a plugin and never imported.
"""

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import diagnose as dg  # noqa: E402

# Tools that can change something. None of these may ever reach the argv.
WRITE_CAPABLE = ("Bash", "Edit", "Write", "NotebookEdit", "MultiEdit", "Agent")

pytest_plugins = ["diagnose_fakes"]

from diagnose_fakes import (FakeRunner, act_alert, good_stdout,  # noqa: E402
                           record_git_reads)


# ==========================================================================
# I1 — no write-capable tool can reach the headless run
# ==========================================================================
def test_build_argv_carries_every_lockdown_flag(tmp_path):
    argv = dg.build_argv(tmp_path / "mcp.json")
    pairs = list(zip(argv, argv[1:]))
    assert argv[0] == "claude" and argv[1] == "-p"
    assert ("--model", "sonnet") in pairs
    assert ("--output-format", "json") in pairs
    assert "--no-session-persistence" in argv
    assert "--disable-slash-commands" in argv
    assert "--safe-mode" in argv
    assert ("--permission-mode", "dontAsk") in pairs
    assert ("--setting-sources", "") in pairs
    assert "--strict-mcp-config" in argv
    assert ("--mcp-config", str(tmp_path / "mcp.json")) in pairs
    assert ("--tools", "Read,Grep,Glob") in pairs
    assert ("--max-turns", str(dg.MAX_TURNS)) in pairs
    assert ("--max-budget-usd", str(float(dg.MAX_BUDGET_USD))) in pairs


def test_built_tools_are_a_subset_of_the_safe_three(tmp_path):
    argv = dg.build_argv(tmp_path / "mcp.json")
    named = set(argv[argv.index("--tools") + 1].split(","))
    assert named and named <= {"Read", "Grep", "Glob"}


@pytest.mark.parametrize("planted", WRITE_CAPABLE)
def test_planting_a_write_capable_tool_fails(tmp_path, planted):
    with pytest.raises(ValueError):
        dg.build_argv(tmp_path / "mcp.json", tools="Read,Grep,%s" % planted)
    with pytest.raises(ValueError):
        dg.build_argv(tmp_path / "mcp.json", tools=planted)


def test_an_empty_tool_list_fails(tmp_path):
    with pytest.raises(ValueError):
        dg.build_argv(tmp_path / "mcp.json", tools="")


def test_the_argv_removes_tools_rather_than_pre_approving_them(tmp_path):
    argv = dg.build_argv(tmp_path / "mcp.json")
    # --allowedTools would only pre-approve; the point is that the tool is absent.
    assert "--allowedTools" not in argv
    joined = " ".join(argv)
    for planted in WRITE_CAPABLE:
        assert planted not in joined


def test_the_argv_disables_the_diagnosed_repositorys_own_customizations(tmp_path):
    """I6 from OUTSIDE the prompt. The run's cwd is the repository being diagnosed,
    so its skills, hooks, plugins, MCP servers, agents and commands would load as
    behaviour the run obeys, where no DATA marker in the prompt can reach them. Its
    CLAUDE.md is a different matter — see build_argv's docstring and
    _evidence/s07/safe-mode-probe.json; `--setting-sources ""` is what stops that."""
    argv = dg.build_argv(tmp_path / "mcp.json")
    assert "--safe-mode" in argv
    assert ("--setting-sources", "") in list(zip(argv, argv[1:]))
    # --bare disables them too, but it makes Anthropic auth strictly ANTHROPIC_API_KEY
    # or apiKeyHelper and never reads OAuth or the keychain. The scheduled runs
    # authenticate from the interactive login, which ADR 0003 measured the billing on.
    assert "--bare" not in argv


def test_child_env_sets_the_subprocess_scrub():
    assert dg.child_env()["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"


def test_child_env_is_an_allowlist_not_a_copy_of_the_environment(monkeypatch):
    """The child reads another repository's content, so it gets named variables only.

    Extending os.environ handed it everything the machine had set — a scheduled job's
    tokens, endpoints and per-project settings included. The planted name below is
    not a secret; it stands for whatever the real environment happens to carry.
    """
    monkeypatch.setenv("FLEET_DIAGNOSE_LEAK_CANARY", "should-not-reach-the-child")
    monkeypatch.setenv("HOME", "/somewhere/home")
    env = dg.child_env()
    assert "FLEET_DIAGNOSE_LEAK_CANARY" not in env
    assert set(env) <= set(dg.CHILD_ENV_KEEP) | {"CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"}
    # HOME must survive: the Anthropic credential is the interactive login under it.
    assert env["HOME"] == "/somewhere/home"
    assert "PATH" in env


def test_the_mcp_config_handed_to_the_cli_is_empty(tmp_path):
    runner = FakeRunner(good_stdout())
    dg.run_headless("prompt", tmp_path, runner=runner)
    assert json.loads(runner.calls[0]["mcp"]) == {"mcpServers": {}}


def test_the_prompt_goes_on_stdin_and_never_into_the_argv(tmp_path):
    runner = FakeRunner(good_stdout())
    dg.run_headless("SECRET-PROMPT-BODY", tmp_path, runner=runner)
    call = runner.calls[0]
    assert call["kwargs"]["input"] == "SECRET-PROMPT-BODY"
    assert "SECRET-PROMPT-BODY" not in " ".join(call["argv"])
    assert call["kwargs"]["env"]["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"


def test_an_alerts_fix_command_is_never_run(box, monkeypatch):
    """run.py's dispatcher calls pm.recover(plan_dir) first, which can write."""
    seen = []
    record_git_reads(monkeypatch, seen)
    dg.diagnose_one(act_alert("p1", "2026-09-01T00:00:00+00:00"), box.checkout, None,
                    runner=FakeRunner(good_stdout()))
    # Only the two fixed git reads ran — the whole command list, not a word in it.
    # Which reads those are, and why neither touches the working tree, is
    # test_diagnose_git.py.
    assert seen == [list(cmd) for cmd in dg.GIT_READS]
    assert "run.py" not in " ".join(" ".join(cmd) for cmd in seen)
