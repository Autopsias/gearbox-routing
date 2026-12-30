"""Additional regression tests for check_view_fidelity.py (Rework Attempt 2 — 12 findings)."""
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


def _make_pptx_show(path: Path, slides_spec: list[tuple[str, str, str | None]]) -> None:
    """Create a minimal .pptx from (visible_text, notes_text, show_attr) tuples."""
    from pptx import Presentation

    prs = Presentation()
    layout = prs.slide_layouts[1]
    for visible, notes, show_attr in slides_spec:
        sl = prs.slides.add_slide(layout)
        sl.shapes.title.text = visible
        if notes:
            sl.notes_slide.notes_text_frame.text = notes
        if show_attr is not None:
            sl._element.set("show", show_attr)
    prs.save(str(path))


def test_finding1_canonical_layer1_allowlist_excludes_unlisted_md(tmp_path: Path) -> None:
    """Finding 1: Unlisted .md under docs/spec/ cannot validate invented figures; canonical files can."""
    spec, docs = _write_layer1(tmp_path)
    (docs / "scratch_copy.md").write_text("Covers 87 sites and 99 regions.\n", encoding="utf-8")
    sub = docs / "drafts"
    sub.mkdir()
    (sub / "notes.md").write_text("Also mentions 64 clusters.\n", encoding="utf-8")

    # Separate view referencing figures only present in unlisted docs/spec/*.md MUST fail
    for label, snippet in (("root_unlisted", "across 87 sites"), ("sub_unlisted", "across 64 clusters")):
        view = tmp_path / f"{label}.html"
        view.write_text(_clean_layer2_html().replace("Protect $542M", f"Protect $542M {snippet}"), encoding="utf-8")
        res = _run_gate(spec, docs, view, 2, "html")
        assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
        assert "NUMBER_DRIFT" in res.stdout

    # Canonical Layer 1 files (log.md, prd-epic-*.md, research/*.md) DO ground figures
    (docs / "log.md").write_text("Decision log: 12 regions approved.\n", encoding="utf-8")
    (docs / "prd-epic-1.md").write_text("Epic 1 covers 18 pipelines.\n", encoding="utf-8")
    research = docs / "research"
    research.mkdir()
    (research / "bench.md").write_text("Benchmark: 250 ms p99.\n", encoding="utf-8")

    ok_view = tmp_path / "canonical_ok.html"
    ok_view.write_text(
        _clean_layer2_html().replace("Protect $542M", "Protect $542M across 12 regions, 18 pipelines, 250 ms"),
        encoding="utf-8",
    )
    res_ok = _run_gate(spec, docs, ok_view, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr


def test_finding2a_visible_ask_id_required_in_html_and_pptx(tmp_path: Path) -> None:
    """Finding 2a: Removing visible ASK-1 ID from HTML or PPTX slide shapes MUST fail with MISSING_ASK."""
    spec, docs = _write_layer1(tmp_path)

    # 1. HTML keeps data-spec-id="ASK-1" and wording, but omits visible "ASK-1"
    no_id_html = tmp_path / "no_ask_id.html"
    no_id_html.write_text(
        _clean_layer2_html().replace(
            "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.",
            "Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.",
        ),
        encoding="utf-8",
    )
    res_html = _run_gate(spec, docs, no_id_html, 2, "html")
    assert res_html.returncode == 1
    assert "MISSING_ASK" in res_html.stdout

    # 2. PPTX Layer 4 decision slide has wording without visible "ASK-1" (even if ASK-1 is in notes)
    common = "Protect $542M. Out of scope: Automated billing or invoice generation. OQ1: Which region hosts the failover replica? (blocking)"
    no_id_slide = "Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15."
    pptx_path = tmp_path / "no_ask_id.pptx"
    _make_pptx_show(pptx_path, [(common, "", None), (no_id_slide, "ASK-1 in notes only", None)])
    res_pptx = _run_gate(spec, docs, pptx_path, 4, "pptx")
    assert res_pptx.returncode == 1
    assert "MISSING_ASK" in res_pptx.stdout


@pytest.mark.parametrize(
    "label,old,new",
    [
        ("do_not_approve", "Approve €1.4M", "Do not approve €1.4M"),
        ("reject", "Approve €1.4M", "Reject €1.4M"),
        ("defer", "Approve €1.4M", "Defer €1.4M"),
        ("extra_owner", "owner: VP Operations", "owner: VP Finance (VP Operations consulted)"),
        ("after_colon", "by: 2026-12-15", "after: 2026-12-15"),
        ("after_space", "by: 2026-12-15", "after 2026-12-15"),
    ],
)
def test_finding2b_rejects_ask_polarity_extra_owner_and_deadline_preposition(
    tmp_path: Path, label: str, old: str, new: str
) -> None:
    """Finding 2b: Polarity inversion, extra/changed owner, and altered deadline preposition fail with CHANGED_ASK."""
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / f"ask_{label}.html"
    view.write_text(_clean_layer2_html().replace(old, new), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
    assert "CHANGED_ASK" in res.stdout


@pytest.mark.parametrize("show_val", ["0", "false", "False"])
def test_finding3_hidden_pptx_slide_show_false_skipped(tmp_path: Path, show_val: str) -> None:
    """Finding 3: PPTX slides with show='0', show='false', or show='False' are skipped."""
    spec, docs = _write_layer1(tmp_path)
    common = "Protect $542M. Out of scope: Automated billing or invoice generation. OQ1: Which region hosts the failover replica? (blocking)"
    ask_txt = "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15."
    pptx_path = tmp_path / f"hidden_{show_val}.pptx"
    _make_pptx_show(pptx_path, [(common, "", None), (ask_txt, "", show_val)])
    res = _run_gate(spec, docs, pptx_path, 4, "pptx")
    assert res.returncode == 1
    assert "MISSING_ASK" in res.stdout


def test_finding4_spelled_metric_cell_and_second_inline_okr_occurrence(tmp_path: Path) -> None:
    """Finding 4: Spelled-out metric cells and secondary inline OKR-N mentions must both be checked."""
    spec, docs = _write_layer1(tmp_path)

    # 1. Spelled-out number in HTML metric cell: 'forty-five minutes' in good cell (canonical good=30)
    spelled_cell = tmp_path / "spelled_cell.html"
    spelled_cell.write_text(
        _clean_layer2_html().replace(
            '<td data-metric-level="good">30</td>',
            '<td data-metric-level="good">forty-five minutes</td>',
        ),
        encoding="utf-8",
    )
    res_cell = _run_gate(spec, docs, spelled_cell, 2, "html")
    assert res_cell.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_cell.stdout

    # 2. Valid bound OKR-1 table PLUS a second wrong inline OKR-1 mention elsewhere in the document
    extra_okr = tmp_path / "extra_okr.html"
    extra_okr.write_text(
        _clean_layer2_html().replace(
            "</body>",
            "<p>Summary: OKR-1 reaches 96% precision.</p></body>",
        ),
        encoding="utf-8",
    )
    res_inline = _run_gate(spec, docs, extra_okr, 2, "html")
    assert res_inline.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_inline.stdout

    # 3. Valid bound OKR-1 table PLUS a second inline OKR-1 level swap ('OKR-1 good: 45 minutes')
    extra_level = tmp_path / "extra_okr_level.html"
    extra_level.write_text(
        _clean_layer2_html().replace(
            "</body>",
            "<p>Summary: OKR-1 good: 45 minutes.</p></body>",
        ),
        encoding="utf-8",
    )
    res_level = _run_gate(spec, docs, extra_level, 2, "html")
    assert res_level.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_level.stdout


@pytest.mark.parametrize("snippet", ["Python `16.2`", "Python (16.2)", "`Python` (16.2)"])
def test_finding5_component_version_backticks_and_parens_caught(tmp_path: Path, snippet: str) -> None:
    """Finding 5: Backticks and parentheses around swapped component versions trigger VERSION_SWAP."""
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "ver_punct.html"
    view.write_text(_clean_layer2_html().replace("Python 3.12", snippet), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "VERSION_SWAP" in res.stdout


@pytest.mark.parametrize(
    "label,snippet",
    [
        ("plus_signed", "Protect $542M (+7 variance)"),
        ("minus_signed", "Protect $542M (-7 variance)"),
        ("unicode_minus", "Protect $542M (−7 variance)"),
        ("single_retries", "Protect $542M with 7 retries"),
        ("single_sites", "Protect $542M across 7 sites"),
    ],
)
def test_finding6_signed_and_single_digit_noun_figures(tmp_path: Path, label: str, snippet: str) -> None:
    """Finding 6: Signed numbers (+7/-7/−7) and single-digit + noun (7 retries, 7 sites) trigger NUMBER_DRIFT."""
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / f"num_{label}.html"
    view.write_text(_clean_layer2_html().replace("Protect $542M", snippet), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
    assert "NUMBER_DRIFT" in res.stdout


@pytest.mark.parametrize(
    "label,repl",
    [
        ("unrelated_open_same_p", '<p data-spec-id="OQ1">OQ1: Failover replica region. Users can open a dashboard.</p>'),
        ("unrelated_open_other_p", '<p data-spec-id="OQ1">OQ1: Failover replica region.</p><p>Users can open a dashboard.</p>'),
        ("non_blocking_paren", '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? (non-blocking)</p>'),
        ("not_blocking", '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? Not blocking.</p>'),
        ("resolved_after_q", '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? Resolved.</p>'),
        ("closed_after_q", '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? Closed.</p>'),
    ],
)
def test_finding7_blocking_oq_local_status_and_non_blocking_rejection(
    tmp_path: Path, label: str, repl: str
) -> None:
    """Finding 7: OQ status checked only in the OQ sentence; non-blocking/not blocking/resolved/closed rejected."""
    spec, docs = _write_layer1(tmp_path)
    orig = '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? (blocking)</p>'
    view = tmp_path / f"oq_{label}.html"
    view.write_text(_clean_layer2_html().replace(orig, repl), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
    assert "DROPPED_BLOCKING_OQ" in res.stdout


@pytest.mark.parametrize(
    "label,repl",
    [
        ("inv_comma_but", "INV-1: The pipeline exposes raw PII to external APIs, but never sends duplicates."),
        ("inv_however", "INV-1: The pipeline exposes raw PII to external APIs; however it never sends duplicates."),
        ("inv_while", "INV-1: The pipeline exposes raw PII to external APIs while never sending duplicates."),
    ],
)
def test_finding8_clause_local_polarity_in_compound_sentences(tmp_path: Path, label: str, repl: str) -> None:
    """Finding 8: Negation in a contrasting clause must not mask a flipped invariant or non-goal clause."""
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / f"clause_{label}.html"
    view.write_text(
        _clean_layer2_html().replace("INV-1: The pipeline must never expose raw PII to external APIs.", repl),
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
    assert "POLARITY_FLIP" in res.stdout

    # Non-goal compound sentence with contrast conjunction
    ng_view = tmp_path / "clause_ng.html"
    ng_view.write_text(
        _clean_layer2_html().replace(
            "Out of scope: Automated billing or invoice generation.",
            "Automated billing or invoice generation is included, but mobile apps are not supported.",
        ),
        encoding="utf-8",
    )
    res_ng = _run_gate(spec, docs, ng_view, 2, "html")
    assert res_ng.returncode == 1
    assert "POLARITY_FLIP" in res_ng.stdout


def test_finding9_in_scope_bullet_with_without_not_treated_as_non_goal(tmp_path: Path) -> None:
    """Finding 9: Under ### In scope / ### Now, bullets containing 'without' are NOT non-goals."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "## Boundaries\n- Out: Automated billing or invoice generation [L4]",
            "## Boundaries\n"
            "### In scope\n"
            "- Dashboard without third-party cookies\n"
            "### Now\n"
            "- Telemetry export without manual CSV steps\n"
            "### Out of scope\n"
            "- Automated billing or invoice generation [L4]",
        ),
        encoding="utf-8",
    )
    view = tmp_path / "clean_without.html"
    view.write_text(_clean_layer2_html(), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 0, res.stdout + res.stderr


def test_finding10_and_11_webvtt_timestamps_and_spoken_decimal_versions(tmp_path: Path) -> None:
    """Findings 10 & 11: WebVTT MM:SS.mmm cues pass; spoken decimals ('three point thirteen') fail vs Python 3.12."""
    spec, docs = _write_layer1(tmp_path)
    vtt_template = (
        "WEBVTT\n\n"
        "00:01.000 --> 00:04.000\n"
        "The service runs on Python {ver} and reaches ninety-six percent precision.\n\n"
        "00:04.500 --> 00:08.000\n"
        "We are not building automated billing or invoice generation.\n\n"
        "00:08.500 --> 00:12.000\n"
        "OQ1 remains blocking on which region hosts the failover replica.\n\n"
        "00:12.500 --> 00:16.000\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs with VP Operations by 2026-12-15.\n"
    )
    good_vtt = tmp_path / "good.vtt"
    good_vtt.write_text(vtt_template.format(ver="three point twelve"), encoding="utf-8")
    res_ok = _run_gate(spec, docs, good_vtt, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

    bad_vtt = tmp_path / "bad.vtt"
    bad_vtt.write_text(vtt_template.format(ver="three point thirteen"), encoding="utf-8")
    res_bad = _run_gate(spec, docs, bad_vtt, 3, "text")
    assert res_bad.returncode == 1
    assert "VERSION_SWAP" in res_bad.stdout or "NUMBER_DRIFT" in res_bad.stdout


def test_s08_render_tech_blueprint_integration_and_within_metric_swap(tmp_path: Path) -> None:
    """S08 integration: render_tech_blueprint.py HTML passes check_view_fidelity.py; within-metric swap fails."""
    spec, docs = _write_layer1(tmp_path)
    out_html = tmp_path / "blueprint.html"
    renderer = Path(__file__).resolve().parent / "render_tech_blueprint.py"
    render_res = subprocess.run(
        [sys.executable, str(renderer), "--spec", str(spec), "--docs", str(docs), "--out", str(out_html), "--brand", "auto"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert render_res.returncode == 0, render_res.stdout + render_res.stderr

    clean_res = _run_gate(spec, docs, out_html, 2, "html")
    assert clean_res.returncode == 0, clean_res.stdout + clean_res.stderr
    assert "0 finding(s)" in clean_res.stdout

    html = out_html.read_text(encoding="utf-8")
    match = re.search(r'<tr[^>]*data-spec-id="OKR-1"[^>]*>.*?</tr>', html, re.S)
    assert match is not None, "Expected OKR-1 bound table row in rendered blueprint"
    row = match.group(0)
    swapped_row = (
        row.replace('data-metric-level="passable"', "__TMP_LEVEL__")
        .replace('data-metric-level="good"', 'data-metric-level="passable"')
        .replace("__TMP_LEVEL__", 'data-metric-level="good"')
    )
    assert swapped_row != row
    swapped_html = tmp_path / "blueprint-swapped.html"
    swapped_html.write_text(html[: match.start()] + swapped_row + html[match.end() :], encoding="utf-8")

    swap_res = _run_gate(spec, docs, swapped_html, 2, "html")
    assert swap_res.returncode == 1
    assert "METRIC_TARGET_SWAP" in swap_res.stdout


def test_s08_rework_finding1_escaped_pipe_in_okr_table(tmp_path: Path) -> None:
    """S08 Finding 1: Escaped pipes in canonical OKR tables do not shift metric bands."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3] |",
            r"| OKR-1 | Triage \| express duration | minutes | 120 | 45 | 30 | 20 | [L3] |",
        ),
        encoding="utf-8",
    )
    out_html = tmp_path / "bp_escaped_pipe.html"
    renderer = Path(__file__).resolve().parent / "render_tech_blueprint.py"
    render_res = subprocess.run(
        [sys.executable, str(renderer), "--spec", str(spec), "--docs", str(docs), "--out", str(out_html), "--brand", "neutral"],
        capture_output=True, text=True, check=False,
    )
    assert render_res.returncode == 0, render_res.stderr
    res_ok = _run_gate(spec, docs, out_html, 2, "html")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr


@pytest.mark.parametrize(
    "label,old,new",
    [
        ("op_flip", "&lt; 60 s", "&gt; 60 s"),
        ("op_weaken", "&lt; 60 s", "&lt;= 60 s"),
        ("op_drop", "&lt; 60 s", "60 s"),
        ("range_upper", "50–80 ms", "50–90 ms"),
        ("range_truncate", "50–80 ms", "50 ms"),
    ],
)
def test_s08_rework_finding2_metric_operators_and_ranges(tmp_path: Path, label: str, old: str, new: str) -> None:
    """S08 Finding 2: Metric checks preserve comparison operators and all tokens in ranges."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3] |",
            "| OKR-1 | Triage duration | seconds | 120 | < 60 s | 50–80 ms | <= 20 s | [L3] |",
        ),
        encoding="utf-8",
    )
    out_html = tmp_path / "bp_ops.html"
    renderer = Path(__file__).resolve().parent / "render_tech_blueprint.py"
    render_res = subprocess.run(
        [sys.executable, str(renderer), "--spec", str(spec), "--docs", str(docs), "--out", str(out_html), "--brand", "neutral"],
        capture_output=True, text=True, check=False,
    )
    assert render_res.returncode == 0, render_res.stderr
    assert _run_gate(spec, docs, out_html, 2, "html").returncode == 0

    # Unicode <= equivalence (≤ 20 s) passes
    uni_html = tmp_path / f"bp_uni_{label}.html"
    uni_html.write_text(out_html.read_text(encoding="utf-8").replace("&lt;= 20 s", "≤ 20 s"), encoding="utf-8")
    assert _run_gate(spec, docs, uni_html, 2, "html").returncode == 0

    # Mutated operator or range fails with METRIC_TARGET_SWAP
    bad_html = tmp_path / f"bp_{label}.html"
    bad_html.write_text(out_html.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    res_bad = _run_gate(spec, docs, bad_html, 2, "html")
    assert res_bad.returncode == 1, f"{label} unexpectedly passed: {res_bad.stdout}"
    assert "METRIC_TARGET_SWAP" in res_bad.stdout


def test_s08_rework_finding3_blocking_oq_explicit_cue_and_closed_loop(tmp_path: Path) -> None:
    """S08 Finding 3: Blocking OQ requires explicit blocking cue (not bare ?/open); closed-loop is not closed."""
    spec, docs = _write_layer1(tmp_path)
    orig = '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? (blocking)</p>'
    for label, repl in (
        ("bare_question", '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica?</p>'),
        ("bare_open", '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? — OPEN</p>'),
    ):
        view = tmp_path / f"oq_{label}.html"
        view.write_text(_clean_layer2_html().replace(orig, repl), encoding="utf-8")
        res = _run_gate(spec, docs, view, 2, "html")
        assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
        assert "DROPPED_BLOCKING_OQ" in res.stdout

    # Hyphenated 'closed-loop' in a blocking OQ passes
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "Which region hosts the failover replica?",
            "Should we use closed-loop failover routing?",
        ),
        encoding="utf-8",
    )
    cl_view = tmp_path / "oq_closed_loop.html"
    cl_view.write_text(
        _clean_layer2_html().replace(
            "Which region hosts the failover replica?",
            "Should we use closed-loop failover routing?",
        ),
        encoding="utf-8",
    )
    res_cl = _run_gate(spec, docs, cl_view, 2, "html")
    assert res_cl.returncode == 0, res_cl.stdout + res_cl.stderr


@pytest.mark.parametrize(
    "ask_body",
    [
        "The board approves €1.4M Phase 1 budget and 4 FTEs",
        "A sponsor approves €1.4M Phase 1 budget and 4 FTEs",
        "Please approve €1.4M Phase 1 budget and 4 FTEs",
    ],
)
def test_s08_rework_finding4_verbatim_ask_leading_article_passes(tmp_path: Path, ask_body: str) -> None:
    """S08 Finding 4: Verbatim asks starting with leading articles/stop words pass cleanly."""
    spec, docs = _write_layer1(tmp_path)
    old = "Approve €1.4M Phase 1 budget and 4 FTEs"
    spec.write_text(spec.read_text(encoding="utf-8").replace(old, ask_body), encoding="utf-8")
    view = tmp_path / "ask_article.html"
    view.write_text(_clean_layer2_html().replace(old, ask_body), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 0, res.stdout + res.stderr


def test_s08_rework_finding5_spelled_out_canonical_numbers(tmp_path: Path) -> None:
    """S08 Finding 5: Spelled-out numbers in canonical Layer 1 bands and prose normalize cleanly."""
    spec, docs = _write_layer1(tmp_path)
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8").replace(
            "| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3] |",
            "| OKR-1 | Triage duration | minutes | 120 | forty-five | thirty | 20 | [L3] |",
        )
        + "\n## Notes\nTarget SLA covers twelve regions.\n",
        encoding="utf-8",
    )
    view = tmp_path / "spelled_canon.html"
    view.write_text(
        _clean_layer2_html().replace("Protect $542M", "Protect $542M across 12 regions"),
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 0, res.stdout + res.stderr


def test_s08_rework_finding6_scope_headings_render_and_pass_gate(tmp_path: Path) -> None:
    """S08 Finding 6: Scope subheadings render in blueprint and pass fidelity gate end-to-end."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "## Boundaries\n- Out: Automated billing or invoice generation [L4]",
            "## Boundaries\n### In scope\n- Real-time sensor telemetry ingestion\n### Out of scope\n- Automated billing or invoice generation [L4]",
        ),
        encoding="utf-8",
    )
    out_html = tmp_path / "bp_scope.html"
    renderer = Path(__file__).resolve().parent / "render_tech_blueprint.py"
    render_res = subprocess.run(
        [sys.executable, str(renderer), "--spec", str(spec), "--docs", str(docs), "--out", str(out_html), "--brand", "neutral"],
        capture_output=True, text=True, check=False,
    )
    assert render_res.returncode == 0, render_res.stderr
    html = out_html.read_text(encoding="utf-8")
    assert '<h4 class="scope-heading">In scope</h4>' in html
    assert '<h4 class="scope-heading">Out of scope</h4>' in html
    res = _run_gate(spec, docs, out_html, 2, "html")
    assert res.returncode == 0, res.stdout + res.stderr
