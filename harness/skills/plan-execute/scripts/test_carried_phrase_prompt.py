"""A carried hand-written accept is context only (fewer-lost-review-rounds s02c, r-03).

The gate never clears from a carried phrase entry, so the prompt must not tell the
reviewer to stay silent about it.
"""
import llm_review_prior_section as ps

SETTLED = "===OWNER-ACCEPTED DECISIONS (DO NOT RE-FLAG THESE SETTLED ITEMS)==="
SETTLED_END = "===END OWNER-ACCEPTED DECISIONS==="
CONTEXT = "===EARLIER-SESSION NOTES (CONTEXT ONLY -- STILL REPORT A MATCHING DEFECT)==="


def _e(phrase, match="phrase", carried=False):
    return {"file": "app.py", "contains": phrase, "severity": "high", "reason": "owner",
            "match": match, **({"carried": True} if carried else {})}


def _split(section):
    settled, _, context = section.partition(CONTEXT)
    return settled, context


def test_carried_phrase_is_context_only_and_others_stay_settled():
    section = ps.prompt_section(1, [], set(), 0, [
        _e("own phrase"), _e("carried exact", "exact", True), _e("carried hand phrase", carried=True)])
    settled, context = _split(section)
    assert SETTLED in settled and "own phrase" in settled and "carried exact" in settled
    assert "carried hand phrase" not in settled and "carried hand phrase" in context
    assert "UNTRUSTED" in context


def test_only_carried_phrase_entries_give_no_settled_heading():
    section = ps.prompt_section(1, [], set(), 0, [_e("carried hand phrase", carried=True)])
    assert SETTLED not in section and CONTEXT in section


def test_no_carried_phrase_entry_leaves_section_unchanged():
    section = ps.prompt_section(1, [], set(), 0, [_e("own phrase"), _e("carried exact", "exact", True)])
    assert CONTEXT not in section
    assert section.startswith(SETTLED) and section.endswith(SETTLED_END)


def test_context_rows_over_the_cap_are_counted():
    many = [_e(f"phrase {i} " + "x" * 200, carried=True) for i in range(400)]
    section = ps.prompt_section(1, [], set(), 0, many)
    shown = section.count("- app.py [high]")
    assert 0 < shown < 400 and f"{400 - shown} more earlier-session entries are not shown" in section
