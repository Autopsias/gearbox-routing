"""Fact-sheet gate: the 2026-12-13 case (a source milestone date and an extra approval step)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fact_sheet_check import check, main  # noqa: E402

SHEET = """# Fact sheet (owner approved)
- date: SAP and Dynamics go live in October 2027
- number: 51 business owners at 20 to 40% of their time, May to September 2027
- body: CEO decides route-1 calls at the decision meeting
- rare: ExCom, Board
"""


def test_clean_output_has_no_finding():
    out = "SAP and Dynamics go live in Oct 2027. 51 owners give 20 to 40% from May to Sep 2027. The CEO decides."
    finds, review = check(SHEET, out, "x")
    assert finds == [] and review == []


def test_source_milestone_date_is_caught():
    finds, _ = check(SHEET, "Companies operating by 31 January 2027.", "x")
    assert any(f.startswith("MONTH") and "january" in f for f in finds)
    assert any(f.startswith("NUMBER") and ": 31 " in f for f in finds)


def test_portuguese_month_is_caught():
    finds, _ = check(SHEET, "Até ao fim de janeiro.", "x")
    assert any("january" in f for f in finds)


def test_may_as_a_verb_is_not_a_month():
    finds, _ = check(SHEET.replace("May to September", "in the summer of"), "The lead may decide.", "x")
    assert not any(f.startswith("MONTH") for f in finds)


def test_unapproved_body_is_caught_and_rare_body_is_listed():
    no_rare = SHEET.replace("- rare: ExCom, Board\n", "")
    finds, _ = check(no_rare, "Then the decision goes up to the ExCom.", "x")
    assert any(f.startswith("BODY") and "ExCom" in f for f in finds)
    finds, review = check(SHEET, "Only rarely does one go on to the ExCom.", "x")
    assert finds == [] and len(review) == 1


def test_cli_exit_codes(tmp_path):
    sheet = tmp_path / "facts.md"
    sheet.write_text(SHEET)
    good, bad = tmp_path / "good.md", tmp_path / "bad.md"
    good.write_text("Go-live in October 2027.")
    bad.write_text("Due by 31 January.")
    assert main([str(sheet), str(good)]) == 0
    assert main([str(sheet), str(bad)]) == 1
