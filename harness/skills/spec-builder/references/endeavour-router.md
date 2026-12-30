# Endeavour flow router

## Contents
- What it is
- Phase sequence and lateral modes
- Disk inspection and vision lookup
- State derivation rules
- Start-time mode routing
- Close-time advisory block
- Handoff to the first plan
- Recording router_state in SPEC.md

## What it is

The endeavour router tracks where a project sits across its pre-plan documents so `spec-builder` guides the owner from one document to the next instead of stopping after a single file. Authority: `contract.md` §10. Shared engine rules: `engine.md`.

The router is adaptive, never a rigid waterfall. It derives state from files on disk, recommends the highest-value next step, and lets the owner pick, skip, or stop.

## Phase sequence and lateral modes

Canonical phase order:

```
vision -> brainstorm / research -> brief -> prd -> architecture & ux -> optional prd-epic -> views -> /plan-builder
```

- **Prototypes are not a phase.** Every phase makes its own before its document closes (`engine.md`, Prototypes; stage table in `~/.claude/references/prototyping.md`). The `prototype-plan` document is only for a prototype that needs more than 30 minutes.
- **Lateral modes:** `business-case` and `small-docs` (`prototype-plan`, `experiment`, `agent-spec`, `prfaq`) can run at any time after `brief` or `prd` and never block forward progress.
- **Valid phase/mode slugs:** `vision`, `brainstorm`, `research`, `brief`, `prd`, `architecture`, `ux`, `prd-epic`, `business-case`, `views`, `plan-builder` (plus `done` for `next_recommended` when every applicable phase is complete or skipped).

## Disk inspection and vision lookup

At both **Start** and **Close**, inspect the endeavour folder `<E>` directly on disk. Disk state always overrides any cached `router_state` in `SPEC.md`:

1. **Vision (reusing `engine.md` lookup):** check `<E>/VISION.md` first — only if it exists AND contains non-whitespace body content, treat it as the vision; otherwise (absent, empty, or whitespace-only) fall through to `## Vision` in `<E>/STRATEGY.md` (requiring non-whitespace body content). An empty or whitespace-only `<E>/VISION.md` never counts as a vision and always falls through to `<E>/STRATEGY.md`.
2. **Endeavour index:** check `<E>/SPEC.md` (frontmatter `router_state`, `## Requirements`, `## Shared decisions`, `## Open questions`, `## Plans`, `## Results`).
3. **Spec documents:** scan `<E>/docs/spec/*.md` (excluding `log.md`) and read each document's frontmatter `template` and `status` (`draft` vs `final`), including `intent-note.md`, `brief.md`, `prd.md`, `prd-epic-*.md`, `architecture.md`, `EXPERIENCE.md`, `DESIGN.md`, `business-case.md`, and small-doc files.
4. **Research reports:** scan `<E>/docs/spec/research/*.md` (`<YYYY-MM-DD>-<decision-slug>.md`) so both final and draft research reports are seen.
5. **Compiled views:** check `<E>/docs/spec/views/*` for generated Layer 2–4 artifacts.
6. **Log:** check `<E>/docs/spec/log.md` for explicit owner declines that back skipped phases.
7. **Prototypes:** read `<E>/docs/spec/prototypes.json`: which records are still `planned`, and which have the result `no` or `unclear`. When the file is absent and documents exist, the first recommendation is the list of doubts (`engine.md`, Prototypes, step 1).

## State derivation rules

Apply these rules deterministically in order:

1. **Completion:** a phase is `completed` only when its artifact on disk has `status: final`:
   - `vision`: uses the exact same non-empty vision predicate as lookup — `<E>/VISION.md` exists AND contains non-whitespace body content, or (when `<E>/VISION.md` is absent, empty, or whitespace-only) `<E>/STRATEGY.md` has a `## Vision` section with non-whitespace body content. An empty or whitespace-only `<E>/VISION.md` never counts as completed vision and always falls through to `<E>/STRATEGY.md`.
   - `architecture` (`SPEC.md`-only exception, `contract.md` §1): if `docs/spec/architecture.md` does not exist AND `SPEC.md` `## Shared decisions` (or `## Architecture`) holds at least one settled, non-placeholder decision (not `[OPEN]` or empty), `architecture` counts as `completed`.
   - `ux`: both `docs/spec/EXPERIENCE.md` and `docs/spec/DESIGN.md` exist with `status: final` (or one is final and the other was explicitly declined in the log).
   - `prd-epic`: at least one `docs/spec/prd-epic-*.md` exists with `status: final` (additional epics may still be deepened when other complex capabilities remain).
   - `views`: at least one compiled view file exists under `<E>/docs/spec/views/`.
2. **Drafts:** a file on disk with `status: draft` is **in-progress**, never `completed`.
3. **Skips:** a phase counts as `skipped` when it is listed in `SPEC.md` `router_state.skipped` (backed by an owner decline entry in `docs/spec/log.md`) OR, when `SPEC.md` does not yet exist, when an explicit owner decline entry (`answer` entry in `docs/spec/log.md`, section `-`, recording the declined phase) is present in `docs/spec/log.md`. A skipped phase is bypassed when choosing `next_recommended`, even if an older `status: draft` file for that phase remains on disk. When `SPEC.md` is later created, carry those logged declines into `router_state.skipped`. If a `status: final` artifact for that phase later appears on disk, disk state wins and moves the phase from `skipped` to `completed`.
4. **Selection priority:**
   - **Priority 1 — Resume open draft:** recommend resuming the highest-precedence **non-skipped** document on disk with `status: draft` (in canonical phase order). Never recommend resuming a skipped phase's draft.
   - **Priority 2 — First applicable remaining phase:** walk the canonical order and pick the first applicable phase not in `completed` or `skipped`:
     - `vision`: when no vision exists and the owner has not declined it in `docs/spec/log.md`.
     - `brainstorm` / `research`: only when the problem is still unformed (`brainstorm`) or a named decision lacks evidence (`research`); do not block `brief` or `prd` if the owner already has a clear problem.
     - `brief`: when no `brief.md` and no `prd.md` exist yet (implicitly bypassed once `prd.md` exists).
     - `prd`: when no `prd.md` exists (or only a brief/intent-note exists).
     - `architecture`: when `SPEC.md` has requirements and two or more plans could clash on a shared decision.
     - `ux`: when the endeavour includes user-facing screens, flows, or visual surfaces.
     - `prd-epic`: when an epic in `prd.md` carries multi-step user journeys, non-trivial failure or permission tables, external seams, or AI evaluation gates.
     - `views`: **only when `views-compiler.md` exists on disk under `references/`** (matching `engine.md`'s conditional Close hook) and stakeholders need an offline FDE HTML blueprint, executive visual explainer, or board deck compiled from Layer 1. `views` appears in recommendations or alternatives **only** when `views-compiler.md` exists on disk; if it does not exist on disk, omit `views` from both `next_recommended` and alternatives and advance to the next check.
     - **Blocking open questions (checked before `plan-builder` and `done`):** scan `<E>/SPEC.md`, every `<E>/docs/spec/*.md`, and every `<E>/docs/spec/research/*.md` (all discovered Layer 1 docs) for unanswered blocking open questions — both legacy `— blocking` (`OQ<n> — blocking`, `E0X-OQ-N — blocking`) and U46 structured `— owner: <role> — blocks: <target>` or informal `Blocks:` wording whose `<target>` blocks the current document or an unqualified gate per `contract.md` §4.3 (ignoring U46 questions explicitly targeting `nothing`, `none`, or a later phase/plan/named-gate/session such as `P5`, `plan-b`, `gate-2`, `s04`, `build`, `ship`, `launch`, `later`). If any blocking open question exists, do **not** recommend `plan-builder` or `done`; recommend resolving the blocking question and name the owning document to update (using that document's phase/mode).
     - `plan-builder`: once `SPEC.md` has settled requirements and no unanswered blocking open questions (legacy `— blocking` or U46 blocking `— blocks: <target>` / `Blocks:` per `contract.md` §4.3) remain in `SPEC.md`, any `docs/spec/*.md`, or any `docs/spec/research/*.md`, **only when** `SPEC.md ## Plans` still has at least one unplanned/thin plan (`status: thin` or no `_plans/` link) OR `SPEC.md ## Requirements` still has uncovered requirements (requirements not covered by a completed plan in `## Results`, i.e., missing an `ACHIEVED` entry or still `GAP` / `NEVER CHECKED`). If all plans are built/recorded, no uncovered requirements remain, and no blocking open questions exist, skip `plan-builder` and recommend `done`.
   - **Priority 3 — Complete:** recommend `done` **only** when all applicable phases are `completed` or `skipped` AND no unanswered blocking open question (legacy `— blocking` or U46 blocking `— blocks: <target>` / `Blocks:` per `contract.md` §4.3) exists in `SPEC.md`, any `docs/spec/*.md`, or any `docs/spec/research/*.md`. Never return `done` while a blocking open question is open.

## Start-time mode routing

When the owner starts `spec-builder` without naming a mode:

1. Run the disk inspection above (including the vision lookup).
2. State what is already on disk in one short phrase, name the single recommended mode and why in one sentence, and list 1–2 close alternatives.
3. Wait for the owner to confirm before loading the mode file and template. On a headless run, nobody can confirm: write the chosen mode and reason as one `[ASSUMPTION]` line directly under the document title and proceed (`contract.md` §1).

## Close-time advisory block

At the Close of every interactive run (after `status: final` or a draft pause), recompute state from disk and print a concise **3 to 5 line** advisory block. Keep it plain and scannable:

- **Line 1 (Status):** list existing documents in `<E>` grouped by `final` vs `draft` (including vision if present), say how many prototypes ran, are planned and changed something, and state views status (`missing` | `current` | `stale` per `contract.md` §10).
- **Line 2 (Recommended next):** name the single `next_recommended` phase/mode and give the one-line reason.
- **Line 3 (Alternatives):** name 1–2 close alternatives, explicitly including stopping here and always offering stakeholder `views` compilation when `views-compiler.md` exists on disk under `references/`.
- **Line 4 (Continue):** offer one-step continuation—if the owner confirms the recommended mode (or an alternative), move straight into it; if the owner declines a recommended phase, log the decline in `docs/spec/log.md` (kind `answer`, section `-`) and, when `SPEC.md` exists, record it in `SPEC.md` `router_state.skipped`.

Example close-time block:

```
Endeavour status: final — vision, prd, SPEC.md; draft — none.
Recommended next: prd-epic — Epic E01 has multi-step intake flows and AI citation gates that need failure rules and telemetry before planning.
Alternatives: architecture (lock shared data-store decisions first), /plan-builder (turn settled requirements into an executable plan), or stop here.
Say which to run next, or "stop" to finish for now.
```

> Note: include `views` in `Recommended next` or `Alternatives` **only** when `views-compiler.md` exists on disk under `references/` (i.e. `skills/spec-builder/references/views-compiler.md` when present).

## Handoff to the first plan

When `next_recommended` is `plan-builder`, the specification ends with one "go" from the owner. Never write a start prompt file, and never give the owner a list of steps that you can do.

1. **Put each fact where the next session finds it.** The new session gets one line, `/plan-builder P<n> from SPEC.md`, so a fact that stands nowhere else is lost.
   - Something that only the owner can do before a plan (a consent, a setting, a message to send): `- OQ<n>: <question> — owner: <role> — blocks: P<n>` in `SPEC.md ## Open questions`.
   - Something that you tested in this run (a tool, a version, a file format): the `## Stack` section of `architecture.md`, with its source and date.
   - Something that you tried as a prototype: its record in `docs/spec/prototypes.json`, with the example in `evidence`. The plan copies the records that touch it.
   - A status line in `CLAUDE.md`, `AGENTS.md` or `README.md` that the new documents make wrong: correct it.
2. **Run the start check:** `python3 ~/.claude/skills/plan-execute/scripts/next_plan.py <E>/SPEC.md`.
   - `covers`: read the check after "shown by" of each requirement. When it cannot run at the end of this plan, keep the id, list it also in the plan where the check runs, and tell the owner what this plan does show.
   - `does_not_name_this_plan`: read each decision. When this plan builds a part of it, add the plan to its `binds:`.
   - `stops`: remove each one on the owner's go (commit the documents, bring the default branch forward). Push only when the project already has a remote and its rules allow it.
3. **Show one card:** the first plan in plain words and what the owner gets from it, each line of `owner_first`, the folders in `not_in_a_new_folder` that the plan needs, and one pick: go, go with a change, or stop here. Say what the go includes: the commit, the plan, its review and its run. Say what the owner still does: one reply to the draft of the plan.
4. **On go,** start the command in a fresh session as `~/.claude/skills/plan-execute/references/land-and-finish.md`, "The next plan", step 2 of "On go" says. Look at the new session once, and tell the owner its name.

## Recording router_state in SPEC.md

When `<E>/SPEC.md` exists, keep its optional `router_state` frontmatter block synchronized at Close (and whenever the owner explicitly skips a phase):

```yaml
router_state:
  completed: [vision, prd]
  skipped: [brief, ux]
  next_recommended: prd-epic
```

If `SPEC.md` does not exist yet (for example after `vision`, `brainstorm`, or `brief`), do not create `SPEC.md` just to store `router_state`; record any owner phase declines in `docs/spec/log.md` (kind `answer`, section `-`) and read declines from `docs/spec/log.md` alongside disk state until `prd` (or an interactive `prd-epic` run) creates `SPEC.md`.
