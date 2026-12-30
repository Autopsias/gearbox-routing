# SPEC.md: how it is written and changed

## Contents
- What it is
- How the prd mode creates it
- How the prd-epic mode links epics and requirements
- How the architecture mode adds to it
- Changing it
- Plans stay thin
- Ids

## What it is

`SPEC.md` is the one specification file of an endeavour, above its plans. It holds the outcome, confirmed sponsor asks (`## Asks`, optional for v1.0), the requirements, the boundaries, the shared decisions, open questions, the list of plans in build order, and closing results. Frontmatter lists the endeavour's documents (`documents:`) and optional `router_state` (`contract.md` section 10). Place, shape and line forms: `contract.md` section 6. This file says how the skill writes and changes it.

## How the prd mode creates it

- The prd mode creates `SPEC.md` in the endeavour folder when it creates `prd.md`. A brief may feed it; no brief is needed.
- Each requirement is written in `SPEC.md` first, as `- R<n>: <what> — shown by: <check> [L<n>]`. The log id is the owner answer it came from. `prd.md` then cites the id and never defines one.
- Outcome, confirmed asks (`- ASK-<n>: <ask> — owner: <decider> — by: <date or gate> [L<n>]`), and boundary lines cite their log id the same way. A line the skill proposes carries `[ASSUMPTION]` until the owner accepts it, then `[L<n>]` of the `accept` entry.
- **Headless exception.** A headless run writes no log, so it cannot give a requirement line a log id. It writes no `SPEC.md`. Its `prd.md` holds requirement candidates as `[ASSUMPTION]` lines or `OQ<n>` lines.
- Shared decisions stay `[OPEN]` until the architecture mode runs.

## How the prd-epic mode links epics and requirements

- When an epic in `docs/spec/prd.md` (`E01`, `E02`, …) is deepened in `docs/spec/prd-epic-<slug>.md`, add `docs/spec/prd-epic-<slug>.md` to `SPEC.md` frontmatter `documents:` and register every settled epic requirement 1-for-1 in `SPEC.md ## Requirements` under its exact ID:
  - Parent-linked: `- E01-FR-1: <testable capability> — shown by: <check> — canonical: docs/spec/prd-epic-<slug>.md#requirements [L<n>]`
  - Standalone (no parent `docs/spec/prd.md`): `- FR-1: <testable capability> — shown by: <check> — canonical: docs/spec/prd-epic-<slug>.md#requirements [L<n>]`
- **Standalone creation:** when `prd-epic` runs standalone in an endeavour that has no `SPEC.md` yet, `prd-epic` creates `<E>/SPEC.md` from the standard index template (`contract.md` section 6.2) and registers its `FR-N` entries there. When `SPEC.md` already exists, `prd-epic` appends and updates it.
- **Plan line coverage:** update the applicable plan line in `SPEC.md ## Plans` so `covers:` lists every registered `E0X-FR-N` (or standalone `FR-N`) ID that plan delivers. `/plan-builder` carries those exact same IDs into item `covers`, and `/plan-execute` writes them back into `SPEC.md ## Results`.
- **Parent deltas:** if epic discovery surfaces changes to parent nouns, invariants, OKR bands, sibling epic boundaries, or shared decisions (`## Changes to parent`), apply confirmed changes to `SPEC.md` first (following Changing it below), then to `docs/spec/prd.md`.
- **Headless exception:** a headless `prd-epic` run writes no log and does not create or edit `SPEC.md`; it writes `docs/spec/prd-epic-<slug>.md` only.

## How the architecture mode adds to it

The architecture mode needs at least one requirement line. It writes each decision as `- D<n>: <rule> — binds: <plans or parts> — prevents: <the clash it stops> [L<n>]` under `## Shared decisions`. With five decisions or fewer and no stack or structure section it may write them there alone and make no `architecture.md` (`contract.md` section 1). Otherwise the section holds one line pointing to `architecture.md` and any decision that binds two plans.

## Changing it

A change of scope goes into `SPEC.md` first: a new, changed or withdrawn requirement, boundary or decision is written there, with its log entry. Then the skill gives the owner one impact list, with the reason for each row:

- **Pause:** each plan in progress that covers the change. Never edit the record of a running plan.
- **Follow up or undo:** each finished plan whose result the change makes wrong or unneeded.
- **Stale:** each document and each plan not yet started that covers it.

Read the status of each plan from its plan line and its folder; a status you cannot read is named as unknown. An empty row says "none". The owner decides what happens to each item, one question per turn. The plans follow; they never change scope first. Set `updated` in the frontmatter on every change.

## Plans stay thin

Each plan is one line, `- P<n>: <title> — covers: <requirement ids> — status: thin`: title, order and requirement ids. List order is build order; a reorder moves lines and keeps ids. When `/plan-builder` takes a plan up, it gives the plan its detail in its own folder, and the line gets that folder (`status: planned <folder>`). The skill never writes a plan's detail itself.

**Detail lines.** When the owner says something that only one plan needs (a screen, a supplier, a way of working), do not refuse it and do not lose it. Log it, then write it under that plan line in the owner's words: `  - Detail: "<words>" [L<n>]` (`contract.md` section 6.4). Never expand it. Before the plan lines exist, the log entry holds it; write the line when the plans are listed. Something that two plans need is a shared decision, not a detail. Something the finished work must make possible is a requirement. A decision to pause, undo, reorder or follow up a plan is not a detail either: it stays in the log, and only a new or moved plan line shows it.

## Ids

Requirement (`R<n>`, imported prefixes like `FR-3`, and epic ids `E0X-FR-N` / standalone `FR-N`), ask (`ASK-<n>`), plan (`P<n>`), decision (`D<n>`), and open-question (`OQ<n>`, `E0X-OQ-N`) ids are never renumbered and never reused. Requirement ids must match `^[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+$` (each hyphenated segment starts with `[A-Z]`, so `R1`, `FR-3`, and `E01-FR-1` pass while `E01-7-FR-1` is rejected). A withdrawn requirement stays as `- R4: WITHDRAWN <date> — <reason> [L<n>]` (or `- E01-FR-2: WITHDRAWN <date> — <reason> [L<n>]`). A new requirement takes the next free number, even after a withdrawal. `check_doc.py --trace <SPEC.md> <log>` prints each requirement with the log entry it came from, and fails when one has none.
