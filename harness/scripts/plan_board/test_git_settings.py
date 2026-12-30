"""A repository that the board reads cannot start a program through its git settings."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from scripts.plan_board import _git_ops as g


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "-c", "core.hooksPath=/dev/null", *args],
        check=True, capture_output=True, text=True, env=env, input=stdin,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Two branches that change one file, and a file whose time makes git look into it."""
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    (r / ".gitattributes").write_text("*.txt filter=f.a=b merge=m.a=b\n")
    (r / "a.txt").write_text("1\n" * 9)
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "one")
    _git(r, "switch", "-qc", "side")
    (r / "a.txt").write_text("1\n" * 9 + "side\n")
    _git(r, "commit", "-qam", "side")
    _git(r, "switch", "-q", "main")
    (r / "a.txt").write_text("main\n" + "1\n" * 9)
    _git(r, "commit", "-qam", "main")
    signed = "tree {}\nparent {}\nauthor t <t@t> 1 +0000\ncommitter t <t@t> 1 +0000\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n -----END PGP SIGNATURE-----\n\ns\n"
    raw = signed.format(_git(r, "rev-parse", "HEAD^{tree}"), _git(r, "rev-parse", "HEAD"))
    _git(r, "update-ref", "refs/heads/main", _git(r, "hash-object", "-t", "commit", "-w", "--stdin", stdin=raw))
    os.utime(r / "a.txt", (1, 1))
    return r


def _program(tmp_path: Path) -> tuple[str, Path]:
    ran, prog = tmp_path / "ran", tmp_path / "hooks" / "post-index-change"
    prog.parent.mkdir()
    prog.write_text(f"#!/bin/sh\ntouch '{ran}'\ncat\n")
    prog.chmod(0o755)
    return str(prog), ran


SETTINGS = {
    "file monitor": {"core.fsmonitor": "{prog}"},
    "hook": {"core.hooksPath": "{dir}"},
    "filter": {"filter.f.a=b.clean": "{prog}"},
    "long-running filter": {"filter.f.a=b.process": "{prog}", "filter.f.a=b.required": "true"},
    "merge driver": {"merge.m.a=b.driver": "{prog} %A"},
    "signature check": {"log.showSignature": "true", "gpg.program": "{prog}"},
}


@pytest.mark.parametrize("name", SETTINGS)
def test_no_setting_of_the_repository_starts_a_program(repo: Path, tmp_path: Path, name: str) -> None:
    prog, ran = _program(tmp_path)
    for key, value in SETTINGS[name].items():
        _git(repo, "config", key, value.format(prog=prog, dir=os.path.dirname(prog)))
    # control: plain git does start it, so a green test means that the board switched it off
    plain = {"merge driver": ["merge-tree", "--write-tree", "main", "side"], "signature check": ["log", "-1"]}.get(name, ["status"])
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    p = subprocess.run(["git", "-C", str(repo), *plain], capture_output=True, check=False, env=env, stdin=subprocess.DEVNULL)
    assert ran.exists(), f"the control did not start the program (exit {p.returncode}): {p.stderr!r}"
    ran.unlink()
    os.utime(repo / "a.txt", (2, 2))
    assert g.worktree_status_dirty(repo) == (False, None)
    merged = g.merge_tree_write_tree(repo, "main", "side")[0]
    assert g._first_parent_commit_files(repo, _git(repo, "merge-base", "main", "side"), "main")  # reads the log
    assert not ran.exists() and merged == ("conflict" if name == "merge driver" else "clean")


def test_a_filter_from_the_owners_own_settings_stays_on(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """git-lfs lives in ~/.gitconfig: without it every large file would look changed."""
    prog, ran = _program(tmp_path)
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".gitconfig").write_text(f'[filter "f.a=b"]\n\tclean = {prog}\n')
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert g.worktree_status_dirty(repo) == (False, None) and ran.exists()


def test_a_submodule_starts_no_program_and_is_never_called_clean(repo: Path, tmp_path: Path) -> None:
    prog, ran = _program(tmp_path)
    outer = tmp_path / "outer"
    outer.mkdir()
    _git(outer, "init", "-q", "-b", "main")
    _git(outer, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(repo), "café")
    _git(outer, "commit", "-qm", "one")
    assert g.worktree_status_dirty(outer) == (None, f"{outer}: nobody looked into the submodule café")
    _git(outer / "café", "config", "filter.f.a=b.clean", prog)
    os.utime(outer / "café" / "a.txt", (2, 2))
    assert g.worktree_status_dirty(outer)[0] is None and not ran.exists()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    p = subprocess.run(["git", "-C", str(outer), "status"], capture_output=True, check=False, env=env)  # control
    assert ran.exists(), f"plain git did not start the program (exit {p.returncode})"
    _git(outer, "submodule", "deinit", "-f", "café")  # its files are gone: nothing to look into
    assert g.worktree_status_dirty(outer) == (False, None)


def test_when_the_drivers_cannot_be_listed_nothing_else_runs(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def refuse(_repo: Path | str, args: list[str], **_kw: object) -> g.GitResult:
        calls.append(args[0])
        return g.GitResult(128, "", "no answer")
    monkeypatch.setattr(g, "run_git", refuse)
    assert g.worktree_status_dirty(repo) == (None, "no answer") and g.merge_tree_write_tree(repo, "main", "side") == ("error", "no answer")
    assert calls == ["config", "config"]


def test_a_file_name_that_is_not_utf8_gives_an_error_and_no_crash(repo: Path) -> None:
    blob = _git(repo, "rev-parse", "main:a.txt")
    subprocess.run(["git", "-C", str(repo), "update-index", "-z", "--index-info"], input=f"100644 {blob}\t".encode() + b"\xff.md\0", check=True)
    assert g.run_git(repo, ["ls-files", "-s", "-z"]).returncode == -1
