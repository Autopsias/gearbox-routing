"""What collect_left_behind counts as a skill. A companion to
test_collect_left_behind.py, which is close to its 800-line limit."""

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_left_behind as cl  # noqa: E402
from test_collect_left_behind import NOW, _commit_dated, _repo_with_skills  # noqa: E402


def _plant(root, relpath):
    p = root / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x\n")


def _universe(root):
    return cl._skill_and_command_universe(root, NOW)


# One root per name: on a case-insensitive disk SyNcEd and synced are one folder.
@pytest.mark.parametrize("name", [".hidden", "_SHARED", "SyNcEd", "Anthropic-Skills"])
def test_excludes_hidden_and_case_variant_reserved_skill_dirs(tmp_path, name):
    _plant(tmp_path, f"skills/{name}/SKILL.md")
    _plant(tmp_path, "skills/visible/SKILL.md")

    assert _universe(tmp_path) == ["visible"]


def test_excludes_support_dirs_without_a_top_level_skill_md(tmp_path):
    for rel in [".ruff_cache/0.1/x", ".trash/old/SKILL.md", "ref/notes.md",
                "synced/inner/SKILL.md", "_shared/ref.md", "real/SKILL.md"]:
        _plant(tmp_path, f"skills/{rel}")

    assert _universe(tmp_path) == ["real"]


def test_a_name_in_both_skills_and_commands_is_listed_once(tmp_path):
    for rel in ["skills/helper/util.py", "commands/helper.md",
                "skills/both/SKILL.md", "commands/both.md"]:
        _plant(tmp_path, rel)

    assert _universe(tmp_path) == ["both", "helper"]


def test_a_new_skill_does_not_hide_an_older_command_of_the_same_name(tmp_path):
    repo = _repo_with_skills(tmp_path / "repo", [], command_names=["both"])
    _plant(repo, "skills/both/SKILL.md")
    _commit_dated(repo, "skills/both/SKILL.md", NOW)

    assert _universe(repo) == ["both"]


def test_symlinked_skill_is_included_and_broken_symlink_is_not(tmp_path):
    _plant(tmp_path, "elsewhere/SKILL.md")
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "linked").symlink_to(tmp_path / "elsewhere")
    (tmp_path / "skills" / "broken").symlink_to(tmp_path / "nowhere")

    assert _universe(tmp_path) == ["linked"]


def test_unreadable_entry_is_excluded_without_raising(tmp_path, monkeypatch):
    _plant(tmp_path, "skills/denied/SKILL.md")
    _plant(tmp_path, "skills/real/SKILL.md")
    real_is_file = Path.is_file

    def is_file(self, **kwargs):
        if self.parent.name == "denied":
            raise PermissionError("denied")
        return real_is_file(self, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)

    assert _universe(tmp_path) == ["real"]


@pytest.mark.parametrize("config, lines", [({}, 1), ({"modules_only": True}, 0)])
def test_a_missing_hook_log_is_a_fault_only_on_a_full_setup(tmp_path, monkeypatch, config, lines):
    monkeypatch.setattr(cl, "DEFAULT_USAGE_LOG", tmp_path / "usage.ndjson")
    for name in ("agents_md_over_codex_limit_left_behind", "diagnosis_failures_left_behind",
                 "diagnose_not_run_left_behind", "dispatch_audit_left_behind"):
        monkeypatch.setattr(cl, name, lambda *a: [])

    assert len(cl.collect(config)["alerts"]) == lines
