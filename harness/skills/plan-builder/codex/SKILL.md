---
name: plan-builder
description: Build a multi-session execution plan directory from Codex — interview, compile a JSON spec, emit a PLAN.html dashboard + manifest.json + per-session prompts that plan-execute runs; not for running an existing plan.
---

# Plan Builder (Codex harness)

**Ponytail does not apply to this task.** This is planning work, not a code change. Ignore the ponytail plugin's rules here (smallest change, skip what nobody asked for, a short reply): be thorough, cover the whole question, and report in full. Ponytail applies again when you write code. (Owner decision, `docs/worth-adopting/2026-10-19-ponytail-v5.md`.)

Produces a plan **directory**: a self-contained `PLAN.html` dashboard (opens in a
browser, no dependencies beyond Google Fonts), plus the execution bundle
`manifest.json` + `sessions/<id>.prompt.md` + `sessions/<id>.context.md`. The
plan then runs from either harness — `plan-execute` here, or `/plan-execute` in
Claude Code. Same directory, same state machine.

The build script and every reference are **shared, not copied**:

```
python3 ~/.claude/skills/plan-builder/scripts/build_plan.py <spec.json> [<plan-dir>] [--register-in <root>]
```

`~/.claude/skills/plan-builder/references/schemas.md` is the **authority** on the
spec schema and on the model rubric. Read it before drafting — do not work from
memory of the summary below.

## What differs from the Claude harness

Three things:

1. **Ask in short, numbered rounds.** Keep the numbered questions and options
   in the local draft until the user answers. Match each reply against this
   conversation or its draft. Never search other conversations for a match.
   Ask only about choices that remain unclear. Keep the decisions in the
   finished plan.
2. **Model and effort are not authored here.** From schema v8 the executor
   resolves them from the session's `task_class` at dispatch, on whichever lane
   runs the plan (`plan-execute --harness codex` included). See the interview
   bullet and section 2 below.
3. Check the research tools available in this session. Use the prior-art pass below.

Everything else — the schema, the dual-layer voice, verify gates, checkpoints,
shipping blocks, the acceptance review, the build script and its validation — is
identical. This file does not restate it; `schemas.md` does.

## Workflow

### 1. Interview

Before interviewing for **every plan**, follow **Check existing work** in
`~/.claude/skills/repo-health/references/fix-plan.md`. Reuse a current comparison
from the caller. For other tasks, skip the health commands.

Open every message that asks or reports with the progress line of the shared
`~/.claude/skills/plan-builder/SKILL.md` ("Four steps"). For `plan-builder P<n> from
SPEC.md`, that command is the whole start prompt: follow "Starting from SPEC.md or a
PRD" in `~/.claude/skills/plan-builder/references/interview-guide.md` (one draft with
every open choice and your pick, one reply, then build and harden).

For repo-health findings, run steps 1–3 there on the intended checkout unless
the caller already supplied current results. Apply the mapping rules only to
uncovered work. Never retype findings from an older dashboard.

Optional first: `python3 ~/.claude/scripts/repo-profile-cache.py get` — on `HIT`
reuse the cached repo profile instead of re-deriving stack/layout/conventions; on
`MISS` derive as usual and `put` it back. Any error or missing script: derive as
usual. The cache is never a correctness dependency.

**Prior rulings on the record.** Before asking the owner a decision question, scan the target project's `~/.claude/projects/*/memory/MEMORY.md` rulings (reading any matched ruling file to the end so the latest dated section wins), `<repo>/docs/adr/`, and `docs/worth-adopting/ledger/overrides/`; cite settled rulings and ask only what remains uncovered.

**Start from the SPEC.md.** If the work is larger than one plan, stop and send the owner to `/spec-builder` first; do not stretch one plan over it. If a SPEC.md exists for this work, read the entry of this plan (its plan line, `P<n>`, and any `Detail:` lines indented under it, which are the owner's own words for this plan) and the requirements it covers, and draft the items and their `covers` from them. A detail that no item takes up is named to the owner. Write `spec_ref` (`path` and `plan`) and each item's `covers` into the plan spec by default; if you draft from a SPEC.md without `spec_ref`, state why in one line of the spec. Reason: `spec_ref` is optional and warn-only, so without this default the coverage warning and the write-back never run. If the owner points to an existing PRD in a repository, read its requirements the same way and keep their ids as the `covers` ids. When optional `docs/spec/prd-epic-*.md` files exist alongside `SPEC.md`, read each linked epic PRD too: pull registered `E0X-FR-N` (or standalone `FR-N`) IDs into item `covers`, pull `## Failure modes, rules and edge cases` (and `## Seams` fallbacks) into session `verify` gates, and pull settled `## Product and AI specifics` evaluation thresholds and fallbacks into plan-level acceptance criteria.

Ask about:

- **Title**, **subtitle / one-line goal**, optional **`owner_request`** (capture the owner's verbatim opening request when approved owner text exists; explicitly omit when none exists; no `plan_schema_version` bump — `build_plan.py` emits it alongside `infographic.narrative` and `out_of_scope` into every `sessions/<sid>.context.md`; use `--rebuild` — with `--preserve-state` on executed plans — after editing those top-level fields), and optional **narrative** (why this plan exists).
- **Categories** — 3–7 logical groupings of work.
- **Items** — the actual action items.
- **Prototypes (mandatory, before the draft).** Read `~/.claude/references/prototyping.md` and "Prototypes before the draft" in `~/.claude/skills/plan-builder/references/interview-guide.md`. Write one record for each doubt in the top-level list `prototypes`, run what can run now, and put the example into the draft. The first build of a new plan is refused without records.
- **Prior-art pass.** Before batching, check existing solutions for each item.
  Check available tools in this session (Ref, Exa, Perplexity or web search) and try a relevant lookup when needed.
  Record `prior_art` with the decision (`adopt`, `adapt` or `build`), source and note per `schemas.md`.
  When you skip a lookup, use `research_status: "skipped"` with a concrete `research_reason`.
  A failed lookup is not evidence that all providers are unavailable.
  Use `unavailable` only if both the session and the configuration check find no research tools.
  The builder reads Codex user settings in a Codex thread. Record failed calls as `skipped` with the reason.
- **Condition-driven Council design comparison (`policy_auto.py`).** After the prior-art pass, inspect `spec_defaults.council_design_candidates(spec)` (`deep_reasoning`/`linchpin` items with `tweak_likelihood: "high"` and `>=2` distinct `alternatives`). When candidates and `~/.claude/skills/council/` exist, run `python3 ~/.claude/skills/council/scripts/policy_auto.py run-design-comparison --spec <spec.json> --item-id <item-id> --repo-root <root> --budget-token <plan-slug>-<item-id>` (SSOT `council_auto_policy`, strict isolation, egress clearance, shared call caps). When `council_auto_policy` disables `plan-builder`, record the skip and make 0 calls (never fall back automatically); only on explicit manual owner request may you run `python3 ~/.claude/skills/council/scripts/council.py --caller plan-builder --approve-brief` with a fresh `--budget-token` (never `--build` or `--debate`). Carry the result into existing item `alternatives` and rationale (`why` / `open_questions`) without changing the plan schema. Preserve prior-art research, never decide an owner-only question, and never prescribe a model in the plan.
- **LLM review gate binding (condition-driven via `spec_defaults.py`).** Auto-fill review gates per session with `spec_defaults.default_review_gates(session)` (`mechanical`/`standard_build` → `llm-review-low`, `agentic_build` → `llm-review-medium`, `deep_reasoning`/`linchpin` → `llm-review-high`, stacking `adversarial-review` when `peer_triggers` is non-empty, `[]` for read-only `acceptance_review: true` or non-code spikes) matching the review policy by task class in `schemas.md`, matching the review policy by task class in `schemas.md`, and preserve the declared independent review requirement.
- **Sessions** — how items batch into execution sessions, plus each session's `dispatch` block (`depends_on`, `parallel_group`, `requires_human_checkpoint`). **Slice vertically**: each session cuts a complete path through every layer it touches and leaves something checkable (that's what its `verify` block bites on) — not one layer at a time. Exception: a wide mechanical refactor sequences **expand → migrate in batches → contract** so every session lands green.
- **Parallelism** — ask **"which of these could run at the same time, if they couldn't conflict?"** Then design for the answer: freeze a shared interface in an early **sequential** session and make the consumers `depends_on` it; group only sessions whose **written paths are disjoint**; name the integration point (group members are barred from committing — for a `dispatch.isolation: "worktree"` group `build_plan.py` writes the integration session itself). Ask for `touches` as **paths, not prose** on every write-heavy item — it is the conflict-matrix input, an item with none makes its session ineligible for a group, and prose is treated as conflicting with everything. Parallel is the default: in a pure chain, the first build refuses a link between file-disjoint sessions that has no `dispatch.depends_why` naming the result it needs; `serial_reason` does not answer a link. Contract: `../../plan-execute/references/parallel-group-contract.md`.
- **Open decisions — the fog test** — for every session, ask whether its prompt hinges on a decision nobody has made yet. If the question **can be stated precisely now** (regardless of whether it can be answered now): resolve it in the interview, or author an early **decision session** (research / prototype / grilling shaped) that `depends_on`-blocks the sessions consuming its answer — with a human checkpoint when it's a genuine judgment call. If it can't be stated sharply yet: record it in top-level `open_questions` with what would sharpen it. Never leave an unmade decision embedded in a build session's prompt — plan-harden's `decision-debt` lint flags exactly that.
- **Out of scope** — "what is this plan consciously NOT doing?" → top-level `out_of_scope`. Entries never graduate into sessions; the closing acceptance review checks the boundary held.
- **Interview for class, risks, touches and checks (schema v8)** — the author says what the work is, what is risky and how it is checked; the executor picks the model and effort (`~/.claude/skills/plan-execute/references/route-at-dispatch-contract.md`; the human word for a session is **slice**, the code keeps `session`). Ask, per slice:
  - **`task_class` (REQUIRED at v8; a v8 session without it fails the build)** — `mechanical|standard_build|agentic_build|deep_reasoning|linchpin`. Offer the class definitions (`references/model-effort-guidance.md` → "Class definitions"); let the user make the `agentic_build` vs `deep_reasoning` vs `linchpin` call. **Do not infer it silently from prose.** Pre-v8 specs keep the old rule: `task_class` optional, `model` required.
  - **Risks (`peer_triggers`)** — "what could go badly wrong here?" Record them as the existing `peer_triggers` risk flags; they raise the override floor. No new field.
  - **`touches` on every item** — paths, not prose (`[]` for none).
  - **Verify gates and checks** — author `verify.gates`, checks and evidence contracts; for a check an EARLIER slice wrote that this slice may not edit, list its repo-relative path in `verify.locked` (regular files only). When a session carries an `llm-review-*`, `cross-family-review-*` or `adversarial-review` gate, also ask for its **`verify.blocking_rule`**: two or three numbered conditions, each a failure a test could show (`build_plan.py` warns when it is missing). Default for later rounds: "After round 1, a later review blocks only when the plan's stated result for the session fails, or when other behaviour changes. All other faults go to a follow-up list that the owner sees." (owner decision D2). Omit `llm-review-*`/`cross-family-review-*` on read-only `acceptance_review: true` sessions (`build_plan.py` refuses them; rely on `verify.checks`, `verify.locked`, and `land`'s whole-branch review).
  - **Model is an override, not a question.** Leave `model`/`reasoning` out. Set both or neither, only as an exception, with a `why_model` saying what the class default would get wrong. It may not sit below the risk floor (refused when the slice has any `peer_triggers` or is `linchpin`).
  - Use the current version from `schemas.md` for new plans (`"plan_schema_version": 9`, including `decision_brief.owner_call` on blocked work). Every session still gets a wall-clock `effort`.
- **Verification posture (condition-driven)** — "how do we KNOW each session is really done?" Draft a `verify` block for any session with a checkable deliverable. Default `on_fail: rework`. Auto-infer `require_evidence: true` via `spec_defaults.should_require_evidence(session)` (always true for bug-fix, safety-mechanism, `deep_reasoning`/`linchpin`, `peer_triggers`, and `acceptance_review` sessions) and infer `dispatch.codex_shell` / `notify_on_halt` / `notify_on_complete` when conditions match. This is the single highest-leverage move for unattended runs; without it `DONE` is just the session's say-so. Bind every strict gate and numeric target to a runtime honest-floor exit: approved wall-proof/ceiling targets must exit 0 in the `argv` gate script (or be encoded in `verify.blocking_rule` for LLM review gates), while unmet hard invariants and fail-closed safety gates never pass as `DONE` and must close `BLOCKED` with `owner_call` and wall-proof evidence (`~/.claude/skills/plan-builder/references/interview-guide.md` → "Evidence & invariant rules").
- **Narrative — the goal beyond the goal** *(2026-10-18)* — always ask: "when this plan succeeds, what happens next, and what would show, after it lands, that it paid off?" Record the answer in `narrative` (WHY the plan exists and what should change once done; 3 of 52 plans had filled it). Its after-landing measurement becomes one acceptance criterion below, with the command and the calendar date it is due. For optimization, cleanup, or hardening plans, test the 4 levers on the same axis (10x–100x leap, radical subtraction, class-wide sweep, or invariant proof — zero extra scope) and record the rejected tame ceiling per `~/.claude/skills/plan-builder/references/interview-guide.md` → "Narrative — the goal beyond the goal".
- **Plan-level acceptance criteria + the closing review** — 3–7 checkable statements, then a final `acceptance_review: true` session that validates them against the repo itself (per criterion ACHIEVED, GAP or NEVER CHECKED; only an all-ACHIEVED review completes without a human halt, GAP and NEVER CHECKED both park the plan, except the after-landing measurement criterion, which may stay NEVER CHECKED until its due date and is reported with that date; with a `spec_ref` in `spec.json` it appends one result line per requirement id to `## Results` of SPEC.md — see `schemas.md` "Closing acceptance review"). `build_plan.py` warns on a ≥4-session plan without one.
- **Depth of a session prompt** *(2026-10-18)* — for a `deep_reasoning` or `agentic_build` session, the drafted prompt names (1) the rawest material the session starts from (logs, transcripts, data, the running system — not a summary of them), (2) the instrument a top professional in that field would use (a profiler, a database query, a statistical test, the real operation end to end — never a text-shape proxy such as a status line, a file size or a plausible reading of the code), and (3) the check other than the agent itself that shows the result is right (the session's `verify` gate or `require_evidence`). Sessions whose prompt named the task and not the instrument are the source of the harness's no-proxy rules.
- **UI sessions** — a session that builds or changes a UI names `ui-craft` (BUILD, then REVIEW) in its prompt, and its REVIEW frames are the session's evidence.
- **Autonomy posture** — "where MUST a human look, vs. where can a gate decide?" A `requires_human_checkpoint: true` gate REQUIRES a companion `dispatch.checkpoint` brief (`reason`, `decision`, optional `options`); the build refuses without it. **Litmus test: if you and the user cannot name what would make the human answer anything other than "proceed", the gate has no decision — don't create it.**
- **Shipping posture** — should any session commit / push / open a PR / deploy when it finishes? Default nothing (opt-in). Ship-ready → `commit-push`; spike/research → `commit` or none.
- **Infographic template** — `phase-journey`, `maturity-ladder`, `hub-spoke`, `before-after`, `pillars`, or `custom`.

#### Dual-layer authoring — the highest-leverage move

For each item and session, draft **two** texts:

- `human_summary` — one or two plain-English sentences, the voice you'd use
  explaining the work to a peer in a hallway. No acronyms, no file paths. This is
  the most prominent text on the card.
- `deliverable` — one sentence: "when done, X exists / Y is verifiable / Z is
  true."

The user almost never volunteers these. Draft both from the title and
description, show the draft, let them refine. Technical detail
(`description`, `agent_instructions`, `schema`, `mockup`, `code`, `touches`) goes
into the agent-spec layer — collapsible, but always in the DOM.

**Lead with what's likely to change.** Put the decisions a reviewer would most
want to change first (data models, interfaces, user-facing behaviour); bury
renames and wiring at the bottom. Flag each judgment call with
`tweak_likelihood` + `alternatives` so it surfaces in the plan's decision
hotspots instead of vanishing into execution order.

### 2. Task classes

<!-- routing-ssot: vN (stamp with your own SSOT's revision) -->
<!-- canonical source: ~/.claude/model-routing.yaml (task_classes). The class definitions live in references/model-effort-guidance.md; the model and effort each class resolves to are the executor's input (that file's history sections and schemas.md -> "Codex rubric"), not the author's choice. -->

Pick the class by what the slice **is**, not by the model you would like. The definitions
(what each class means, how to pick, when an override is justified) are in
`~/.claude/skills/plan-builder/references/model-effort-guidance.md` → "Class definitions".
This file does not restate the model table: the resolver owns it, and a copy here goes
stale. Keep `effort` (wall-clock size: `S`/`~2h`/`half day`) separate from reasoning depth.

### 3. Build the spec and run the script

Compile the answers into a JSON spec (full schema: `schemas.md`) and save it —
`/tmp/plan-spec.json` is fine.

For each session the `prompt` field is the **task body** the dispatched session
receives, 150–300 words: specific instructions, pre-session decisions called out.
`build_plan.py` wraps it with the item scope, a pointer to the context bundle,
and the closeout contract — never write closeout instructions yourself.

Never put a design record or contract freeze and a long proof in one session.
Session 1 writes the record and passes review; the proof session depends on it.

Preview the combined review with `python3 ~/.claude/skills/plan-builder/scripts/session_size_lint.py /tmp/plan-spec.json`.
Follow “Review sizing” in `~/.claude/skills/plan-builder/references/schemas.md` before building.

```bash
python3 ~/.claude/skills/plan-builder/scripts/build_plan.py /tmp/plan-spec.json [<plan-dir>] [--register-in <project-root>]
```

Emits:

```
<plan-dir>/
├── PLAN.html          # canonical dashboard + per-item/session state
├── spec.json          # authoring input (kept for rebuilds)
├── manifest.json      # immutable dispatch graph
├── run_state.json     # mutable runtime state
├── _closeouts/        # write-ahead log
├── sessions/sNN.prompt.md + sNN.context.md
└── run.ndjson
```

Default output is `./_plans/<slug>-<today>/`. `--rebuild` regenerates over an
existing directory.

Rebuilding a plan that has already run needs `--preserve-state`, and is REFUSED
without it. Per-session/item status lives ONLY in PLAN.html's `data-status`
attributes (that is what /plan-execute dispatches from), and a rebuild renders
every article at `TODO`. `--preserve-state` carries the recorded state forward —
status, closeout notes, `data-updated`, the shipping badge, plus
`run_state.json`. Sessions/items the rebuild ADDS start at `TODO`; ones it
REMOVES stay gone. To restart a plan deliberately, delete `PLAN.html` first.

Useful before building anything destructive:
`build_plan.py <spec.json> --dry-run-shipping` prints every commit/push/PR/deploy
action declared across the plan and writes nothing.

**Dashboard JS guard.** The build runs ESLint `no-undef` over the dashboard's
assembled inline `<script>` before writing `PLAN.html` and aborts on any
undefined identifier. A single runtime `ReferenceError` there silently freezes
the status nav at its authored fallbacks while the page still *looks* valid —
this is how an `isOpus is not defined` typo shipped once. It degrades to a warning
if Node/ESLint aren't installed. A failure is a real bug in
`assets/base-template.html` or `assets/infographics/*.js`, not something to
route around.

### 4. Register the plan

`--register-in <project-root>` updates `<root>/_plans_index.md` with the run
command and amends `.gitignore` so runtime state (`.lock`, `_closeouts/`,
`run.ndjson`, `run_state.json`, `HALT_NOTICE.txt`, `LAND_NOTICE.txt`,
`_worktrees/`) stays local while `PLAN.html`,
`manifest.json` and `sessions/*` are committed. It also prints a one-line snippet
for the project's `CLAUDE.md` / `AGENTS.md`.

When Orca is running, follow “Open the plan in Orca” in `~/.claude/skills/plan-builder/references/build-and-architecture.md` for the plan dashboard.

**Condition-driven hardening (default-ON).** After building, compute `mode = spec_defaults.should_auto_harden(spec, no_harden=no_harden)` (`skip` on `--no-harden`, `quick` for docs-only `<=2`-session plans with empty `peer_triggers`, `full` otherwise) and call `spec_defaults.record_plan_defaults(plan_dir, harden_source=source, harden_mode=mode, preserve_existing_source=False)` (`explicit_flag` for `--harden`, `default` for auto-chained, `explicit_opt_out` for `--no-harden`) BEFORE invoking `plan-harden` (which calls `record_plan_defaults(..., preserve_existing_source=True)` so builder's `explicit_flag` is preserved).

When the repository has another active plan, ALWAYS add an order table to the report: number, plan title, when to start it, the owner's part, and which plans can run at the same time (same number, different letter). Take the shared files from the last lines of `session_size_lint.py <plan-dir>`; plans that share a file do not get the same number.

Report back: the path to `PLAN.html`, the next command (if unhardened via `--no-harden`, ALWAYS recommend the **plan-harden** skill first and list **plan-execute** only as the post-hardening command; if hardened, report hardened status and the run command), the index snippet, and the
counts (sessions, items, categories) plus the first session.

### 5. Running the plan

From Codex:

```bash
python3 ~/.claude/skills/plan-execute/scripts/run.py plan <plan-dir> --harness codex
```

…then invoke the **plan-execute** skill, which owns the dispatch loop. From
Claude Code: `/plan-execute <plan-dir>` (no `--harness`).

Invoke `plan-harden` before execution. Report the reviews that actually ran.
A required independent review must complete before the plan is ready.

## Operating principles

- **The dual-layer principle.** One document, two audiences: a human-readable plan (prominent, serif, callouts) and an agent-runnable spec (inside `<details class="agent-spec">` — visually quiet, always in the DOM). If the human layer can't stand on its own, the plan won't survive a quarter on the shelf.
- **Why the comment anchors matter.** Every `<article>` is wrapped in `<!-- ARTICLE:<id>:BEGIN -->` / `:END -->` anchors placed *between* elements. They give the runner a collision-proof target for atomic whole-block replacement. Don't move them inside a start tag or remove them — the runner depends on exactly one pair per id.
- **Why state is split.** `PLAN.html` is canonical for per-item/session status. `manifest.json` is the **immutable** dispatch graph. `run_state.json` holds mutable runtime state. `_closeouts/<sid>.json` is the write-ahead log. **Never put mutable runtime state in `manifest.json`.**
- **Why dispatched sessions never edit the plan.** They return a `<plan-execute-closeout>` block; the orchestrator does every write. This keeps a crashed session from corrupting state and keeps mutation idempotent.
- **`dispatch.subagent_type` is a Claude concept.** It is *ignored* under `--harness codex` (effort rides `-c model_reasoning_effort=`), and the literal `"fork"` is **BLOCKED** there outright — a fork needs the orchestrator's live conversation context, which `codex exec` reading a prompt file cannot reproduce. If a plan may run from Codex, leave `subagent_type` `null` unless you have a Claude-specific reason.
- **Don't design sessions around a particular dispatch transport.** Human checkpoints and cross-session resume live outside what any single-turn dispatch mechanism can host; the runner decides transport, and that decision is invisible to the plan.

## Files and references

- `~/.claude/skills/plan-builder/scripts/build_plan.py` — builds the plan directory from a spec.
- `~/.claude/skills/plan-builder/scripts/spec_defaults.py` — strictly read-only CLI (`--spec`, `--measure-adoption`, `--audit-safety`, 0 provider calls) and deterministic defaults/provenance/audit helpers.
- `~/.claude/skills/plan-builder/scripts/validate_spec.py` — validates a spec before build (IDs, dependency graph, dispatch fields).
- `~/.claude/skills/plan-builder/references/schemas.md` — **the authority**: full spec schema, model + reasoning rubric, Codex rubric, verify/shipping/checkpoint blocks, closing acceptance review.
- `~/.claude/skills/plan-builder/references/interview-guide.md` — deep interview rules, honest-floor exits, ambition check on the same axis, parallelism shaping, postures, and prompt depth.
- `~/.claude/skills/plan-builder/references/examples.md` — sample specs per plan archetype, with dispatch patterns.
- `~/.claude/skills/plan-builder/references/infographic-templates.md` — what data each of the 5 templates needs and when to recommend it.
- `~/.claude/skills/plan-execute/references/dual-harness-contract.md` — how one plan directory runs from either harness; read before authoring Codex-pinned sessions.
