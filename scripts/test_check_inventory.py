"""check_inventory.py must fail on each kind of rot it claims to catch."""
from check_inventory import TOC_ALLOWED, problems


def _data(links=(), symlinks=(), fixtures=(), warnings=(), truncated=False, files=({"kind": "skill"},)):
    return {
        "repo": {"scan_truncated": truncated},
        "rot": {"broken_markdown_links": list(links), "broken_symlinks": list(symlinks)},
        "evals_and_tests": {"unreferenced_fixture_dirs": list(fixtures)},
        "agentic_surfaces": {"files": list(files), "warnings": list(warnings)},
    }


def _warning(code, path):
    return {"code": code, "path": path, "detail": "d"}


def test_clean_and_allowlisted_data_pass():
    assert problems(_data()) == []
    assert problems(_data(warnings=[_warning("reference_missing_toc", p) for p in TOC_ALLOWED])) == []


def test_each_kind_of_rot_fails():
    for planted in (
        _data(links=[{"file": "a.md", "target": "b.md"}]),
        _data(symlinks=[{"path": "a"}]),
        _data(fixtures=["x/fixtures"]),
        _data(warnings=[_warning("skill_md_over_500_lines", "x/SKILL.md")]),
        _data(warnings=[_warning("reference_missing_toc", "x/references/y.md")]),
        _data(truncated=True),
        _data(files=[]),
    ):
        assert len(problems(planted)) == 1, planted
