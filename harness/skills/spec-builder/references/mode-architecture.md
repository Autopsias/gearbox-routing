# Mode: architecture

## Contents
- What it is
- Reads and writes
- The test for a decision
- How the run goes
- Diagrams, seams and stack examples
- The short form
- Rules for this mode

## What it is

The architecture document (`templates/architecture.md`, version 2.0) records the system topology, cross-part seams, and technical decisions that bind more than one plan of an endeavour. The value is drawing each shared decision and boundary out of the owner, not designing the system for them. Engine rules: `engine.md`. Formats and paths: `contract.md`.

## Reads and writes

- Reads: `SPEC.md` (needs at least one requirement line), `docs/spec/prd.md`, research reports, `docs/adr`, `VISION.md` (or `STRATEGY.md` `## Vision`) if present, and `docs/spec/log.md`.
- Writes: `docs/spec/architecture.md`, the `## Shared decisions` section of `SPEC.md`, and append-only entries in `docs/spec/log.md`.
- Headless: there is no `SPEC.md` to read or write (`prd` writes none headless). Cite the input requirements as `[S1]`, write `architecture.md` only, include the C4 Context/Container and data-flow Mermaid diagrams from input facts, and map each requirement to a part as `[S1]` or `[ASSUMPTION]` (no digits on `[ASSUMPTION]`-only lines).

## The test for a decision

Record a decision only when two plans could make it in two ways that do not fit together. Ask: if two planners each chose alone, could they pick two different answers that clash? If no, drop it; it belongs to one plan. Each decision is one line:

`- D<n>: <the rule> — binds: <which plans or parts> — prevents: <the clash it stops> [L<n>]`

A decision already recorded in `docs/adr` is cited by its file name, never repeated. Decisions, not lengthy rationale: the reasons stay in the log.

## How the run goes

1. Read `SPEC.md` and `docs/spec/prd.md`. Name the plans (`P<n>`) that exist or are listed. State in one line why this mode runs and name the active path (`freeform` default, `coaching`/`fast` on request, `headless` explicit-only). Headless: nothing to confirm; continue.
2. Ask for the template's missing inputs as `engine.md` says (I8).
3. Walk the sections in `order` (`design-paradigm` -> `system-diagrams-and-seams` -> `decisions` -> `conventions?` -> `stack?` -> `structural-seed?` -> `requirements-to-parts` -> `deferred?`), respecting the active path's question cap (I5).
4. **System diagrams and seams:** confirm the system boundary, containers, external seams, and primary read/write data flow with the owner before writing the two Mermaid diagrams (C4 Context/Container and data flow) and the seams list/table.
5. **Decisions (Advocate rule):** work one shared decision at a time. Ask what the owner already settled; for each open decision, state every real option, including doing nothing, and make the strongest case for every option not chosen before the owner rules it out. Then record the `D<n>` line. Headless: write decisions stated in the input with `[S1]`, or inferred ones with `[ASSUMPTION]` plus an `OQ<n>` line, and note on one `[ASSUMPTION]` line that the advocate step was skipped.
6. **Stack:** one row for each tool, language and service: name, version, and why it is there in one line. Ask the owner for the reason, or take it from a source or from the `D<n>` line that chose the tool. A version or a reason nobody gave is an `OQ<n>` line, never a guess (I3). A tool that no requirement and no decision needs is a question to the owner: does it stay?
7. **Technical prototypes** (`engine.md`, Prototypes): for each `D<n>` that nobody tested on this machine, and for each seam between two parts, write the bar and run the smallest script that can fail: does the tool do it, how fast on real data, what happens at its limit and when the other side is down. Two real options still open: try both against the same bar. Write the result into the `D<n>` line with the record's id. A decision with the result `no` goes back to step 5 with the measurement. The owner reads one line for each, not the script.
8. **Requirements to parts:** walk every requirement id (`R<n>` or `E0X-FR-N`). An id with no part becomes an open question.
9. Close as `engine.md` says, including the fresh-reader check (I13), the close-time endeavour router advice (`contract.md` section 10), and **Domain Contract Sync** (`engine.md` Close step 6, `contract.md` section 12): on interactive `create`/`update` runs with shell access, sync newly settled shared decisions, boundaries/seams, and candidate guarded paths (in `data_notes`, never `runtime_guards`) into `$CONTRACT` with repo-root-relative `canonical_source` (omitting `canonical_source` on spec-only enums) and run `ontology_cli.py validate --contract "$CONTRACT"` (skipped on `headless`, `--intent validate`, and no-Bash runs).

## Diagrams, seams and stack examples

Keep `templates/architecture.md` as a pure skeleton (no literal tables or code fences); use these shapes when writing `docs/spec/architecture.md`. Keep Mermaid node labels plain text (no raw HTML tags) so Layer 2 offline HTML blueprints (`htmlLabels: false`, `securityLevel: strict`) render them identically.

### C4 Context and Container diagram (Mermaid)

```mermaid
flowchart TB
    Tech["Field Technician - Phone browser"]
    Clerk["Warehouse Clerk - Phone browser"]
    subgraph SparePartsApp["Spare Parts Web App (System Boundary)"]
        Lookup["Lookup View (P1) - Read-only part search"]
        Update["Count Update View (P2) - Stock write endpoint"]
        Store[("Shared Stock Table - Key: uppercase PART_NO")]
    end
    Tech -->|"Search part number"| Lookup
    Clerk -->|"Submit new count"| Update
    Lookup -->|"Read counts"| Store
    Update -->|"Write counts"| Store
```

Use plain single-line labels with no HTML tags so every diagram stays valid under `htmlLabels: false` and `securityLevel: strict`.

### Primary data-flow diagram (Mermaid)

```mermaid
sequenceDiagram
    participant Clerk as Warehouse Clerk
    participant Update as Count Update (P2)
    participant Store as Shared Stock Table
    participant Lookup as Part Lookup (P1)
    participant Tech as Field Technician
    Clerk->>Update: Submit uppercase PART_NO and count
    Update->>Store: Upsert stock row by PART_NO
    Tech->>Lookup: Query PART_NO from depot
    Lookup->>Store: Read rows for PART_NO
    Store-->>Lookup: Warehouse counts
    Lookup-->>Tech: Warehouses holding stock
```

### Seams and shared decisions alongside diagrams

```markdown
| Seam | Producer | Consumer | Contract | Failure boundary | Source |
|---|---|---|---|---|---|
| Stock record | Count Update (P2) | Part Lookup (P1) | Shared table keyed by uppercase part number | Stale read if write fails or lags | [L4] |

- D1: All plans run inside one phone-friendly web app with no app-store binary — binds: P1, P2 — prevents: split mobile clients with mismatched release cycles [L5]
- D2: Both plans read and write one shared stock table keyed solely by uppercase part number — binds: P1, P2 — prevents: duplicate part tables or case-mismatch misses [L6]
```

### Stack table

```markdown
| Tool | Version | Why it is there | Source |
|---|---|---|---|
| PostgreSQL | 18 | Keeps the one shared stock table (D2) | [L6] |
| Python | 3.14 | The team already runs its other services on it | [L7] |
```

The Layer 2 page shows this table below the diagrams, under "Technologies, and why each one is there".

## The short form

Trigger: the run ends with five decisions or fewer and no stack and no structural seed. Then offer the owner (never decide for the owner) to write the decisions into the `## Shared decisions` section of `SPEC.md` and write no `architecture.md`. Headless: no offer; write `architecture.md`. When `architecture.md` is written, `SPEC.md ## Shared decisions` holds one line `See docs/spec/architecture.md` `[L<n>]` plus any decision that binds two plans.

## Rules for this mode

- Never rank options for the owner; make the strongest case for each, then ask.
- Mark each option the project's vision resists, quoting the vision line (`engine.md`, the project's vision). Still make the case for it; if the owner picks it, ask one confirming question rather than accepting it silently.
- A decision with no binding, no clash prevented, or no rule is not written.
- Length follows the stakes: two to three pages by default, five at most.
- Changing a decision after plans exist: update `SPEC.md` first, then name every plan that is now stale to the owner.
