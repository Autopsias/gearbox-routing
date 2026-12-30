---
name: routing-update
description: "Check and update model routing after a release, price change, deprecation, effort change or CLI update. Covers Claude, Claude GLM, Codex and Antigravity. Use routing-retro to assess past outcomes."
allowed-tools: [Read, Write, Edit, Bash, Glob, Grep, Skill, AskUserQuestion, WebFetch, WebSearch, mcp__exa__web_search_exa, mcp__exa__web_fetch_exa, mcp__exa__agent_run, mcp__perplexity-ask__perplexity_ask, mcp__ref__ref_search_documentation, mcp__ref__ref_read_url]
effort: high  # SSOT recalibration is judgment-heavy (pricing/tier tradeoffs feed every future dispatch); the mechanical apply is checklist-driven. Verified honored in binary 2.1.170.
---

# /routing-update — model-landscape change → researched, approved, applied everywhere

One command to take a model-landscape change (new model/family, price change, deprecation,
effort-semantics change, Claude Code binary bump) from **research** to **a single
operator-approved changeset** to **every consumer surface regenerated, guard-verified, and
committed**. Replaces the edit-by-hand sweep across ~9 files.

**Prime directive — read, never hardcode.** This skill reads `~/.claude/model-routing.yaml`
(the SSOT) and `~/.claude/evals/routing/README.md` (the runbook) at runtime for every tier
value, price, agent pin, and trigger. Nothing in this skill's own prose carries a model
name, price, or effort tier as ground truth — so the skill never drifts and never joins the
SSOT `consumers:` list. If an instruction here ever disagrees with the SSOT, the SSOT wins.

**Edit in the source worktree, deploy to see it live.** Every `~/.claude/...` path above is
where the SSOT is *read from* (or, for a live `~/.claude`, deployed to) — the actual edits
this skill makes land in the source worktree `~/your-private-harness`, committed and pushed
there, then fast-forwarded into `~/.claude` (`git -C ~/.claude pull --ff-only`). Never hand-edit
routing surfaces directly in `~/.claude`; see `~/.claude/CLAUDE.md` § "This tree is a DEPLOY
TARGET".

**One approval, then everything.** The operator approves the changeset ONCE (step 4); after
that the full apply checklist runs without further per-file questions. Only a `verify-routing.sh`
failure or a genuinely new decision discovered mid-apply comes back to the operator.

## Checklist (all 6 steps)

- [ ] **Snapshot** — read SSOT, runbook, check git status
- [ ] **Research** — parallel fan-out (`/claude-api` first, then external priors), or binary-bump canary
- [ ] **Impact diff** — map findings onto SSOT blocks + consumer surfaces (incl. the three skills' prose CONTENT, not just their stamps)
- [ ] **Changeset proposal** — write the changeset file, get operator approval (the one gate)
- [ ] **Apply** — run the full checklist top to bottom, guard-verified
- [ ] **Post-apply** — eval re-run scope, nudge retro, owner-gate check, memory pointer, decay pass (generation change, or 90 days since the last pass)

## Flow

### 1. Snapshot

- Read `~/.claude/model-routing.yaml` — note `version:`, `last_reviewed:`, the `prices:`
  block, `task_classes:`, `effort_policy:`, `agents:`, `degradation:`, `main_session:`,
  and the `consumers:` list (this list IS the apply surface set — don't work from a stale
  copy of it in your head).
- Read `~/.claude/evals/routing/README.md` — the re-run triggers table decides what class
  of update this is and what post-apply eval it demands.
- **Read accepted benchmark evidence offline (read-only dry run):** run
  `python3 ~/.claude/skills/routing-update/scripts/read_modeval_bundle.py --dry-run` (verifies
  the bundle named by `~/.claude/docs/modeval-bundle-pin.json` against its independent SHA-256
  pin, enforces schema compatibility and freshness, and screens EVCC `[CANARY-CANDIDATE]`
  entries without editing `model-routing.yaml`). If the bundle is missing, damaged, stale, or
  incomplete, the reader exits non-zero and routing policy stays unchanged. Without the reader
  script, skip this step.
- `git -C ~/.claude status --short` — the apply step (5) requires a clean tree for the
  files it touches. Pre-existing unrelated dirt is fine (stage only your files at commit),
  but any pre-existing dirt ON a routing surface must be resolved or explicitly deferred
  by the operator before applying.
- Classify the trigger:
  - **binary bump** → the research step is a Core-36 multi-level run in the private benchmark
    repository `<your-org>/<your-eval-repo>` (`run_ladder.py run --run-name <name> --phase core36_anthropic --repeats 1 --core36 core36.json --provider anthropic --model sonnet --levels low medium high`;
    for gateway providers `bedrock`/`openrouter`/`orca`, `run_ladder.py probe-model`), not web research.
    Consume its published output in Gearbox only via `evals/routing/modeval-bundle/`.
    See `references/research-protocol.md` §Binary-bump.
  - **new model / pricing / deprecation / tier-semantics change** → full research fan-out
    (step 2).
  - **retro evidence** (invoked with a `/routing-retro` report as input) → skip web
    research for facts the report already grounds; still verify prices via `/claude-api`
    if any `prices:` row is touched.

### 2. Check each provider and task class

- [ ] Run `python3 scripts/resolve_route.py` in the source checkout before and after the edit.
  Compare every class, escalation, unavailable route and review setting across all profiles.
- [ ] Check the installed catalogs with `codex debug models` and `agy models`.
  Verify every routed effort, including the suffix on each Gemini ID.
  For Claude and the `glm` alias, probe each alias with a harmless prompt, tools disabled,
  and JSON output. Compare the served model in `modelUsage` with the requested alias.
  Record session effort overrides separately. A CLI accepting a flag does not prove it binds.
- [ ] Check builder, harden and execute against the same unpinned plan. Run
  `scripts/pytest-m -q skills/plan-execute/scripts/test_route_at_dispatch_e2e.py`.
  Check the review path separately with `scripts/pytest-m -q skills/plan-execute/scripts/test_codex_review_backend.py scripts/test_codex_supervised.py`.
- [ ] Report missing access, quota refusals, prices and evidence gaps per provider.
  Keep unmeasured choices provisional. Do not equate effort names or cost across vendors.

### Research sources

Follow `references/research-protocol.md`. Summary:

- **For Anthropic, use `/claude-api` when available** — authoritative model IDs, pricing, deprecations, effort
  availability per model. This is how the SSOT's `prices:` were verified originally
  ("never from memory"). For each vendor, cite its official model, price and deprecation pages. Leave unavailable prices unknown.
- **External priors in parallel** — Exa (`mcp__exa__web_search_exa`, `mcp__exa__agent_run` for
  a genuinely new tier) + Perplexity for benchmarks/practitioner signal; `mcp__ref` for
  Anthropic docs deltas (effort doc, models overview, Claude Code model-config).
  Precedent artifact shape: `evals/routing/external-priors-vulcanbench-2026-07.md`.
- **Binary bump path** — run the effort-canary preflight instead; its verdict (dial live
  vs inert per model) IS the research output.

### 3. Impact diff

Map research findings onto the SSOT, block by block: which `prices:` rows, `task_classes:`
defaults, `effort_policy:` shapes, `agents:` pins, `degradation:` entries,
`main_session:` values change — and which consumers that touches. Walk
`references/apply-checklist.md`'s surface table top to bottom and mark each surface
**touched / untouched**; explicitly check the three easy-to-miss surfaces:

1. `skills/plan-execute/scripts/run.py` (`_FALLBACK_LADDER` / `_REASONING_DIRECTIVE` —
   code-authoritative carve-out; a ladder/tier change edits CODE first, SSOT mirrors),
2. `epic-dev-assignments.yaml` (authoritative for `epic-*` rows),
3. `~/.claude/settings.json` (`model` + `effortLevel` vs `main_session:` — warn-checked by
   `verify-routing.sh` but user-owned; drift here is a finding even when nothing else changed).

Then map the change onto the **prose CONTENT** of the three skills that carry routing
advice for each provider — `/plan-builder`, `/plan-harden`, `/plan-execute`. Their stamps
are guard-checked; their content is not, so this is where the SSOT and reality drift apart.
List every rubric cell, lint rule and dispatch paragraph the change touches. Run
`scripts/check_stale_values.py` with the superseded literals to get the mechanical half of
the list. Details: `references/apply-checklist.md` §Step 7.

**If the diff is empty** (no landscape change found): report "no model-landscape change
detected", but STILL report any surface drift the walk uncovered (e.g. settings.json vs
`main_session:`, or a stale-value hit in a consumer skill) — that is this skill's built-in
regression check, not noise.

### 4. Changeset proposal — the one operator gate

Write `evals/routing/results/<today>/ROUTING-v<N+1>-PROPOSED-CHANGESET.md` in the
FINAL-CHANGESET house format (precedent:
`evals/routing/results/2026-07-03/ROUTING-v1.1-FINAL-CHANGESET.md`): a **Governing
principle** paragraph, then **Diffs** as `D1..Dn` bullets — each with the exact
old → new value, the file(s) it lands in, and bracketed evidence (eval cell, `/claude-api`
verification, doc URL, operator decision + date) — then **Digest must reflect** and
**Confidence** sections.

Present a compact summary and ask via AskUserQuestion (lead with a recommendation, marked
`(Recommended)` — never neutral options): approve all / edit specific diffs / abort.
On approval, rename/annotate the file `PROPOSED` → `FINAL` with the approval date. The
runbook's SSOT-change protocol (README §"SSOT change protocol") applies from here on.

### 5. Apply — the full checklist, in order

Run `references/apply-checklist.md` top to bottom. Order matters (SSOT first, renders after,
guard last). Never `--no-verify`; a guard failure is fixed forward, never bypassed. The
commit message carries the literal token `routing-pin-change: approved-by-operator <YYYY-MM-DD>`.

**Adoption registry (canary/proposal changesets only).** When this changeset ADOPTS or
ROLLS BACK a `/routing-retro`-sourced `aggregate_outcomes.py` proposal (an upgrade,
downgrade, or canary in `cells[]`/`canaries[]` — carrying a `proposal_id`), append one line
to `evals/routing/adoptions.ndjson` in the source worktree as part of this same apply:
`{"proposal_id": ..., "ssot_version": <the NEW version this changeset produces>, "date":
"YYYY-MM-DD", "class": ..., "old_rung": "<model>@<reasoning>", "new_rung":
"<model>@<reasoning>", "action": "adopt" | "rollback"}`. **`ssot_version` is an INTEGER**
— the SSOT's own `version:` value, written bare (`16`, not `"16"` and not `"v16"`). This
file is hand-authored, so the type was left unstated once and a quoted value crashed the
whole aggregation run on an ordered comparison; `did_it_help` now coerces `"16"`/`"v16"`
and skips a record it cannot read at all, but write the integer. This is the boundary
`aggregate_outcomes.py`'s `did_it_help` reads back at the next retro to compare the
class's verified cohorts before vs after — by `ssot_version_ran`, never by calendar date,
since a source adoption is not live in the ledger until `gearbox deploy` ships it (see
`did_it_help` in `skills/routing-retro/scripts/aggregate_outcomes.py`). A changeset with no
`proposal_id` in play (an ordinary price/model-landscape update) skips this — the registry
is only for retro-sourced proposal adopt/rollback decisions.

### 6. Post-apply

- **Eval re-run scope** — from the runbook's re-run triggers table: binary bump → effort
  probe already run; price-only change → re-price existing Core-36 results against updated
  `prices:` at minimum; new model GA / task_classes semantics change → recommend a
  Core-36 calibration eval in `<your-org>/<your-eval-repo>` (`run_ladder.py run --run-name <name> --phase <phase> --repeats 1 --core36 core36.json --provider <provider> --model <model> --levels <levels>`, where `<phase>` is `core36_<provider>` or `core36_gemini` for `agy`), then vendor and pin the accepted bundle under `evals/routing/modeval-bundle/` + `docs/modeval-bundle-pin.json`.
  Recommend, with the runbook row cited; the operator decides spend.
- **Re-try failed plan sessions** (new model GA or generation change only) — list retired
  sessions whose retire reason names a failed review, a gate budget or a model
  limit: `grep -oE 'session .s[0-9]+[a-z]?. was retired [^ ]+ [^"\\]*(review|rounds|gate budget|model)[^"\\]*' ~/your-private-harness/_plans/*/spec.json ~/DeveloperFolder/*/_plans/*/spec.json | sort -u`
  (12 lines; read each, keep only the ones the agent failed).
  Offer up to 3 as re-dispatch candidates on the new model, each with a sharper prompt and the
  original check; the operator decides spend. Trial from 2026-12-10
  (`docs/worth-adopting/2026-12-10-addy-osmani-ambition-bottleneck.md`): keep this bullet if 2
  or more pass their original check without owner help, else delete it; book that check with
  `/followups` on the day this step runs.
- **Nudge the retro**: "run `/routing-retro` after ~1 week of sessions on the new mapping" —
  the update changes the table; the retro is what proves the table works.
- **Owner-gate check** (runbook §"Peer-gate-miss promotion"): while you're the reviewer
  touching the SSOT, check `evals/routing/MISROUTES.md` for any `peer-gate-miss`-classed
  entry; if one exists, surface the promotion obligation to the operator.
- **Memory pointer**: if key facts changed (SSOT version, default pairs, new operating
  commands), update `~/.claude/projects/-Users-USER-DeveloperFolder-example-project/memory/reference_model_effort_routing_system_20260703.md`
  and its MEMORY.md index line.
- **Instruction-decay pass — model-generation changes, or 90 days since the last pass.**
  When the trigger was a new family or a major version of a lineup model, or the newest
  `evals/routing/results/*/RETIRED-RULES.md` is more than 90 days old, run `references/instruction-decay.md`:
  probe whether the failure-derived rules in CLAUDE.md and the skills' gotcha sections
  still earn their context on the new model, and propose retirements through the same
  changeset gate. Skip for price/deprecation/binary-bump triggers — those change costs
  and plumbing, not model behavior.

## Failure modes to refuse

- Editing any consumer surface WITHOUT bumping the SSOT `version:` (stamp checks will
  fail, and rightly so — a content change without a version bump is not a supported path).
- Applying a `prices:` change sourced from memory or a news article alone — `/claude-api`
  verification is mandatory for price rows.
- Moving a model, tier or effort pin on price alone — a cost decision wearing a quality
  decision's clothes. Carry a quality reading from our own data: the outcome ledger
  (`/routing-retro`), a canary, or the calibration eval. Equally: citing a gap inside its
  confidence interval as if it were a finding.
- **Bumping a `routing-ssot` stamp without running the step-7 content scan.** The stamp
  asserts the prose agrees with the SSOT; the guard only checks the number. Bumping it
  while the prose still recommends the old value is the failure this skill exists to
  prevent, and it passes every gate we have.
- Bypassing a red `verify-routing.sh` with `--no-verify` or the recovery env escapes —
  those escapes are for hook-documented recovery cases only, never for landing this skill's
  changes.
- Editing `degradation:` in the SSOT without editing `run.py::_FALLBACK_LADDER` FIRST
  (code is authoritative; the SSOT mirrors), or `agents.epic_*` rows without
  `epic-dev-assignments.yaml` (same, sibling-SSOT-authoritative).
