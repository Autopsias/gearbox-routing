"""Tests for the ignored_changed warning: git-ignored non-packet files do not make a packet stale."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_packet as rp  # noqa: E402
from test_review_packet_hardening import _init_git_repo, _make_sel  # noqa: E402


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "ign_repo"
    _init_git_repo(repo)
    (repo / ".gitignore").write_text("notes/.cache/\n", encoding="utf-8")
    (repo / "a.py").write_text("A = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    (repo / "notes" / ".cache").mkdir(parents=True)
    (repo / "notes" / ".cache" / "handoff.md").write_text("one\n", encoding="utf-8")
    return repo


def test_without_ignored_set_the_same_change_is_stale(tmp_path: Path, monkeypatch) -> None:
    import review_packet_ignored as rpign

    monkeypatch.setattr(rpign, "ignored_untracked", lambda root: frozenset())
    repo = _repo(tmp_path)
    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    (repo / "notes" / ".cache" / "handoff.md").write_text("two, longer\n", encoding="utf-8")
    assert rp.verify_packet_integrity(pkt).ok is False


def test_ignored_file_change_warns_but_tracked_and_packet_changes_stay_stale(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert rp.verify_packet_integrity(pkt).ok is True

    brain = repo / "notes" / ".cache"
    (brain / "handoff.md.tmp").write_text("two, longer\n", encoding="utf-8")
    os.replace(brain / "handoff.md.tmp", brain / "handoff.md")  # a hook rewrites by rename
    (brain / "memory").mkdir()
    (brain / "memory" / "new.md").write_text("new\n", encoding="utf-8")  # new file in a new ignored folder
    res = rp.verify_packet_integrity(pkt)
    assert res.ok is True
    assert res.warnings == ("ignored_changed: notes/.cache/handoff.md", "ignored_changed: notes/.cache/memory/new.md")
    assert "notes/.cache/handoff.md" not in pkt.revision.file_hashes  # not review content

    (repo / "a.py").write_text("A = 2\n", encoding="utf-8")  # tracked packet file
    res_tracked = rp.verify_packet_integrity(pkt)
    assert res_tracked.ok is False and "changed_evidence" in res_tracked.reason
