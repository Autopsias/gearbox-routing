#!/usr/bin/env python3
"""Tests for generalized CONTROL.html generator foundation (U45 v1)."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import control_parse  # noqa: E402
import render_control  # noqa: E402

EXT_URL_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://|//+[A-Za-z0-9][A-Za-z0-9.-]*(?:\.[A-Za-z0-9-]+|:\d+|/)|@import\b|<link[^>]+href=|<script[^>]+src=",
    re.I,
)
ABS_PATH_RE = re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\)")
HREF_HASH_RE = re.compile(r'href="#([^"]+)"')
ID_ATTR_RE = re.compile(r'(?<=\s)id="([^"]+)"')


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _assert_hygiene(html_out: str, root: Path) -> None:
    assert not EXT_URL_RE.search(html_out), "External URL or remote asset detected"
    assert "<!--" not in html_out and "-->" not in html_out, "HTML comment detected"
    assert not ABS_PATH_RE.search(html_out), "Absolute local host path leaked"
    assert str(root.resolve()) not in html_out, "Resolved temp path leaked"
    raw_ids = ID_ATTR_RE.findall(html_out)
    assert len(raw_ids) == len(set(raw_ids)), f"Duplicate id attributes: {[i for i in raw_ids if raw_ids.count(i) > 1]}"
    ids = set(raw_ids)
    hrefs = HREF_HASH_RE.findall(html_out)
    assert hrefs, "Expected internal #anchor links"
    missing = [h for h in hrefs if h not in ids]
    assert not missing, f"Broken internal #links: {missing}"
    assert 'data-compiled-from="' in html_out
    assert "Compiled from:" in html_out
    assert 'data-control-action="' in html_out
    assert 'data-item-id="' in html_out


def _make_stage1_after_prd(root: Path, northwind: bool = False) -> None:
    org_line = "Operated for Northwind Retail Logistics (Internal)." if northwind else "Operated for Harborlight Warehousing."
    _write(
        root / "SPEC.md",
        f"""---
endeavour: Harborlight Inventory Sync
folder: .
updated: 2026-12-01
log: docs/spec/log.md
documents: [docs/spec/prd.md]
---
# Harborlight Inventory Sync — specification

## Outcome
Keep warehouse stock counts accurate within 60 seconds across regional depots. {org_line} [L1]

## Asks
- ASK-1: Approve depot scanner budget — owner: Ops VP — by: 2026-12-15 [L2]

## Requirements
- R1: Ingest barcode scans offline and sync on reconnect — shown by: replay test [L3]
- R2: Flag stock discrepancies above 2% — shown by: alert suite [L4]

## Shared decisions
- D1: Append-only ledger for stock deltas — binds: P1 — prevents: silent overwrites [L5]

## Open questions
- OQ1: Confirm barcode format for legacy pallets — owner: Depot Lead — blocks: P1
- OQ2: closed by L6

## Plans
- P1: Core Sync Pipeline — covers: R1, R2 — status: thin
""",
    )
    _write(
        root / "docs/spec/prd.md",
        """---
template: prd
template_version: "2.0"
title: Harborlight Inventory Sync PRD
status: final
path: freeform
created: 2026-11-28
updated: 2026-12-01
log: docs/spec/log.md
---
# Harborlight Inventory Sync PRD

## OKRs
| ID | Metric | Unit | Today | Passable | Good | Excellent | Source |
|---|---|---|---|---|---|---|---|
| OKR-1 | Sync lag | seconds | 3600 | 120 | 60 | 15 | [L1] |

## Open questions
- OQ3: Confirm archive retention window — owner: Compliance — blocks: later
""",
    )
    _write(
        root / "docs/spec/log.md",
        """# Log — Harborlight Inventory Sync

## L1 · 2026-11-28 · prd · outcome · answer
Q: What is the target outcome?
A: "Keep warehouse stock counts accurate within 60 seconds."
""",
    )


def _add_stage2_review_held(root: Path, use_fallback: bool = False) -> None:
    rev_dir = root / ("review" if use_fallback else "docs/spec/review")
    _write(
        rev_dir / "gate-1-review.md",
        """---
title: Architecture Gate Review
status: held
---
# Architecture Gate Review
- HELD: Confirm retry queue storage cap before starting P1.
""",
    )
    spec_p = root / "SPEC.md"
    spec_p.write_text(
        spec_p.read_text(encoding="utf-8").replace(
            "## Open questions\n",
            "## Open questions\n- OQ4: Decide retry queue cap — owner: Platform — blocking\n",
        ),
        encoding="utf-8",
    )


def _add_plan(root: Path, slug: str, spec_ref_path: str, run_state: dict | None, plan_id: str = "P1", title: str = "Core Sync Pipeline") -> Path:
    pdir = root / "_plans" / slug
    _write(pdir / "manifest.json", json.dumps({"title": title, "sessions": [{"id": "s01"}, {"id": "s02"}]}))
    _write(pdir / "spec.json", json.dumps({"title": title, "spec_ref": {"path": spec_ref_path, "plan": plan_id}, "sessions": [{"id": "s01"}, {"id": "s02"}]}))
    if run_state is not None:
        _write(pdir / "run_state.json", json.dumps(run_state))
    return pdir


def test_stage1_after_prd(tmp_path: Path) -> None:
    root = tmp_path / "harborlight"
    _make_stage1_after_prd(root)
    html_out = render_control.render_control_html(root, brand_arg="auto", tz_name="UTC")
    _assert_hygiene(html_out, root)
    assert 'data-brand="neutral"' in html_out
    assert "Harborlight Inventory Sync" in html_out
    assert "OKR-1" in html_out
    assert "OQ1" in html_out and "OQ2" in html_out and "OQ3" in html_out


def test_stage2_after_review_held_and_fallback_review_dir(tmp_path: Path) -> None:
    for use_fallback in (False, True):
        root = tmp_path / f"harbor-rev-{use_fallback}"
        _make_stage1_after_prd(root)
        _add_stage2_review_held(root, use_fallback=use_fallback)
        html_out = render_control.render_control_html(root)
        _assert_hygiene(html_out, root)
        assert "Held review decision" in html_out
        assert "Architecture Gate Review" in html_out
        assert "OQ4" in html_out


def test_stage3_plan_running(tmp_path: Path) -> None:
    root = tmp_path / "harbor-run"
    _make_stage1_after_prd(root)
    spec_p = root / "SPEC.md"
    spec_p.write_text(spec_p.read_text(encoding="utf-8").replace("status: thin", "status: planned _plans/harbor-core-2026-12-01/"), encoding="utf-8")
    pdir = _add_plan(root, "harbor-core-2026-12-01", "SPEC.md", {"sessions": {"s01": {"status": "done"}, "s02": {"status": "running"}}})
    _write(pdir / "_closeouts/s01.json", json.dumps({"session": "s01", "result": "DONE"}))
    _write(pdir / "GRILL-LOG.md", "# Grill Log\nResolved storage format.\n")
    _write(pdir / "HARDEN_REPORT.md", "# Harden Report\nAll checks passed.\n")
    _write(pdir / "control_notes.json", json.dumps({"note": "Watch scanner replay latency in s02."}))
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert "1/2 sessions done" in html_out
    assert "Running plan P1" in html_out
    assert "GRILL-LOG.md" in html_out
    assert "HARDEN_REPORT.md" in html_out
    assert "Watch scanner replay latency in s02." in html_out


def test_stage4_plan_done(tmp_path: Path) -> None:
    root = tmp_path / "harbor-done"
    _make_stage1_after_prd(root)
    spec_p = root / "SPEC.md"
    spec_p.write_text(
        spec_p.read_text(encoding="utf-8").replace("status: thin", "status: planned _plans/harbor-core-2026-12-01/")
        + "\n## Results\n- R1: ACHIEVED — 2026-12-05 — _plans/harbor-core-2026-12-01/ — evidence: pytest\n"
        + "- R2: ACHIEVED — 2026-12-05 — _plans/harbor-core-2026-12-01/ — evidence: alert-check\n",
        encoding="utf-8",
    )
    _add_plan(root, "harbor-core-2026-12-01", "SPEC.md", {"sessions": {"s01": {"status": "done"}, "s02": {"status": "done"}}})
    _write(root / "docs/spec/views/harbor-blueprint.html", "<html><body>blueprint</body></html>")
    _write(root / "docs/spec/views/harbor-explainer.html", "<html><body>explainer</body></html>")
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert "2/2 sessions done" in html_out
    assert "ACHIEVED" in html_out
    assert "harbor-blueprint.html" in html_out
    assert "harbor-explainer.html" in html_out
    assert "All clear" in html_out


def test_edge_missing_spec_pre_prd(tmp_path: Path) -> None:
    root = tmp_path / "northwind-pre-prd"
    _write(
        root / "docs/spec/brief.md",
        """---
template: brief
title: Northwind Fleet Brief
status: draft
updated: 2026-12-01
---
# Northwind Fleet Brief
""",
    )
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert "Pre-PRD" in html_out
    assert "docs/spec/brief.md" in html_out


def test_edge_missing_run_state_is_planned_todo(tmp_path: Path) -> None:
    root = tmp_path / "solstice-planned"
    _make_stage1_after_prd(root)
    _add_plan(root, "solstice-p1-2026-12-02", "SPEC.md", run_state=None, plan_id="P1", title="Solstice Grid Phase 1")
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert "Planned (not yet executed" in html_out
    assert "Solstice Grid Phase 1" in html_out
    assert html_out.count('id="plan-P1"') == 1


def test_reg_duplicate_plan_anchors_unique(tmp_path: Path) -> None:
    root = tmp_path / "dup-plans"
    _make_stage1_after_prd(root)
    _add_plan(root, "p1-alpha", "SPEC.md", run_state=None, plan_id="P1", title="Alpha P1")
    _add_plan(root, "p1-beta", "SPEC.md", run_state=None, plan_id="P1", title="Beta P1")
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert 'id="plan-P1"' in html_out and 'id="plan-P1-p1-beta"' in html_out
    assert 'href="#plan-P1"' in html_out and 'href="#plan-P1-p1-beta"' in html_out


def test_reg_symlink_containment_blocks_external_reads(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _write(outside / "SPEC.md", "---\nendeavour: Leaked Secret Title\n---\n# Leaked\n")
    _write(outside / "log.md", '## L99 · 2026-12-01 · prd · x · answer\nA: "Leaked log entry"\n')
    _write(outside / "run_state.json", json.dumps({"sessions": {"s01": {"status": "done"}, "s02": {"status": "done"}}}))
    _write(outside / "notes.json", json.dumps({"note": "Leaked external note"}))
    root = tmp_path / "contained"
    _make_stage1_after_prd(root)
    pdir = _add_plan(root, "p1-sym", "SPEC.md", run_state=None)
    (root / "docs/spec/log.md").unlink()
    (root / "docs/spec/log.md").symlink_to(outside / "log.md")
    (pdir / "run_state.json").symlink_to(outside / "run_state.json")
    (pdir / "control_notes.json").symlink_to(outside / "notes.json")
    (root / "control_notes.json").symlink_to(outside / "notes.json")
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert "Leaked log entry" not in html_out
    assert "Leaked external note" not in html_out
    assert "2/2 sessions done" not in html_out
    root2 = tmp_path / "sym-spec"
    root2.mkdir()
    (root2 / "SPEC.md").symlink_to(outside / "SPEC.md")
    assert "Leaked Secret Title" not in render_control.render_control_html(root2)


def test_reg_compiled_from_tracks_all_rendered_inputs(tmp_path: Path) -> None:
    root = tmp_path / "stamp-check"
    _make_stage1_after_prd(root)
    pdir = _add_plan(root, "p1-stamp", "SPEC.md", {"sessions": {"s01": {"status": "done"}}})
    def _stamp() -> str:
        m = re.search(r'data-compiled-from="([^"]+)"', render_control.render_control_html(root))
        assert m
        return m.group(1)
    s0 = _stamp()
    _write(pdir / "control_notes.json", json.dumps({"note": "Note v1"}))
    s1 = _stamp()
    assert s1 != s0
    _write(pdir / "_closeouts/s01.json", json.dumps({"session": "s01"}))
    s2 = _stamp()
    assert s2 != s1
    _write(pdir / "GRILL-LOG.md", "# Grill\n")
    s3 = _stamp()
    assert s3 != s2
    _write(root / "docs/spec/views/brief.html", "<html>v1</html>")
    s4 = _stamp()
    assert s4 != s3
    vtarget = root / "docs/spec/views/brief.html"
    alias1 = root / "docs/spec/views/exec-a.html"
    alias1.symlink_to(vtarget)
    s5 = _stamp()
    assert s5 != s4
    alias1.unlink()
    (root / "docs/spec/views/exec-b.html").symlink_to(vtarget)
    s6 = _stamp()
    assert s6 != s5
    st = vtarget.stat()
    os.utime(vtarget, (st.st_atime, st.st_mtime - 3600))
    s7 = _stamp()
    assert s7 != s6
    prd_p = root / "docs/spec/prd.md"
    pst = prd_p.stat()
    os.utime(prd_p, (pst.st_atime, pst.st_mtime + 7200))
    s8 = _stamp()
    assert s8 != s7


def test_reg_external_urls_stripped_from_source_text(tmp_path: Path) -> None:
    root = tmp_path / "url-strip"
    _make_stage1_after_prd(root)
    spec_p = root / "SPEC.md"
    spec_p.write_text(
        spec_p.read_text(encoding="utf-8").replace(
            "60 seconds",
            "60 seconds (see https://example.com/runbook, ftp://example.test/runbook, //example.test/help, hthttp://tp://nested.test/x)",
        ),
        encoding="utf-8",
    )
    pdir = _add_plan(root, "p1-url", "SPEC.md", run_state=None)
    _write(pdir / "control_notes.json", json.dumps({"note": "Check http://internal.test/doc and s3://bucket.test/key"}))
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    for expected in ("example.com/runbook", "example.test/runbook", "example.test/help", "nested.test/x", "internal.test/doc", "bucket.test/key"):
        assert expected in html_out


def test_reg_file_row_anchors_unique_on_colliding_names(tmp_path: Path) -> None:
    root = tmp_path / "file-anchors"
    _make_stage1_after_prd(root)
    _write(root / "docs/spec/a.b.md", "---\ntitle: Doc Dot\nstatus: draft\n---\n# Doc Dot\n")
    _write(root / "docs/spec/a-b.md", "---\ntitle: Doc Dash\nstatus: draft\n---\n# Doc Dash\n")
    _write(root / "docs/spec/review/gate.1.md", "---\ntitle: Gate Dot\nstatus: held\n---\n- HELD: dot\n")
    _write(root / "docs/spec/review/gate-1.md", "---\ntitle: Gate Dash\nstatus: held\n---\n- HELD: dash\n")
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    doc_hrefs = re.findall(r'data-control-action="finalize-doc"[^>]*>.*?href="(#file-[^"]+)"', html_out)
    rev_hrefs = re.findall(r'data-control-action="resolve-review"[^>]*>.*?href="(#file-[^"]+)"', html_out)
    assert len(doc_hrefs) == 2 and len(set(doc_hrefs)) == 2
    assert len(rev_hrefs) == 2 and len(set(rev_hrefs)) == 2


def test_reg_invalid_and_foreign_plan_folders_dropped(tmp_path: Path) -> None:
    root = tmp_path / "invalid-plans"
    _make_stage1_after_prd(root)
    (root / "_plans/empty-dir").mkdir(parents=True)
    _add_plan(root, "foreign-plan", "other-endeavour/SPEC.md", run_state=None, plan_id="P2", title="Foreign Plan")
    spec_p = root / "SPEC.md"
    spec_p.write_text(
        spec_p.read_text(encoding="utf-8").replace("status: thin", "status: planned _plans/empty-dir/")
        + "- P2: Foreign Ref — covers: R2 — status: planned _plans/foreign-plan/\n",
        encoding="utf-8",
    )
    parsed = control_parse.parse_endeavour(root)
    by_id = {p["id"]: p for p in parsed["plans"]}
    assert by_id["P1"]["folder"] == "" and by_id["P2"]["folder"] == ""
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert 'data-control-action="start-plan"' not in html_out
    assert "_plans/empty-dir" not in html_out and "_plans/foreign-plan" not in html_out


def test_reg_foreign_spec_ref_dots_and_slashes_rejected(tmp_path: Path) -> None:
    root = tmp_path / "ref-scope"
    _make_stage1_after_prd(root)
    _add_plan(root, "p-rel-ok", "../../SPEC.md", run_state=None, plan_id="P1", title="Valid Relative Plan")
    _add_plan(root, "p-dotdot", "../SPEC.md", run_state=None, plan_id="P2", title="Parent Escape Plan")
    _add_plan(root, "p-abs", "/SPEC.md", run_state=None, plan_id="P3", title="Root Slash Plan")
    _add_plan(root, "p-deep", "../../../SPEC.md", run_state=None, plan_id="P4", title="Deep Escape Plan")
    titles = [p["title"] for p in control_parse.parse_endeavour(root)["plans"]]
    assert "Valid Relative Plan" in titles
    assert "Parent Escape Plan" not in titles
    assert "Root Slash Plan" not in titles
    assert "Deep Escape Plan" not in titles


def test_reg_blocked_plan_without_run_state_and_retired_sessions(tmp_path: Path) -> None:
    root = tmp_path / "blocked-and-retired"
    _make_stage1_after_prd(root)
    spec_p = root / "SPEC.md"
    spec_p.write_text(
        spec_p.read_text(encoding="utf-8").replace("status: thin", "status: blocked _plans/p1-blk/")
        + "- P2: Active Plan — covers: R2 — status: planned _plans/p2-ret/\n",
        encoding="utf-8",
    )
    _add_plan(root, "p1-blk", "SPEC.md", run_state=None, plan_id="P1", title="Blocked Plan")
    _add_plan(root, "p2-ret", "SPEC.md", {"sessions": {"s01": {"status": "done"}, "s99-old": {"status": "done"}, "s98-old": {"status": "blocked"}}}, plan_id="P2", title="Active Plan")
    parsed = control_parse.parse_endeavour(root)
    by_id = {p["id"]: p for p in parsed["plans"]}
    assert by_id["P1"]["status"] == "blocked"
    assert by_id["P2"]["status"] == "running" and by_id["P2"]["done_sessions"] == 1 and by_id["P2"]["total_sessions"] == 2
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert "Blocked plan P1" in html_out
    assert 'data-control-action="start-plan"' not in html_out
    assert "1/2 sessions done" in html_out


def test_reg_held_json_review_and_invalid_utf8_metadata(tmp_path: Path) -> None:
    root = tmp_path / "json-rev-utf8"
    _make_stage1_after_prd(root)
    _write(root / "docs/spec/review/gate-2.json", json.dumps({"title": "Security Gate", "verdict": "held", "summary": "Pending pen-test"}))
    _write(root / "docs/spec/review/gate-3.json", json.dumps({"title": "Perf Gate", "verdict": "needs_changes"}))
    pdir = _add_plan(root, "p1-bad", "SPEC.md", run_state=None, plan_id="P1", title="Bad UTF8 Plan")
    (pdir / "run_state.json").write_bytes(b"\xff\xfe\x00invalid-utf8")
    (root / "control_notes.json").write_bytes(b"\x80\x81bad")
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert "Held review decision" in html_out
    assert "Security Gate" in html_out and "Pending pen-test" in html_out
    assert "Perf Gate" in html_out
    assert "All clear" not in html_out


def test_edge_spec_ref_scoping_and_path_containment(tmp_path: Path) -> None:
    root = tmp_path / "alpha-endeavour"
    _make_stage1_after_prd(root)
    _add_plan(root, "alpha-plan-2026-12-01", "SPEC.md", run_state=None, plan_id="P1", title="Alpha Matching Plan")
    _add_plan(root, "beta-plan-2026-12-01", "other-endeavour/SPEC.md", run_state=None, plan_id="P9", title="Foreign Excluded Plan")
    outside = tmp_path / "escaped-plan"
    _write(outside / "manifest.json", json.dumps({"title": "Escaped Plan", "sessions": []}))
    spec_p = root / "SPEC.md"
    spec_p.write_text(
        spec_p.read_text(encoding="utf-8") + "\n- P2: Escaped — covers: R2 — status: planned ../escaped-plan\n",
        encoding="utf-8",
    )
    parsed = control_parse.parse_endeavour(root)
    titles = [p["title"] for p in parsed["plans"]]
    assert "Alpha Matching Plan" in titles
    assert "Foreign Excluded Plan" not in titles
    assert "Escaped Plan" not in titles
    html_out = render_control.render_control_html(root)
    _assert_hygiene(html_out, root)
    assert "../escaped-plan" not in html_out


def test_brand_auto_and_explicit_overrides(tmp_path: Path) -> None:
    neutral_root = tmp_path / "neutral-endeavour"
    _make_stage1_after_prd(neutral_root, northwind=False)
    northwind_root = tmp_path / "northwind-endeavour"
    _make_stage1_after_prd(northwind_root, northwind=True)
    assert 'data-brand="neutral"' in render_control.render_control_html(neutral_root, brand_arg="auto")
    assert 'data-brand="northwind"' in render_control.render_control_html(northwind_root, brand_arg="auto")
    assert 'data-brand="northwind"' in render_control.render_control_html(neutral_root, brand_arg="northwind")
    assert 'data-brand="neutral"' in render_control.render_control_html(northwind_root, brand_arg="neutral")


def test_cli_flags_and_default_out(tmp_path: Path) -> None:
    root = tmp_path / "cli-check"
    _make_stage1_after_prd(root)
    rc = render_control.main([str(root)])
    assert rc == 0
    default_out = root / "CONTROL.html"
    assert default_out.is_file()
    _assert_hygiene(default_out.read_text(encoding="utf-8"), root)

    custom_out = tmp_path / "custom" / "out.html"
    rc2 = render_control.main([str(root), "--out", str(custom_out), "--brand", "northwind", "--tz", "Europe/Lisbon"])
    assert rc2 == 0
    txt = custom_out.read_text(encoding="utf-8")
    assert 'data-brand="northwind"' in txt
    assert "Europe/Lisbon" in txt


def test_loc_caps_and_css_rules() -> None:
    parse_loc = len((SCRIPT_DIR / "control_parse.py").read_text(encoding="utf-8").splitlines())
    render_loc = len((SCRIPT_DIR / "render_control.py").read_text(encoding="utf-8").splitlines())
    css_text = (SCRIPT_DIR.parent / "assets" / "control.css").read_text(encoding="utf-8")
    css_loc = len(css_text.splitlines())
    test_loc = len(Path(__file__).read_text(encoding="utf-8").splitlines())
    assert parse_loc <= 300, f"control_parse.py is {parse_loc} LOC (>300)"
    assert css_loc <= 160, f"control.css is {css_loc} LOC (>160)"
    assert render_loc <= 350, f"render_control.py is {render_loc} LOC (>350)"
    assert test_loc <= 500, f"test_render_control.py is {test_loc} LOC (>500)"
    assert "scroll-padding-top" not in css_text
    sizes = [int(m) for m in re.findall(r"font-size:\s*(\d+)px", css_text)]
    assert sizes and min(sizes) >= 12, f"Found font-size < 12px: {sizes}"


def test_research_template_and_cross_doc_oq_collision(tmp_path: Path) -> None:
    assert control_parse._parse_oqs("- OQ1: Which? — owner: a — blocks: research-report", "docs/spec/research/2026-12-01-parser.md")[0]["status"] == "blocking"
    _write(tmp_path / "SPEC.md", "---\nendeavour: Collide\nupdated: 2026-12-01\n---\n## Open questions\n- OQ1: closed by L1\n")
    _write(tmp_path / "docs/spec/architecture.md", "---\ntemplate: architecture\nstatus: final\n---\n## Open questions\n- OQ1: Which database? — blocking\n")
    _write(tmp_path / "docs/spec/research/2026-12-01-parser.md", "---\ntemplate: research-report\nstatus: final\n---\n## Open questions\n- OQ2: Which parser? — owner: a — blocks: research-report\n")
    oqs, html_out = control_parse.parse_endeavour(tmp_path)["open_questions"], render_control.render_control_html(tmp_path)
    assert any(o["id"] == "OQ1" and o["status"] == "blocking" and "Which database" in o["text"] for o in oqs) and any(o["id"] == "OQ2" and o["status"] == "blocking" for o in oqs)
    assert "All clear" not in html_out and "Which database" in html_out
    _assert_hygiene(html_out, tmp_path)
