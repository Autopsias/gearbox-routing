"""The /followups skill names only real followup.py commands and flags."""
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SKILL = (HERE / "SKILL.md").read_text(encoding="utf-8")
sys.path.insert(0, str(HERE.parent.parent / "scripts"))
import followup  # noqa: E402


def test_the_frontmatter_names_the_folder():
    assert re.search(r"^name: followups$", SKILL, re.M)
    desc = re.search(r"^description: (.+)$", SKILL, re.M).group(1)
    assert len(desc) <= 1024 and "/followups" in desc


@pytest.mark.parametrize("cmd", sorted(set(re.findall(r"followup\.py (\w+)", SKILL))))
def test_every_subcommand_the_skill_names_exists(cmd, capsys):
    with pytest.raises(SystemExit) as e:
        followup.main([cmd, "--help"])
    assert e.value.code == 0


def test_every_add_flag_the_skill_names_exists(capsys):
    with pytest.raises(SystemExit):
        followup.main(["add", "--help"])
    help_text = capsys.readouterr().out
    for flag in re.findall(r"`(--[a-z-]+)`", SKILL):
        assert flag in help_text or flag == "--help", flag
