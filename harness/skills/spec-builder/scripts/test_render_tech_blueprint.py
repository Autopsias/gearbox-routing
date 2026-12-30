#!/usr/bin/env python3
"""Unit tests for skills/spec-builder/scripts/render_tech_blueprint.py."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent / "render_tech_blueprint.py"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


SPEC_TEMPLATE = """---
endeavour: Spare Parts Lookup ({org_tag})
folder: "."
updated: 2026-12-03
log: docs/spec/log.md
documents: [docs/spec/prd.md]
---
# Spare Parts Lookup — specification

## Outcome
Technicians find stocked parts on the first stop without calling the warehouse. [L1]

## Asks
- ASK-1: Approve 6-week pilot environment and depot tablets — owner: Operations VP — by: 2026-12-15 [L2]

## Requirements
- R1: Technician searches by uppercase part number and sees warehouses with stock — shown by: spot check of 10 parts [L3]
- E01-FR-1: Intake blocks password-locked PDFs and names the file — shown by: locked PDF upload test [L4]

## Boundaries
- Out: Automated supplier purchase ordering [L5]

## Shared decisions
- D1: Single phone-friendly web app with no app-store binary — binds: P1, P2 — prevents: split release cycles [L6]
- D2: Shared stock table keyed by uppercase PART_NO — binds: P1, P2 — prevents: case-mismatch misses [L7]

## Open questions
- OQ1: Which regional depots join wave two? — not blocking
- OQ2: Confirm identity provider callback URL — blocking

## Plans
- P1: Lookup and intake core — covers: R1, E01-FR-1 — status: thin [L8]
"""

PRD_DOC = """---
template: prd
template_version: "2.0"
title: Spare Parts PRD
status: final
path: freeform
created: 2026-12-03
updated: 2026-12-03
log: docs/spec/log.md
---
# Spare Parts PRD

## Problem and users
Field technicians lose time driving to depots with zero stock. [L1]

## OKRs
| ID | Metric | Unit | Today | Passable | Good | Excellent | Source |
|---|---|---|---|---|---|---|---|
| OKR-1 | First-stop part hit rate | % | 62 | 85 | 92 | 98 | [L2] |
| OKR-2 | Clerk stock update time | seconds | 300 | 60 | 45 | 30 | [L3] |

- OKR-1 measurement: Monthly spot check by depot lead [L2]
- Confirmed ask: ASK-1 [L2]

## Invariants
- INV-1: Pass if zero-stock depots never appear as available (R1) [L4]

## Shared nouns and seams
| Noun | Meaning | Owner epic | Source |
|---|---|---|---|
| Part | Spare item keyed by uppercase PART_NO | E01 | [L5] |

```mermaid
erDiagram
    WAREHOUSE ||--o{ STOCK_COUNT : holds
    PART ||--o{ STOCK_COUNT : tracked_by
```

## Journeys
- UJ-1: Technician checks part stock before leaving depot (R1) [L6]

```mermaid
flowchart LR
    T[Technician at depot] --> L[Lookup part on phone]
    L --> W[Drive to warehouse with stock]
```
"""

ARCH_DOC = """---
template: architecture
template_version: "2.0"
title: Spare Parts Architecture
status: final
path: freeform
created: 2026-12-03
updated: 2026-12-03
log: docs/spec/log.md
---
# Spare Parts Architecture

## Design paradigm
One mobile web application backed by a shared relational stock ledger. [L6]

## System diagrams and seams
```mermaid
flowchart TB
    Tech["Field Technician - Phone browser"]
    subgraph SparePartsApp["Spare Parts Web App (System Boundary)"]
        Lookup["Lookup View (P1) - Read-only search"]
        Store[("Shared Stock Table - Key: PART_NO")]
    end
    Tech -->|"Search part number"| Lookup
    Lookup -->|"Read counts"| Store
```

```mermaid
sequenceDiagram
    participant Clerk as Warehouse Clerk
    participant Store as Shared Stock Table
    participant Tech as Field Technician
    Clerk->>Store: Upsert stock row by PART_NO
    Tech->>Store: Query PART_NO from depot
    Store-->>Tech: Warehouses holding stock
```

| Seam | Producer | Consumer | Contract | Failure boundary | Source |
|---|---|---|---|---|---|
| Stock record | Update (P2) | Lookup (P1) | Shared table keyed by PART_NO | Stale read if write fails | [L7] |

## Decisions
- D1: Single phone-friendly web app with no app-store binary — binds: P1, P2 — prevents: split release cycles [L6]
- D2: Shared stock table keyed by uppercase PART_NO — binds: P1, P2 — prevents: case-mismatch misses [L7]
"""

EPIC_DOC = """---
template: prd-epic
template_version: "1.0"
title: Epic E01 Intake & Verification
status: final
path: freeform
created: 2026-12-03
updated: 2026-12-03
log: docs/spec/log.md
---
# Epic E01 Intake & Verification

## Context
Deepens E01 from docs/spec/prd.md under OKR-1 and INV-1. [L8]

## Journeys and flows
- E01-UJ-1: Analyst uploads manifest and reviews extraction status (E01-FR-1) [L8]

```mermaid
flowchart TD
    A[Analyst uploads manifest] --> B{Format valid?}
    B -- Yes --> C[Parse rows and index parts]
    B -- No --> D[Show exact file error]
```

## Failure modes, rules and edge cases
```mermaid
stateDiagram-v2
    [*] --> Queued
    Queued --> Extracting: worker claims job
    Extracting --> Ready: citations verified
    Extracting --> Failed: parser timeout
    Failed --> Queued: owner retries upload
```

| Beat / Trigger | Rule or Failure Mode | User-Visible Outcome | Recovery / Guardrail | Source |
|---|---|---|---|---|
| Upload PDF | Password-locked file | Upload blocked naming file | Owner unlocks and retries | [L9] |

## Requirements
- E01-FR-1: Intake blocks password-locked PDFs and names the file — shown by: locked PDF upload test [L4]

## Instrumentation
- Emit `intake.parse.completed` with duration and status on every job [L10]

## Seams
```mermaid
sequenceDiagram
    participant Intake as Epic E01 Intake
    participant Vault as Document Store
    Intake->>Vault: Store encrypted upload
    Vault-->>Intake: Return document handle
```

## Product and AI specifics
| Dimension | Ship Threshold | Rollback Trigger | Fallback Behavior | Source |
|---|---|---|---|---|
| Citation precision | >= 95% exact page match | < 90% on weekly sample | Flag claim as unverified | [L11] |

## Open questions
- E01-OQ-1: Maximum batch upload size in MB? — blocking
"""


def _write_full_endeavour(root: Path, include_arch: bool = True, northwind_marker: bool = True) -> tuple[Path, Path]:
    docs = root / "docs" / "spec"
    docs.mkdir(parents=True, exist_ok=True)
    org_tag = "Northwind Technology (Internal)" if northwind_marker else "Acme Field Ops"
    spec = root / "SPEC.md"
    spec.write_text(SPEC_TEMPLATE.format(org_tag=org_tag), encoding="utf-8")
    (docs / "prd.md").write_text(PRD_DOC, encoding="utf-8")
    if include_arch:
        (docs / "architecture.md").write_text(ARCH_DOC, encoding="utf-8")
    (docs / "prd-epic-intake.md").write_text(EPIC_DOC, encoding="utf-8")
    return spec, docs


def test_render_without_architecture_doc(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=False, northwind_marker=False)
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "auto")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")
    assert 'data-brand="neutral"' in html_text
    assert "No docs/spec/architecture.md present" in html_text
    assert 'data-spec-id="D1"' in html_text
    assert 'data-spec-id="D2"' in html_text
    assert "Single phone-friendly web app" in html_text
    assert 'data-spec-section="shared-decisions"' in html_text


def test_render_canonical_mermaid_fences(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=True)
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "auto")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")

    # Auto-detected Northwind brand
    assert 'data-brand="northwind-tech"' in html_text
    # All s03/s04 Mermaid fence types rendered as HTML-over-SVG diagrams
    assert "Spare Parts Web App (System Boundary)" in html_text
    assert "Warehouse Clerk" in html_text
    assert "WAREHOUSE" in html_text and "STOCK_COUNT" in html_text
    assert "Format valid?" in html_text
    assert "worker claims job" in html_text
    assert "Store encrypted upload" in html_text
    # Offline diagram parity: zero foreignObject, unique diag-<n>- SVG IDs, zero duplicate IDs
    assert "<foreignObject" not in html_text
    assert "diag-1-arr-1" in html_text
    assert "diag-2-arr-1" in html_text
    assert "diag-5-arr-1" in html_text
    all_ids = re.findall(r'(?<![-\w])id="([^"]+)"', html_text)
    assert len(all_ids) == len(set(all_ids)), f"duplicate HTML/SVG IDs found: {len(all_ids)} vs {len(set(all_ids))}"


def test_frozen_semantic_hooks_and_anchors(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=True)
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "northwind-tech")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")

    for section in ("outcome", "asks", "okrs", "invariants", "requirements", "boundaries", "shared-decisions", "seams", "failure-modes", "instrumentation", "open-questions"):
        assert f'data-spec-section="{section}"' in html_text
    for spec_id in ("ASK-1", "OKR-1", "OKR-2", "INV-1", "R1", "E01-FR-1", "D1", "OQ1", "E01-OQ-1", "P1"):
        assert f'data-spec-id="{spec_id}"' in html_text
        assert f'id="id-{spec_id}"' in html_text
    for level in ("today", "passable", "good", "excellent"):
        assert f'data-metric-level="{level}"' in html_text
    assert 'data-metric-unit="%"' in html_text
    assert 'data-metric-unit="seconds"' in html_text
    assert 'data-structural="true"' in html_text
    assert 'href="#id-R1"' in html_text


def test_zero_cdn_and_strict_escaping(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=False)
    # Inject raw HTML/XSS attempt into a Mermaid diagram and prose to verify strict escaping
    arch = docs / "architecture.md"
    arch.write_text(
        arch.read_text(encoding="utf-8").replace(
            "## Decisions",
            '```mermaid\nflowchart LR\n    X["<script>alert(1)</script>"] --> Y["<img src=x onerror=alert(2)>"]\n```\n\n## Decisions',
        ),
        encoding="utf-8",
    )
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")

    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert "onerror=alert(2)" not in html_text or "&lt;img" in html_text
    assert not re.search(r'(?:src|href)\s*=\s*["\']https?://', html_text, re.I)
    assert "@import" not in html_text
    assert "@media print" in html_text
    assert "beforeprint" in html_text


@pytest.mark.parametrize(
    ("extra_args", "expected_err"),
    [
        (["--brand", "northwind"], "invalid choice"),
        (["--brand", "invalid-theme"], "invalid choice"),
    ],
)
def test_invalid_brand_rejected(tmp_path: Path, extra_args: list[str], expected_err: str) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=False, northwind_marker=False)
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), *extra_args)
    assert res.returncode != 0
    assert expected_err in res.stderr


def test_missing_inputs_fail_cleanly(tmp_path: Path) -> None:
    res = _run_cli("--spec", str(tmp_path / "missing.md"), "--docs", str(tmp_path), "--out", str(tmp_path / "out.html"))
    assert res.returncode != 0
    assert "SPEC file not found" in res.stderr


def test_escaped_pipes_and_deferred_gantt_and_long_actor_wrap(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=True)
    prd = docs / "prd.md"
    prd_text = prd.read_text(encoding="utf-8").replace(
        "| OKR-1 | First-stop part hit rate | % | 62 | 85 | 92 | 98 | [L2] |",
        r"| OKR-1 | First-stop \| express hit rate | % | 62 | 85 | 92 | 98 | [L2] |",
    )
    prd_text += """
## Deferred decisions and risks
| Item | Trigger | Owner |
|---|---|---|
| Offline bay sync | North-region pilot | Depot lead |

```mermaid
gantt
    title Pilot Milestones
    dateFormat YYYY-MM-DD
    section Wave 1
    Pilot launch :milestone, m1, 2027-03-01, 0d
```
"""
    prd.write_text(prd_text, encoding="utf-8")

    long_actor = "EnterpriseDocumentVerificationOrchestratorServiceV2"
    arch = docs / "architecture.md"
    arch.write_text(
        arch.read_text(encoding="utf-8").replace(
            "participant Clerk as Warehouse Clerk",
            f"participant Clerk as {long_actor}",
        ),
        encoding="utf-8",
    )

    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "northwind-tech")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")

    # Escaped pipe unescaped and OKR metric bands not shifted
    assert "First-stop | express hit rate" in html_text
    assert r"First-stop \|" not in html_text
    assert 'data-metric-unit="%" data-metric-level="today">62</span>' in html_text
    assert 'data-metric-unit="%" data-metric-level="passable">85</span>' in html_text
    assert 'data-metric-unit="%" data-metric-level="good">92</span>' in html_text
    assert 'data-metric-unit="%" data-metric-level="excellent">98</span>' in html_text

    # PRD Deferred decisions and risks gantt diagram rendered
    assert "Milestone Timeline 1 (prd.md)" in html_text
    assert "Wave 1 · Pilot launch" in html_text
    assert 'class="gantt-row"' in html_text

    # Long unbroken actor rendered and CSS wrapping rules present
    assert long_actor in html_text
    assert "overflow-wrap: anywhere;" in html_text
    assert "word-break: break-word;" in html_text
    assert "max-width: 100%;" in html_text


def test_unrecognized_mermaid_journey_fallback_pre_wraps(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=True)
    long_journey_line = "    " + ("FieldTechnicianDepotLookupVerificationStep" * 6) + "_EndToEndTraceability1: 5: Tech"
    assert len(long_journey_line) == 287
    arch = docs / "architecture.md"
    arch.write_text(
        arch.read_text(encoding="utf-8").replace(
            "## Decisions",
            f"```mermaid\njourney\n    title Field Lookup Journey\n    section Depot\n{long_journey_line}\n```\n\n## Decisions",
        ),
        encoding="utf-8",
    )
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "northwind-tech")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")

    assert '<pre class="diagram-fallback"><code>journey' in html_text
    assert long_journey_line in html_text
    assert "white-space: pre-wrap;" in html_text
    assert "overflow-wrap: anywhere;" in html_text
    assert "word-break: break-word;" in html_text
    assert "max-width: 100%;" in html_text
    assert "box-sizing: border-box;" in html_text


def test_boundaries_preserve_scope_subheadings(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=False, northwind_marker=False)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "## Boundaries\n- Out: Automated supplier purchase ordering [L5]",
            "## Boundaries\n"
            "### Now\n"
            "- Uppercase part lookup across regional depots\n"
            "### Later\n"
            "- Barcode scanner integration\n"
            "### Never\n"
            "- Automated supplier purchase ordering [L5]",
        ),
        encoding="utf-8",
    )
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")
    now_pos = html_text.find('<h4 class="scope-heading">Now</h4>')
    later_pos = html_text.find('<h4 class="scope-heading">Later</h4>')
    never_pos = html_text.find('<h4 class="scope-heading">Never</h4>')
    assert 0 < now_pos < later_pos < never_pos
    assert "Uppercase part lookup across regional depots" in html_text[now_pos:later_pos]
    assert "Barcode scanner integration" in html_text[later_pos:never_pos]
    assert "Automated supplier purchase ordering" in html_text[never_pos:]


def test_no_dangling_id_links_and_chained_flowchart_edges(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=False)
    arch = docs / "architecture.md"
    arch.write_text(
        arch.read_text(encoding="utf-8").replace(
            '    Tech -->|"Search part number"| Lookup\n    Lookup -->|"Read counts"| Store',
            "    Tech --> Lookup --> Store",
        ),
        encoding="utf-8",
    )
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")

    # Every internal #id-... link must point to a real HTML id in the document
    html_ids = set(re.findall(r'(?<![-\w])id="([^"]+)"', html_text))
    linked_ids = set(re.findall(r'href="#(id-[^"]+)"', html_text))
    assert linked_ids, "expected at least one internal #id-... link"
    assert linked_ids <= html_ids, f"dangling links: {sorted(linked_ids - html_ids)}"

    # Chained flowchart 'Tech --> Lookup --> Store' must emit both edges
    assert html_text.count("Field Technician - Phone browser") >= 2
    assert html_text.count("Shared Stock Table - Key: PART_NO") >= 2
    assert html_text.count("Lookup View (P1) - Read-only search") >= 3


def test_u46_oq_blocking_vs_open_badges(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=False)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "## Open questions\n"
            "- OQ1: Which regional depots join wave two? — not blocking\n"
            "- OQ2: Confirm identity provider callback URL — blocking",
            "## Open questions\n"
            "- OQ1: Wave two depots? — not blocking\n"
            "- OQ2: Legacy blocker — blocking\n"
            "- OQ3: Structured this-doc — owner: Lead — blocks: this-doc\n"
            "- OQ4: Structured current — blocks: current\n"
            "- OQ5: Structured final — blocks: final\n"
            "- OQ6: Structured gate — blocks: gate\n"
            "- OQ7: Structured the gate — blocks: the gate\n"
            "- OQ8: Informal blocker (Blocks: this-doc)\n"
            "- OQ9: Ambiguous fail-closed — blocks: mystery-target\n"
            "- OQ10: Explicitly nothing — owner: Ops — blocks: nothing\n"
            "- OQ11: Explicitly none — blocks: none\n"
            "- OQ12: Later phase — blocks: P5\n"
            "- OQ13: Later plan — blocks: plan-b\n"
            "- OQ14: Named gate — blocks: gate-2\n"
            "- OQ15: Later session — blocks: s04\n"
            "- OQ16: Later build — blocks: build\n"
            "- OQ17: Later ship — blocks: ship\n"
            "- OQ18: Later launch — blocks: launch\n"
            "- OQ19: Later generic — blocks: later\n"
            "- OQ20: closed by L9\n"
            "- OQ22: Empty trailing blocker — blocks:\n"
            "- OQ23: Empty mid-line blocker — blocks: — owner: QA\n"
            "- OQ24: Empty tight mid-line blocker — blocks:— owner: QA\n"
            "- OQ25: Empty parenthetical blocker (blocks:)",
        ),
        encoding="utf-8",
    )
    (docs / "prd.md").write_text(
        (docs / "prd.md").read_text(encoding="utf-8")
        + "\n## Open questions\n- OQ21: Matches prd stem — blocks: prd\n",
        encoding="utf-8",
    )
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")

    def _status_for(oqid: str) -> str:
        m = re.search(rf'id="id-{oqid}".*?<td data-label="Status">([^<]+)</td>', html_text, re.S)
        assert m, f"missing row for {oqid}"
        return m.group(1).strip()

    for bid in ("OQ2", "OQ3", "OQ4", "OQ5", "OQ6", "OQ7", "OQ8", "OQ9", "OQ21", "OQ22", "OQ23", "OQ24", "OQ25"):
        assert _status_for(bid) == "BLOCKING", f"{bid} should be BLOCKING"
    for oid in ("OQ1", "OQ10", "OQ11", "OQ12", "OQ13", "OQ14", "OQ15", "OQ16", "OQ17", "OQ18", "OQ19"):
        assert _status_for(oid) == "OPEN", f"{oid} should be OPEN"
    assert _status_for("OQ20") == "CLOSED"


def test_frontmatter_classification_rendered_with_structural_attr(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=False, northwind_marker=False)
    out = tmp_path / "blueprint-no-cls.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res.returncode == 0, res.stderr
    assert "classification-pill" not in out.read_text(encoding="utf-8")

    spec.write_text(
        spec.read_text(encoding="utf-8").replace("updated: 2026-12-03\n", "updated: 2026-12-03\nclassification: Internal\n"),
        encoding="utf-8",
    )
    out_cls = tmp_path / "blueprint-cls.html"
    res2 = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out_cls), "--brand", "neutral")
    assert res2.returncode == 0, res2.stderr
    html_cls = out_cls.read_text(encoding="utf-8")
    assert '<span class="chip classification-pill" data-structural="true">Classification: Internal</span>' in html_cls
    assert '<span class="classification-mark" data-structural="true">Classification: Internal</span>' in html_cls


def test_data_added_overwrite_warning(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path, include_arch=False, northwind_marker=False)
    out = tmp_path / "blueprint.html"
    res_first = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res_first.returncode == 0
    assert "data-added" not in res_first.stderr

    out.write_text(
        out.read_text(encoding="utf-8")
        + '<p>Describe the data-added marker in the instructions.</p>'
        + '<!-- <div data-added="true">commented out</div> -->'
        + '<p title="data-added">attr value only</p>',
        encoding="utf-8",
    )
    res_prose = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res_prose.returncode == 0
    assert "data-added" not in res_prose.stderr

    out.write_text(
        out.read_text(encoding="utf-8")
        + '<section data-added="true">Hand note 1</section><p data-added>Hand note 2</p>',
        encoding="utf-8",
    )
    res_overwrite = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res_overwrite.returncode == 0
    assert "data-added" in res_overwrite.stderr
    assert "2" in res_overwrite.stderr
    assert "Hand note 1" not in out.read_text(encoding="utf-8")


_DOM_CLICK_HARNESS_TMPL = """<!DOCTYPE html>
<html><body><div id="result">PENDING</div>
<script>
const BP_HTML = __BP_JSON__;
function probeFrame(frame) {
  return new Promise((resolve, reject) => {
    frame.addEventListener("load", () => {
      try {
        const doc = frame.contentDocument;
        const win = frame.contentWindow;
        const beforeHref = win.location.href;
        const target = doc.getElementById("id-R1");
        const panel = target.closest(".atlas-panel");
        const drawer = target.closest("details.atlas-drawer");
        panel.classList.add("hidden-by-tab");
        drawer.open = false;
        let scrollCall = null;
        target.scrollIntoView = function (opts) {
          scrollCall = {
            opts: opts,
            drawerOpenAtScroll: drawer.open,
            panelVisibleAtScroll: !panel.classList.contains("hidden-by-tab"),
          };
        };
        const link = doc.querySelector("a[href='#id-R1']");
        const ev = new win.MouseEvent("click", { bubbles: true, cancelable: true });
        link.dispatchEvent(ev);

        drawer.open = false;
        const encLink = doc.createElement("a");
        encLink.setAttribute("href", "#id-R%31");
        encLink.textContent = "R1";
        doc.body.appendChild(encLink);
        let encScroll = false;
        target.scrollIntoView = function () { encScroll = drawer.open; };
        const encEv = new win.MouseEvent("click", { bubbles: true, cancelable: true });
        encLink.firstChild.dispatchEvent(encEv);

        let bareTextErr = null;
        try {
          const tn = doc.createTextNode("plain");
          doc.body.appendChild(tn);
          tn.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true }));
        } catch (e) {
          bareTextErr = String(e);
        }
        resolve({
          defaultPrevented: ev.defaultPrevented,
          scrollCall: scrollCall,
          locationUnchanged: win.location.href === beforeHref,
          encTextNodePrevented: encEv.defaultPrevented,
          encTextNodeScrolledWithOpenDrawer: encScroll,
          bareTextErr: bareTextErr,
        });
      } catch (err) {
        reject(err);
      }
    });
  });
}
(async () => {
  try {
    const fSrcdoc = document.createElement("iframe");
    fSrcdoc.srcdoc = BP_HTML;
    const p1 = probeFrame(fSrcdoc);
    document.body.appendChild(fSrcdoc);

    const fBlob = document.createElement("iframe");
    fBlob.src = URL.createObjectURL(new Blob([BP_HTML], { type: "text/html" }));
    const p2 = probeFrame(fBlob);
    document.body.appendChild(fBlob);

    const [srcdocRes, blobRes] = await Promise.all([p1, p2]);
    document.getElementById("result").textContent = JSON.stringify({ srcdoc: srcdocRes, blob: blobRes });
  } catch (err) {
    document.getElementById("result").textContent = JSON.stringify({ error: String(err) });
  }
})();
</script></body></html>"""


def _run_chrome_dom_harness(chrome_bin: str, blueprint_html: str) -> dict[str, object]:
    import http.server
    import json
    import threading

    bp_json = json.dumps(blueprint_html).replace("</", "<\\/")
    harness_html = _DOM_CLICK_HARNESS_TMPL.replace("__BP_JSON__", bp_json)

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = harness_html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        proc = subprocess.run(
            [
                chrome_bin,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--virtual-time-budget=3000",
                "--dump-dom",
                f"http://127.0.0.1:{port}/harness.html",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert proc.returncode == 0, proc.stderr
    m = re.search(r'<div id="result">(.*?)</div>', proc.stdout, re.S)
    assert m, f"missing #result in Chrome DOM output: {proc.stdout[:500]}"
    return json.loads(m.group(1))


def test_dom_click_blob_and_srcdoc_and_text_node_guard(tmp_path: Path) -> None:
    import shutil

    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=False)
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")

    scrub = subprocess.run(
        [sys.executable, str(SCRIPT.parent / "scrub_views.py"), str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert scrub.returncode == 0, scrub.stdout + scrub.stderr

    chrome_candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
    ]
    chrome_bin = next((c for c in chrome_candidates if c and Path(c).is_file()), None)
    assert chrome_bin, "headless Chrome is required for blob: and srcdoc DOM click verification"

    payload = _run_chrome_dom_harness(chrome_bin, html_text)
    assert "error" not in payload, payload
    for mode in ("srcdoc", "blob"):
        r = payload[mode]
        assert isinstance(r, dict)
        assert r["defaultPrevented"] is True, (mode, r)
        assert r["locationUnchanged"] is True, (mode, r)
        assert r["scrollCall"] is not None, (mode, r)
        assert r["scrollCall"]["drawerOpenAtScroll"] is True, (mode, r)
        assert r["scrollCall"]["panelVisibleAtScroll"] is True, (mode, r)
        assert r["scrollCall"]["opts"] == {"behavior": "smooth", "block": "start"}, (mode, r)
        assert r["encTextNodePrevented"] is True, (mode, r)
        assert r["encTextNodeScrolledWithOpenDrawer"] is True, (mode, r)
        assert r["bareTextErr"] is None, (mode, r)


def test_cross_doc_oq1_collision_and_epic_template_blocking(tmp_path: Path) -> None:
    """Bugs 3 & 4: Cross-doc OQ1 collision keeps blocking OQ with unique ids; epic frontmatter template blocks."""
    spec, docs = _write_full_endeavour(tmp_path, include_arch=True, northwind_marker=False)
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "- OQ1: Which regional depots join wave two? — not blocking\n"
            "- OQ2: Confirm identity provider callback URL — blocking",
            "- OQ1: closed by L1",
        ),
        encoding="utf-8",
    )
    (docs / "architecture.md").write_text(
        (docs / "architecture.md").read_text(encoding="utf-8")
        + "\n## Open questions\n- OQ1: Which database? — blocking\n",
        encoding="utf-8",
    )
    (docs / "prd-epic-foo.md").write_text(
        "---\ntemplate: prd-epic\ntitle: Foo Epic\nstatus: draft\n---\n"
        "## Open questions\n- OQ3: Which queue? — owner: Arch — blocks: prd-epic\n",
        encoding="utf-8",
    )
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert res.returncode == 0, res.stderr
    html_text = out.read_text(encoding="utf-8")
    assert "Which database?" in html_text
    assert re.search(r"Which database\?.*?BLOCKING", html_text, re.S)
    assert re.search(r"Which queue\?.*?BLOCKING", html_text, re.S)
    ids = re.findall(r'(?<=\s)id="([^"]+)"', html_text)
    assert len(ids) == len(set(ids)), f"Duplicate id attributes: {[i for i in ids if ids.count(i) > 1]}"
