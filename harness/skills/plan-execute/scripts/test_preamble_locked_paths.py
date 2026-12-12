"""The dispatch prompt names the session's locked check files.

Run: scripts/pytest-m -q skills/plan-execute/scripts/test_preamble_locked_paths.py
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import codex_command as cc  # noqa: E402
import locked_checks as lc  # noqa: E402
import plan_scope as ps  # noqa: E402
import uv_envs  # noqa: E402

PATHS = ["tests/test_one.py", "tests/test_two.py"]
HEADER = "Locked check files"
NEW_FILE = "put new tests in a new file you own"
SESSIONS = {"s01": {"id": "s01"}, "s02": {"id": "s02", "verify": {"locked": PATHS}}}


@pytest.fixture
def plan_dir(tmp_path, monkeypatch):
    # The uv note is stubbed out so the locked-files note is the only one.
    for mod in (uv_envs, lc):
        monkeypatch.setattr(mod, "uv_preamble_note", lambda *a, **k: "")
    d = tmp_path / "_plans" / "p"
    (d / "sessions").mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps(
        {"plan_schema_version": 8, "sessions": list(SESSIONS.values())}))
    for sid in SESSIONS:
        (d / "sessions" / f"{sid}.prompt.md").write_text(f"work {sid}\n")
    return d


def _codex(plan_dir, sid):
    src = plan_dir / "sessions" / f"{sid}.prompt.md"
    return src, Path(cc._codex_worktree_files(plan_dir, SESSIONS[sid], src, None, "st")[0])


def _assert_named(text):
    assert all(p in text for p in PATHS) and NEW_FILE in text


def test_claude_preamble_names_the_locked_paths(plan_dir):
    _assert_named(ps.dispatch_preamble_with_digest(plan_dir, SESSIONS["s02"], "s02", None))


def test_claude_preamble_says_nothing_for_an_unlocked_session(plan_dir):
    text = ps.dispatch_preamble_with_digest(plan_dir, SESSIONS["s01"], "s01", None)
    assert HEADER not in text and not any(p in text for p in PATHS)


def test_codex_copies_prompt_when_locked_paths_are_the_only_note(plan_dir):
    src, effective = _codex(plan_dir, "s02")
    assert effective != src
    _assert_named(effective.read_text())


def test_codex_keeps_the_original_prompt_for_an_unlocked_session(plan_dir):
    src, effective = _codex(plan_dir, "s01")
    assert effective == src


def test_codex_no_worktree_prompt_names_the_locked_paths(plan_dir):
    src = plan_dir / "sessions" / "s02.prompt.md"
    _assert_named(Path(cc._codex_no_worktree_prompt(plan_dir, "s02", src, "st")).read_text())
