"""Tests for skills/spec-builder/scripts/check_view_fidelity.py (contract.md §11)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path(__file__).resolve().parent / "check_view_fidelity.py"
DECK_ARCH_SCRIPT = REPO_ROOT / "skills/deck-architect/scripts/deck_architecture.py"
EVIDENCE_BUILDER_SCRIPT = REPO_ROOT / "skills/evidence-map/scripts/evidence_builder.py"
RENDER_DECK_SCRIPT = REPO_ROOT / "skills/deck-architect/scripts/render_deck.py"


def _write_layer1(tmp_path: Path) -> tuple[Path, Path]:
    """Create a realistic Layer 1 SPEC.md + docs/spec/ fixture."""
    docs_dir = tmp_path / "docs" / "spec"
    docs_dir.mkdir(parents=True)
    spec_path = tmp_path / "SPEC.md"
    spec_path.write_text(
        """---
endeavour: Telemetry Grid
folder: "."
updated: 2026-12-03
log: docs/spec/log.md
documents: [docs/spec/prd.md, docs/spec/architecture.md]
---
# Telemetry Grid — specification

## Outcome
Cut sensor triage latency while protecting $542M in annual plant throughput. [L1]

## Asks
- ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15 [L2]

## Requirements
- R1: Stream telemetry alerts at 96% precision — shown by: replay eval [L3]

## Boundaries
- Out: Automated billing or invoice generation [L4]

## Shared decisions
- D1: Runtime uses Python 3.12 and PostgreSQL 16.2 (v2.4.1 schema) [L5]

## Open questions
- OQ1: Which region hosts the failover replica? — blocking

## Plans
- P1: Core pipeline — covers: R1 — status: thin
""",
        encoding="utf-8",
    )
    (docs_dir / "prd.md").write_text(
        """---
template: prd
template_version: "2.0"
title: Telemetry Grid PRD
status: final
path: freeform
created: 2026-12-03
updated: 2026-12-03
log: docs/spec/log.md
---
# Telemetry Grid PRD

## OKRs
| ID | Metric | Unit | Today | Passable | Good | Excellent | Source |
|---|---|---|---|---|---|---|---|
| OKR-1 | Triage duration | minutes | 120 | 45 | 30 | 20 | [L3] |
| OKR-2 | Alert precision | % | 78 | 90 | 96 | 99 | [L3] |

## Invariants
- INV-1: The pipeline must never expose raw PII to external APIs. [L6]
- INV-2: Every alert must carry a signed source timestamp. [L6]

## Eval gates
- Gate: Hallucinated sensor readings must not exceed 0% on the replay suite. [L7]
""",
        encoding="utf-8",
    )
    return spec_path, docs_dir


def _clean_layer2_html() -> str:
    return """<!doctype html>
<html>
<head><style>.grid { width: 1280px; margin: 16px; z-index: 999; }</style></head>
<body>
<script>const STEP_COUNT = 42; const MAX_WIDTH = 1440;</script>
<header>
  <h1>Telemetry Grid Blueprint</h1>
  <span data-structural="true">Exported 2026-12-03 · Page 1 of 8 · 77 items</span>
</header>
<svg viewBox="0 0 1200 640" width="1200" height="640">
  <rect x="10" y="20" width="320" height="140"/>
  <text x="20" y="50">96% precision</text>
</svg>
<section data-spec-section="outcome">
  <p>Protect $542M in annual plant throughput using Python 3.12 and PostgreSQL 16.2 (v2.4.1).</p>
</section>
<section data-spec-section="okrs">
  <table>
    <tr data-spec-id="OKR-1" data-metric-unit="minutes">
      <td data-metric-level="today">120</td>
      <td data-metric-level="passable">45</td>
      <td data-metric-level="good">30</td>
      <td data-metric-level="excellent">20</td>
    </tr>
    <tr data-spec-id="OKR-2" data-metric-unit="%">
      <td data-metric-level="today">78%</td>
      <td data-metric-level="passable">90%</td>
      <td data-metric-level="good">96%</td>
      <td data-metric-level="excellent">99%</td>
    </tr>
  </table>
</section>
<section data-spec-section="invariants">
  <p data-spec-id="INV-1">INV-1: The pipeline must never expose raw PII to external APIs.</p>
  <p data-spec-id="INV-2">INV-2: Every alert must carry a signed source timestamp.</p>
  <p>Hallucinated sensor readings must not exceed 0% on the replay suite.</p>
</section>
<section data-spec-section="boundaries">
  <p>Out of scope: Automated billing or invoice generation.</p>
</section>
<section data-spec-section="open-questions">
  <p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? (blocking)</p>
</section>
<section data-spec-section="asks">
  <p data-spec-id="ASK-1">ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.</p>
</section>
</body>
</html>
"""


def _run_gate(spec: Path, docs: Path, view: Path, layer: int, fmt: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable, str(SCRIPT),
            "--spec", str(spec),
            "--docs", str(docs),
            "--view", str(view),
            "--layer", str(layer),
            "--format", fmt,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_clean_layer2_html_passes(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "blueprint.html"
    view.write_text(_clean_layer2_html(), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 0, res.stdout + res.stderr


def test_rejects_invented_number(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "blueprint.html"
    view.write_text(_clean_layer2_html().replace("Protect $542M", "Protect $542M across 87 sites"), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "NUMBER_DRIFT" in res.stdout


def test_rejects_rnwa_unit_scale_drift(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "blueprint.html"
    view.write_text(_clean_layer2_html().replace("$542M", "$542K"), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "NUMBER_DRIFT" in res.stdout


def test_rejects_swapped_metric_targets(tmp_path: Path) -> None:
    """Reject BOTH within-metric (passable vs good) AND cross-metric (OKR-1 vs OKR-2) swaps."""
    spec, docs = _write_layer1(tmp_path)

    # 1. Within-metric swap on fixture Layer 2 HTML: (OKR-1, passable)=30 and (OKR-1, good)=45
    within = tmp_path / "within_swap.html"
    within.write_text(
        _clean_layer2_html()
        .replace('<td data-metric-level="passable">45</td>', '<td data-metric-level="passable">30</td>')
        .replace('<td data-metric-level="good">30</td>', '<td data-metric-level="good">45</td>'),
        encoding="utf-8",
    )
    res_within = _run_gate(spec, docs, within, 2, "html")
    assert res_within.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_within.stdout

    # 2. Cross-metric swap: OKR-1 receives OKR-2's 96% target in text view
    cross = tmp_path / "cross_swap.md"
    cross.write_text(
        "OKR-1 triage target: 96%\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica?\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n",
        encoding="utf-8",
    )
    res_cross = _run_gate(spec, docs, cross, 3, "text")
    assert res_cross.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_cross.stdout


def test_stack_version_drift_fails_export_timestamp_passes(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)

    # Changed export timestamp inside data-structural="true" MUST pass
    ts_view = tmp_path / "ts.html"
    ts_view.write_text(_clean_layer2_html().replace("Exported 2026-12-03", "Exported 2026-12-04"), encoding="utf-8")
    res_ts = _run_gate(spec, docs, ts_view, 2, "html")
    assert res_ts.returncode == 0, res_ts.stdout

    # Changed stack version (Python 3.12 -> 3.11) MUST fail
    ver_view = tmp_path / "ver.html"
    ver_view.write_text(_clean_layer2_html().replace("Python 3.12", "Python 3.11"), encoding="utf-8")
    res_ver = _run_gate(spec, docs, ver_view, 2, "html")
    assert res_ver.returncode == 1
    assert "NUMBER_DRIFT" in res_ver.stdout

    # Changed semver (v2.4.1 -> v2.5.0) MUST fail
    sem_view = tmp_path / "sem.html"
    sem_view.write_text(_clean_layer2_html().replace("v2.4.1", "v2.5.0"), encoding="utf-8")
    res_sem = _run_gate(spec, docs, sem_view, 2, "html")
    assert res_sem.returncode == 1
    assert "NUMBER_DRIFT" in res_sem.stdout


def test_structural_digits_ignored(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "struct.html"
    html = _clean_layer2_html().replace(
        "</header>",
        '<span data-structural="true">Step 99 of 500 · build 8888</span></header>',
    )
    view.write_text(html, encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 0, res.stdout


def test_rejects_changed_ask(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "changed_ask.html"
    view.write_text(_clean_layer2_html().replace("€1.4M Phase 1 budget", "€2.5M Phase 1 budget"), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "CHANGED_ASK" in res.stdout


def test_rejects_missing_ask(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "missing_ask.html"
    html = _clean_layer2_html().replace(
        '<p data-spec-id="ASK-1">ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.</p>',
        "<p>Summary complete.</p>",
    )
    view.write_text(html, encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "MISSING_ASK" in res.stdout


def test_video_caption_spelled_out_numbers(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    base_srt = (
        "1\n00:00:01,000 --> 00:00:04,000\n"
        "Alerts reach {pct} precision while cutting triage to forty-five minutes.\n\n"
        "2\n00:00:04,500 --> 00:00:08,000\n"
        "We are not building automated billing or invoice generation.\n\n"
        "3\n00:00:08,500 --> 00:00:12,000\n"
        "OQ1 remains blocking on which region hosts the failover replica.\n\n"
        "4\n00:00:12,500 --> 00:00:16,000\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs with VP Operations by 2026-12-15.\n"
    )
    good_srt = tmp_path / "good.srt"
    good_srt.write_text(base_srt.format(pct="ninety-six percent"), encoding="utf-8")
    res_ok = _run_gate(spec, docs, good_srt, 3, "text")
    assert res_ok.returncode == 0, res_ok.stdout

    bad_srt = tmp_path / "bad.srt"
    bad_srt.write_text(base_srt.format(pct="ninety-seven percent"), encoding="utf-8")
    res_bad = _run_gate(spec, docs, bad_srt, 3, "text")
    assert res_bad.returncode == 1
    assert "NUMBER_DRIFT" in res_bad.stdout


def test_paraphrased_non_goal_passes_dropped_fails(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    eli5_ok = tmp_path / "eli5_ok.html"
    eli5_ok.write_text(
        """<html><body>
        <p>This release protects $542M in throughput and hits 96% alert precision.</p>
        <p>We are not building automated invoicing or billing in this release.</p>
        <p>Open blocker OQ1: Which region hosts the failover replica?</p>
        <p>ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs with VP Operations by 2026-12-15.</p>
        </body></html>""",
        encoding="utf-8",
    )
    assert _run_gate(spec, docs, eli5_ok, 3, "html").returncode == 0

    eli5_dropped = tmp_path / "eli5_dropped.html"
    eli5_dropped.write_text(
        eli5_ok.read_text(encoding="utf-8").replace(
            "<p>We are not building automated invoicing or billing in this release.</p>", ""
        ),
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, eli5_dropped, 3, "html")
    assert res.returncode == 1
    assert "DROPPED_NON_GOAL" in res.stdout


def test_rejects_dropped_blocking_oq(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "no_oq.html"
    view.write_text(
        _clean_layer2_html().replace(
            '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? (blocking)</p>', ""
        ),
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "DROPPED_BLOCKING_OQ" in res.stdout


def test_rejects_polarity_flip(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "flip.html"
    view.write_text(
        _clean_layer2_html().replace(
            "INV-1: The pipeline must never expose raw PII to external APIs.",
            "INV-1: The pipeline exposes raw PII to external APIs.",
        ),
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "POLARITY_FLIP" in res.stdout


@pytest.mark.parametrize("marker", ["TBD", "TODO", "[OPEN]", "[to confirm]"])
def test_rejects_placeholders(tmp_path: Path, marker: str) -> None:
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "ph.html"
    view.write_text(_clean_layer2_html().replace("Telemetry Grid Blueprint", f"Telemetry Grid {marker}"), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "PLACEHOLDER" in res.stdout


def _write_neutral_deck_inputs(run_dir: Path, spec: Path, docs: Path) -> tuple[Path, Path]:
    source_packet = {
        "run_id": "s07-neutral-test",
        "sources": [
            {"id": "S1", "title": "SPEC.md", "locator": str(spec), "date": "2026-12-03", "source_status": "current"},
            {"id": "S2", "title": "docs/spec/prd.md", "locator": str(docs / "prd.md"), "date": "2026-12-03", "source_status": "current"},
        ],
        "claims": [
            {
                "id": "C1", "metric": "Alert precision", "value": "96%", "class": "fact",
                "review_status": "verified",
                "provenance": {
                    "claim": "Alert precision reaches 96% while cutting triage to 45 minutes and protecting $542M.",
                    "supporting": [{"source_id": "S2", "locator": "docs/spec/prd.md#okrs", "confidence": 1.0, "rationale": "Layer 1 OKR table"}],
                },
            },
            {
                "id": "C2", "metric": "Scope boundaries and blocker", "value": "OQ1", "class": "fact",
                "review_status": "verified",
                "provenance": {
                    "claim": "Automated billing or invoice generation is out of scope; OQ1 failover replica region remains blocking.",
                    "supporting": [{"source_id": "S1", "locator": "SPEC.md#boundaries", "confidence": 1.0, "rationale": "Layer 1 SPEC"}],
                },
            },
            {
                "id": "ASK-1", "metric": "Confirmed Phase 1 Ask", "value": "€1.4M / 4 FTEs", "class": "fact",
                "review_status": "verified",
                "provenance": {
                    "claim": "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.",
                    "supporting": [{"source_id": "S1", "locator": "SPEC.md#asks [L2]", "confidence": 1.0, "rationale": "Confirmed Layer 1 decision record"}],
                },
            },
        ],
        "open_questions": [{"id": "OQ1", "claim_id": "C2", "question": "Which region hosts the failover replica?"}],
    }
    file_spec = {
        "audience": "Senior executives",
        "deck_slide_map": [
            {"slide": 1, "title": "Telemetry Grid Executive Review", "headlines": []},
            {"slide": 2, "title": "Target Outcomes", "headlines": [{"text": "C1", "claim_id": "C1"}]},
            {"slide": 3, "title": "Scope and Open Blocker", "headlines": [{"text": "C2", "claim_id": "C2"}]},
            {"slide": 4, "title": "Decision Ask", "headlines": [{"text": "ASK-1", "claim_id": "ASK-1"}]},
        ],
    }
    sp_path, fs_path = run_dir / "source-packet.json", run_dir / "file-spec.json"
    sp_path.write_text(json.dumps(source_packet, indent=2), encoding="utf-8")
    fs_path.write_text(json.dumps(file_spec, indent=2), encoding="utf-8")
    return sp_path, fs_path


def test_neutral_layer4_deck_ask_binding_and_pptx_fidelity(tmp_path: Path) -> None:
    """End-to-end neutral Layer 4 deck: source-packet ASK-1 binding -> DA-01 -> EM-02 -> DA-03 -> fidelity gate."""
    from pptx import Presentation

    spec, docs = _write_layer1(tmp_path)
    run_dir = tmp_path / "deck_run"
    run_dir.mkdir()
    sp_path, fs_path = _write_neutral_deck_inputs(run_dir, spec, docs)

    # 1. DA-01 architecture with --approve
    da_res = subprocess.run(
        [sys.executable, str(DECK_ARCH_SCRIPT), "--source-packet", str(sp_path), "--file-spec", str(fs_path), "--approve", "--out", str(run_dir)],
        capture_output=True, text=True, check=False,
    )
    assert da_res.returncode == 0, da_res.stdout + da_res.stderr
    arch = json.loads((run_dir / "deck-architecture.json").read_text(encoding="utf-8"))
    assert arch["status"] in {"ok", "ok-with-warnings"}
    assert arch["gate"]["render_blockers"] == []

    # 2. EM-02 evidence map
    em_res = subprocess.run(
        [sys.executable, str(EVIDENCE_BUILDER_SCRIPT), "--architecture", str(run_dir / "deck-architecture.json"), "--source-packet", str(sp_path), "--out", str(run_dir)],
        capture_output=True, text=True, check=False,
    )
    assert em_res.returncode == 0, em_res.stdout + em_res.stderr

    # 3. DA-03 render_deck.py with evidence-map.json
    rd_res = subprocess.run(
        [
            sys.executable, str(RENDER_DECK_SCRIPT),
            "--architecture", str(run_dir / "deck-architecture.json"),
            "--evidence-map", str(run_dir / "evidence-map.json"),
            "--out", str(run_dir),
            "--deck-name", "telemetry-deck.pptx",
        ],
        capture_output=True, text=True, check=False,
    )
    assert rd_res.returncode == 0, rd_res.stdout + rd_res.stderr
    render_report = json.loads((run_dir / "render-report.json").read_text(encoding="utf-8"))
    assert render_report["summary"]["must_fix_deviations"] == 0, render_report

    # Verify rendered .pptx has a visible Ask slide with ASK-1 AND speaker-note citation
    deck_path = run_dir / "telemetry-deck.pptx"
    prs = Presentation(str(deck_path))
    ask_slides = [sl for sl in prs.slides if sl.shapes.title is not None and "ASK-1" in sl.shapes.title.text]
    assert len(ask_slides) == 1
    ask_notes = ask_slides[0].notes_slide.notes_text_frame.text
    assert "Source IDs:" in ask_notes and "S1" in ask_notes

    # 4. Run check_view_fidelity.py --format pptx --layer 4 on the rendered neutral deck
    gate_res = _run_gate(spec, docs, deck_path, 4, "pptx")
    assert gate_res.returncode == 0, gate_res.stdout + gate_res.stderr


# --- Rework regression tests (9 findings) ---


def test_excludes_views_dir_and_self_from_layer1_scan(tmp_path: Path) -> None:
    """Finding 1: views/ directory and --view itself must never self-validate invented figures."""
    spec, docs = _write_layer1(tmp_path)
    base_md = (
        "Protect $542M in throughput across {invented}.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n"
    )
    views_dir = docs / "views"
    views_dir.mkdir()
    md_in_views = views_dir / "exec-summary.md"
    md_in_views.write_text(base_md.format(invented="87 sites"), encoding="utf-8")
    res_views = _run_gate(spec, docs, md_in_views, 3, "text")
    assert res_views.returncode == 1
    assert "NUMBER_DRIFT" in res_views.stdout

    md_in_docs = docs / "generated_view.md"
    md_in_docs.write_text(base_md.format(invented="99 regions"), encoding="utf-8")
    res_self = _run_gate(spec, docs, md_in_docs, 3, "text")
    assert res_self.returncode == 1
    assert "NUMBER_DRIFT" in res_self.stdout


def test_rejects_changed_ask_owner_or_decision(tmp_path: Path) -> None:
    """Finding 2: Changing ASK owner, decision verb/object, or timing must fail even when numbers match."""
    spec, docs = _write_layer1(tmp_path)
    for label, old, new in (
        ("owner", "VP Operations", "VP Finance"),
        ("verb", "Approve €1.4M", "Defer €1.4M"),
        ("object", "Phase 1 budget", "Phase 1 hardware"),
    ):
        view = tmp_path / f"ask_{label}.html"
        view.write_text(_clean_layer2_html().replace(old, new), encoding="utf-8")
        res = _run_gate(spec, docs, view, 2, "html")
        assert res.returncode == 1, f"{label} change unexpectedly passed: {res.stdout}"
        assert "CHANGED_ASK" in res.stdout

    # Non-numeric timing change (by: Q1 -> by: Q3)
    spec.write_text(spec.read_text(encoding="utf-8").replace("by: 2026-12-15", "by: Q1"), encoding="utf-8")
    timing_view = tmp_path / "ask_timing.html"
    timing_view.write_text(_clean_layer2_html().replace("by: 2026-12-15", "by: Q3"), encoding="utf-8")
    res_timing = _run_gate(spec, docs, timing_view, 2, "html")
    assert res_timing.returncode == 1
    assert "CHANGED_ASK" in res_timing.stdout


def _make_pptx(path: Path, slides_spec: list[tuple[str, str, bool]]) -> None:
    """Create a minimal .pptx from (visible_text, notes_text, hidden) tuples."""
    from pptx import Presentation

    prs = Presentation()
    layout = prs.slide_layouts[1]
    for visible, notes, hidden in slides_spec:
        sl = prs.slides.add_slide(layout)
        sl.shapes.title.text = visible
        if notes:
            sl.notes_slide.notes_text_frame.text = notes
        if hidden:
            sl._element.set("show", "0")
    prs.save(str(path))


def test_pptx_speaker_notes_and_hidden_slide_do_not_satisfy_visible_ask(tmp_path: Path) -> None:
    """Finding 3: Speaker notes and hidden slides never satisfy ASK visibility; notes still checked for drift."""
    spec, docs = _write_layer1(tmp_path)
    common = "Protect $542M. Out of scope: Automated billing or invoice generation. OQ1: Which region hosts the failover replica? (blocking)"
    ask_txt = "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15."

    # 1. ASK-1 only in speaker notes -> MISSING_ASK
    notes_only = tmp_path / "notes_only.pptx"
    _make_pptx(notes_only, [(common, ask_txt, False)])
    res_notes = _run_gate(spec, docs, notes_only, 4, "pptx")
    assert res_notes.returncode == 1
    assert "MISSING_ASK" in res_notes.stdout

    # 2. ASK-1 only on a hidden slide -> MISSING_ASK
    hidden_ask = tmp_path / "hidden_ask.pptx"
    _make_pptx(hidden_ask, [(common, "", False), (ask_txt, "", True)])
    res_hidden = _run_gate(spec, docs, hidden_ask, 4, "pptx")
    assert res_hidden.returncode == 1
    assert "MISSING_ASK" in res_hidden.stdout

    # 3. Visible ASK-1 passes, but invented number in speaker notes still fails with NUMBER_DRIFT
    notes_drift = tmp_path / "notes_drift.pptx"
    _make_pptx(notes_drift, [(common, "Covers 87 sites in notes.", False), (ask_txt, "", False)])
    res_drift = _run_gate(spec, docs, notes_drift, 4, "pptx")
    assert res_drift.returncode == 1
    assert "NUMBER_DRIFT" in res_drift.stdout


def test_bound_metric_cell_and_inline_metric_reject_mixed_swapped_value(tmp_path: Path) -> None:
    """Finding 4: One valid value in a metric cell/block must not mask a swapped target or wrong unit."""
    spec, docs = _write_layer1(tmp_path)

    # 1. Bound cell has BOTH valid 30 and swapped 45
    mixed_cell = tmp_path / "mixed_cell.html"
    mixed_cell.write_text(
        _clean_layer2_html().replace('<td data-metric-level="good">30</td>', '<td data-metric-level="good">30 (target 45)</td>'),
        encoding="utf-8",
    )
    res_mixed = _run_gate(spec, docs, mixed_cell, 2, "html")
    assert res_mixed.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_mixed.stdout

    # 2. Bound cell has valid value 30 but wrong unit % instead of minutes
    bad_unit = tmp_path / "bad_unit.html"
    bad_unit.write_text(
        _clean_layer2_html().replace('<td data-metric-level="good">30</td>', '<td data-metric-level="good">30%</td>'),
        encoding="utf-8",
    )
    res_unit = _run_gate(spec, docs, bad_unit, 2, "html")
    assert res_unit.returncode == 1
    assert "METRIC_UNIT_DRIFT" in res_unit.stdout

    # 3. Inline text has valid OKR-1 value (120 minutes) AND swapped OKR-2 value (96%)
    inline_mix = tmp_path / "inline_mix.md"
    inline_mix.write_text(
        "OKR-1 triage target: 120 minutes today, 96% target.\n"
        "Out of scope: Automated billing or invoice generation.\n"
        "OQ1: Which region hosts the failover replica? (blocking)\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs — owner: VP Operations — by: 2026-12-15.\n",
        encoding="utf-8",
    )
    res_inline = _run_gate(spec, docs, inline_mix, 3, "text")
    assert res_inline.returncode == 1
    assert "METRIC_TARGET_SWAP" in res_inline.stdout


def test_rejects_swapped_component_versions(tmp_path: Path) -> None:
    """Finding 5: Swapping versions between stack components (Python 16.2 / PostgreSQL 3.12) must fail."""
    spec, docs = _write_layer1(tmp_path)
    view = tmp_path / "ver_swap.html"
    view.write_text(
        _clean_layer2_html().replace("Python 3.12 and PostgreSQL 16.2", "Python 16.2 and PostgreSQL 3.12"),
        encoding="utf-8",
    )
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 1
    assert "VERSION_SWAP" in res.stdout


def test_rejects_invented_signed_and_single_digit_figures(tmp_path: Path) -> None:
    """Finding 6: Signed figures, single-digit comparisons/units, and single-digit caption words must be checked."""
    spec, docs = _write_layer1(tmp_path)
    for label, snippet in (
        ("neg_pct", "Protect $542M (-15% variance)"),
        ("neg_single", "Protect $542M with -4 drift"),
        ("cmp_single", "Protect $542M with < 7 retries"),
        ("unit_single", "Protect $542M across 7 sites"),
    ):
        view = tmp_path / f"fig_{label}.html"
        view.write_text(_clean_layer2_html().replace("Protect $542M", snippet), encoding="utf-8")
        res = _run_gate(spec, docs, view, 2, "html")
        assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
        assert "NUMBER_DRIFT" in res.stdout

    # Single-digit English word in video captions (.srt)
    bad_srt = tmp_path / "single_word.srt"
    bad_srt.write_text(
        "1\n00:00:01,000 --> 00:00:04,000\n"
        "Alerts reach ninety-six percent across seven regions with minus three percent error.\n\n"
        "2\n00:00:04,500 --> 00:00:08,000\n"
        "We are not building automated billing or invoice generation.\n\n"
        "3\n00:00:08,500 --> 00:00:12,000\n"
        "OQ1 remains blocking on which region hosts the failover replica.\n\n"
        "4\n00:00:12,500 --> 00:00:16,000\n"
        "ASK-1: Approve €1.4M Phase 1 budget and 4 FTEs with VP Operations by 2026-12-15.\n",
        encoding="utf-8",
    )
    res_srt = _run_gate(spec, docs, bad_srt, 3, "text")
    assert res_srt.returncode == 1
    assert "NUMBER_DRIFT" in res_srt.stdout


def test_rejects_bare_blocking_oq_id_or_closed_status(tmp_path: Path) -> None:
    """Finding 7: Bare OQ ID mention or closed/resolved wording must not satisfy blocking OQ check."""
    spec, docs = _write_layer1(tmp_path)
    orig = '<p data-spec-id="OQ1">OQ1: Which region hosts the failover replica? (blocking)</p>'
    for label, repl in (
        ("bare_id", '<p data-spec-id="OQ1">See OQ1.</p>'),
        ("resolved", '<p data-spec-id="OQ1">OQ1: Failover replica region is resolved.</p>'),
        ("no_status", '<p data-spec-id="OQ1">OQ1: Failover replica region.</p>'),
    ):
        view = tmp_path / f"oq_{label}.html"
        view.write_text(_clean_layer2_html().replace(orig, repl), encoding="utf-8")
        res = _run_gate(spec, docs, view, 2, "html")
        assert res.returncode == 1, f"{label} unexpectedly passed: {res.stdout}"
        assert "DROPPED_BLOCKING_OQ" in res.stdout


def test_unrelated_negation_does_not_mask_reversed_rule(tmp_path: Path) -> None:
    """Finding 8: Negation in an unrelated neighboring sentence must not mask a reversed invariant or non-goal."""
    spec, docs = _write_layer1(tmp_path)

    # 1. Reversed INV-1 + unrelated negated sentence in the same <p>
    inv_view = tmp_path / "inv_masked.html"
    inv_view.write_text(
        _clean_layer2_html().replace(
            "INV-1: The pipeline must never expose raw PII to external APIs.",
            "INV-1: The pipeline exposes raw PII to external APIs. Legacy queues are not used.",
        ),
        encoding="utf-8",
    )
    res_inv = _run_gate(spec, docs, inv_view, 2, "html")
    assert res_inv.returncode == 1
    assert "POLARITY_FLIP" in res_inv.stdout

    # 2. Reversed non-goal + unrelated negated sentence in the same <p>
    ng_view = tmp_path / "ng_masked.html"
    ng_view.write_text(
        _clean_layer2_html().replace(
            "Out of scope: Automated billing or invoice generation.",
            "Automated billing or invoice generation is included in Phase 1. Mobile apps are not supported.",
        ),
        encoding="utf-8",
    )
    res_ng = _run_gate(spec, docs, ng_view, 2, "html")
    assert res_ng.returncode == 1
    assert "POLARITY_FLIP" in res_ng.stdout


def test_in_scope_bullets_under_boundaries_do_not_fail_clean_view(tmp_path: Path) -> None:
    """Finding 9: Positive in-scope bullets under Boundaries / Scope and non-goals must not be treated as non-goals."""
    spec, docs = _write_layer1(tmp_path)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "## Boundaries\n- Out: Automated billing or invoice generation [L4]",
            "## Boundaries\n"
            "### In scope (Now)\n"
            "- Real-time sensor telemetry ingestion\n"
            "- In: Alert triage dashboard\n"
            "### Out of scope\n"
            "- Automated billing or invoice generation [L4]",
        ),
        encoding="utf-8",
    )
    prd = docs / "prd.md"
    prd.write_text(
        prd.read_text(encoding="utf-8")
        + "\n## Scope and non-goals\n### Now\n- Replay evaluation harness\n### Non-goals\n- Automated billing or invoice generation\n",
        encoding="utf-8",
    )
    view = tmp_path / "clean_in_scope.html"
    view.write_text(_clean_layer2_html(), encoding="utf-8")
    res = _run_gate(spec, docs, view, 2, "html")
    assert res.returncode == 0, res.stdout + res.stderr
