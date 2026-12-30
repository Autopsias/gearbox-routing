# Layer 2 View: Technical / FDE Interactive HTML Blueprint

## Purpose and approved direction

The Layer 2 Technical Blueprint compiles canonical Layer 1 Markdown (`SPEC.md` and `docs/spec/*.md`) into one offline, self-contained HTML file for Forward-Deployed Engineers (FDEs), architects, and technical reviewers.

It implements **Direction A — Progressive-Disclosure Architecture Atlas** (approved at session `s02`):

- **Command hero:** brand lockup, metadata chips, Print/PDF button, endeavour title, outcome statement, and above-the-fold KPI strip derived from `OKR-N` targets.
- **Tab and anchor navigation:** filters panels (`All Sections`, `Architecture`, `OKRs & Asks`, `Seams`, `Failures & AI Evals`, `Requirements`, `Open Qs`) and expands target `<details>` drawers when clicking any cross-referenced ID (`#id-R1`, `#id-E01-FR-1`, `#id-D1`, `#id-OQ1`, `#id-ASK-1`, `#id-OKR-1`, `#id-INV-1`).
- **Progressive-disclosure drawers:** Architecture diagrams and Confirmed Asks open by default; deeper technical panels expand on demand and auto-expand during `beforeprint` for complete PDF output.

## Frozen CLI and branding

```bash
python3 skills/spec-builder/scripts/render_tech_blueprint.py \
  --spec <path-to-SPEC.md> \
  --docs <path-to-docs/spec-dir> \
  --out <output.html> \
  --brand auto|northwind-tech|neutral
```

- `--spec`: path to canonical `SPEC.md` (required; exits non-zero if missing).
- `--docs`: path to `docs/spec` directory (required; exits non-zero if missing).
- `--out`: destination HTML path (parent directories created automatically).
- `--brand`: strictly validated against `auto`, `northwind-tech`, and `neutral` (`contract.md` §11.2–11.3).
  - `auto` selects `northwind-tech` when Northwind context markers (`Northwind`, `northwind.example`, or `Internal`) appear in the resolved paths or Layer 1 documents; otherwise it selects `neutral`.
  - Both token sets live in `skills/spec-builder/assets/tech-blueprint.css` and are inlined into `<style>` at render time.

## Layer 1 inputs and optional `architecture.md` fallback

The renderer reads:

1. `SPEC.md` (required): frontmatter, `## Outcome`, `## Asks`, `## Requirements`, `## Boundaries`, `## Shared decisions`, `## Open questions`, `## Plans`.
2. `docs/spec/prd.md` (optional): `## Problem and users`, `## OKRs` (canonical 8-column table), `## Invariants`, `## Shared nouns and seams`, `## Journeys`, `## Open questions`.
3. `docs/spec/architecture.md` (optional): `## Design paradigm`, `## System diagrams and seams`, `## Decisions`, `## Stack`, `## Open questions`.
   - **Fallback when `architecture.md` is absent:** the Architecture & Shared Decisions panel renders `D<n>` rules directly from `SPEC.md ## Shared decisions` alongside any Mermaid diagrams present in `prd.md`, with an explicit structural note that `architecture.md` is absent.
4. `docs/spec/prd-epic-*.md` (optional, sorted by filename): `## Journeys and flows`, `## Failure modes, rules and edge cases`, `## Requirements`, `## Instrumentation`, `## Seams`, `## Product and AI specifics`, `## Open questions`.

## Canonical Mermaid diagram grammar

`skills/spec-builder/scripts/render_tech_blueprint_diagrams.py` parses every fenced ```` ```mermaid ```` block emitted by `prd`, `architecture`, and `prd-epic` modes and compiles it into one card (zero `<foreignObject>`, zero CDN scripts, strict HTML escaping). The card shows a **picture** first: boxes, groups and arrows in one inline `<svg>`. Below it, "The same as a list" opens the same content as HTML text.

| Mermaid header | Source sections | Supported syntax | The list below the picture |
|---|---|---|---|
| `flowchart` / `graph` (`TB`, `TD`, `LR`) | `architecture.md ## System diagrams and seams`, `prd.md ## Journeys`, `prd-epic-*.md ## Journeys and flows` | `subgraph Id["Label"] ... end`, nodes `A[Label]`, `A["Label"]`, `A(Label)`, `A[(Store)]`, `A[("Store")]`, `A{Decision}`, edges `-->`, `-->\|label\|`, `-->\|"label"\|`, `-- label -->`, `-.->`, `==>` | Grouped HTML node cards + inline SVG arrow rows |
| `sequenceDiagram` | `architecture.md ## System diagrams and seams`, `prd-epic-*.md ## Seams` | `participant Alias as Label`, `participant Name`, messages `->>`, `-->>`, `->`, `-->` | Actor strip + numbered message rows with solid/dashed inline SVG arrows |
| `stateDiagram-v2` / `stateDiagram` | `prd-epic-*.md ## Failure modes, rules and edge cases` | `[*] --> State`, `StateA --> StateB: trigger`, `StateA --> [*]` | State strip + transition rows with inline SVG arrows |
| `erDiagram` | `prd.md ## Shared nouns and seams` | `ENTITY_A \|\|--o{ ENTITY_B : relationship` (all standard crow's-foot connectors) | Entity strip + relationship rows showing cardinality and inline SVG arrows |
| `gantt` | `prd.md ## Deferred decisions and risks` | `section <name>`, `<Task> : <meta>` | Structured milestone rows (no picture) |

### The pictures

- `diagram_picture.py` measures the text and draws. `layout_diagram.cjs` gives the positions with `vendor/dagre` (pinned in `vendor-pin-dagre.json`). Both run when the page is built. The page itself holds no script from them.
- An arrow changes lane only between two ranks, so it never passes behind another box or label.
- In a label, `Name - detail` becomes a bold name with the detail below it.
- **Read the warnings.** The renderer prints `warning: a diagram line is not on the page: <line>` for each line that it cannot read. Correct the Markdown and render again before delivery.
- Without Node there is no picture. The card shows the list, and the renderer prints a warning.

### Technologies

`architecture.md ## Stack` appears below the diagrams as "Technologies, and why each one is there". Its table has the columns `Tool | Version | Why it is there | Source` (`mode-architecture.md`).

### Sources and levels

- A "Source" column shows the markers of its row, for example `L97 S34`. The page footer says what they mean.
- The badge of an OKR card names the target: `Target: good`, `Target: passable`, or `No level yet` when the table gives no figure. It never says that a level is reached.

### Offline diagram parity rules (`contract.md` §11.5)

1. **Zero CDN:** no external `<script>`, `<link>`, `@import`, remote fonts, or remote images.
2. **No `<foreignObject>`:** the labels of a picture are SVG `<text>` of 13px. The labels of the list are HTML (`>= 12px`). A picture keeps its size on a phone and scrolls inside its card, so its labels do not shrink.
3. **Unique SVG ID prefixes:** every diagram increments a document-wide index and prefixes all internal IDs and `url(#...)` references with `diag-<n>-` (for example `diag-1-arr-1`, `diag-2-arr-1`).
4. **Strict security (`securityLevel: strict`):** all Markdown and Mermaid text is escaped with `html.escape(..., quote=True)` before emission; raw HTML tags or event handlers in source text are never executed.
5. **Print-matched fonts:** `Verdana, Geneva, sans-serif` for prose and `"IBM Plex Mono", ui-monospace, ...` for IDs, numerals, and code across both screen and `@media print`.

## Semantic HTML fidelity hooks (`contract.md` §11.4)

`check_view_fidelity.py` reads these attributes directly:

- `data-spec-id`: exact Layer 1 ID (`R1`, `E01-FR-1`, `OKR-1`, `INV-1`, `D1`, `OQ1`, `E01-OQ-1`, `ASK-1`, `P1`).
- `data-spec-section`: canonical section slug (`outcome`, `asks`, `okrs`, `invariants`, `requirements`, `boundaries`, `shared-decisions`, `seams`, `failure-modes`, `instrumentation`, `open-questions`).
- `data-structural="true"`: decorative chrome, counters, step numbers, and layout labels excluded from Layer 1 fact checks.
- `data-metric-unit` and `data-metric-level` (`today`, `passable`, `good`, `excellent`): emitted on every OKR band value and KPI tile.

## Visual and accessibility QA checks

Before accepting changes to `skills/spec-builder/assets/tech-blueprint.css` or `skills/spec-builder/scripts/render_tech_blueprint.py`, run:

1. **Unit tests:** `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest -q skills/spec-builder/scripts/test_render_tech_blueprint.py skills/spec-builder/scripts/test_diagram_picture.py`
2. **SVG text audit:** `python3 skills/eli5/scripts/svg_text_audit.py <rendered.html>` (0 findings required, with two exceptions. `under the phone floor`: that rule is for a drawing that shrinks on a phone, and these pictures scroll. `crossed by vertical line` in a sequence picture: the label has its own ground over the line, and the audit does not see it).
3. **ui-craft staged frame & box-fit gate:**
   - Run `bash skills/ui-craft/scripts/stage.sh` directly and capture its printed directory `<W>`.
   - Capture frames at 1366px and 390px: `node skills/ui-craft/scripts/shoot.mjs --stage <W> <rendered.html> --out <dir> --name blueprint`.
   - Run strict box-fit checks at both widths: `node <W>/scripts/layout.mjs file://<rendered.html> --width 1366 --strict` and `--width 390 --strict` (exit 0 required at both widths).
4. **Playwright disclosure, label-floor, box-fit, and WCAG 4.5:1 contrast check:**
   - Open all `<details class="atlas-drawer">` disclosures at 1366px and 390px in both `northwind-tech` and `neutral` themes.
   - Verify zero horizontal overflow (`scrollWidth <= clientWidth`), every diagram label `>= 12px`, zero box clipping, and computed WCAG AA contrast `>= 4.5:1` for all visible text elements.
