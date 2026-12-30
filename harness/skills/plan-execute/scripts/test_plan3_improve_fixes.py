"""Regression tests for Plan 3 /improve fixes: project ruff lookup and GOVRUN_LOCAL."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import commit_preflight as cp  # noqa: E402
import ship_state_io as ssio  # noqa: E402


def _make_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def test_resolve_ruff_prefers_repo_venv_then_common_dir_then_path(tmp_path, monkeypatch):
    global_ruff = _make_exe(tmp_path / "global" / "ruff")
    monkeypatch.setattr(cp.shutil, "which", lambda name: str(global_ruff) if name == "ruff" else None)

    plain = tmp_path / "plain"
    plain.mkdir()
    assert cp._resolve_ruff(plain) == str(global_ruff)

    local = tmp_path / "repo"
    local_ruff = _make_exe(local / ".venv" / "bin" / "ruff")
    assert cp._resolve_ruff(local) == str(local_ruff)

    primary = tmp_path / "primary"
    primary.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=primary, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "init"], cwd=primary, check=True)
    primary_ruff = _make_exe(primary / ".venv" / "bin" / "ruff")
    wt = tmp_path / "linked-wt"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "feat", str(wt)], cwd=primary, check=True)
    assert cp._resolve_ruff(wt) == str(primary_ruff)


def test_build_allowlisted_env_preserves_govrun_local(monkeypatch):
    monkeypatch.setenv("GOVRUN_LOCAL", "1")
    monkeypatch.setenv("UNRELATED_SECRET", "nope")
    env = ssio.build_allowlisted_env()
    assert env.get("GOVRUN_LOCAL") == "1"
    assert "UNRELATED_SECRET" not in env
