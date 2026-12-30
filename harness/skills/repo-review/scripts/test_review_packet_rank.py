"""Tests for packet file ranking (src/tests first) and SHA-256 duplicate skipping."""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_packet as rp  # noqa: E402
import review_packet_rank as rpr  # noqa: E402
from test_review_packet_hardening import _make_sel  # noqa: E402


def _mirrored_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "mirror_repo"
    skill = "# Skill\n" + ("same skill text\n" * 190)
    for mirror in (".agents/skills/x", ".claude/skills/x", "plugins/x"):
        (repo / mirror).mkdir(parents=True)
        (repo / mirror / "SKILL.md").write_text(skill, encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    return repo


def test_src_first_and_mirrored_copies_skipped_with_first_path(tmp_path: Path) -> None:
    repo = _mirrored_repo(tmp_path)
    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted", max_packet_bytes=3200)
    hashes = pkt.revision.file_hashes
    assert "src/app.py" in hashes
    assert ".agents/skills/x/SKILL.md" in hashes
    dups = {o.path: o for o in pkt.omissions if o.category == "duplicate_of"}
    assert set(dups) == {".claude/skills/x/SKILL.md", "plugins/x/SKILL.md"}
    assert {o.reason for o in dups.values()} == {"same SHA-256 as .agents/skills/x/SKILL.md"}
    assert not any(o.category == "budget_exceeded" for o in pkt.omissions)


def test_rank_key_puts_src_tests_and_ci_before_mirrors() -> None:
    paths = [".claude/skills/x/SKILL.md", "docs/a.md", "tests/test_a.py", ".github/workflows/ci.yml", "src/a.py", "README.md"]
    ordered = sorted(paths, key=rpr.rank_key)
    assert set(ordered[:3]) == {"tests/test_a.py", ".github/workflows/ci.yml", "src/a.py"}
