"""check_roundtrip.compare: the folder-name stamp is ignored, any other byte is not."""
import sys
from pathlib import Path

import pytest

from check_roundtrip import compare

HEADER = "The plan dashboard is at the sibling `PLAN.html` in this directory: `{}/`.\nbody\n"


def _plan(root: Path, name: str, files: dict) -> Path:
    d = root / name
    (d / "sessions").mkdir(parents=True)
    for fname, text in files.items():
        (d / "sessions" / fname).write_text(text.format(name))
    return d


def test_folder_name_only_difference_is_identical(tmp_path):
    live = _plan(tmp_path, "my-plan-2026-12-03", {"s01.prompt.md": HEADER})
    rebuilt = _plan(tmp_path, "zz-rt-my-plan-2026-12-03-1", {"s01.prompt.md": HEADER})
    assert compare(live, rebuilt) == []


def test_planted_byte_is_caught(tmp_path):
    live = _plan(tmp_path, "my-plan-2026-12-03", {"s01.prompt.md": HEADER})
    rebuilt = _plan(tmp_path, "zz-rt-my-plan-2026-12-03-1", {"s01.prompt.md": HEADER.replace("body", "bodY")})
    assert compare(live, rebuilt) == ["differs: s01.prompt.md"]


def test_missing_and_extra_files_are_caught(tmp_path):
    live = _plan(tmp_path, "p", {"s01.prompt.md": HEADER, "s02.prompt.md": HEADER})
    rebuilt = _plan(tmp_path, "zz-rt-p-1", {"s01.prompt.md": HEADER, "s03.prompt.md": HEADER})
    assert compare(live, rebuilt) == ["only in live: s02.prompt.md", "only in rebuild: s03.prompt.md"]


if __name__ == "__main__":   # the session gate starts this file as a script (scripts/pytest-m --python)
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
