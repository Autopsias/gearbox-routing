# Mode: prd-epic

## Contents
- What it is
- Reads and writes
- Parent-linked vs standalone
- How the run goes
- Diagrams and structured tables
- SPEC.md registration and /plan-builder boundary
- Headless runs
- Rules for this mode

## What it is

The `prd-epic` mode deepens one complex capability into concrete user journeys, edge-case and failure rules, testable behavioral requirements, telemetry, cross-system seams, and domain guardrails (including AI evaluation gates). Template: `templates/prd-epic.md`. `SPEC.md` rules: `spec-format.md`. Shared engine rules: `engine.md`. Formats and invariants: `contract.md`.

Use `prd-epic` when a single capability carries multi-step journeys, non-trivial permission or failure rules, external seams, or model evaluation thresholds. Skip it when `docs/spec/prd.md` and `SPEC.md` already make the thin plan line unambiguous.

**Hard boundary with `/plan-builder`:** `prd-epic` never writes a story-slice map, a coverage matrix, session boundaries, or file-touch lists. Vertical slicing, `spec_ref`, item `covers`, and closing write-back belong exclusively to `/plan-builder`, `/plan-harden`, and `/plan-execute`.

## Reads and writes

- **Reads:** `<E>/VISION.md` (or `## Vision` in `<E>/STRATEGY.md`) first; parent `docs/spec/prd.md` and `SPEC.md` when present; relevant research reports or architecture notes if present; `docs/spec/log.md`; the owner's messages.
- **Writes:** `docs/spec/prd-epic-<slug>.md` (where `<slug>` is a short kebab-case capability name, e.g. `docs/spec/prd-epic-intake.md`), updates (or creates when absent during an interactive run) `<E>/SPEC.md`, appends to `docs/spec/log.md`, and applies owner-confirmed parent deltas to `docs/spec/prd.md` when a parent PRD exists.
- Multiple `prd-epic` files may live in one endeavour—one per deepened epic. Running `prd-epic` again for the same slug is an `update` of that file.

## Parent-linked vs standalone

Check `<E>/docs/spec/prd.md` at Start:

- **Parent-linked (parent `docs/spec/prd.md` exists):**
  - Anchor `## Context` to the parent PRD by file handle (`docs/spec/prd.md`) and epic ID (`E01`, `E02`, …). Cite inherited OKR bands (`OKR-N -> Passable | Good | Excellent`) and inherited invariants (`INV-N`) by ID instead of copying parent prose.
  - Prefix epic-local IDs with the epic handle: journeys `E0X-UJ-N`, functional requirements `E0X-FR-N`, and open questions `E0X-OQ-N`.
  - Offer `## Changes to parent` whenever epic discovery alters a shared noun, invariant, OKR band, sibling epic boundary, or shared decision (`D<n>`). Apply confirmed changes to `SPEC.md` first (`spec-format.md`), then to `docs/spec/prd.md`.
  - If `<E>/SPEC.md` does not yet exist (for example, when the parent `docs/spec/prd.md` came from a headless run), an interactive `prd-epic` run creates `<E>/SPEC.md` from the standard index template (`contract.md` §6.2) and registers its settled `E0X-FR-N` entries there (same as standalone `prd-epic`). If `<E>/SPEC.md` already exists, append and update it.
- **Standalone (no parent `docs/spec/prd.md`):**
  - Capture compact goal, actors, success bars, and non-goals in `## Context`.
  - Use unprefixed IDs: journeys `UJ-N`, functional requirements `FR-N`, and open questions `OQ<n>`.
  - If `<E>/SPEC.md` does not yet exist, create it using the standard index template (`contract.md` §6.2) and register each settled `FR-N` there. If `<E>/SPEC.md` already exists, append and update it.
  - Offer `## Changes to parent` only to decline it (`[SETTLED OUT] [L<n>]`) or skip it on headless runs (`Not offered. [ASSUMPTION]`).

## How the run goes

1. **Start and vision check.** Read `<E>/VISION.md` (or `STRATEGY.md` `## Vision`) before anything else (`engine.md`). Read `SPEC.md`, `docs/spec/prd.md`, and `docs/spec/log.md` if present. Read back purpose, reader, stakes, parent handle (or standalone), and active path (`freeform` default, 0–3 independent questions per turn). Log volunteered opening statements in `docs/spec/log.md` before writing any section.
2. **Create skeleton on disk.** Confirm the epic slug, create `docs/spec/prd-epic-<slug>.md` from `templates/prd-epic.md` with every section `[OPEN]` and `status: draft`, and give its path.
3. **Walk sections in `order`.** Ask focused, independent questions at each section's stance, log each owner answer in `docs/spec/log.md` before writing, and show the document as it settles (I6, I7):
   - **Context:** confirm parent epic ID, inherited `OKR-N` bands, inherited `INV-N` constraints, and epic-level non-goals (or standalone scope).
   - **Journeys and flows:** walk each primary journey (`E0X-UJ-N` or `UJ-N`) from actor and starting state through concrete beats to the value moment, then alternate branches and role differences. Add a Mermaid flowchart when flows branch.
   - **Failure modes, rules and edge cases:** walk every journey beat for input validation, permission checks, empty/error states, concurrency races, and dependency outages. Write a structured failure table and a Mermaid `stateDiagram-v2` when the capability has stateful lifecycles.
   - **Requirements:** distill testable behavioral requirements (`E0X-FR-N` or `FR-N`) from settled journeys and rules, each linked to its journey beat and paired with an observable check. Register every settled requirement in `SPEC.md ## Requirements` first, then write it in `docs/spec/prd-epic-<slug>.md`.
   - **Instrumentation:** name the production events, metrics, logs, and benchmarks that prove which OKR band shipped, plus who inspects them and how often. Any required signal that is not yet captured becomes a new `E0X-FR-N` (or `FR-N`) requirement before Close.
   - **Optional sections (`Seams`, `Product and AI specifics`, `Changes to parent`):** offer each when applicable. Record `[SETTLED OUT] [L<n>]` when the owner declines an optional section.
   - **Open questions (`## Open questions`):** record unresolved epic decisions as `- E0X-OQ-N: <question>` (or `- OQ<n>: <question>` when standalone), adding ` — blocking` when planning cannot start without the answer, plus any out-of-epic details routed to sibling epics.
4. **Prototypes** (`engine.md`, Prototypes): one thin path of kind `flow` through the main journey, and one of kind `output` for each AI answer, with at least two rows of the failure table in it. Take ship thresholds from its measured result or leave them open.
5. **Sync `SPEC.md`.** Add `docs/spec/prd-epic-<slug>.md` to `SPEC.md` frontmatter `documents:` list, confirm every `E0X-FR-N` (or `FR-N`) appears in `SPEC.md ## Requirements`, and ensure the applicable plan line in `SPEC.md ## Plans` lists every registered epic requirement ID in `covers:`.
6. **Close.** Follow `engine.md` Close: check length against the template limit (I12), run a fresh reader with only the epic document, name the three least-sure decisions, wait for owner confirmation before `status: final` (I11, I13), print the 3–5 line next-step recommendation from `references/endeavour-router.md`, and run **Domain Contract Sync** (`engine.md` Close step 6, `contract.md` section 12): on interactive `create`/`update` runs with shell access, sync newly settled epic entities, state lifecycles, failure rules/policies, and candidate guarded paths (in `data_notes`, never `runtime_guards`) into `$CONTRACT` with repo-root-relative `canonical_source` (omitting `canonical_source` on spec-only enums) and run `ontology_cli.py validate --contract "$CONTRACT"` (skipped on `headless`, `--intent validate`, and no-Bash runs).

## Diagrams and structured tables

`templates/prd-epic.md` is a pure comment-only skeleton (`check_doc.py --template-lint`). Use the patterns below inside the generated `docs/spec/prd-epic-<slug>.md`. Every table data row is a statement line and MUST carry a provenance marker (`[L<n>]`, `[S<n>]`, or `[ASSUMPTION]` with no digits).

### Branching journey flowchart (`## Journeys and flows`)

```mermaid
flowchart TD
    A[Analyst uploads deal packet] --> B{Format valid?}
    B -- Yes --> C[Parse clauses and index citations]
    B -- No --> D[Show exact file and page error]
    C --> E[Open findings queue for review]
```

### Lifecycle state diagram (`## Failure modes, rules and edge cases`)

```mermaid
stateDiagram-v2
    [*] --> Queued
    Queued --> Extracting: worker claims job
    Extracting --> Ready: citations verified
    Extracting --> Failed: parser or timeout error
    Failed --> Queued: owner retries upload
    Ready --> Archived: deal closed
```

### Failure modes and edge cases table (`## Failure modes, rules and edge cases`)

| Beat / Trigger | Rule or Failure Mode | User-Visible Outcome | Recovery / Guardrail | Source |
|---|---|---|---|---|
| Upload PDF | File exceeds size limit or is password-locked | Upload blocked with plain reason naming the file | Owner splits or unlocks file and retries | [L6] |
| Parallel edit | Two reviewers update the same finding at once | Second save warns of newer version | Reload latest finding and re-apply delta | [L7] |
| OCR outage | Extraction worker unreachable past timeout | Job moves to `Failed` with retry banner | Automatic retry queue; manual re-run button | [L8] |

### External or cross-epic sequence diagram (`## Seams`)

```mermaid
sequenceDiagram
    participant Intake as Epic E01 Intake
    participant Index as Citation Index
    participant Vault as Document Store
    Intake->>Vault: Store encrypted upload
    Vault-->>Intake: Return document handle
    Intake->>Index: Enqueue extraction job
    Index-->>Intake: Emit job-ready or job-failed event
```

### AI / LLM evaluation thresholds and fallbacks (`## Product and AI specifics`)

| Dimension | Ship Threshold | Rollback Trigger | Fallback Behavior | Source |
|---|---|---|---|---|
| Citation precision | >= 95% exact page match on golden set | < 90% on weekly sample | Flag claim as unverified; block export | [L12] |
| Model timeout | p95 response under 12 s | > 10% requests time out in 15 min | Return cached outline and offer retry | [L13] |
| Low confidence / refusal | Confidence score below owner bar | Refusal rate spikes above baseline | Route item to human review queue | [L14] |

Never invent threshold numbers: if the owner has not supplied a ship or rollback figure, record `open` in the cell and add an `E0X-OQ-N` (or `OQ<n>`) line in `## Open questions` (I3).

## SPEC.md registration and /plan-builder boundary

- **1-for-1 registration:** Every settled epic requirement in `## Requirements` is registered in `SPEC.md ## Requirements` under the exact same ID (`E0X-FR-N` when parent-linked, `FR-N` when standalone), pointing to its canonical text and citing its log entry:
  - Parent-linked: `- E01-FR-1: <testable capability> — shown by: <observable check> — canonical: docs/spec/prd-epic-<slug>.md#requirements [L<n>]`
  - Standalone: `- FR-1: <testable capability> — shown by: <observable check> — canonical: docs/spec/prd-epic-<slug>.md#requirements [L<n>]`
- **Plan line coverage:** Update the matching plan line in `SPEC.md ## Plans` so `covers:` includes every registered `E0X-FR-N` (or `FR-N`) ID that plan delivers.
- **ID grammar:** Epic requirement IDs must match `^[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+$` (each hyphenated segment starts with `[A-Z]`, so `E01-FR-1` passes while `E01-7-FR-1` fails).
- **No story slicing:** Do not create story slices, session counts, file `touches`, or a `100% FR Coverage Matrix`. `/plan-builder` reads `SPEC.md` and `docs/spec/prd-epic-<slug>.md` to slice vertical sessions and validate `covers`.

## Headless runs

A headless run (`Path: headless` or explicit owner request) writes no log entry (`contract.md` §4.2), so it writes `docs/spec/prd-epic-<slug>.md` only and does not create or edit `SPEC.md` or parent `docs/spec/prd.md`. Treat the input fixture as source `S1` (listed in `## Sources` as a Markdown table with location and run date). Tag input-backed lines `[S1]`, inferred lines `[ASSUMPTION]` (with zero digits, I3), unoffered optional sections `Not offered. [ASSUMPTION]`, and missing owner-only inputs or figures as `E0X-OQ-N` (or `OQ<n>`) lines. End with `STATUS: complete`, `STATUS: partial`, or `STATUS: blocked`.

## Rules for this mode

- **Cite, do not duplicate:** Reference parent `OKR-N` bands and `INV-N` invariants by ID; never copy paragraphs from `docs/spec/prd.md`.
- **Vision alignment:** Test proposed scope, journeys, and non-goals against `<E>/VISION.md` (or `STRATEGY.md` `## Vision`). Surface any clash to the owner quoting the vision line before writing (`engine.md`).
- **Observable checks only:** Every `E0X-FR-N` / `FR-N` line pairs its behavior with an observable check after `— shown by:`.
- **Telemetry closes the loop:** Any metric required to evaluate an inherited OKR band that lacks an implementing requirement becomes a concrete `E0X-FR-N` (or `FR-N`) before Close.
- **No silent parent drift:** Confirmed changes to parent nouns, invariants, OKRs, or sibling epics go into `SPEC.md` first, then `docs/spec/prd.md`, backed by log entries.
