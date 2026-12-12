"""The front door's goal table points at procedures that exist.

SKILL.md § "Pick what to review" maps each goal to its procedure by a link, and
references/reviews.md links back into SKILL.md. A renamed heading breaks such a
link silently: the run follows a goal to a section that is not there. These
tests resolve every one of those links.
"""
import re
from pathlib import Path

SKILL_DIR = Path(__file__).parents[1]
SKILL_MD = SKILL_DIR / "SKILL.md"
REVIEWS_MD = SKILL_DIR / "references" / "reviews.md"
CORRECTNESS_MD = SKILL_DIR / "references" / "correctness.md"


def slug(heading):
    """GitHub's heading anchor: lowercase, punctuation dropped, spaces to hyphens."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def anchors(path):
    return {slug(h) for h in re.findall(r"^#+ (.+)$", path.read_text(), re.M)}


def goal_rows():
    text = SKILL_MD.read_text()
    section = text.split("\n## Pick what to review\n", 1)[1].split("\n## ", 1)[0]
    return re.findall(r"^\| `([a-z-]+)` \|(.*)$", section, re.M)


def test_the_goal_table_is_parsed():
    # Known positive for the next test: an empty parse would pass it on nothing.
    goals = {g for g, _ in goal_rows()}
    assert {"health", "security", "refactoring", "over-engineering",
            "performance", "correctness", "all"} <= goals, goals


def test_every_goal_links_to_a_heading_that_exists():
    """A link names any file under references/ (or none, meaning SKILL.md); both must exist."""
    for goal, row in goal_rows():
        for target, anchor in re.findall(r"\]\(([^)#]*)#([^)]+)\)", row):
            path = SKILL_MD if not target else (SKILL_DIR / target)
            assert path.is_file(), f"{goal}: {target} is not a file"
            assert anchor in anchors(path), f"{goal}: no heading #{anchor} in {target or 'SKILL.md'}"


def test_the_correctness_goal_has_a_procedure_and_stays_out_of_all():
    rows = dict(goal_rows())
    assert "references/correctness.md#" in rows["correctness"], rows["correctness"]
    assert "correctness" in rows["all"] and "not" in rows["all"].lower(), rows["all"]
    assert "correctness" in SKILL_MD.read_text().split("\n---\n", 1)[0], "description lost the goal"


def test_correctness_md_links_resolve():
    text = CORRECTNESS_MD.read_text()
    back = re.findall(r"\]\(\.\./SKILL\.md#([^)]+)\)", text)
    inside = re.findall(r"\]\(#([^)]+)\)", text)
    sibling = re.findall(r"\]\(([a-z-]+\.md)#([^)]+)\)", text)
    assert back and inside and sibling, "correctness.md lost its links, so this test checks nothing"
    assert not set(back) - anchors(SKILL_MD), set(back) - anchors(SKILL_MD)
    assert not set(inside) - anchors(CORRECTNESS_MD), set(inside) - anchors(CORRECTNESS_MD)
    for name, anchor in sibling:
        assert anchor in anchors(SKILL_DIR / "references" / name), f"no heading #{anchor} in {name}"


def test_reviews_md_links_resolve():
    text = REVIEWS_MD.read_text()
    back = re.findall(r"\]\(\.\./SKILL\.md#([^)]+)\)", text)
    inside = re.findall(r"\]\(#([^)]+)\)", text)
    assert back and inside, "reviews.md lost its links, so this test checks nothing"
    assert not set(back) - anchors(SKILL_MD), set(back) - anchors(SKILL_MD)
    assert not set(inside) - anchors(REVIEWS_MD), set(inside) - anchors(REVIEWS_MD)


def test_correctness_is_named_only_never_preset_or_asked():
    section = SKILL_MD.read_text().split("\n## Pick what to review\n", 1)[1].split("\n| Goal |", 1)[0]
    preset = next(s for s in section.splitlines() if s.startswith("- **Checks (preset"))
    asked = next(s for s in section.splitlines() if s.startswith("- **Design reviews (asked)"))
    assert "`health`" in preset and "`refactoring`" in asked, "the preset or question line moved"   # known positive
    assert "correctness" not in preset and "correctness" not in asked, (preset, asked)
    assert "`correctness` (named only, never asked)" in section
    assert "named or picked" not in CORRECTNESS_MD.read_text() and "when the arguments name it" in CORRECTNESS_MD.read_text()


def test_correctness_md_never_runs_the_shared_git_status_step():
    """A plain `git status` runs the target's clean filter with the operator's rights, before prepare's safeguards."""
    shared = REVIEWS_MD.read_text().split("\n## Before any review\n", 1)[1]
    assert shared.startswith("\n1. Run `git -C <repo> status --short`"), "the shared step 1 moved"   # known positive
    prepare = CORRECTNESS_MD.read_text().split("\n## 2. Prepare\n", 1)[1].split("\n## ", 1)[0]
    step1 = next(s for s in prepare.splitlines() if s.startswith("1. "))
    assert "steps 2 to 4 of [reviews.md" in step1 and "Skip its step 1" in step1, step1
    assert "uncommitted in the area:" in step1 and "git status --short" not in prepare
