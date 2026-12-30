"""Plan A regression and planted-fault tests for check_doc.py (CHK-01, CHK-02)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from check_doc_parse import find_log  # noqa: E402

LOG = """# Log — Demo

## L1 · 2026-12-06 · vision · purpose · answer
Q: What is the purpose?
A: "Keep work fast."

## L2 · 2026-12-06 · brief · problem · answer
Q: What is the problem?
A: "Slow checks."
"""


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HERE / "check_doc.py"), *args],
        capture_output=True,
        text=True,
    )


def _vision_doc(log_decl: str = "docs/spec/log.md", status: str = "draft", body_extra: str = "") -> str:
    return f"""---
template: vision
template_version: "1.0"
title: Demo Vision
status: {status}
path: freeform
created: 2026-12-06
updated: 2026-12-06
log: {log_decl}
---
# Demo Vision

## Purpose
Keep work fast. [L1]
{body_extra}
## Principles
Fast feedback wins. [L1]

## Scope
CLI scripts only. [L1]

## Alignment test
Does it cut cycle time? [L1]
"""


def _research_doc(
    template: str = "research-report",
    log_decl: str = "../log.md",
    size_line: str = "Standard run. [L1]",
    findings_extra: str = "",
    status: str = "draft",
    oq_section: str = "",
) -> str:
    return f"""---
template: {template}
template_version: "1.0"
title: Tool Choice
status: {status}
path: freeform
created: 2026-12-06
updated: 2026-12-06
log: {log_decl}
---
# Tool Choice

## Decision
Pick a parser. [L1]

## Size
{size_line}

## Questions
Which parser is fastest? [L1]

## Findings
Fast parser wins. [L1]
{findings_extra}
## Choice
Option A wins. [L1]

## Gaps
None noted. [L1]
{oq_section}"""


def _brief_doc(
    status: str = "final",
    template_version: str = "1.0",
    oq_section: str = "",
    problem_line: str = "Slow checks. [L2]",
    log_decl: str = "docs/spec/log.md",
) -> str:
    return f"""---
template: brief
template_version: "{template_version}"
title: Demo Brief
status: {status}
path: freeform
created: 2026-12-06
updated: 2026-12-06
log: {log_decl}
---
# Demo Brief

## Problem
{problem_line}

## Who has it
Engineers. [L2]

## Today
Manual runs. [L2]

## Success
Fast checks. [L2]

## Out of scope
Unrelated tools. [L2]

## Risks
None noted. [L2]
{oq_section}"""


def _prd_v2_doc(status: str = "final", oq_section: str = "") -> str:
    return f"""---
template: prd
template_version: "2.0"
title: Demo PRD
status: {status}
path: freeform
created: 2026-12-06
updated: 2026-12-06
log: docs/spec/log.md
---
# Demo PRD

## Problem and users
Engineers face slow checks. [L1]

## OKRs
OKR-1 tracks check latency. [L1]

## Scope and non-goals
Only spec-builder scripts. [L1]

## Invariants
- INV-1: Never lose data. [L1]

## Shared nouns and seams
Endeavour root holds specs. [L1]

## Journeys
- UJ-1: Owner runs checker. [L1]

## Epic map
- E01: Checker repairs — Saved for this epic: none. [L1]

## Deferred decisions and risks
None noted. [L1]
{oq_section}"""


# ---------------------------------------------------------------- CHK-01: find_log

def test_find_log_root_vision_passes_and_rejects_escape(tmp_path: Path) -> None:
    (tmp_path / "docs/spec").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)
    # Also place a decoy log outside <E> to prove ../log.md is rejected even if a file exists there.
    sub = tmp_path / "endeavour"
    (sub / "docs/spec").mkdir(parents=True)
    (sub / "docs/spec/log.md").write_text(LOG)
    (tmp_path / "log.md").write_text(LOG)

    vision_ok = sub / "VISION.md"
    vision_ok.write_text(_vision_doc("docs/spec/log.md"))
    r_ok = run_cli(str(vision_ok))
    assert r_ok.returncode == 0, r_ok.stdout
    assert "prefix check: skipped" in r_ok.stdout

    vision_escape = sub / "VISION_BAD.md"
    vision_escape.write_text(_vision_doc("../log.md"))
    assert find_log(vision_escape, "../log.md") is None
    r_bad = run_cli(str(vision_escape))
    assert r_bad.returncode == 1 and "I7: log file not found" in r_bad.stdout, r_bad.stdout


def test_find_log_nested_research_relative_and_missing_retains_path(tmp_path: Path) -> None:
    (tmp_path / "docs/spec/research").mkdir(parents=True)
    doc = tmp_path / "docs/spec/research/r.md"
    doc.write_text(_research_doc(log_decl="../log.md"))

    # Missing log.md must still return exact inside-<E> path <E>/docs/spec/log.md.
    expected = (tmp_path / "docs/spec/log.md").resolve()
    assert find_log(doc, "../log.md") == expected
    r_missing = run_cli(str(doc))
    assert r_missing.returncode == 1 and str(expected) in r_missing.stdout, r_missing.stdout

    # Escape above <E> from research/ must be rejected.
    assert find_log(doc, "../../../../log.md") is None

    # Once log.md exists, check_doc.py passes without --log.
    expected.write_text(LOG)
    r_ok = run_cli(str(doc))
    assert r_ok.returncode == 0, r_ok.stdout


# ---------------------------------------------------------------- CHK-01: template alias & suggestion

def test_template_research_alias_passes_full_validation_and_unknown_suggests(tmp_path: Path) -> None:
    (tmp_path / "docs/spec/research").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)

    doc = tmp_path / "docs/spec/research/r.md"
    doc.write_text(_research_doc(template="research", log_decl="../log.md"))
    r = run_cli(str(doc))
    assert r.returncode == 0, r.stdout
    assert "template alias: 'research' -> 'research-report'" in r.stdout

    typo_doc = tmp_path / "docs/spec/research/typo.md"
    typo_doc.write_text(_research_doc(template="research-repot", log_decl="../log.md"))
    r_typo = run_cli(str(typo_doc))
    assert r_typo.returncode == 1, r_typo.stdout
    assert "S-template:" in r_typo.stdout and "did you mean 'research-report'?" in r_typo.stdout


# ---------------------------------------------------------------- CHK-01: I12 word-count advisory

@pytest.mark.parametrize(
    "size_line,word_count,expect_warn",
    [
        ("Quick run. [L1]", 380, True),       # > 1p (350w)
        ("Quick run. [L1]", 200, False),      # <= 1p (350w)
        ("Standard run. [L1]", 730, True),    # > 2p (700w)
        ("Standard run. [L1]", 500, False),   # <= 2p (700w)
        ("Deep run. [L1]", 1080, True),       # > 3p (1050w)
        ("Deep run. [L1]", 900, False),       # <= 3p (1050w)
        ("Custom scope. [L1]", 730, True),    # unknown -> default standard 2p (700w)
    ],
)
def test_i12_research_report_size_budgets(tmp_path: Path, size_line: str, word_count: int, expect_warn: bool) -> None:
    (tmp_path / "docs/spec/research").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)
    filler = " ".join(["word"] * word_count) + " [L1]\n"
    doc = tmp_path / "docs/spec/research/r.md"
    doc.write_text(_research_doc(size_line=size_line, findings_extra=filler))
    r = run_cli(str(doc))
    assert r.returncode == 0, r.stdout  # I12 is always exit 0 advisory
    assert ("I12:" in r.stdout) is expect_warn, r.stdout


def test_i12_vision_two_page_budget_advisory(tmp_path: Path) -> None:
    (tmp_path / "docs/spec").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)

    clean = tmp_path / "VISION_CLEAN.md"
    clean.write_text(_vision_doc())
    r_clean = run_cli(str(clean))
    assert r_clean.returncode == 0 and "I12:" not in r_clean.stdout, r_clean.stdout

    over = tmp_path / "VISION_OVER.md"
    over.write_text(_vision_doc(body_extra=" ".join(["word"] * 720) + " [L1]\n"))
    r_over = run_cli(str(over))
    assert r_over.returncode == 0 and "I12:" in r_over.stdout and "700 words" in r_over.stdout, r_over.stdout


# ---------------------------------------------------------------- CHK-02: U46 blocking & owner/blocks matrix

@pytest.mark.parametrize(
    "oq_line,want_code,want_substr",
    [
        ("- OQ1: Who approves the rollout? Blocks: the gate", 1, "blocking open question"),
        ("- OQ1: Who approves? (Blocks: gate)", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: this-doc", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: current", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: final", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: brief", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: ambiguous-target", 1, "blocking open question"),
        ("- OQ1: Who approves? — blocking", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: P5", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: gate-2", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: nothing", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: none", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: s04", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: architecture", 0, "OK"),
        # Opting into owner/blocks on v1.0 requires both fields:
        ("- OQ1: Who approves? — owner: ops", 1, "missing '— blocks: <target>'"),
        ("- OQ1: Who approves? — blocks: P5", 1, "missing '— owner: <role>'"),
        # Legacy v1.0 non-blocking OQ stays green:
        ("- OQ1: Who approves?", 0, "OK"),
    ],
)
def test_u46_target_matrix_on_final_brief(tmp_path: Path, oq_line: str, want_code: int, want_substr: str) -> None:
    (tmp_path / "docs/spec").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)
    doc = tmp_path / "docs/spec/brief.md"
    doc.write_text(_brief_doc(status="final", oq_section=f"\n## Open questions\n{oq_line}\n"))
    r = run_cli(str(doc))
    assert r.returncode == want_code and want_substr in r.stdout, r.stdout


def test_u46_research_alias_own_stem_blocks_final(tmp_path: Path) -> None:
    (tmp_path / "docs/spec/research").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)
    doc = tmp_path / "docs/spec/research/r.md"
    doc.write_text(
        _research_doc(
            template="research",
            status="final",
            oq_section="\n## Open questions\n- OQ1: Need extra source? — owner: lead — blocks: research-report\n",
        )
    )
    r = run_cli(str(doc))
    assert r.returncode == 1 and "blocking open question" in r.stdout, r.stdout


def test_u46_v2_final_requires_owner_and_blocks_and_oq_asks_accepts_metadata(tmp_path: Path) -> None:
    (tmp_path / "docs/spec").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)

    # v2.0 final PRD with bare OQ fails missing owner + blocks
    bad_prd = tmp_path / "docs/spec/prd_bad.md"
    bad_prd.write_text(_prd_v2_doc(status="final", oq_section="\n## Open questions\n- OQ1: Which vendor?\n"))
    r_bad = run_cli(str(bad_prd))
    assert r_bad.returncode == 1
    assert "missing '— owner: <role>'" in r_bad.stdout
    assert "missing '— blocks: <target>'" in r_bad.stdout

    # v2.0 final PRD with full U46 non-blocking OQ passes
    good_prd = tmp_path / "docs/spec/prd_good.md"
    good_prd.write_text(
        _prd_v2_doc(
            status="final",
            oq_section="\n## Open questions\n- OQ1: Which vendor? — owner: architect — blocks: P5\n",
        )
    )
    r_good = run_cli(str(good_prd))
    assert r_good.returncode == 0, r_good.stdout

    # OQ_ASKS_V2 accepts structured owner/blocks inside a statement section (e.g. ## Problem)
    body_oq = tmp_path / "docs/spec/brief_body_oq.md"
    body_oq.write_text(
        _brief_doc(
            status="final",
            problem_line="- OQ1: How many teams are affected? — owner: pm — blocks: P5",
        )
    )
    r_body = run_cli(str(body_oq))
    assert r_body.returncode == 0, r_body.stdout


def test_u46_trace_spec_requires_owner_and_blocks(tmp_path: Path) -> None:
    log_file = tmp_path / "log.md"
    log_file.write_text(LOG)

    base_spec = "# Demo\n\n## Requirements\n- R1: Keep work fast — shown by: test [L1]\n\n## Open questions\n"

    spec_good = tmp_path / "SPEC_good.md"
    spec_good.write_text(
        base_spec
        + "- OQ1: Which region first? — owner: ops — blocks: P5\n"
        + "- OQ2: closed by L1\n"
    )
    r_good = run_cli("--trace", str(spec_good), str(log_file))
    assert r_good.returncode == 0 and "R1 <- L1" in r_good.stdout, r_good.stdout

    spec_no_meta = tmp_path / "SPEC_no_meta.md"
    spec_no_meta.write_text(base_spec + "- OQ1: Which region first?\n")
    r_no_meta = run_cli("--trace", str(spec_no_meta), str(log_file))
    assert r_no_meta.returncode == 1
    assert "TR-oq:" in r_no_meta.stdout and "missing '— owner: <role>'" in r_no_meta.stdout
    assert "missing '— blocks: <target>'" in r_no_meta.stdout

    spec_no_owner = tmp_path / "SPEC_no_owner.md"
    spec_no_owner.write_text(base_spec + "- OQ1: Which region first? — blocks: P5\n")
    r_no_owner = run_cli("--trace", str(spec_no_owner), str(log_file))
    assert r_no_owner.returncode == 1 and "missing '— owner: <role>'" in r_no_owner.stdout

    spec_no_blocks = tmp_path / "SPEC_no_blocks.md"
    spec_no_blocks.write_text(base_spec + "- OQ1: Which region first? — owner: ops\n")
    r_no_blocks = run_cli("--trace", str(spec_no_blocks), str(log_file))
    assert r_no_blocks.returncode == 1 and "missing '— blocks: <target>'" in r_no_blocks.stdout


# ---------------------------------------------------------------- Rework regressions

@pytest.mark.parametrize(
    "problem_line,want_code,want_substr",
    [
        ("- oq1: Who approves? — blocking", 1, "I1/I2:"),
        ("- OQ1: Closed by L99", 1, "I1/I2:"),
        ("- OQ1: closed by l99", 1, "I1/I2:"),
        ("- OQ1: Who approves? — Owner: ops — Blocks: P5", 0, "OK"),
        ("- OQ1: Who approves? — owner: M&A — blocks: P5 — blocks: s04", 0, "OK"),
        ("- OQ1: Who approves? — blocks: P5 — owner: M&A — blocks: s04", 0, "OK"),
        ("- OQ1: Who approves? — owner: M&A — blocks: ", 1, "I1/I2:"),
    ],
)
def test_oq_asks_case_matches_validators(
    tmp_path: Path, problem_line: str, want_code: int, want_substr: str
) -> None:
    (tmp_path / "docs/spec").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)
    doc = tmp_path / "docs/spec/brief.md"
    doc.write_text(_brief_doc(status="final", problem_line=problem_line))
    r = run_cli(str(doc))
    assert r.returncode == want_code and want_substr in r.stdout, r.stdout


@pytest.mark.parametrize(
    "oq_line,want_code,want_substr",
    [
        ("- OQ1: Who approves? — owner: ops — blocks: P5 — blocks: this-doc", 1, "blocking open question"),
        ("- OQ1: Who approves? (Blocks: gate) — owner: ops — blocks: P5", 1, "blocking open question"),
        ("- OQ1: Who approves? Blocks: this-doc — owner: ops — blocks: P5", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: P5 — blocks: s04", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: main", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: everything", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: merge", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: email", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: epic-foo", 1, "blocking open question"),
        ("- OQ1: Who approves? — owner: ops — blocks: m2", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: e3", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: phase-2", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: plan-b", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: epic-2", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: milestone-2", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: build", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: ship", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: launch", 0, "OK"),
        ("- OQ1: Who approves? — owner: ops — blocks: later", 0, "OK"),
        ("- OQ1: Which of these blocks: onboarding, access, or training, needs review?", 0, "OK"),
        ("- OQ1: Which of these blocks: onboarding, access, or training, needs review? — owner: ops — blocks: P5", 0, "OK"),
        ("- OQ1: Decide rollout — blocks: this-doc", 1, "blocking open question"),
    ],
)
def test_u46_multi_blocks_and_strict_milestones(
    tmp_path: Path, oq_line: str, want_code: int, want_substr: str
) -> None:
    (tmp_path / "docs/spec").mkdir(parents=True)
    (tmp_path / "docs/spec/log.md").write_text(LOG)
    doc = tmp_path / "docs/spec/brief.md"
    doc.write_text(_brief_doc(status="final", oq_section=f"\n## Open questions\n{oq_line}\n"))
    r = run_cli(str(doc))
    assert r.returncode == want_code and want_substr in r.stdout, r.stdout


def test_find_log_root_precedence_over_sibling(tmp_path: Path) -> None:
    (tmp_path / "docs/spec").mkdir(parents=True)
    doc = tmp_path / "docs/spec/brief.md"
    doc.write_text(_brief_doc(log_decl="log.md"))
    root_log = (tmp_path / "log.md").resolve()
    sibling_log = (tmp_path / "docs/spec/log.md").resolve()

    # Sibling only -> resolves to sibling
    sibling_log.write_text(LOG)
    assert find_log(doc, "log.md") == sibling_log

    # Both root and sibling -> endeavour root takes precedence
    root_log.write_text(LOG)
    assert find_log(doc, "log.md") == root_log


def test_find_log_root_relative_with_dotdot_inside_root(tmp_path: Path) -> None:
    (tmp_path / "docs/spec/research").mkdir(parents=True)
    log_path = (tmp_path / "docs/spec/log.md").resolve()
    log_path.write_text(LOG)
    doc = tmp_path / "docs/spec/research/r.md"
    doc.write_text(_research_doc(log_decl="docs/spec/research/../log.md"))
    assert find_log(doc, "docs/spec/research/../log.md") == log_path
    assert find_log(tmp_path / "VISION.md", "docs/spec/research/../log.md") == log_path
    assert find_log(tmp_path / "VISION.md", "docs/../../log.md") is None
    assert run_cli(str(doc)).returncode == 0


def test_legacy_blocking_suffixes_and_ancestor_research_dir() -> None:
    from _check_doc_plan_a import parse_oq_meta, resolve_doc_template
    for s in ("— blocking (L3)", "— blocking.", "— blocking [L3] [ASSUMPTION]", "— blocking for the pilot"):
        assert parse_oq_meta(f"OQ1: Which DB? {s}")["legacy_blocking"] is True
    assert parse_oq_meta("OQ1: Which DB? — non-blocking")["legacy_blocking"] is False
    assert resolve_doc_template("/home/x/research/proj/SPEC.md") == "spec"
    assert resolve_doc_template("docs/spec/research/2026-12-01-parser.md") == "research-report"


def test_oq_meta_tail_ignores_question_mark_inside_metadata() -> None:
    """A '?' inside trailing metadata does not hide legacy blocking or blocks: targets."""
    from _check_doc_plan_a import parse_oq_meta

    m1 = parse_oq_meta("OQ1: Which DB? — blocking (ask ops?)")
    assert m1["legacy_blocking"] is True
    m2 = parse_oq_meta("OQ1: Which DB? — blocks: this-doc (why now?)")
    assert m2["has_blocks_field"] is True
    assert any(t.startswith("this-doc") for t in m2["blocks_targets"])
    m3 = parse_oq_meta("OQ1: Which DB — blocking (ask ops?)")
    assert m3["legacy_blocking"] is True
    # Regression guard: question text containing 'blocks:' before '?' is still NOT metadata.
    m4 = parse_oq_meta("OQ1: Which of these blocks: onboarding, access, or training, needs review?")
    assert m4["has_any_blocks"] is False
    assert m4["legacy_blocking"] is False
