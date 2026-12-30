"""Regression tests for S08 structural fixes (all 8 HIGH findings)."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from test_check_view_fidelity import _clean_layer2_html, _run_gate, _write_layer1  # noqa: E402

RENDERER = Path(__file__).resolve().parent / "render_tech_blueprint.py"


def _render_bp(spec: Path, docs: Path, out: Path) -> str:
    res = subprocess.run(
        [sys.executable, str(RENDERER), "--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral"],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    return out.read_text(encoding="utf-8")


def test_s08_f1_okr_row_without_trailing_pipe_catches_swap(tmp_path: Path) -> None:
    """Finding 1: OKR-1 row without trailing pipe still parses and catches metric-target swap."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3] |",
            "| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3]",
        ),
        encoding="utf-8",
    )
    out = tmp_path / "bp.html"
    html = _render_bp(spec, docs, out)
    assert _run_gate(spec, docs, out, 2, "html").returncode == 0

    m = re.search(r'<tr[^>]*data-spec-id="OKR-1"[^>]*>.*?</tr>', html, re.S)
    assert m is not None
    swapped = (
        m.group(0)
        .replace('data-metric-level="passable"', "__TMP__")
        .replace('data-metric-level="good"', 'data-metric-level="passable"')
        .replace("__TMP__", 'data-metric-level="good"')
    )
    bad = tmp_path / "bp_swap.html"
    bad.write_text(html[: m.start()] + swapped + html[m.end() :], encoding="utf-8")
    res = _run_gate(spec, docs, bad, 2, "html")
    assert res.returncode == 1
    assert "METRIC_TARGET_SWAP" in res.stdout


def test_s08_f2_metric_name_with_number_passes_unchanged_bands(tmp_path: Path) -> None:
    """Finding 2: Numbers in metric names ('Day 2 triage duration') do not trigger false swaps."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace("Triage duration", "Day 2 triage duration"),
        encoding="utf-8",
    )
    out = tmp_path / "bp_day2.html"
    html = _render_bp(spec, docs, out)
    res_ok = _run_gate(spec, docs, out, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    # Swapping a band under the renamed metric still fails
    bad = tmp_path / "bp_day2_swap.html"
    bad.write_text(
        html.replace('data-metric-level="good">30</span>', 'data-metric-level="good">45</span>'),
        encoding="utf-8",
    )
    res_bad = _run_gate(spec, docs, bad, 2, "html")
    assert res_bad.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_bad.stdout


def test_s08_f3_question_wording_closed_with_explicit_blocking_status(tmp_path: Path) -> None:
    """Finding 3: Prose 'closed' in question wording does not override explicit BLOCKING status."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "Which region hosts the failover replica?",
            "Which depots stay closed during the pilot?",
        ),
        encoding="utf-8",
    )
    out = tmp_path / "bp_closed_word.html"
    html = _render_bp(spec, docs, out)
    res_ok = _run_gate(spec, docs, out, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    # Dropping the OQ1 row or marking it CLOSED still fails
    dropped = tmp_path / "bp_oq_dropped.html"
    dropped.write_text(re.sub(r'<tr[^>]*data-spec-id="OQ1"[^>]*>.*?</tr>', "", html, flags=re.S), encoding="utf-8")
    res_drop = _run_gate(spec, docs, dropped, 2, "html")
    assert res_drop.returncode == 1
    assert "DROPPED_BLOCKING_OQ" in res_drop.stdout


@pytest.mark.parametrize(
    ("heading", "body"),
    [
        ("Non-goals", "- Automated billing or invoice generation [L4]"),
        ("Out of scope", "- Automated billing or invoice generation [L4]"),
        ("Scope", "### In scope\n- Real-time telemetry\n### Out of scope\n- Automated billing or invoice generation [L4]"),
    ],
)
def test_s08_f4_scope_section_variants_render_and_pass_gate(tmp_path: Path, heading: str, body: str) -> None:
    """Finding 4: Non-goals, Out of scope, and Scope headings all render and pass fidelity gate."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "## Boundaries\n- Out: Automated billing or invoice generation [L4]",
            f"## {heading}\n{body}",
        ),
        encoding="utf-8",
    )
    out = tmp_path / f"bp_{heading.lower().replace(' ', '_')}.html"
    html = _render_bp(spec, docs, out)
    assert 'data-spec-section="boundaries"' in html
    assert "Automated billing or invoice generation" in html
    res = _run_gate(spec, docs, out, 2, "html")
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.parametrize(
    ("label", "repl"),
    [
        ("numberless_dash", '<td data-metric-level="good">—</td>'),
        ("numberless_empty", '<td data-metric-level="good"></td>'),
        ("missing_cell", ""),
    ],
)
def test_s08_f5_missing_or_numberless_bound_metric_cell_fails(tmp_path: Path, label: str, repl: str) -> None:
    """Finding 5: Missing or numberless bound metric cells fail with METRIC_TARGET_SWAP."""
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / f"metric_{label}.html"
    view.write_text(_clean_layer2_html().replace('<td data-metric-level="good">30</td>', repl), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
    assert "METRIC_TARGET_SWAP" in res.stdout


@pytest.mark.parametrize(
    ("label", "old", "new"),
    [
        ("bound_gt", '<td data-metric-level="good">30</td>', '<td data-metric-level="good">&gt;30</td>'),
        ("bound_lt", '<td data-metric-level="good">30</td>', '<td data-metric-level="good">&lt;30</td>'),
        ("inline_gt", "</body>", "<p>Summary: OKR-1 good: &gt;30 minutes.</p></body>"),
    ],
)
def test_s08_f6_exact_target_to_operator_fails_bound_and_inline(tmp_path: Path, label: str, old: str, new: str) -> None:
    """Finding 6: Changing exact '30' to '>30' or '<30' fails in both bound cells and inline targets."""
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / f"op_{label}.html"
    view.write_text(_clean_layer2_html().replace(old, new), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
    assert "METRIC_TARGET_SWAP" in res.stdout


@pytest.mark.parametrize("abbrev_val", ["30 h", "30 s", "30h", "30s"])
def test_s08_f7_abbreviated_unit_change_h_and_s_fails(tmp_path: Path, abbrev_val: str) -> None:
    """Finding 7: Abbreviated 'h' and 's' unit changes on a 'minutes' metric trigger METRIC_UNIT_DRIFT."""
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / f"unit_{abbrev_val.replace(' ', '_')}.html"
    view.write_text(
        _clean_layer2_html().replace('<td data-metric-level="good">30</td>', f'<td data-metric-level="good">{abbrev_val}</td>'),
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1, f"{abbrev_val} unexpectedly passed: {res.stdout}"
    assert "METRIC_UNIT_DRIFT" in res.stdout


def test_s08_f8_blocking_oq_with_trailing_source_citation_caught_if_dropped(tmp_path: Path) -> None:
    """Finding 8: Trailing '(L8)' after '— blocking' still tracks OQ1 as blocking and catches drop."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace("— blocking", "— blocking (L8)"),
        encoding="utf-8",
    )
    out = tmp_path / "bp_cited_oq.html"
    html = _render_bp(spec, docs, out)
    res_ok = _run_gate(spec, docs, out, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    dropped = tmp_path / "bp_cited_oq_dropped.html"
    dropped.write_text(re.sub(r'<tr[^>]*data-spec-id="OQ1"[^>]*>.*?</tr>', "", html, flags=re.S), encoding="utf-8")
    res_drop = _run_gate(spec, docs, dropped, 2, "html")
    assert res_drop.returncode == 1
    assert "DROPPED_BLOCKING_OQ" in res_drop.stdout


def test_tbd_unknown_okr_baseline_permitted_but_unpermitted_tbd_rejected(tmp_path: Path) -> None:
    """Bug 1: Contract-permitted TBD baseline passes; unpermitted TBD elsewhere or on numeric baseline fails."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3] |",
            "| OKR-1 | Triage duration | minutes | TBD | 45 | 30 | 20 | [L3] |",
        ),
        encoding="utf-8",
    )
    out = tmp_path / "bp_tbd_ok.html"
    html = _render_bp(spec, docs, out)
    res_ok = _run_gate(spec, docs, out, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    # Negative (a): extra unpermitted TBD outside the permitted baseline cell must still fail
    extra_tbd = tmp_path / "bp_tbd_extra.html"
    extra_tbd.write_text(html.replace("</body>", "<p>Deployment region: TBD</p></body>"), encoding="utf-8")
    res_extra = _run_gate(spec, docs, extra_tbd, 2, "html")
    assert res_extra.returncode == 1
    assert "PLACEHOLDER" in res_extra.stdout

    # Negative (b): replacing a canonical numeric baseline (OKR-2 today=78) with TBD must fail
    bad_cell = tmp_path / "bp_tbd_numeric.html"
    bad_cell.write_text(
        html.replace('data-metric-unit="%" data-metric-level="today">78</span>', 'data-metric-unit="%" data-metric-level="today">TBD</span>'),
        encoding="utf-8",
    )
    res_bad = _run_gate(spec, docs, bad_cell, 2, "html")
    assert res_bad.returncode == 1
    assert "PLACEHOLDER" in res_bad.stdout
    assert "METRIC_TARGET_SWAP" in res_bad.stdout


def test_kpi_tile_unit_with_digits_passes_and_catches_real_swap(tmp_path: Path) -> None:
    """Bug 2: OKR units containing digits ('parts of 10', 'per 1000 requests') pass renderer+gate; swaps still fail."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8")
        .replace(
            "| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3] |",
            "| OKR-1 | First-stop part hit rate | parts of 10 | TBD | 8 | 9 | 10 | [L3] |",
        )
        .replace(
            "| OKR-2 | Alert precision | % | 78 | 90 | 96 | 99 | [L3] |",
            "| OKR-2 | Defect-free rate | per 1000 requests | 950 | 980 | 990 | 999 | [L3] |",
        ),
        encoding="utf-8",
    )
    out = tmp_path / "bp_digit_unit.html"
    html = _render_bp(spec, docs, out)
    res_ok = _run_gate(spec, docs, out, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    # Real target swap on OKR-1 (good 9 -> 8) must still fail
    swapped = tmp_path / "bp_digit_unit_swap.html"
    swapped.write_text(
        html.replace('data-metric-unit="parts of 10" data-metric-level="good">9</span>', 'data-metric-unit="parts of 10" data-metric-level="good">8</span>'),
        encoding="utf-8",
    )
    res_swap = _run_gate(spec, docs, swapped, 2, "html")
    assert res_swap.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_swap.stdout


def test_business_case_and_v2_docs_ground_figures_and_okrs(tmp_path: Path) -> None:
    """Bug 3a: docs/spec/business-case.md (and v2 canonical docs) ground figures and OKR tables."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "business-case.md").write_text(
        """# Business Case

## Financial summary
Expected annual savings of €3.2M across 14 depots. [L9]

## OKRs
| ID | Metric | Unit | Today | Passable | Good | Excellent | Source |
|---|---|---|---|---|---|---|---|
| OKR-3 | Payback period | months | 24 | 18 | 12 | 9 | [L9] |
""",
        encoding="utf-8",
    )
    (docs / "EXPERIENCE.md").write_text("# Experience\nTarget flow completes in 3 taps. [L10]\n", encoding="utf-8")
    (docs / "experiment-pilot.md").write_text("# Pilot Experiment\nSample size is 250 tickets. [L11]\n", encoding="utf-8")

    view = tmp_path / "exec_view.md"
    view.write_text(
        "Protect $542M throughput. Annual savings €3.2M across 14 depots with 250 tickets in 3 taps.\n"
        "OKR-3 payback: good 12 months (today 24 months).\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n",
        encoding="utf-8",
    )
    res_ok = _run_gate(spec, docs, view, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    # Swapping OKR-3 good target (12 -> 18) must be caught via business-case.md OKR parsing
    bad_view = tmp_path / "exec_view_swap.md"
    bad_view.write_text(view.read_text(encoding="utf-8").replace("good 12 months", "good 18 months"), encoding="utf-8")
    res_bad = _run_gate(spec, docs, bad_view, 3, "text")
    assert res_bad.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_bad.stdout


def test_superseded_log_entry_figure_rejected_as_number_drift(tmp_path: Path) -> None:
    """Bug 3b: A figure present ONLY in a superseded log.md entry is caught as NUMBER_DRIFT."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "log.md").write_text(
        """# Log — Telemetry Grid

## L1 · 2026-12-03 · business-case · cost · answer
Q: What is the estimated migration budget?
A: "777777 EUR for Phase 1."

## L2 · 2026-12-04 · business-case · cost · correct
Supersedes: L1
Q: What is the revised migration budget?
A: "500 EUR for Phase 1."
""",
        encoding="utf-8",
    )
    base_view = (
        "Protect $542M throughput. Migration budget is {budget}.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n"
    )
    good_view = tmp_path / "log_active.md"
    good_view.write_text(base_view.format(budget="500 EUR"), encoding="utf-8")
    res_ok = _run_gate(spec, docs, good_view, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    stale_view = tmp_path / "log_superseded.md"
    stale_view.write_text(base_view.format(budget="777777 EUR"), encoding="utf-8")
    res_bad = _run_gate(spec, docs, stale_view, 3, "text")
    assert res_bad.returncode == 1
    assert "NUMBER_DRIFT" in res_bad.stdout


_U33_BASE_VIEW = (
    "Protect $542M throughput.\n"
    "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
    "Out of scope: Automated billing or invoice generation.\n"
    "OQ1: Which region hosts the failover replica? (blocking)\n"
)


def test_u33_inline_okr_compound_modifier_passes_but_target_bound_compound_fails(tmp_path: Path) -> None:
    """U33(a): '100-page document' on an OKR line passes, while 'OKR-1 good: the 45-minute target' fails."""
    spec, docs = _write_layer1(tmp_path)
    ok_view = tmp_path / "okr_compound_ok.md"
    ok_view.write_text(
        _U33_BASE_VIEW + "OKR-1 tracks triage on a 100-page document with good target 30 minutes.\n",
        encoding="utf-8",
    )
    res_ok = _run_gate(spec, docs, ok_view, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    swap_view = tmp_path / "okr_compound_swap.md"
    swap_view.write_text(
        _U33_BASE_VIEW + "OKR-1 good: the 45-minute target.\n",
        encoding="utf-8",
    )
    res_swap = _run_gate(spec, docs, swap_view, 3, "text")
    assert res_swap.returncode == 1, res_swap.stdout
    assert "METRIC_TARGET_SWAP" in res_swap.stdout


def test_u33_percent_unit_phrase_equivalence_and_real_unit_drift(tmp_path: Path) -> None:
    """U33(b): '98%' matches '% of checked items', while real unit drift ('98 ms' / '98 pp') fails."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-2 | Alert precision | % | 78 | 90 | 96 | 99 | [L3] |",
            "| OKR-2 | Citation accuracy | % of checked items | 85 | 95 | 98 | 99 | [L3] |",
        ),
        encoding="utf-8",
    )
    ok_html = (
        _clean_layer2_html()
        .replace('<td data-metric-level="today">78%</td>', '<td data-metric-level="today">85%</td>')
        .replace('<td data-metric-level="passable">90%</td>', '<td data-metric-level="passable">95%</td>')
        .replace('<td data-metric-level="good">96%</td>', '<td data-metric-level="good">98%</td>')
    )
    ok_view = tmp_path / "pct_ok.html"
    ok_view.write_text(ok_html, encoding="utf-8")
    res_ok = _run_gate(spec, docs, ok_view, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    for bad_val in ("98 ms", "98 pp"):
        bad_view = tmp_path / f"pct_drift_{bad_val.replace(' ', '_')}.html"
        bad_view.write_text(
            ok_html.replace('<td data-metric-level="good">98%</td>', f'<td data-metric-level="good">{bad_val}</td>'),
            encoding="utf-8",
        )
        res_bad = _run_gate(spec, docs, bad_view, 2, "html")
        assert res_bad.returncode == 1, f"{bad_val} unexpectedly passed"
        assert "METRIC_UNIT_DRIFT" in res_bad.stdout


def test_u33_nothing_negation_passes_without_poisoning_pos_must_invariant(tmp_path: Path) -> None:
    """U33(c): 'nothing' satisfies SOFT_NEG_RE on non-goals, does not poison POS_MUST, and real flips fail."""
    spec, docs = _write_layer1(tmp_path)
    ok_view = tmp_path / "nothing_ok.md"
    ok_view.write_text(
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Nothing for automated billing or invoice generation is built.\n"
        "INV-2: Every alert must carry a signed source timestamp; nothing else is required.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n",
        encoding="utf-8",
    )
    res_ok = _run_gate(spec, docs, ok_view, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    flip_view = tmp_path / "flip_bad.md"
    flip_view.write_text(
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Automated billing or invoice generation is included in Phase 1.\n"
        "INV-2: Alerts must not carry a signed source timestamp.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n",
        encoding="utf-8",
    )
    res_flip = _run_gate(spec, docs, flip_view, 3, "text")
    assert res_flip.returncode == 1
    assert res_flip.stdout.count("POLARITY_FLIP") >= 2


def test_u33_copyright_footer_ignored_while_real_figure_on_same_line_fails(tmp_path: Path) -> None:
    """U33(d): '©2026' copyright footer passes, but ungrounded figures beside it still fail NUMBER_DRIFT."""
    spec, docs = _write_layer1(tmp_path)
    ok_view = tmp_path / "footer_ok.md"
    ok_view.write_text(_U33_BASE_VIEW + "\n©2026 Telemetry Grid Corp — All rights reserved.\n", encoding="utf-8")
    res_ok = _run_gate(spec, docs, ok_view, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    bad_view = tmp_path / "footer_bad.md"
    bad_view.write_text(_U33_BASE_VIEW + "\n©2026 — Protect $999M throughput.\n", encoding="utf-8")
    res_bad = _run_gate(spec, docs, bad_view, 3, "text")
    assert res_bad.returncode == 1
    assert "NUMBER_DRIFT" in res_bad.stdout


def test_u33_pdf_text_joins_wrapped_lines_only_under_pdf_text_format(tmp_path: Path) -> None:
    """U33(e): Identical wrapped PDF bytes pass --format pdf-text and fail --format text."""
    spec, docs = _write_layer1(tmp_path)
    wrapped = tmp_path / "wrapped_pdf.txt"
    wrapped.write_text(
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner:\n"
        "VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated bill-\n"
        "ing or invoice generation.\n"
        "OQ1: Which region hosts the\n"
        "failover replica? (blocking)\n",
        encoding="utf-8",
    )
    res_pdf = _run_gate(spec, docs, wrapped, 3, "pdf-text")
    assert res_pdf.returncode == 0, res_pdf.stdout + res_pdf.stderr

    res_txt = _run_gate(spec, docs, wrapped, 3, "text")
    assert res_txt.returncode == 1
    assert "CHANGED_ASK" in res_txt.stdout


def test_u33_owner_waivers_valid_and_rejected_bypass_classes(tmp_path: Path) -> None:
    """U33(f): Active affirmative owner waivers pass; invalid/denied/superseded/#2/skill/import/unrelated fail."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "log.md").write_text(
        """# Log — Telemetry Grid

## L1 · 2026-12-03 · views · rounding · accept
P: "Waive rounded plant throughput figure in the executive view."
Click: answer q1 accept #1: Rounding waiver
A: "[click]"

## L2 · 2026-12-04 · views · rounding · accept
P: "Do not waive rounded plant throughput figure."
Click: answer q1 accept #2: Rounding waiver
A: "[click]"

## L3 · 2026-12-04 · views · rounding · answer
Q: Can we waive rounded plant throughput in the executive view?
A: "Yes, approved to waive rounded plant throughput figure."

## L4 · 2026-12-04 · views · rounding · correct
Supersedes: L3
Q: Revised rounding decision for plant throughput?
A: "No, keep exact plant throughput figures."

## L5 · 2026-12-05 · views · rounding · answer
Q: Can we waive rounded plant throughput?
A: "No, do not waive plant throughput."

## L6 · 2026-12-05 · views · rounding · idea
By: skill
A: "Waive rounded plant throughput figure."

## L7 · 2026-12-05 · views · rounding · import
From: old-deck.pptx
A: "Waive rounded plant throughput figure."

## L8 · 2026-12-05 · views · branding · answer
Q: Can we waive the logo colour?
A: "Yes, approved to waive the logo colour."

## L9 · 2026-12-05 · views · rounding · answer
Q: Can the executive summary round plant throughput to the nearest ten million?
A: "Yes, approved to waive rounded plant throughput figure in the executive view."
""",
        encoding="utf-8",
    )
    ok_md = tmp_path / "waive_ok.md"
    ok_md.write_text(
        "Protect ~$540M plant throughput. [waive: L9]\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n",
        encoding="utf-8",
    )
    res_ok = _run_gate(spec, docs, ok_md, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    ok_html = tmp_path / "waive_ok.html"
    ok_html.write_text(
        _clean_layer2_html().replace(
            "</body>",
            '<p data-waive-log="L9">Protect ~$540M plant throughput.</p></body>',
        ),
        encoding="utf-8",
    )
    res_html = _run_gate(spec, docs, ok_html, 2, "html")
    assert res_html.returncode == 0, res_html.stdout + res_html.stderr

    for bad_id in ("L999", "L1", "L3", "L5", "L6", "L7", "L8"):
        bad_md = tmp_path / f"waive_bad_{bad_id}.md"
        bad_md.write_text(
            f"Protect ~$540M plant throughput. [waive: {bad_id}]\n"
            "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
            "Out of scope: Automated billing or invoice generation.\n"
            "OQ1: Which region hosts the failover replica? (blocking)\n",
            encoding="utf-8",
        )
        res_bad = _run_gate(spec, docs, bad_md, 3, "text")
        assert res_bad.returncode == 1, f"{bad_id} unexpectedly passed"
        assert "INVALID_WAIVER" in res_bad.stdout, f"{bad_id}: {res_bad.stdout}"


@pytest.mark.parametrize("target", ["current", "this-doc"])
def test_u33_u46_blocking_oq_targets_enforced_and_downgrade_rejected(tmp_path: Path, target: str) -> None:
    """U33(g): U46 blocks: current/this-doc are blocking; downgrading to non-blocking targets fails."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "- OQ1: Which region hosts the failover replica? — blocking",
            f"- OQ1: Which region hosts the failover replica? — owner: Ops Lead — blocks: {target}",
        ),
        encoding="utf-8",
    )
    ok_view = tmp_path / f"oq_{target}_ok.md"
    ok_view.write_text(
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        f"OQ1: Which region hosts the failover replica? — blocks: {target}\n",
        encoding="utf-8",
    )
    res_ok = _run_gate(spec, docs, ok_view, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    for downgrade in ("nothing", "none", "later", "gate-2", "P5"):
        bad_view = tmp_path / f"oq_{target}_down_{downgrade}.md"
        bad_view.write_text(
            ok_view.read_text(encoding="utf-8").replace(f"blocks: {target}", f"blocks: {downgrade}"),
            encoding="utf-8",
        )
        res_bad = _run_gate(spec, docs, bad_view, 3, "text")
        assert res_bad.returncode == 1, f"{target}->{downgrade} unexpectedly passed"
        assert "DROPPED_BLOCKING_OQ" in res_bad.stdout


@pytest.mark.parametrize("target", ["none", "nothing"])
def test_u33_u46_non_blocking_oq_targets_not_required_in_view(tmp_path: Path, target: str) -> None:
    """U33(g): U46 blocks: none/nothing in Layer 1 are non-blocking and do not fail when omitted."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "- OQ1: Which region hosts the failover replica? — blocking",
            f"- OQ1: Which region hosts the failover replica? — owner: Ops Lead — blocks: {target}",
        ),
        encoding="utf-8",
    )
    view = tmp_path / f"oq_nonblock_{target}.md"
    view.write_text(
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n",
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, view, 3, "text")
    assert res.returncode == 0, res.stdout + res.stderr


