"""Self-check for hooks/git-tree-guard.py.

The guard exists because a real command destroyed real work, so the
KNOWN POSITIVE — a dirty tree plus `git reset --hard` must be refused — is the
test that matters. The known negatives matter just as much: a guard that blocks
ordinary work gets disabled, and then it protects nothing.

Run: scripts/pytest-m hooks/test_git_tree_guard.py -q
"""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent / "git-tree-guard.py"


def run(command, cwd, env=None):
    payload = json.dumps({"tool_input": {"command": command}, "cwd": str(cwd)})
    return subprocess.run([sys.executable, str(HOOK)], input=payload,
                          capture_output=True, text=True, env=env)


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(tmp_path), "config", k, v], check=True)
    (tmp_path / "tracked.txt").write_text("original\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "init"], check=True)
    return tmp_path


def dirty(repo):
    (repo / "tracked.txt").write_text("MODIFIED — not committed anywhere\n")
    return repo


# --- known positives: the tree is dirty, the command discards it -------------
@pytest.mark.parametrize("command", [
    "git reset --hard HEAD",
    "git reset --hard",
    "git reset -q --hard HEAD",
    "git revert --abort 2>/dev/null; git reset -q --hard HEAD 2>/dev/null",  # the real one
    "cd /tmp && git reset --hard origin/main",
    "git checkout -- .",
    "git checkout .",
    "git restore .",
    "git clean -fd",
    "git -C . reset --hard",
])
def test_blocks_when_tracked_work_would_be_lost(repo, command):
    r = run(command, dirty(repo))
    assert r.returncode == 2, f"{command!r} was ALLOWED over a dirty tree"
    assert "BLOCKED" in r.stderr and "tracked modification" in r.stderr


def test_the_block_names_what_is_at_risk(repo):
    r = run("git reset --hard", dirty(repo))
    assert "tracked.txt" in r.stderr
    assert "GEARBOX_ALLOW_DIRTY_RESET=1" in r.stderr      # the way through is stated


# --- known negatives: blocking these would make the guard get switched off ---
def test_allows_when_the_tree_is_clean(repo):
    assert run("git reset --hard HEAD", repo).returncode == 0


def test_allows_a_path_scoped_checkout(repo):
    assert run("git checkout -- tracked.txt", dirty(repo)).returncode == 0


def test_allows_a_soft_or_mixed_reset(repo):
    d = dirty(repo)
    assert run("git reset --soft HEAD~1", d).returncode == 0
    assert run("git reset HEAD", d).returncode == 0


def test_allows_ordinary_commands(repo):
    d = dirty(repo)
    for command in ("git status", "git diff", "pytest -q", "ls -la",
                    "git stash list", "git clean -n", "git log --oneline"):
        assert run(command, d).returncode == 0, command


def test_does_not_fire_on_the_words_inside_a_string(repo):
    d = dirty(repo)
    for command in ('echo "never run git reset --hard here"',
                    "grep -rn 'git reset --hard' docs/",
                    "cat <<'EOF'\ngit reset --hard\nEOF"):
        assert run(command, d).returncode == 0, command


def test_escape_hatch_lets_a_deliberate_discard_through(repo):
    r = run("GEARBOX_ALLOW_DIRTY_RESET=1 git reset --hard", dirty(repo))
    assert r.returncode == 0


def test_allows_outside_a_git_repo(tmp_path):
    assert run("git reset --hard", tmp_path).returncode == 0


def test_never_crashes_on_junk_input():
    r = subprocess.run([sys.executable, str(HOOK)], input="not json",
                       capture_output=True, text=True)
    assert r.returncode == 0


# --- security review: the escape hatch and the wrapper -------------
@pytest.mark.parametrize("command", [
    'echo "GEARBOX_ALLOW_DIRTY_RESET=1" && git reset --hard',   # token, not a prefix
    "grep GEARBOX_ALLOW_DIRTY_RESET= notes.md; git reset --hard",
])
def test_the_token_alone_does_not_open_the_hatch(repo, command):
    assert run(command, dirty(repo)).returncode == 2, command


@pytest.mark.parametrize("command", [
    "bash -c 'git reset --hard'",
    'sh -c "git reset --hard HEAD"',
    "zsh -c 'cd /tmp && git clean -fd'",
])
def test_blocks_through_a_shell_wrapper(repo, command):
    assert run(command, dirty(repo)).returncode == 2, command


def test_the_hatch_still_works_as_a_real_prefix(repo):
    assert run("GEARBOX_ALLOW_DIRTY_RESET=1 git reset --hard", dirty(repo)).returncode == 0


def test_the_hatch_works_from_the_environment(repo):
    import os
    env = dict(os.environ, GEARBOX_ALLOW_DIRTY_RESET="1")
    assert run("git reset --hard", dirty(repo), env=env).returncode == 0


# --- end-to-end run: the session cwd is not the target repo --------
# The guard was live, its unit tests green, and a real `cd <scratch repo> && git
# reset --hard` STILL destroyed the file — the hook judged the clean session
# directory. A live run, not a config check, is what found it.
def test_blocks_a_cd_into_a_dirty_repo_from_a_clean_cwd(repo, tmp_path):
    clean = tmp_path / "clean"
    clean.mkdir()
    subprocess.run(["git", "init", "-q", str(clean)], check=True)
    r = run(f"cd {dirty(repo)} && git reset --hard HEAD", clean)
    assert r.returncode == 2
    assert "tracked.txt" in r.stderr


def test_blocks_git_C_at_a_dirty_repo_from_a_clean_cwd(repo, tmp_path):
    clean = tmp_path / "clean2"
    clean.mkdir()
    subprocess.run(["git", "init", "-q", str(clean)], check=True)
    assert run(f"git -C {dirty(repo)} reset --hard", clean).returncode == 2


def test_a_cd_into_a_clean_repo_is_still_allowed(repo, tmp_path):
    clean = tmp_path / "clean3"
    clean.mkdir()
    subprocess.run(["git", "init", "-q", str(clean)], check=True)
    assert run(f"cd {clean} && git reset --hard", clean).returncode == 0


@pytest.mark.parametrize("command", [
    "R={0}; cd $R && git reset --hard", 'export R="{0}"\ncd "${{R}}"\ngit restore .', "A={1} R=$A/x; git -C $R reset --hard",
    "(cd {0} && git reset --hard); ls"])
def test_judges_a_folder_from_a_name_or_in_brackets(repo, tmp_path_factory, monkeypatch, command):
    """2026-12-29: 7 of 42 real commands named a plan worktree or a plugin folder so, and the guard did not look there."""
    spec = importlib.util.spec_from_file_location("git_tree_guard", HOOK)
    assert spec is not None and spec.loader is not None
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    monkeypatch.setattr(guard, "THROWAWAY", ("/nowhere/",))  # the test folders are temporary ones
    top = tmp_path_factory.mktemp("top")
    (top / "x").symlink_to(repo)
    target = str(top / "x")
    assert target in guard.candidate_dirs(command.format(target, top), "/")


def test_a_temporary_folder_from_a_name_stays_free(repo):
    command = f"R={dirty(repo)}; cd $R && git reset --hard"
    assert run(command.replace(str(repo), "/private" + str(repo) if str(repo).startswith("/var/") else str(repo)), "/").returncode == 0


def test_heredoc_opener_may_carry_trailing_shell(repo):
    """Observed live: `git commit -F - <<'EOF' 2>&1 | tail -2` left the
    body unstripped, so a commit MESSAGE describing the command was refused."""
    command = ("git commit -q -F - <<'EOF' 2>&1 | tail -2\n"
               "fix: a message that mentions git reset --hard HEAD\n"
               "EOF")
    assert run(command, dirty(repo)).returncode == 0


# --- the settings.json entry: fail closed, with a shell fast path ------------
SETTINGS = Path(__file__).resolve().parent.parent / "settings.json"


MATCHER = {"PreToolUse": "Bash", "PreSkillShellCommand": "Bash|PowerShell"}


def _entry(event="PreToolUse"):
    found = [h for g in json.loads(SETTINGS.read_text())["hooks"][event] if g.get("matcher") == MATCHER[event]
             for h in g["hooks"] if "git-tree-guard.py" in h["command"]]
    assert len(found) == 1, f"git-tree-guard entry on {event}: {len(found)}"
    return found[0]


def wrapped(payload_obj, guard_src=None, path=None, tmp=None, event="PreToolUse"):
    """Run the settings.json command string with a fake HOME holding the guard."""
    assert tmp is not None, "wrapped() needs a tmp dir"
    home = tmp / "home"
    (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
    g = home / ".claude" / "hooks" / "git-tree-guard.py"
    if guard_src == "real":
        shutil.copy(HOOK, g)
    elif guard_src is not None:
        g.write_text(guard_src)
    env = {"HOME": str(home), "PATH": path or os.environ["PATH"]}
    stdin = payload_obj if isinstance(payload_obj, str) else json.dumps(payload_obj)   # a str is the raw payload text
    return subprocess.run(["/bin/bash", "-c", _entry(event)["command"]], input=stdin,
                          capture_output=True, text=True, env=env)


MARKER_GUARD = ("import sys,pathlib\n"
                "pathlib.Path(__file__).with_name('ran').write_text(sys.stdin.read())\n")


@pytest.mark.parametrize("event", list(MATCHER))
def test_entry_fails_closed_with_a_fast_path(event):
    e = _entry(event)
    assert e["command"] == _entry()["command"]
    assert e["onFailure"] == "block" and e["timeout"] == 60  # load stalls of 10 s+ refused calls
    assert "case " in e["command"] and "in=$(cat)" in e["command"]


def test_no_git_in_the_payload_never_starts_python(tmp_path):
    r = wrapped({"tool_input": {"command": "ls -la"}, "cwd": "/tmp"}, MARKER_GUARD, tmp=tmp_path)
    assert r.returncode == 0
    assert not (tmp_path / "home/.claude/hooks/ran").exists()


def test_git_in_the_payload_reaches_the_guard_with_the_full_stdin(tmp_path):
    payload = {"tool_input": {"command": "GIT status"}, "cwd": "/tmp"}
    assert wrapped(payload, MARKER_GUARD, tmp=tmp_path).returncode == 0
    assert json.loads((tmp_path / "home/.claude/hooks/ran").read_text()) == payload


@pytest.mark.parametrize("event", list(MATCHER))
def test_wrapped_command_still_refuses_a_destructive_command(repo, tmp_path, event):
    payload = {"hook_event_name": event, "tool_name": "Bash", "tool_input": {"command": "git reset --hard"},
               "cwd": str(dirty(repo)), "command_name": "canary", "invoked_by": "user"}
    r = wrapped(payload, "real", tmp=tmp_path, event=event)
    assert r.returncode == 2 and "BLOCKED" in r.stderr and "tracked.txt" in r.stderr


@pytest.mark.parametrize("event", list(MATCHER))
def test_wrapped_command_allows_a_clean_tree(repo, tmp_path, event):
    payload = {"tool_input": {"command": "git reset --hard"}, "cwd": str(repo)}
    assert wrapped(payload, "real", tmp=tmp_path, event=event).returncode == 0


MARKED_GUARD = ("import pathlib,runpy\n"
                "pathlib.Path(__file__).with_name('ran').write_text('x')\n"
                f"runpy.run_path({str(HOOK)!r}, run_name='__main__')\n")


@pytest.mark.parametrize("command,reaches_guard", [
    ('node "${CLAUDE_PLUGIN_ROOT}/scripts/codex-companion.mjs" status "$ARGUMENTS"', False),
    ("date -u +%Y-%m-%dT%H:%M:%SZ", False),
    ("git status --short", True),
])
def test_pre_skill_allows_clean_plugin_commands(repo, tmp_path, command, reaches_guard):
    payload = {"hook_event_name": "PreSkillShellCommand", "tool_name": "Bash",
               "tool_input": {"command": command}, "cwd": str(dirty(repo))}
    r = wrapped(payload, MARKED_GUARD, tmp=tmp_path / "w", event="PreSkillShellCommand")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "w/home/.claude/hooks/ran").exists() is reaches_guard


def test_a_crashing_guard_is_refused_and_named(tmp_path):
    r = wrapped({"tool_input": {"command": "git status"}}, "import sys; sys.exit(1)\n", tmp=tmp_path)
    assert r.returncode == 2
    assert "git-tree-guard.py" in r.stderr and "guard itself failed" in r.stderr and "tried again" in r.stderr


def test_a_missing_python_is_refused(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("cat", "tr"):
        (bindir / tool).symlink_to(shutil.which(tool))
    r = wrapped({"tool_input": {"command": "git status"}}, "print(1)\n", path=str(bindir), tmp=tmp_path)
    assert r.returncode == 2 and "guard itself failed" in r.stderr


def test_a_missing_guard_file_still_allows(tmp_path):
    # Deliberate (owner accepted 2026-11-14): the guard file ships at deploy time, so a block here would lock git out of an undeployed machine.
    assert wrapped({"tool_input": {"command": "git reset --hard"}}, None, tmp=tmp_path).returncode == 0


def test_known_limit_a_git_command_hidden_in_a_variable_passes_the_fast_path(tmp_path):
    r = wrapped({"tool_input": {"command": "g=gi; ${g}t reset --hard"}}, MARKER_GUARD, tmp=tmp_path)
    assert r.returncode == 0 and not (tmp_path / "home/.claude/hooks/ran").exists()


@pytest.mark.parametrize("command", ["git status", "ls -la"])
def test_a_failing_tool_in_the_fast_path_is_refused_not_read_as_no_git(tmp_path, command):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "cat").symlink_to(shutil.which("cat"))
    (bindir / "tr").write_text("#!/bin/sh\nexit 1\n")
    (bindir / "tr").chmod(0o755)
    r = wrapped({"tool_input": {"command": command}}, MARKER_GUARD, path=str(bindir), tmp=tmp_path)
    assert r.returncode == 2 and "guard itself failed" in r.stderr


def test_a_printf_that_fails_in_the_fast_path_is_refused(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("cat", "tr"):
        (bindir / tool).symlink_to(shutil.which(tool))
    home = tmp_path / "home"
    (home / ".claude" / "hooks").mkdir(parents=True)
    (home / ".claude" / "hooks" / "git-tree-guard.py").write_text(MARKER_GUARD)
    cmd = "printf(){ return 1; }; " + _entry()["command"]   # a printf that writes nothing and fails
    r = subprocess.run(["/bin/bash", "-c", cmd], input=json.dumps({"tool_input": {"command": "git status"}}),
                       capture_output=True, text=True, env={"HOME": str(home), "PATH": str(bindir)})
    assert r.returncode == 2 and "guard itself failed" in r.stderr


def test_a_json_escaped_letter_still_reaches_the_guard(repo, tmp_path):
    raw = '{"tool_input": {"command": "g\\u0069t reset --hard"}, "cwd": "%s"}' % dirty(repo)   # the guard decodes it; the shell text has no `git`
    r = wrapped(raw, "real", tmp=tmp_path)
    assert r.returncode == 2 and "BLOCKED" in r.stderr


# --- payload shapes (fail-closed followups G-03) -------------------------------
def _stdin(text):
    return subprocess.run([sys.executable, str(HOOK)], input=text, capture_output=True, text=True)


@pytest.mark.parametrize("tool_input", ["false", "0", '""', "[]", "null"])
def test_a_tool_input_that_is_not_an_object_is_refused_and_named(tool_input):
    r = _stdin('{"tool_name": "Bash", "tool_input": %s}' % tool_input)
    assert r.returncode == 2 and "tool_input" in r.stderr and len(r.stderr.strip().splitlines()) == 1, r.stderr


@pytest.mark.parametrize("text,rc", [
    ('{"cwd": "/tmp", "tool_input": {"command": "git reset --har', 0),   # cut-off JSON: deliberate allow (docstring: "does not parse")
    ('["git reset --hard"]', 2),                                          # parsed, not an object: refused
    ('{"cwd": "/tmp"}', 0),                                               # no tool_input at all: nothing to judge
    ('{"tool_input": {}}', 0),                                            # an object tool_input is still allowed
])
def test_the_other_payload_shapes_keep_their_result(text, rc):
    assert _stdin(text).returncode == rc


@pytest.mark.parametrize("command", ['["git", "reset", "--hard"]', '{"git": "reset --hard"}', "7", "[]", "false"])
def test_a_command_that_is_not_text_is_refused_and_named(command):
    r = _stdin('{"tool_name": "Bash", "tool_input": {"command": %s}}' % command)
    assert r.returncode == 2 and "command" in r.stderr and "not text" in r.stderr, r.stderr


def test_no_answer_from_git_status_is_refused_with_a_way_out(repo, monkeypatch, capsys):
    """A busy Mac: `git status` runs out of time. The guard then knows nothing about the tree."""
    spec = importlib.util.spec_from_file_location("git_tree_guard_mod", HOOK)
    assert spec and spec.loader
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)

    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    monkeypatch.setattr(guard.subprocess, "run", slow)
    monkeypatch.delenv("GEARBOX_ALLOW_DIRTY_RESET", raising=False)

    def call(command):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"tool_input": {"command": command}, "cwd": str(repo)})))
        return guard.main()
    assert call("git reset --hard") == 2
    err = capsys.readouterr().err
    assert "did not answer in 10 s" in err and "GEARBOX_ALLOW_DIRTY_RESET=1" in err
    assert call("GEARBOX_ALLOW_DIRTY_RESET=1 git reset --hard") == 0 and call("git status") == 0
