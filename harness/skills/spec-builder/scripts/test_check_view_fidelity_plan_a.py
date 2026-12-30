"""Regression tests for Plan A s04 rework (all 11 cross-family review findings)."""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from test_check_view_fidelity import _clean_layer2_html, _run_gate, _write_layer1  # noqa: E402

_U33_BASE_VIEW = (
    "Protect $542M throughput.\n"
    "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
    "Out of scope: Automated billing or invoice generation.\n"
    "OQ1: Which region hosts the failover replica? (blocking)\n"
)


def test_rework_f1_f2_f3_f4_waiver_denial_scope_case_and_reaccept(tmp_path: Path) -> None:
    """Findings 1-4: 'not authorized', Q-vs-A scope isolation, lowercase by/supersedes, and re-accept #2 + Supersedes."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "log.md").write_text(
        """# Log — Telemetry Grid

## L1 · 2026-12-03 · views · rounding · accept
P: "Do not waive rounded plant throughput figure."
Click: answer q1 accept #1: Rounding waiver
A: "[click]"

## L2 · 2026-12-04 · views · rounding · accept
supersedes: L1
P: "Waive rounded plant throughput figure in the executive view."
Click: answer q1 accept #2: Rounding waiver
A: "[click]"

## L3 · 2026-12-05 · views · rounding · answer
Q: Can we round plant throughput?
A: "Not authorized to waive rounded plant throughput."

## L4 · 2026-12-05 · views · rounding · answer
Q: Can we round plant throughput?
A: "Yes, authorized to waive rounded plant throughput."

## L5 · 2026-12-05 · views · branding · answer
Q: Can we waive the logo colour and round plant throughput?
A: "Yes, approved to waive the logo colour; explicitly require exact plant throughput."

## L6 · 2026-12-05 · views · branding · answer
Q: Can we waive the logo colour and round plant throughput?
A: "Yes, approved to waive the logo colour."

## L7 · 2026-12-05 · views · rounding · answer
by: skill
Q: Can we waive rounded plant throughput?
A: "Yes, approved to waive rounded plant throughput."
""",
        encoding="utf-8",
    )
    tpl = (
        "Protect ~$540M plant throughput. [waive: {wid}]\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n"
    )
    for good_id in ("L2", "L4"):
        v = tmp_path / f"waive_good_{good_id}.md"
        v.write_text(tpl.format(wid=good_id), encoding="utf-8")
        res = _run_gate(spec, docs, v, 3, "text")
        assert res.returncode == 0, f"{good_id}: {res.stdout + res.stderr}"

    for bad_id in ("L1", "L3", "L5", "L6", "L7"):
        v = tmp_path / f"waive_bad_{bad_id}.md"
        v.write_text(tpl.format(wid=bad_id), encoding="utf-8")
        res = _run_gate(spec, docs, v, 3, "text")
        assert res.returncode == 1, f"{bad_id} unexpectedly passed: {res.stdout}"
        assert "INVALID_WAIVER" in res.stdout, f"{bad_id}: {res.stdout}"


def test_rework_f5_f6_oq_citations_qualifiers_and_pdf_gate_wrap(tmp_path: Path) -> None:
    """Findings 5-6: Citations/qualifiers after non-blocking targets and PDF-wrapped 'gate-\\n2' both fail."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "- OQ1: Which region hosts the failover replica? — blocking",
            "- OQ1: Which region hosts the failover replica? — owner: Ops Lead — blocks: current",
        ),
        encoding="utf-8",
    )
    base = (
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
    )
    ok_v = tmp_path / "oq_cited_current.md"
    ok_v.write_text(base + "OQ1: Which region hosts the failover replica? — blocks: current (L1)\n", encoding="utf-8")
    assert _run_gate(spec, docs, ok_v, 3, "text").returncode == 0

    for bad_target in ("none (L1)", "none (tracked separately)", "nothing, tracked separately"):
        v = tmp_path / f"oq_bad_{bad_target[:6].strip()}.md"
        v.write_text(base + f"OQ1: Which region hosts the failover replica? — blocks: {bad_target}\n", encoding="utf-8")
        res = _run_gate(spec, docs, v, 3, "text")
        assert res.returncode == 1, f"{bad_target} unexpectedly passed"
        assert "DROPPED_BLOCKING_OQ" in res.stdout

    pdf_bad = tmp_path / "oq_pdf_wrap.txt"
    pdf_bad.write_text(base + "OQ1: Which region hosts the failover replica? — blocks: gate-\n2\n", encoding="utf-8")
    res_pdf = _run_gate(spec, docs, pdf_bad, 3, "pdf-text")
    assert res_pdf.returncode == 1, res_pdf.stdout
    assert "DROPPED_BLOCKING_OQ" in res_pdf.stdout


def test_rework_f7_spelled_percentage_points_rejected_as_unit_drift(tmp_path: Path) -> None:
    """Finding 7: '98 percentage points' and '98 percent points' fail METRIC_UNIT_DRIFT vs '% of checked items'."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-2 | Alert precision | % | 78 | 90 | 96 | 99 | [L3] |",
            "| OKR-2 | Citation accuracy | % of checked items | 85 | 95 | 98 | 99 | [L3] |",
        ),
        encoding="utf-8",
    )
    base_html = (
        _clean_layer2_html()
        .replace('<td data-metric-level="today">78%</td>', '<td data-metric-level="today">85%</td>')
        .replace('<td data-metric-level="passable">90%</td>', '<td data-metric-level="passable">95%</td>')
        .replace('<td data-metric-level="good">96%</td>', '<td data-metric-level="good">98 percent</td>')
    )
    ok_v = tmp_path / "pct_word_ok.html"
    ok_v.write_text(base_html, encoding="utf-8")
    assert _run_gate(spec, docs, ok_v, 2, "html").returncode == 0

    for bad_unit in ("98 percentage points", "98 percent points"):
        bad_v = tmp_path / f"pp_{bad_unit.replace(' ', '_')}.html"
        bad_v.write_text(base_html.replace("98 percent", bad_unit), encoding="utf-8")
        res = _run_gate(spec, docs, bad_v, 2, "html")
        assert res.returncode == 1, f"{bad_unit} unexpectedly passed"
        assert "METRIC_UNIT_DRIFT" in res.stdout


def test_rework_f8_unrelated_negation_does_not_hide_scope_reversal(tmp_path: Path) -> None:
    """Finding 8: Unrelated 'nothing'/'no' does not mask an unnegated scope inclusion reversal."""
    spec, docs = _write_layer1(tmp_path)
    base = (
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n"
    )
    ok_v = tmp_path / "ng_ok.md"
    ok_v.write_text(base + "Nothing for automated billing or invoice generation is built.\n", encoding="utf-8")
    assert _run_gate(spec, docs, ok_v, 3, "text").returncode == 0

    for bad_line in (
        "Automated billing or invoice generation is included with nothing extra to configure.",
        "Automated billing or invoice generation is included with no extra setup.",
        "Nothing prevents automated billing or invoice generation from being included.",
    ):
        v = tmp_path / f"ng_bad_{abs(hash(bad_line)) % 10000}.md"
        v.write_text(base + bad_line + "\n", encoding="utf-8")
        res = _run_gate(spec, docs, v, 3, "text")
        assert res.returncode == 1, f"Unexpectedly passed: {bad_line}"
        assert "POLARITY_FLIP" in res.stdout


def test_rework_f9_f10_f11_compounds_copyright_and_inline_html_waiver(tmp_path: Path) -> None:
    """Findings 9-11: Hyphenated quantities, copyright range tightening, and inline HTML tags in waived spans."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3] |",
            "| OKR-1 | Triage duration | minutes | 120 | 60 | 30 | 20 | [L3] |",
        ),
        encoding="utf-8",
    )
    for snippet in ("999-user rollout.", "For OKR-1 we commit to a 45-minute turnaround."):
        v = tmp_path / f"comp_{abs(hash(snippet)) % 10000}.md"
        v.write_text(_U33_BASE_VIEW + snippet + "\n", encoding="utf-8")
        res = _run_gate(spec, docs, v, 3, "text")
        assert res.returncode == 1, f"Unexpectedly passed: {snippet}"
        assert "NUMBER_DRIFT" in res.stdout or "METRIC_TARGET_SWAP" in res.stdout

    ok_copy = tmp_path / "copy_range_ok.md"
    ok_copy.write_text(_U33_BASE_VIEW + "Copyright 2024-2026 Telemetry Grid Corp.\n", encoding="utf-8")
    assert _run_gate(spec, docs, ok_copy, 3, "text").returncode == 0

    bad_copy = tmp_path / "copy_adj_bad.md"
    bad_copy.write_text(_U33_BASE_VIEW + "©2026 — 1200 users enrolled.\n", encoding="utf-8")
    res_copy = _run_gate(spec, docs, bad_copy, 3, "text")
    assert res_copy.returncode == 1, res_copy.stdout
    assert "NUMBER_DRIFT" in res_copy.stdout

    (docs / "log.md").write_text(
        """# Log — Telemetry Grid

## L9 · 2026-12-05 · views · rounding · answer
Q: Can the executive summary round plant throughput?
A: "Yes, approved to waive rounded plant throughput figure in the executive view."

## L5 · 2026-12-05 · views · rounding · answer
Q: Can we waive plant throughput?
A: "Not authorized to waive plant throughput."
""",
        encoding="utf-8",
    )
    ok_inline = tmp_path / "waive_inline_ok.html"
    ok_inline.write_text(
        _clean_layer2_html()
        .replace('<td data-metric-level="passable">45</td>', '<td data-metric-level="passable">60</td>')
        .replace("</body>", '<p data-waive-log="L9">Protect ~<strong>$540M</strong> plant throughput.</p></body>'),
        encoding="utf-8",
    )
    res_in_ok = _run_gate(spec, docs, ok_inline, 2, "html")
    assert res_in_ok.returncode == 0, res_in_ok.stdout + res_in_ok.stderr

    bad_inline = tmp_path / "waive_inline_bad.html"
    bad_inline.write_text(
        ok_inline.read_text(encoding="utf-8").replace('data-waive-log="L9"', 'data-waive-log="L5"'),
        encoding="utf-8",
    )
    res_in_bad = _run_gate(spec, docs, bad_inline, 2, "html")
    assert res_in_bad.returncode == 1
    assert "INVALID_WAIVER" in res_in_bad.stdout


def test_rework2_html_waiver_does_not_erase_unwaived_copy(tmp_path: Path) -> None:
    """Rework 2 (1): Positional HTML waiver skips only the waived element, never an unwaived duplicate."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "log.md").write_text(
        """# Log — Telemetry Grid

## L9 · 2026-12-05 · views · rounding · answer
Q: Can the executive summary round plant throughput?
A: "Yes, approved to waive rounded plant throughput figure in the executive view."
""",
        encoding="utf-8",
    )
    waived_only = tmp_path / "html_waived_only.html"
    waived_only.write_text(
        _clean_layer2_html().replace(
            "</body>",
            '<div data-spec-id="EXEC-1"><p data-waive-log="L9">Protect ~<strong>$540M</strong> plant throughput.</p></div></body>',
        ),
        encoding="utf-8",
    )
    res_ok = _run_gate(spec, docs, waived_only, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    unwaived_before = tmp_path / "html_unwaived_before.html"
    unwaived_before.write_text(
        _clean_layer2_html().replace(
            "</body>",
            '<p>Protect ~$540M plant throughput.</p>'
            '<p data-waive-log="L9">Protect ~<strong>$540M</strong> plant throughput.</p></body>',
        ),
        encoding="utf-8",
    )
    res_bad = _run_gate(spec, docs, unwaived_before, 2, "html")
    assert res_bad.returncode == 1, res_bad.stdout
    assert "NUMBER_DRIFT" in res_bad.stdout


def test_rework2_stale_correction_cannot_preserve_revoked_waiver(tmp_path: Path) -> None:
    """Rework 2 (2): A correction citing already-superseded L1 cannot overwrite card_latest and leave L2 active."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "log.md").write_text(
        """# Log — Telemetry Grid

## L1 · 2026-12-03 · views · rounding · accept
P: "Waive rounded plant throughput figure."
Click: answer q1 accept #1: Rounding waiver
A: "[click]"

## L2 · 2026-12-04 · views · rounding · accept
P: "Waive rounded plant throughput figure in the executive view."
Click: answer q1 accept #2: Rounding waiver
A: "[click]"

## L3 · 2026-12-05 · views · rounding · correct
Supersedes: L1
A: "Note on L1 wording."

## L4 · 2026-12-06 · views · rounding · accept
P: "Do not waive plant throughput."
Click: answer q1 accept #3: Revoke rounding waiver
A: "[click]"
""",
        encoding="utf-8",
    )
    v = tmp_path / "stale_corr.md"
    v.write_text(
        "Protect ~$540M plant throughput. [waive: L2]\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n",
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, v, 3, "text")
    assert res.returncode == 1, res.stdout
    assert "INVALID_WAIVER" in res.stdout
    assert "superseded by L4" in res.stdout


def test_rework2_limited_waiver_withheld_and_multiclaim_suppression(tmp_path: Path) -> None:
    """Rework 2 (3): Limited waiver approves logo without approving throughput; withheld & multi-claim fail."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "log.md").write_text(
        """# Log — Telemetry Grid

## L10 · 2026-12-05 · views · branding · answer
Q: Can we waive the logo colour and round plant throughput?
A: "Approve logo waiver; keep plant throughput exact."

## L11 · 2026-12-05 · views · rounding · answer
Q: Can we waive rounded plant throughput?
A: "Withhold approval for rounding plant throughput."

## L12 · 2026-12-05 · views · branding · answer
Q: Can we waive the logo colour?
A: "Yes, approved to waive the logo colour."
""",
        encoding="utf-8",
    )
    ok_logo = tmp_path / "waive_limited_logo_ok.md"
    ok_logo.write_text(_U33_BASE_VIEW + "Logo colour uses 99% coral tint. [waive: L10]\n", encoding="utf-8")
    res_ok = _run_gate(spec, docs, ok_logo, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    bad_tp = tmp_path / "waive_limited_tp_bad.md"
    bad_tp.write_text(
        "Protect ~$540M plant throughput. [waive: L10]\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n",
        encoding="utf-8",
    )
    assert _run_gate(spec, docs, bad_tp, 3, "text").returncode == 1

    bad_withheld = tmp_path / "waive_withheld_bad.md"
    bad_withheld.write_text(bad_tp.read_text(encoding="utf-8").replace("L10", "L11"), encoding="utf-8")
    res_w = _run_gate(spec, docs, bad_withheld, 3, "text")
    assert res_w.returncode == 1 and "INVALID_WAIVER" in res_w.stdout

    bad_smuggle = tmp_path / "waive_smuggle_bad.md"
    bad_smuggle.write_text(
        _U33_BASE_VIEW + "Logo colour updated; protect ~$540M plant throughput. [waive: L12]\n",
        encoding="utf-8",
    )
    res_s = _run_gate(spec, docs, bad_smuggle, 3, "text")
    assert res_s.returncode == 1 and "INVALID_WAIVER" in res_s.stdout


def test_rework2_source_oq_lowercase_empty_blocks_and_colon_pipe_qualifiers(tmp_path: Path) -> None:
    """Rework 2 (4): Lowercase 'oq1', empty 'blocks:', and 'blocks: none: tracked' / 'none | tracked'."""
    spec, docs = _write_layer1(tmp_path)
    base_no_oq = (
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
    )
    orig_spec = spec.read_text(encoding="utf-8")

    # Lowercase oq1 in source
    spec.write_text(orig_spec.replace("- OQ1:", "- oq1:"), encoding="utf-8")
    v_missing = tmp_path / "oq_missing.md"
    v_missing.write_text(base_no_oq, encoding="utf-8")
    res_lc = _run_gate(spec, docs, v_missing, 3, "text")
    assert res_lc.returncode == 1 and "DROPPED_BLOCKING_OQ" in res_lc.stdout

    # Empty blocks: in source (fail-closed -> blocking)
    spec.write_text(orig_spec.replace("— blocking", "— blocks:"), encoding="utf-8")
    res_empty = _run_gate(spec, docs, v_missing, 3, "text")
    assert res_empty.returncode == 1 and "DROPPED_BLOCKING_OQ" in res_empty.stdout

    # Colon and pipe qualifiers in view
    spec.write_text(orig_spec.replace("— blocking", "— blocks: current"), encoding="utf-8")
    for bad_q in ("none: tracked", "none | tracked"):
        v_q = tmp_path / f"oq_qual_{abs(hash(bad_q)) % 10000}.md"
        v_q.write_text(
            base_no_oq + f"OQ1: Which region hosts the failover replica? — blocks: {bad_q}\n",
            encoding="utf-8",
        )
        res_q = _run_gate(spec, docs, v_q, 3, "text")
        assert res_q.returncode == 1 and "DROPPED_BLOCKING_OQ" in res_q.stdout


def test_rework2_pp_mixed_case_pdf_gate_copyright_and_adverb_polarity(tmp_path: Path) -> None:
    """Rework 2 (5-6): Mixed-case percentage points, PDF lowercase gate wrap & heading, copyright count, adverb scope."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-2 | Alert precision | % | 78 | 90 | 96 | 99 | [L3] |",
            "| OKR-2 | Citation accuracy | % of checked items | 85 | 95 | 98 | 99 | [L3] |",
        ),
        encoding="utf-8",
    )
    base_html = (
        _clean_layer2_html()
        .replace('<td data-metric-level="today">78%</td>', '<td data-metric-level="today">85%</td>')
        .replace('<td data-metric-level="passable">90%</td>', '<td data-metric-level="passable">95%</td>')
        .replace('<td data-metric-level="good">96%</td>', '<td data-metric-level="good">98 percent</td>')
    )
    for bad_pp in ("98 percent Points", "98 Percentage Points"):
        v = tmp_path / f"pp_case_{abs(hash(bad_pp)) % 10000}.html"
        v.write_text(base_html.replace("98 percent", bad_pp), encoding="utf-8")
        res = _run_gate(spec, docs, v, 2, "html")
        assert res.returncode == 1 and "METRIC_UNIT_DRIFT" in res.stdout, f"{bad_pp}: {res.stdout}"

    # PDF wrap: lowercase gate name & next heading after completed blocks: target
    base_no_oq = (
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
    )
    for pdf_tail in (
        "OQ1: Which region hosts the failover replica? — blocks: gate-\nbeta\n",
        "OQ1: Which region hosts the failover replica? — blocks: gate-2\nSummary\n",
    ):
        v_pdf = tmp_path / f"pdf_wrap_{abs(hash(pdf_tail)) % 10000}.txt"
        v_pdf.write_text(base_no_oq + pdf_tail, encoding="utf-8")
        res_pdf = _run_gate(spec, docs, v_pdf, 3, "pdf-text")
        assert res_pdf.returncode == 1 and "DROPPED_BLOCKING_OQ" in res_pdf.stdout, pdf_tail

    # Copyright range: unspaced en dash + 4-digit count not consumed
    for bad_copy in ("©2026–2000 users enrolled.\n", "©2024–2050 users enrolled.\n"):
        v_c = tmp_path / f"copy_{abs(hash(bad_copy)) % 10000}.md"
        v_c.write_text(_U33_BASE_VIEW + bad_copy, encoding="utf-8")
        res_c = _run_gate(spec, docs, v_c, 3, "text")
        assert res_c.returncode == 1 and "NUMBER_DRIFT" in res_c.stdout, bad_copy

    # Non-goal polarity with intervening adverb
    base_no_ng = (
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n"
    )
    v_adv_bad = tmp_path / "ng_adv_bad.md"
    v_adv_bad.write_text(
        base_no_ng + "Automated billing or invoice generation is now included and requires no setup.\n",
        encoding="utf-8",
    )
    res_adv = _run_gate(spec, docs, v_adv_bad, 3, "text")
    assert res_adv.returncode == 1 and "POLARITY_FLIP" in res_adv.stdout

    v_adv_ok = tmp_path / "ng_adv_ok.md"
    v_adv_ok.write_text(
        base_no_ng + "Automated billing or invoice generation is not currently included.\n",
        encoding="utf-8",
    )
    assert _run_gate(spec, docs, v_adv_ok, 3, "text").returncode == 0


def test_high_bug1_waiver_negation_denials(tmp_path: Path) -> None:
    """Bug 1: Any negation in a waiver clause denies approval; valid split-clause waivers still pass."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "log.md").write_text(
        """# Log — Telemetry Grid

## L21 · 2026-12-06 · views · rounding · answer
Q: Can we waive plant throughput?
A: "We should not waive plant throughput."

## L22 · 2026-12-06 · views · rounding · answer
Q: Can we waive plant throughput?
A: "I would not approve rounding plant throughput."

## L23 · 2026-12-06 · views · rounding · answer
Q: Can we waive plant throughput?
A: "I do not want to waive plant throughput."

## L24 · 2026-12-06 · views · rounding · answer
Q: Can we waive plant throughput?
A: "Not going to approve plant throughput rounding."

## L25 · 2026-12-06 · views · branding · answer
Q: Can we waive the logo colour and round plant throughput?
A: "Approve logo waiver; keep plant throughput exact."
""",
        encoding="utf-8",
    )
    tpl = (
        "Protect ~$540M plant throughput. [waive: {wid}]\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n"
    )
    for bad_id in ("L21", "L22", "L23", "L24", "L25"):
        v = tmp_path / f"neg_waive_{bad_id}.md"
        v.write_text(tpl.format(wid=bad_id), encoding="utf-8")
        res = _run_gate(spec, docs, v, 3, "text")
        assert res.returncode == 1, f"{bad_id} unexpectedly passed: {res.stdout}"
        assert "INVALID_WAIVER" in res.stdout, f"{bad_id}: {res.stdout}"

    ok_logo = tmp_path / "neg_waive_logo_ok.md"
    ok_logo.write_text(_U33_BASE_VIEW + "Logo uses 99% coral tint. [waive: L25]\n", encoding="utf-8")
    assert _run_gate(spec, docs, ok_logo, 3, "text").returncode == 0


def test_high_bug2_hyphenated_counts_trigger_number_drift(tmp_path: Path) -> None:
    """Bug 2: Invented hyphenated counts fail NUMBER_DRIFT; allowlisted prose modifiers like 100-page pass."""
    spec, docs = _write_layer1(tmp_path)
    for bad_phrase in (
        "We serve a 7000-person workforce.",
        "Planned 450-store rollout.",
        "Expanding across a 12-country footprint.",
    ):
        v = tmp_path / f"hyp_{abs(hash(bad_phrase)) % 10000}.md"
        v.write_text(_U33_BASE_VIEW + bad_phrase + "\n", encoding="utf-8")
        res = _run_gate(spec, docs, v, 3, "text")
        assert res.returncode == 1, f"Unexpectedly passed: {bad_phrase}"
        assert "NUMBER_DRIFT" in res.stdout, f"{bad_phrase}: {res.stdout}"

    ok_v = tmp_path / "hyp_prose_ok.md"
    ok_v.write_text(_U33_BASE_VIEW + "Summarized from a 100-page handbook.\n", encoding="utf-8")
    assert _run_gate(spec, docs, ok_v, 3, "text").returncode == 0


def test_high_bug3_frontmatter_template_and_path_inference(tmp_path: Path) -> None:
    """Bug 3: Frontmatter template: and research/ or prd-epic- paths resolve current doc template for OQs."""
    from _view_fidelity_rules import parse_blocking_oq_line

    line_rr = "- OQ1: Which? — owner: a — blocks: research-report"
    assert parse_blocking_oq_line(line_rr, "2026-12-01-parser", template="research-report") == ("OQ1", "Which?")
    assert parse_blocking_oq_line(line_rr, "docs/spec/research/2026-12-01-parser.md") == ("OQ1", "Which?")
    assert parse_blocking_oq_line("- OQ1: Which? — owner: a — blocks: prd-epic", "prd-epic-foo") == ("OQ1", "Which?")

    spec, docs = _write_layer1(tmp_path)
    research_dir = docs / "research"
    research_dir.mkdir(parents=True, exist_ok=True)
    (research_dir / "2026-12-01-parser.md").write_text(
        "---\ntemplate: research-report\nstatus: draft\n---\n## Open questions\n"
        "- OQ9: Which parser handles PDF tables? — owner: Tech Lead — blocks: research-report\n",
        encoding="utf-8",
    )
    (docs / "prd-epic-billing.md").write_text(
        "---\ntemplate: prd-epic\nstatus: draft\n---\n## Open questions\n"
        "- OQ8: Which ledger stores invoices? — owner: FinOps — blocks: prd-epic\n",
        encoding="utf-8",
    )
    v_missing = tmp_path / "missing_tpl_oqs.md"
    v_missing.write_text(_U33_BASE_VIEW, encoding="utf-8")
    res = _run_gate(spec, docs, v_missing, 3, "text")
    assert res.returncode == 1
    assert "DROPPED_BLOCKING_OQ: OQ9" in res.stdout
    assert "DROPPED_BLOCKING_OQ: OQ8" in res.stdout


def test_high_bug4_cross_doc_oq1_collision_preserves_blocking(tmp_path: Path) -> None:
    """Bug 4: Cross-doc OQ1 collision does not hide blocking OQs from architecture.md or prd.md."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "- OQ1: Which region hosts the failover replica? — blocking",
            "- OQ1: closed by L1",
        ),
        encoding="utf-8",
    )
    (docs / "architecture.md").write_text(
        "---\ntemplate: architecture\nstatus: draft\n---\n## Open questions\n"
        "- OQ1: Which database? — blocking\n",
        encoding="utf-8",
    )
    (docs / "prd.md").write_text(
        (docs / "prd.md").read_text(encoding="utf-8")
        + "\n## Open questions\n- OQ1: Which cache tier? — blocking\n",
        encoding="utf-8",
    )
    base_no_oq = (
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
    )
    v_drop = tmp_path / "oq1_drop.md"
    v_drop.write_text(base_no_oq + "OQ1: closed by L1\n", encoding="utf-8")
    res_drop = _run_gate(spec, docs, v_drop, 3, "text")
    assert res_drop.returncode == 1
    assert "Which database?" in res_drop.stdout
    assert "Which cache tier?" in res_drop.stdout

    v_ok = tmp_path / "oq1_ok.md"
    v_ok.write_text(
        base_no_oq
        + "OQ1: closed by L1\n"
        + "OQ1: Which database? (blocking)\n"
        + "OQ1: Which cache tier? (blocking)\n",
        encoding="utf-8",
    )
    assert _run_gate(spec, docs, v_ok, 3, "text").returncode == 0


def test_waiver_denies_curly_apostrophe_contractions_and_negative_pronouns() -> None:
    """Curly apostrophes, haven't/hasn't/wasn't/weren't, and nobody/none/neither/nor/unwilling/object deny waivers."""
    from _view_fidelity_waivers import LogEntry, validate_waiver
    from check_view_fidelity_parse import significant_stems

    refusals = [
        "I don\u2019t approve rounding the latency figure.",
        "I haven\u2019t approved rounding the latency figure.",
        "I haven't approved rounding the latency figure.",
        "She hasn't approved rounding the latency figure.",
        "That wasn't approved: keep the latency figure exact.",
        "These rounding waivers weren't approved.",
        "Nobody approved rounding the latency figure.",
        "None of the approvers waived the latency figure.",
        "Neither team approved rounding the latency figure.",
        "I am unwilling to waive the latency figure.",
        "I object to approving the latency figure waiver.",
    ]
    for ans in refusals:
        entries = {
            "L3": LogEntry("L3", "answer", {"q": "May the view round the latency figure?", "a": ans}, True, None)
        }
        err = validate_waiver("L3", "The latency figure is about 50 minutes", entries, significant_stems)
        assert err is not None, f"expected refusal to fail waiver validation: {ans!r}"


def test_later_oq_downgrade_line_caught_even_after_topic_match(tmp_path: Path) -> None:
    """A later 'OQ1 is now closed' / 'OQ1 status: resolved' / 'OQ1 — blocks: nothing' fails the gate."""
    from check_view_fidelity import ParsedView, _check_single_oq
    from check_view_fidelity_parse import significant_stems

    q = "Which database engine stores the audit ledger?"
    for downgrade in ("OQ1 is now closed", "OQ1 status: resolved", "OQ1 — blocks: nothing"):
        lines = [f"OQ1: {q} — blocking", downgrade]
        joined = "\n".join(lines)
        view = ParsedView(
            text=joined,
            lines=lines,
            visible_text=joined,
            visible_lines=lines,
            spec_blocks={},
            metric_cells=[],
            is_caption=False,
        )
        err = _check_single_oq("OQ1", q, significant_stems(q), view, lines, "prd")
        assert err is not None and "marked closed/non-blocking" in err, f"missed downgrade {downgrade!r}: {err!r}"


def test_legacy_blocking_suffixes_pass_gate_verbatim(tmp_path: Path) -> None:
    """Views copying '— blocking for the pilot', '— blocking.', and '— blocking [L3] [ASSUMPTION]' verbatim pass."""
    for suffix in ("— blocking for the pilot", "— blocking.", "— blocking [L3] [ASSUMPTION]"):
        sub = tmp_path / f"case_{abs(hash(suffix))}"
        sub.mkdir()
        spec, docs = _write_layer1(sub)
        spec.write_text(
            spec.read_text(encoding="utf-8").replace(
                "- OQ1: Which region hosts the failover replica? — blocking",
                f"- OQ1: Which region hosts the failover replica? {suffix}",
            ),
            encoding="utf-8",
        )
        v = sub / "view.md"
        v.write_text(
            "Protect $542M throughput.\n"
            "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
            "Out of scope: Automated billing or invoice generation.\n"
            f"OQ1: Which region hosts the failover replica? {suffix}\n",
            encoding="utf-8",
        )
        res = _run_gate(spec, docs, v, 3, "text")
        assert res.returncode == 0, f"suffix {suffix!r} failed gate:\n{res.stdout}\n{res.stderr}"


def test_waiver_affirmative_only_rejects_oppose_defer_bare_no_and_conditionals() -> None:
    """Affirmative-only waiver validation rejects opposition, deferral, apostrophe-less dont, bare No, and conditionals."""
    from _view_fidelity_waivers import LogEntry, validate_waiver
    from check_view_fidelity_parse import significant_stems

    refusals = [
        "I am against approving the plant throughput waiver.",
        "I oppose waiving plant throughput.",
        "Disagree with the waiver for plant throughput.",
        "I dont approve rounding plant throughput.",
        "Approved to waive plant throughput? No.",
        "Approval for rounding plant throughput is deferred.",
        "Allowed only after legal signs off on plant throughput.",
    ]
    for ans in refusals:
        entries = {
            "L1": LogEntry("L1", "answer", {"q": "Can we waive plant throughput?", "a": ans}, True, None)
        }
        err = validate_waiver("L1", "Protect ~$540M plant throughput.", entries, significant_stems)
        assert err is not None, f"expected refusal/conditional to fail waiver validation: {ans!r}"


def test_hyphenated_source_figures_pass_verbatim_in_view(tmp_path: Path) -> None:
    """Copying hyphenated figures like '90-day' or '24-hour' verbatim from source passes without NUMBER_DRIFT."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "brief.md").write_text(
        "---\ntemplate: brief\nstatus: draft\n---\nWe run a 90-day pilot with 24-hour monitoring.\n",
        encoding="utf-8",
    )
    v = tmp_path / "view_hyphen.md"
    v.write_text(
        "Protect $542M throughput.\n"
        "We run a 90-day pilot with 24-hour monitoring.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n",
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, v, 3, "text")
    assert res.returncode == 0, res.stdout + res.stderr


def test_compound_blocks_target_is_fail_closed_in_view_gate(tmp_path: Path) -> None:
    """Compound source targets like 'blocks: P5, this-doc' stay blocking in the view gate."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "- OQ1: Which region hosts the failover replica? — blocking",
            "- OQ1: Which region hosts the failover replica? — owner: ops — blocks: P5, this-doc",
        ),
        encoding="utf-8",
    )
    v = tmp_path / "view_drop_compound.md"
    v.write_text(
        "Protect $542M throughput.\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
        "Out of scope: Automated billing or invoice generation.\n",
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, v, 3, "text")
    assert res.returncode == 1
    assert "DROPPED_BLOCKING_OQ: OQ1" in res.stdout
