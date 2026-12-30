# Mode: prd

## Contents
- What it is
- Reads and writes
- How the run goes
- Section formats and examples
- Headless runs
- Rules for this mode

## What it is

The initiative PRD (`templates/prd.md`, version 2.0) is a thin, decision-ready specification that aligns the owner, stakeholders, and downstream planners on the problem, graded OKRs (`OKR-N`), confirmed owner asks (`ASK-N`), scope boundaries, pass/fail invariants (`INV-N`), shared nouns and seams, core journeys (`UJ-N`), thin epic map (`E01`..`Enn`), and deferred decisions and risks.

It creates or updates `<E>/SPEC.md` (standalone `prd-epic` may also create `SPEC.md` when no parent PRD or `SPEC.md` exists; `contract.md` section 6.1). How `SPEC.md` is written and changed: `spec-format.md`. Engine rules: `engine.md`. Formats and paths: `contract.md`.

A brief is optional input, never a prerequisite. With no brief, start from the owner's first message and ask the template's inputs directly.

## Reads and writes

- Reads: the owner's first message; `VISION.md` (or `STRATEGY.md` `## Vision`) if present; the brief, intent note, and research reports if they exist; an existing PRD the owner imports; the log (`docs/spec/log.md`).
- Writes: `docs/spec/prd.md`, `SPEC.md` in the endeavour folder, and append-only entries in `docs/spec/log.md`.
- One initiative PRD and one `SPEC.md` per endeavour. A second request is an update of both.

## How the run goes

1. Take the owner's first message whole. Read back purpose, reader, and stakes in one turn, and name the active path (`freeform` by default, `coaching` or `fast` on request, `headless` only when explicitly requested or run by `run_fixture.sh`).
2. Log any opening facts volunteered by the owner before writing (`Q: (opening context — volunteered by owner)`). Ask for every missing template input before defaulting anything (I8).
3. Create `docs/spec/prd.md` from `templates/prd.md` (v2.0) with every section `[OPEN]`, and create `SPEC.md` with the shape of `spec-format.md`.
4. Walk the 8 sections in `order` (`problem-and-users` -> `okrs` -> `scope-and-non-goals` -> `invariants` -> `shared-nouns-and-seams` -> `journeys` -> `epic-map` -> `deferred-decisions-and-risks`), following the active path's question cap (I5: 0 to 3 independent questions per turn on `freeform`, 1 on `coaching`). Log each owner answer before writing the section (I6, I7).
5. **Syncing `SPEC.md` as sections settle:**
   - **Outcome:** sync the headline outcome from `Problem and users` / `OKRs` into `SPEC.md ## Outcome` with its `[L<n>]` marker.
   - **Asks (`ASK-N`):** when the owner confirms a leadership or resource ask, write the canonical line in `SPEC.md ## Asks` first (`- ASK-1: <ask> — owner: <decider> — by: <date or gate> [L<n>]`, always citing a log id, never `[ASSUMPTION]` alone). Cite `ASK-1` by ID in `prd.md ## OKRs` without redefining it. Put unconfirmed or pending asks in `## Open questions` as `OQ<n>`.
   - **Requirements (`R<n>`):** each testable capability settled during `Invariants`, `Journeys`, or `Epic map` gets the next requirement id in `SPEC.md ## Requirements` first (`- R1: <what> — shown by: <check> [L<n>]`). Cite `R1` in `prd.md`; `prd.md` never defines requirement ids.
   - **Boundaries:** sync `Later` and `Never` exclusions from `Scope and non-goals` into `SPEC.md ## Boundaries` (`- Out: <item> [L<n>]`).
   - **Plans (`P<n>`):** translate the ordered `Epic map` (`E01`, `E02`, ...) into thin plan lines in `SPEC.md ## Plans` (`- P1: <title> — covers: <R ids> — status: thin`). Copy any single-epic owner detail from `Saved for this epic` under its plan line as `  - Detail: "<owner words>" [L<n>]`. For each id in `covers`, ask if the check after "shown by" can run at the end of that plan. When it cannot (a base plan covers "263 files are loaded" and loads none), list the id also in the plan where the check runs.
6. **Prototypes** (`engine.md`, Prototypes): make one for each journey, one for each requirement whose "shown by" check nobody can picture, and one of kind `process` for each workflow, run on 3 to 5 real past cases. Correct the requirement from the result before the epic map closes. The example becomes the "shown by" check when it can.
7. Never design or slice stories here; `/plan-builder` owns vertical slicing and session breakdown, and optional `prd-epic` deepens a single complex capability when needed.
8. Close as `engine.md` says, including the fresh-reader check (I13), the close-time endeavour router advice (`contract.md` section 10), and **Domain Contract Sync** (`engine.md` Close step 6, `contract.md` section 12): on interactive `create`/`update` runs with shell access, sync newly settled shared nouns/entities, lifecycles, invariants/policies, and candidate guarded paths (in `data_notes`, never `runtime_guards`) into `$CONTRACT` with repo-root-relative `canonical_source` (omitting `canonical_source` on spec-only enums) and run `ontology_cli.py validate --contract "$CONTRACT"` (skipped on `headless`, `--intent validate`, and no-Bash runs).

## Section formats and examples

Keep `templates/prd.md` free of literal tables and code fences; follow the concrete shapes below when writing `docs/spec/prd.md`. Keep Mermaid labels plain text (no raw HTML tags) so Layer 2 offline renderers (`htmlLabels: false`, `securityLevel: strict`) render them cleanly.

### OKRs (canonical Layer 1 table + measurement + counter-metrics + ASK-N)

Every graded OKR uses the exact 8-column table required by `contract.md` section 11.3 so downstream views and `check_view_fidelity.py` parse `(value, unit, target_level)` deterministically:

```markdown
| ID | Metric | Unit | Today | Passable | Good | Excellent | Source |
|---|---|---|---|---|---|---|---|
| OKR-1 | First-stop part hit rate | parts of 10 | TBD | 8 | 9 | 10 | [L3] |
| OKR-2 | Clerk stock count update time | seconds | 300 | 60 | 45 | 30 | [L4] |

- OKR-1 measurement: Monthly 10-part spot check run by the depot manager [L5]
- OKR-1 counter-metric: Technician depot departure time must not increase [L5]
- OKR-2 measurement: Timed observation of clerk count updates on a phone [L4]
- OKR-2 counter-metric: Weekly stock count discrepancy rate must not rise [L4]
- Confirmed ask: ASK-1 (defined in SPEC.md ## Asks) [L6]
```

If a baseline (`Today`) or band is unknown, write `TBD` or an `OQ<n>` reference in the cell and record an open question under `## Open questions` — never guess a number (I3).

### Scope and non-goals

```markdown
- Now: North-region technician part lookup and clerk phone stock updates [L7]
- Later: South-region rollout after north-region validation [L8]
- Never: Automated supplier purchase ordering or vendor billing [L8]
```

### Invariants

After writing the journeys, check each restriction. Could doing nothing, returning nothing or refusing every request pass? If a valid request must succeed, cite its journey or requirement in the invariant and state what result must appear. If the expected outcome is unclear, ask the owner or record an open question in headless mode. Keep intentional refusals.

```markdown
- INV-1: Show only warehouses with stock. If any warehouse has the part, show at least one that has it. Fail on an empty result in that case or on any zero-stock suggestion (R1, UJ-1) [L9] [L12]
- INV-2: Pass if a clerk stock update is visible to lookups without paper handoff, fail if manual re-entry is needed (R2) [L10]
```

### Shared nouns and seams

Pair a short glossary table and explicit seams list with one Mermaid diagram (`erDiagram`, `stateDiagram-v2`, or `flowchart`):

```markdown
| Noun | Meaning | Owner epic | Source |
|---|---|---|---|
| Part | Spare item keyed by uppercase part number | E01 | [L11] |
| Stock Count | Current quantity of one Part at one Warehouse | E02 | [L11] |

- Seam: Clerk count updates write the same Stock Count record that technician lookups read [L11]

```mermaid
erDiagram
    WAREHOUSE ||--o{ STOCK_COUNT : holds
    PART ||--o{ STOCK_COUNT : tracked_by
```
```

### Journeys

Pair numbered `UJ-N` lines with one Mermaid `flowchart`:

```markdown
- UJ-1: Technician checks a part number on a phone before leaving the depot and drives directly to a warehouse holding it (R1) [L12]
- UJ-2: Warehouse clerk updates a part's count on a phone in under a minute without paper forms (R2) [L13]

```mermaid
flowchart LR
    T[Technician at depot] --> L[Lookup part on phone]
    L --> W[Drive to warehouse with stock]
    C[Warehouse clerk] --> U[Update count on phone]
    U --> S[(Shared stock counts)]
    S --> L
```
```

### Epic map

Keep each epic thin, ordered by build sequence, and linked to `SPEC.md ## Plans`:

```markdown
- E01 (P1): Technician part lookup — covers R1 — Saved for this epic: phone screen layout and offline fallback behavior [L14]
- E02 (P2): Clerk stock count update — covers R2 — Saved for this epic: large touch buttons for clerks wearing thick gloves [L15]
```

### Deferred decisions and risks

Use a table for postponed decisions and delivery risks, plus a Mermaid `gantt` chart only when owner- or source-supplied dates exist (never invent dates):

```markdown
| Item | Kind | Trigger or gate | Owner | Source |
|---|---|---|---|---|
| Database engine choice | Deferred decision | Before E01 starts implementation | Tech lead | [L16] |
| Weak depot mobile signal | Risk | Field pilot in north depot | Depot manager | [L16] |
```

## Headless runs

A headless run writes no log (`contract.md` section 4.2), and every requirement and ask line in `SPEC.md` must cite a log id (sections 6.2 and 6.3). So a headless run writes `docs/spec/prd.md` only and writes no `SPEC.md`. Every line drawn from the fixture input cites `[S1]`; inferred lines carry `[ASSUMPTION]` with zero digits (I3); missing values become `TBD` or `OQ<n>` lines under `## Open questions`. A guided interactive run later turns candidates into `SPEC.md` IDs.

## Rules for this mode

- Every capability registered in `SPEC.md` names an observable check after `shown by:`. A figure comes from the owner (`[L<n>]`) or a dated/located source (`[S<n>]`), or becomes an `OQ<n>` line.
- `OKR-N` rows must keep explicit units and never invent missing band digits; `ASK-N` is defined once in `SPEC.md ## Asks` and only cited by ID here.
- An imported PRD keeps its original requirement prefix (`contract.md` section 6.3); log an `import` entry first.
- Test scope boundaries, invariants, and capabilities against the project's vision (`engine.md`). Any proposal the vision resists goes to the owner as one question quoting the vision line before it is written.
- Do not expand single-epic details or write story slices here; capture single-epic notes under `Saved for this epic` and hand off to `/plan-builder` (or optional `prd-epic` for deep capabilities).
