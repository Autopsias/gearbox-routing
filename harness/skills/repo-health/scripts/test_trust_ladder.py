"""trust_ladder.py counts what it claims to count, on a repo whose counts are known.

Every section of the report is fed a planted fixture with a known answer, and
the script is RUN as a subprocess, the way the review runs it. Hermetic: HOME
points at a temporary folder, the memory folder is passed explicitly, and the
fixture commits carry their own identity and dates, so a CI runner with an
empty HOME and no git identity gets the same numbers.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import trust_ladder  # noqa: E402

SCRIPT = Path(__file__).parent / "trust_ladder.py"
DAY = 86400

FILES = {
    "CLAUDE.md": "# Rules\n"
                 "- NEVER run `git stash` without a cleanup path.\n"   # candidate: command
                 "- Never guess a cause from memory.\n"                # no token: not a candidate
                 "- The guide is `docs/missing.md`.\n"                 # broken doc path
                 "- The checker is `scripts/check_x.py`.\n"            # resolves
                 "- Never call `Task` from a subagent.\n"
                 "- The hook always exits 0 under `--quiet`.\n",         # narrative: counted apart             # bare word: not grep-able
    "AGENTS.md": "Always pass `--json` to the collector.\n",           # candidate: flag
    ".claude/rules/small.md": "ALWAYS keep changes small.\n",           # no token
    ".claude/hooks/guard.sh": "#!/bin/sh\nexit 0\n",
    ".claude/launch.json": "{}\n",
    "pyproject.toml": "[tool.ruff]\nline-length = 100\n",
    ".github/workflows/ci.yml": "on: push\n",
    "Makefile": "check:\n\tpytest\n",
    "scripts/check_x.py": "print('ok')\n",
    "tests/test_a.py": "def test_a():\n    pass\n",
    "tests/e2e/test_flow.py": "def test_flow():\n    pass\n",
}
MEMORY_NOTE = "Never read `~/.ssh` from a probe.\n"                    # candidate: path


def _env(home):
    return {**os.environ, "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo, home, *args, age_days=None):
    env = _env(home)
    if age_days is not None:
        stamp = f"{int(time.time() - age_days * DAY)} +0000"
        env.update(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   cwd=repo, env=env, check=True, capture_output=True)


def _commit(repo, home, subject, age_days):
    _git(repo, home, "commit", "-q", "--allow-empty", "-m", subject, age_days=age_days)


def _init(path, home):
    path.mkdir()
    _git(path, home, "-c", "init.defaultBranch=main", "init", "-q")
    return path


def _run(repo, home, *extra):
    p = subprocess.run([sys.executable, str(SCRIPT), str(repo), "--json", *extra],
                       env=_env(home), capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout), p.stderr


def _fixture(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = _init(tmp_path / "repo", home)
    for rel, text in FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _git(repo, home, "add", "-A")
    _commit(repo, home, "fix: an old bug", age_days=200)          # outside 90 days
    _commit(repo, home, "fix: a new bug", age_days=10)
    _commit(repo, home, 'Revert "a change"', age_days=9)
    _commit(repo, home, "hotfix: the release", age_days=8)
    _commit(repo, home, "add fixture data", age_days=7)          # "fixture" is not a fix
    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "note.md").write_text(MEMORY_NOTE)
    return repo, home, memory


def test_every_section_counts_the_planted_fixture(tmp_path):
    repo, home, memory = _fixture(tmp_path)
    r, _ = _run(repo, home, "--memory-dir", str(memory))

    assert r["prose"]["CLAUDE.md"] == {"files": 1, "bytes": len(FILES["CLAUDE.md"])}
    assert r["prose"]["AGENTS.md"]["files"] == 1
    assert r["prose"]["rules"]["files"] == 1
    assert r["prose"]["memory"] == {"files": 1, "bytes": len(MEMORY_NOTE)}

    m = r["mechanical"]["configs"]
    assert m["ruff"] == ["pyproject.toml [tool.ruff]"]
    assert m["ci"] == [".github/workflows/ci.yml"]
    assert m["claude-hooks"] == [".claude/hooks/guard.sh"]
    assert m["custom-checks"] == ["scripts/check_x.py"]
    assert m["eslint"] == m["mypy"] == m["tsc"] == m["pre-commit"] == []
    assert r["mechanical"]["test_files"] == 2

    where = sorted((c["file"], c["line"]) for c in r["candidates"])
    assert where == [("AGENTS.md", 1), ("CLAUDE.md", 2), ("memory/note.md", 1)], where

    assert (r["rule_lines"], r["narrative_lines"], len(r["candidates"])) == (3, 1, 3)
    # no exception list and no commit 30 days old in the fixture: none, never 0
    assert r["cleanup_trend"]["lists"][".file-size-exceptions"] == {"now": None, "then": None}

    assert r["history"] == {"window_days": 90, "commits": 4, "fix": 1,
                            "revert": 1, "hotfix": 1}

    assert r["docs_drift"]["checked"] == 2
    assert r["docs_drift"]["paths"] == [{"file": "CLAUDE.md", "line": 4,
                                         "path": "docs/missing.md"}]

    assert r["verification"] == {"launch_json": True, "makefile_check_target": True,
                                 "e2e_or_integration_dirs": ["tests/e2e"]}
    assert set(r["see_also"]) == {"hyg.todo-density", "ai.verify-command"}


def test_default_memory_dir_follows_the_slug_and_absent_is_null(tmp_path):
    repo, home, _ = _fixture(tmp_path)
    r, err = _run(repo, home)
    assert r["memory_dir_found"] is False
    assert r["prose"]["memory"] == {"files": None, "bytes": None}
    assert "memory dir not found:" in err

    derived = home / ".claude" / "projects" / trust_ladder.memory_slug(repo) / "memory"
    derived.mkdir(parents=True)
    (derived / "n.md").write_text(MEMORY_NOTE)
    r, _ = _run(repo, home)
    assert r["memory_dir"] == str(derived)
    assert r["prose"]["memory"]["files"] == 1


def test_default_memory_dir_falls_back_to_main_checkout_in_linked_worktree(tmp_path):
    repo, home, _ = _fixture(tmp_path)
    main_mem = home / ".claude" / "projects" / trust_ladder.memory_slug(repo) / "memory"
    main_mem.mkdir(parents=True)
    (main_mem / "n.md").write_text(MEMORY_NOTE)
    wt = tmp_path / "linked-wt"
    subprocess.run(["git", "worktree", "add", "-b", "wt-branch", str(wt)],
                   cwd=repo, check=True, capture_output=True)
    r, err = _run(wt, home)
    assert r["memory_dir_found"] is True
    assert r["memory_dir"] == str(main_mem)
    assert r["prose"]["memory"]["files"] == 1
    assert "memory dir not found:" not in err
    wt_mem = home / ".claude" / "projects" / trust_ladder.memory_slug(wt) / "memory"
    wt_mem.mkdir(parents=True)
    (wt_mem / "a.md").write_text(MEMORY_NOTE)
    (wt_mem / "b.md").write_text(MEMORY_NOTE)
    r2, _ = _run(wt, home)
    assert r2["memory_dir"] == str(wt_mem)
    assert r2["prose"]["memory"]["files"] == 2


def test_slug_turns_every_non_alphanumeric_into_a_dash():
    assert trust_ladder.memory_slug("/Users/x/.claude") == "-Users-x--claude"
    assert trust_ladder.memory_slug("/Users/x/my_proj") == "-Users-x-my-proj"


def test_an_empty_repo_yields_zeros_not_an_exception(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = _init(tmp_path / "empty", home)
    memory = tmp_path / "memory"
    memory.mkdir()
    r, _ = _run(repo, home, "--memory-dir", str(memory))
    assert all(v == {"files": 0, "bytes": 0} for v in r["prose"].values()), r["prose"]
    assert all(v == [] for v in r["mechanical"]["configs"].values())
    assert r["mechanical"]["test_files"] == 0
    assert r["candidates"] == []
    assert r["history"] == {"window_days": 90, "commits": 0, "fix": 0,
                            "revert": 0, "hotfix": 0}
    assert r["docs_drift"] == {"checked": 0, "unresolved": 0, "paths": []}
    assert r["verification"] == {"launch_json": False, "makefile_check_target": False,
                                 "e2e_or_integration_dirs": []}


def test_the_text_report_names_every_section(tmp_path):
    repo, home, memory = _fixture(tmp_path)
    p = subprocess.run([sys.executable, str(SCRIPT), str(repo), "--memory-dir", str(memory)],
                       env=_env(home), capture_output=True, text=True, check=True)
    for header in ("## Prose layer", "## Mechanical layer", "## Graduation candidates: 3 listed", "## Clean-up trend", "no list shrank",
                   "## Fix and revert history", "## Docs drift: 1 of 2",
                   "## Verification base", "hyg.todo-density", "ai.verify-command"):
        assert header in p.stdout, header


def test_a_hooks_path_outside_the_repo_is_listed_not_a_crash(tmp_path):
    # A plan worktree shares the main clone's hooks: core.hooksPath is absolute
    # and outside the worktree. The report must list it, not raise ValueError.
    repo, home, memory = _fixture(tmp_path)
    hooks = tmp_path / "shared-hooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 0\n")
    _git(repo, home, "config", "core.hooksPath", str(hooks))
    r, _ = _run(repo, home, "--memory-dir", str(memory))
    assert r["mechanical"]["configs"]["pre-commit"] == [str(hooks / "pre-commit")]


def test_a_path_with_a_line_suffix_resolves(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = _init(tmp_path / "cite", home)
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("x = 1\n")
    (repo / "CLAUDE.md").write_text("See `src/app.py:12` and `src/app.py:3-5`; "
                                    "not `src/gone.py:7`.\n")
    _git(repo, home, "add", "-A")
    memory = tmp_path / "memory"
    memory.mkdir()
    r, _ = _run(repo, home, "--memory-dir", str(memory))
    assert r["docs_drift"] == {"checked": 3, "unresolved": 1, "paths": [
        {"file": "CLAUDE.md", "line": 1, "path": "src/gone.py"}]}


def test_first_real_run_nested_configs_plan_probes_and_memory_pointers(tmp_path):
    # Found on a real run: lint configs beside the app they lint read as
    # "ruff: 0"; plan probes counted as standing checks;
    # CLAUDE.md pointers to memory notes by bare name read as broken paths.
    home = tmp_path / "home"
    home.mkdir()
    repo = _init(tmp_path / "mono", home)
    for rel, text in {
        "apps/api/ruff.toml": "line-length = 100\n",
        "apps/api/mypy.ini": "[mypy]\n",
        "apps/api/pyproject.toml": "# [tool.mypy] was removed; see mypy.ini\n[tool.ruff]\n",
        "scripts/check-size.py": "",
        "_plans/p/_evidence/s01/probe_check.py": "",
        "_evidence/x/family_check.py": "",
        "CLAUDE.md": "See `feedback_x.md` and `gone_note.md`.\n",
    }.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _git(repo, home, "add", "-A")
    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "feedback_x.md").write_text("x\n")
    r, _ = _run(repo, home, "--memory-dir", str(memory))
    m = r["mechanical"]["configs"]
    assert m["ruff"] == ["apps/api/ruff.toml", "apps/api/pyproject.toml [tool.ruff]"]
    assert m["mypy"] == ["apps/api/mypy.ini"]
    assert m["custom-checks"] == ["scripts/check-size.py"]
    assert r["docs_drift"] == {"checked": 2, "unresolved": 1, "paths": [
        {"file": "CLAUDE.md", "line": 1, "path": "gone_note.md"}]}


def test_candidates_are_capped_ranked_and_the_trend_reads_the_old_commit(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = _init(tmp_path / "repo", home)
    rules = "".join(f"- NEVER touch `scripts/f{i}.py`.\n" for i in range(7))
    (repo / "CLAUDE.md").write_text(rules)
    (repo / ".file-size-exceptions").write_text("# c\na.py\nb.py\nc.py\n")
    _git(repo, home, "add", "-A")
    _commit(repo, home, "old", age_days=40)
    (repo / ".file-size-exceptions").write_text("a.py\n")
    _git(repo, home, "add", "-A")
    _commit(repo, home, "fix: scripts/f5.py again", age_days=2)
    r, _ = _run(repo, home, "--memory-dir", str(tmp_path / "none"))
    assert len(r["candidates"]) == 5 and r["rule_lines"] == 7
    assert r["candidates"][0]["tokens"] == ["scripts/f5.py"]  # the fix commit names it
    assert r["cleanup_trend"]["lists"][".file-size-exceptions"] == {"now": 1, "then": 3}
    assert r["cleanup_trend"]["lists"][".complexity-exceptions"] == {"now": None, "then": None}


def test_json_exception_lists_count_entries_not_lines_and_flag_malformed(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = _init(tmp_path / "json_exc", home)
    (repo / ".complexity-exceptions").write_text(
        json.dumps({"exceptions": [{"file": "a.py", "complexity": 20}, {"file": "b.py", "complexity": 15}]}, indent=2)
    )
    (repo / ".file-size-exceptions").write_text('{"exceptions": []}\n')
    (repo / ".function-length-exceptions").write_text(
        json.dumps({"exceptions": {"a.py:f": {"lines": 120}, "b.py:g": {"lines": 130}}}, indent=2)
    )
    _git(repo, home, "add", "-A")
    _commit(repo, home, "old json exceptions", age_days=40)

    # Shrink complexity from 2 -> 1 (pretty-printed), keep empty file-size as multi-line,
    # reformat function-length onto one compact line (count must stay 2), and test malformed JSON separately.
    (repo / ".complexity-exceptions").write_text(
        json.dumps({"exceptions": [{"file": "a.py", "complexity": 20}]}, indent=4) + "\n"
    )
    (repo / ".file-size-exceptions").write_text('{\n  "exceptions": []\n}\n')
    (repo / ".function-length-exceptions").write_text(
        json.dumps({"exceptions": {"a.py:f": {"lines": 120}, "b.py:g": {"lines": 130}}})
    )
    _git(repo, home, "add", "-A")
    _commit(repo, home, "shrink complexity", age_days=1)

    r, _ = _run(repo, home, "--memory-dir", str(tmp_path / "none"))
    lists = r["cleanup_trend"]["lists"]
    assert lists[".complexity-exceptions"] == {"now": 1, "then": 2}
    assert lists[".file-size-exceptions"] == {"now": 0, "then": 0}
    assert lists[".function-length-exceptions"] == {"now": 2, "then": 2}

    # Malformed JSON must fail closed as invalid_json, never count raw lines
    (repo / ".file-size-exceptions").write_text('{\n  "exceptions": [\n')
    (repo / ".complexity-exceptions").write_text('{"wrong_key": [1, 2]}\n')
    r_bad, _ = _run(repo, home, "--memory-dir", str(tmp_path / "none"))
    assert r_bad["cleanup_trend"]["lists"][".file-size-exceptions"]["now"] is None
    assert r_bad["cleanup_trend"]["lists"][".file-size-exceptions"]["now_error"] == "invalid_json"
    assert r_bad["cleanup_trend"]["lists"][".complexity-exceptions"]["now"] is None
    assert r_bad["cleanup_trend"]["lists"][".complexity-exceptions"]["now_error"] == "invalid_json"
    txt = trust_ladder.format_report(r_bad)
    assert ".file-size-exceptions: now invalid_json, then 0, change n/a" in txt


def test_uat_directory_and_runner_detected_while_plan_records_ignored(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = _init(tmp_path / "uat_repo", home)
    for rel in (
        "scripts/run_uat.py",
        "uat/uat-script.md",
        "_plans/demo/_evidence/test_probe.py",
        "_plans/demo/uat/dummy.txt",
    ):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x\n")
    _git(repo, home, "add", "-A")
    _commit(repo, home, "init uat", age_days=1)
    r, _ = _run(repo, home, "--memory-dir", str(tmp_path / "none"))
    assert r["mechanical"]["test_files"] == 1
    assert r["verification"]["e2e_or_integration_dirs"] == ["uat"]
