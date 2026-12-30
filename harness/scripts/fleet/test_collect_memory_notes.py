"""The memory-notes check of collect_alerts.py, against a scratch git repo or a fake git."""

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect_alerts as ca  # noqa: E402
from test_collect_alerts import _stub  # noqa: E402


def test_memory_notes_left_behind_filters_to_the_memory_path(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "projects" / "proj1" / "memory").mkdir(parents=True)
    (tmp_path / "projects" / "proj1" / "memory" / "note.md").write_text("x")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "file.txt").write_text("x")
    monkeypatch.setattr(ca, "CLAUDE_DIR", tmp_path)
    behind, alerts = ca.memory_notes_left_behind()
    assert alerts == []
    assert len(behind) == 1
    assert behind[0]["count"] == 1
    assert behind[0]["items"] == ["projects/proj1/memory/note.md"]


def test_memory_notes_left_behind_nonzero_exit_with_normal_looking_output_is_not_silently_healthy(
        tmp_path, monkeypatch):
    # A `git status` that exits nonzero but still prints normal-looking
    # porcelain output must not be trusted — the same bug class as the two
    # named findings, checked here per the orchestrator's callout (line ~294).
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _stub(fake_bin / "git", "echo '?? projects/proj1/memory/note.md'\nexit 1")
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(ca, "CLAUDE_DIR", tmp_path)
    behind, alerts = ca.memory_notes_left_behind()
    assert behind == []
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "untracked memory notes" in alerts[0]["text"]


def test_memory_notes_left_behind_survives_a_git_slower_than_the_short_limit(tmp_path, monkeypatch):
    # On a busy Mac `git status` passed the short limit and the page showed a false alert.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _stub(fake_bin / "git", "sleep 0.5\necho '?? projects/proj1/memory/note.md'")
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(ca, "CLAUDE_DIR", tmp_path)
    monkeypatch.setattr(ca, "CMD_TIMEOUT_S", 0.1)
    behind, alerts = ca.memory_notes_left_behind()
    assert alerts == []
    assert behind[0]["count"] == 1
