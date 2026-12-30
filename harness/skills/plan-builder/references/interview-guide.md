# Plan Builder — Interview & Authoring Guide

Deep interview procedures, authoring rules, and posture guidance for `/plan-builder`. Read the relevant section during step 1 (interview) and step 2 (spec compilation) of `SKILL.md`.

## Contents

- [Starting from SPEC.md or a PRD](#starting-from-specmd-or-a-prd)
- [Repo profile cache](#repo-profile-cache)
- [Narrative and Explainer](#narrative-and-explainer)
- [Prior-art pass (RS-01)](#prior-art-pass-rs-01)
- [Sessions, vertical slicing, and parallelism (PL-03)](#sessions-vertical-slicing-and-parallelism-pl-03)
- [Open decisions, embedded programs, and grammar scopes](#open-decisions-embedded-programs-and-grammar-scopes)
- [Schema v8 — class, risks, touches, checks, and overrides](#schema-v8--class-risks-touches-checks-and-overrides)
- [Codex-shell posture](#codex-shell-posture)
- [Verification posture and LLM review levels](#verification-posture-and-llm-review-levels)
- [Plan-level acceptance criteria and closing review](#plan-level-acceptance-criteria-and-closing-review)
- [Autonomy posture and decision briefs](#autonomy-posture-and-decision-briefs)
- [Shipping posture](#shipping-posture)
- [Dual-layer authoring](#dual-layer-authoring)
- [Prompt depth and subagent_type steering](#prompt-depth-and-subagent_type-steering)

---

## Starting from SPEC.md or a PRD

*(2026-11-20)* If the work is larger than one plan, stop and send the owner to `/spec-builder` first; do not stretch one plan over it.

**One draft, one reply.** With a `SPEC.md`, the owner already answered the questions of scope. Do this, in this order:

1. Run `python3 ~/.claude/skills/plan-execute/scripts/next_plan.py <SPEC.md> P<n>`. `covers`, `binds` and `boundaries` are settled: carry them over and do not ask them again. An `L<n>` marker points to the owner's words in `docs/spec/log.md`; read it when a line can be read in two ways. Show each line of `owner_first` that this plan cannot start without. Treat `open_from_earlier` as work of this plan or name the plan that takes it.
2. Test what this plan stands on, on this machine: each tool of the `## Stack` section that the plan uses (installed, version, does it start), each file format it must read or make, and each new dependency. A test settles a choice that would otherwise be a question. Do the prior-art pass (RS-01) here, before the draft: a draft that says "nothing exists" without a search sends the owner's one reply to the wrong choice.
3. For each id in `covers`, decide if the check after "shown by" can run at the end of this plan. When it cannot, say what this plan proves and which plan proves the rest.
4. Make the prototypes ("Prototypes before the draft", below). Then write one draft: the result in one sentence, the example that you made, each open choice with your pick and the reason, the steps, and what is not in the plan. When a hook names a file for a draft, the draft goes there and follows the hook's form. That file is this draft, not an extra round.
5. The owner's reply settles the draft. Build and harden without another question, except for a rail that needs the owner (money, credentials, an irreversible act). A comment on one line changes that line; it does not open a new round.

If a `SPEC.md` exists for this work, read the entry of this plan (its plan line, `P<n>`, and any `Detail:` lines indented under it, which are the owner's own words for this plan) and the requirements it covers, and draft the items and their `covers` from them. A detail that no item takes up is named to the owner. Write `spec_ref` (`path` and `plan`) and each item's `covers` into the plan spec by default; if you draft from a `SPEC.md` without `spec_ref`, state why in one line of the spec. Reason: `spec_ref` is optional and warn-only, so without this default the coverage warning and the write-back never run. If the owner points to an existing PRD in a repository, read its requirements the same way and keep their ids as the `covers` ids.

When optional epic PRDs (`docs/spec/prd-epic-*.md`) exist alongside `SPEC.md`, read every epic PRD linked from the plan's requirements:
- **Requirements -> `covers`:** carry the exact registered epic IDs (`E0X-FR-N` when parent-linked, `FR-N` when standalone) from `SPEC.md ## Requirements` and the linked `prd-epic-*.md` into item `covers`. Both the `SPEC.md` row (with its canonical epic link and `[L<n>]` citation) and the linked epic definition are required for zero coverage warnings.
- **Failure modes -> `verify` gates:** turn rows from `## Failure modes, rules and edge cases` (and any `## Seams` outage fallbacks) into concrete session `verify` checks and invariant tests so failure paths are tested, not deferred.
- **AI eval thresholds -> acceptance criteria:** pull settled ship thresholds, rollback triggers, and refusal/timeout fallbacks from `## Product and AI specifics` into plan-level acceptance criteria and session verify checks (never invent thresholds left as `open` or `E0X-OQ-N`).

## Prototypes before the draft

*(2026-12-30, owner decision; check due 2027-01-30.)* The method is `~/.claude/references/prototyping.md`. In a plan:

1. **Ask each deliverable: "who will see or use this, and what would make them say it is wrong?"** Ask each link between two sessions: "what if the first result is not what the second one needs?" Each answer that nobody has tried is a doubt and gets one record.
2. **Run now** what needs no new code or a short script. Run independent ones at the same time.
3. **Run in the plan** what needs parts of the build: the first session makes one thin path on real data (`kind: spike` when its code is thrown away), and the sessions that depend on its answer have it in `depends_on`. For a screen, that session names `ui-craft` DIRECTION and REVIEW.
4. **Show, do not describe.** The draft holds the example (the text itself, or a picture or a page to open) and one question for it. The owner's one reply settles the draft and the example.
5. **Take the example into the acceptance criteria:** "the result matches PT2 on a new day of real data". The closing review checks it with a fresh AI user.
6. **`--auto` or no owner:** take the version that won the AI comparison and write `waiting` in `owner_look`.

## Repo profile cache

Before deriving any repo grounding for the interview (stack, layout, conventions — e.g. to draft `touches`, session prompts, or `why_model`), run:

```bash
python3 ~/.claude/scripts/repo-profile-cache.py get
```

- On `HIT`: reuse the cached profile instead of re-reading manifests.
- On `MISS`: derive as usual and `put` the derived profile (five keys: `stack`, `dependencies`, `topology`, `conventions`, `vocabulary`) so the next run reuses it.
- On `NO-CACHE`, script missing, or any error: derive as usual — the cache is never a correctness dependency. *(Added 2026-07-09, source: everyinc/compound-engineering-plugin gap review.)*

## Narrative and Explainer

### Owner request — verbatim capture (optional)

*(Optional top-level `owner_request`; no `plan_schema_version` bump.)* During the interview, check whether the owner provided an approved opening request or brief. When approved owner text exists, record it verbatim in top-level `owner_request` so `build_plan.py` emits it (alongside `infographic.narrative` and `out_of_scope`) in every `sessions/<sid>.context.md` under `## Plan goal & owner words (verbatim)` — with closeout/fence markers scrubbed, up to 4000 chars inline, a `../spec.json` pointer whenever modified, and explicit precedence for later owner-approved decisions (`open_questions` resolutions, `out_of_scope`, session rules). When no approved owner text exists, **explicitly omit** `owner_request` rather than synthesizing or paraphrasing one. After editing top-level `owner_request`, `infographic.narrative`, or `out_of_scope`, run `build_plan.py --rebuild` (with `--preserve-state` on executed plans) to regenerate `sessions/*.context.md`.

### Narrative — the goal beyond the goal

*(Optional field, always asked; 2026-10-18, Rieseberg-derived.)* Ask: *"when this plan succeeds, what happens next, and what would show, after it lands, that it paid off?"*

Record the answer in `narrative` (1–2 sentences: WHY this plan exists and what it should change once done); it renders inside the Plan Achievement section. Measured: 3 of 52 plans filled it, so plans recorded what they build and never what for — one built part (the cross-session findings digest) was removed 2026-10-13 when a later re-measure showed it changed nothing, and no plan step could have caught that. The after-landing measurement from this answer becomes one of the plan-level acceptance criteria.

- **Ambition check on the same axis *(2026-12-05, TRIAL due 2027-01-05)*:** on optimization, cleanup, or hardening plans only, name the tame ceiling the ask implicitly settles for and test whether one of four levers on the same axis beats an incremental tweak — (1) 10x–100x metric leap, (2) radical subtraction (50%+ deleted while preserving behavior), (3) total systematization (sweep the whole bug/surface class), or (4) invariant proof/counterexample — paired with a hard invariant and an honest floor, with zero unrelated scope added. Record the rejected tame ceiling and chosen lever (or `kept incremental: <why>`) in `infographic.narrative` or an item `alternatives` entry so the 2027-01-05 audit can observe shifts without schema changes.

### Explainer — "The plan, explained"

*(2026-08-24, eli5-derived.)* Once the sessions exist, draft the `explainer` field and offer it on every plan. First read the eli5 skill's rules (`../../eli5/SKILL.md` → "Rules for the page") and apply them to ALL human-layer text you draft (`narrative`, `human_summary`, and `explainer`): pictures carry the explanation, show the causal chain, keep and define real names, say only what is true.

Draft from the sessions you just decomposed:
1. A **causal chain** of 2–5 steps, each mapping to one or more session ids, each with a one-sentence `caption` (what this step changes) and an `unlocks` sentence (what becomes possible when it is done — the causal link to the next step).
2. **One analogy** with the place it breaks — never without `breaks`, the build refuses a half-analogy.
3. At most ~3 `terms` the reader cannot follow the chain without.
4. A one-line `recap`.

Draft it yourself and let the user refine — they will never volunteer it. The rendered section's live half (step colors, "You are here", the "Where we are" paragraph) repaints from session `data-status` on every page load, so it follows `/plan-execute` with no runtime writes. Field reference: `schemas.md` → `explainer`.

## Prior-art pass (RS-01)

*(2026-08-12, RS-01.)* Once items exist but BEFORE batching them into sessions, run one bounded research pass per major item: does a proven solution already cover this scope?

Use the same tiered detection order plan-harden's Fork B uses (`~/.claude/references/plan-harden/fork-prompts.md` → "Fork B — external research"): **Perplexity → Exa (web) → Exa (deep) → Ref**, first hit wins, no redundant tier calls. This is a decision input, not a literature review — one question per item, capped findings, don't research the plan's whole domain.

Record the outcome on the item as `prior_art: {decision: "adopt"|"adapt"|"build", source, note}`:
- `adopt` — an existing tool covers it as-is.
- `adapt` — covers most of it; note what is still custom.
- `build` — nothing credible covers it, or nothing fits. **A `build` call made despite a credible alternative surfacing requires `note` to say why.**

Degrade honestly instead of guessing or silently skipping — never leave the field absent. Two honest degrades, and **the builder tells them apart for itself**:
- `research_status: "skipped"` + `research_reason` — when you chose not to run the pass.
- `research_status: "unavailable"` — when the tooling was genuinely not there. Do not reach for `"unavailable"` to save a step: at build time `validate_spec` runs its own configuration probe and **refuses the spec** if it can see research capability configured here, naming what it found (on a stock install, built-in `WebSearch`/`WebFetch` alone make that verdict *available*). The probe reads configuration only (MCP server names + permission deny-lists); it proves "configured and permitted", not "reachable".

Either way, the probe's record is stamped into the built plan as `research_env`, so the skip is recorded by the system and not only asserted by you. `build_plan.py` enforces that every item carries one shape or the other; see `schemas.md` → "Prior-art decision".

## Sessions, vertical slicing, and parallelism (PL-03)

### Vertical slicing vs expand–migrate–contract

*(2026-08-01, from mattpocock/skills to-tickets.)* **Slice sessions vertically**: each session cuts a narrow but complete path through every layer it touches and leaves something demoable or checkable behind — that is what gives its `verify` block teeth — not one layer at a time ("all the schemas", then "all the endpoints").

Exception: a wide mechanical refactor (rename a shared symbol, retype a column) whose blast radius spans the codebase. Sequence it **expand → migrate in batches → contract**, each batch its own session, so every session lands green.

### Parallelism — ask it as a question, not an afterthought

*(2026-08-12, PL-03.)* Once the sessions exist, ask the user plainly: **"which of these could run at the same time, if they couldn't conflict?"** Then design for the answer:

- **Freeze the shared interface first.** If two sessions both need a schema, an API shape, a config format, or a file layout, put an early **sequential** session that decides and freezes it, and make the consumers `depends_on` it. Contract first, fan-out second.
- **Split by files, not by topic.** Sessions belong in one `parallel_group` when their **written paths are disjoint**. Overlapping writes are refused on a shared tree (contract M5) and are a merge cost even under isolation.
- **Name the integration point.** Group members are barred from committing (M1) — shipping is a whole-group act. For a **worktree-isolated** group `build_plan.py` writes the integration session for you (merge producer-first, re-run the union of the members' gates, commit); for a shared-tree group, say which later session absorbs the group's work.
- **Ask for `touches` on every write-heavy item** — a comma-separated list of **paths**, not prose (e.g., `"skills/plan-builder/scripts/build_plan.py, skills/plan-builder/references/schemas.md"`). This is the input the conflict matrix computes from at build and dispatch time: an item with no `touches` makes its session ineligible for a group (refused, contract M2a), and prose is conservatively treated as conflicting with everything.
- **A pure chain must name what each link waits for.** The first build of a new plan refuses a `depends_on` link between two file-disjoint sessions unless `dispatch.depends_why` names the result needed: a path in the earlier session's `touches` or one of its item ids. Otherwise put the sessions in one `parallel_group`. The code checks that the named result exists, not that it is needed; the load of the Mac is not a result, because full test runs go to AWS. `serial_reason` stays a general note. Never silence the refusal by inventing a wrong group or result.

Full field reference: `schemas.md` → "Parallel groups"; frozen contract: `../../plan-execute/references/parallel-group-contract.md`.

### Log events — who writes, who reads

Ask: **"which sessions write a log event, and which sessions read it?"** Ask it whenever two sessions' `touches` share a log, ledger or `run_state` module. Record the answer in each session's `log_events`, and give the reader a `roundtrip_test` (`schemas.md` → "Log events a session writes or reads").

## Open decisions, embedded programs, and grammar scopes

### Open decisions — the fog test

*(2026-08-01, wayfinder-derived.)* For every session, ask whether its prompt hinges on a decision nobody has made yet. Test whether the question **can be stated precisely now — not whether it can be answered now**:
- **Statable** → resolve it in the interview, or author an early **decision session** (research / throwaway-prototype / grilling shaped, sized to answer the question and nothing more) that `depends_on`-blocks every session consuming the answer. Give genuine judgment calls a human checkpoint — auto-accept is for critiquing decisions already made, never for making them.
- **Not statable yet** → record it in top-level `open_questions` with what would sharpen it, instead of pre-slicing the fog into guessed sessions.

**Never leave an unmade decision embedded in a build session's prompt** — plan-harden's `decision-debt` lint flags exactly that.

### Never leave a program embedded in a build session's prompt

*(2026-08-21, measured.)* A prompt may carry an illustrative excerpt (a signature, a config shape, one command). It must not carry a program the session is expected to RUN. A review pass reads prose and cannot execute code: measured on the context-budget plan, a 139-line arming snippet sat at 8, then 8, then 6 open review findings across three rounds (`ast.parse` accepted it and it still raised `NameError` on its first real input) and all six closed the moment it moved into a script with tests. Author it the other way round: one session BUILDS `<script>.py` with its tests, and every later session RUNS it. `build_plan.py` warns on any heredoc of 10+ lines in a session prompt (threshold and evidence in `scripts/plan_limits.py`).

### Narrow scope for stdlib-only grammar readers

*(2026-11-21, two plans.)* A session that builds a stdlib-only reader of a grammar (YAML, shell) names its narrow scope in the prompt: the top-level shapes it must read, and that every other shape is accepted unread. A prompt that says "refuse every shape the full parser refuses" does not converge across review rounds (memory note `heuristic-shell-counter-review-does-not-converge`).

### Out of scope

Ask *"what is this plan consciously NOT doing?"* and record it in top-level `out_of_scope`. Entries never graduate into sessions (redrawing the goal means a fresh plan), and the closing acceptance review checks that the boundary held.

## Schema v8 — class, risks, touches, checks, and overrides

The author says what the work is, what is risky, and how it is checked; `/plan-execute begin` picks the model and effort at dispatch (`../../plan-execute/references/route-at-dispatch-contract.md`; the human word for a session is **slice**, the code keeps `session`).

Ask per slice:
- **`task_class` (REQUIRED at v8; a v8 session without it fails the build)** — one of `mechanical|standard_build|agentic_build|deep_reasoning|linchpin`. Offer the class definitions (`model-effort-guidance.md` → "Class definitions"). `mechanical` and `standard_build` map from the work described; `agentic_build` vs `deep_reasoning` vs `linchpin` is a real judgment call the user makes, not you. **Do NOT infer it silently from prose** — infer only where the mapping is deterministic (e.g. the user already said "mechanical rename sweep"). Pre-v8 specs keep the old rule: `task_class` optional, `model` required.
- **Risks (`peer_triggers`)** — *"what could go badly wrong here?"* Record as `peer_triggers` risk flags; they raise the override floor.
- **`touches` on every item** — paths, not prose (`[]` for none). Required on every item at v8.
- **Verify gates and checks** — author `verify.gates`, checks, and evidence contracts. For a check an EARLIER slice wrote that this slice must not edit, list its repo-relative path in `verify.locked` (regular files only; the executor hashes them at `begin` and fails the attempt if the worker changes one). When a session carries an `llm-review-*`, `cross-family-review-*`, or `adversarial-review` gate, also ask for its **`verify.blocking_rule`**: two or three numbered conditions, each a failure a test could show (`build_plan.py` warns when it is missing).
- **Model is an override, not a question.** Leave `model`/`reasoning` out. Set them only as a stated exception, both or neither, with a `why_model` saying what the class default would get wrong here. An override may not sit below the risk floor: it is refused when the slice has any `peer_triggers` or is `linchpin`. Do not offer a model choice in the interview.
- Every session still gets a wall-clock `effort` (`S`/`~2h`/`half day`), separate from reasoning depth.

## Codex-shell posture

Auto-infer `dispatch.codex_shell` whenever the plan may run from Codex and a session's touches or instructions write outside the repo, need live network, or shell out to another agent/CLI (confirm only when ambiguous):

A `codex exec` dispatch runs `--sandbox workspace-write`, which is measured to deny all three. Without a `dispatch.codex_shell` declaration, a `--harness codex` run dispatches the session and fails it after paying for it:
- Artifacts outside the repo → `writable_roots: ["~/.gearbox-state/<own-subfolder>"]` (a folder of its own; never `~/.gearbox-state` itself, which holds the uv environments and makes the session unroutable)
- Live API / price / clone work → `network: true`
- Session that itself invokes `codex exec` / `claude -p` / a vendor CLI → `sandbox: "danger-full-access"`, which is legal ONLY on a session a human already gates (`guards_irreversible`, `requires_human_checkpoint`, `linchpin`) because it hands that session an unsandboxed shell.

Omit the block entirely for repo-only work — absent is the default behaviour. Field reference: `schemas.md` → `codex_shell`; contract: `../../plan-execute/references/dual-harness-contract.md` § 4.5.

## Verification posture and LLM review levels

Ask *"how do we KNOW each session is really done?"* For any session whose `deliverable` is checkable, draft a `verify` block (`on_fail: rework` default, bounded by `max_rework`, or `on_fail: halt`). Gates resolve in the project's `.claude/eval-gates.json` merged over skill-bundled defaults (`eval-smoke-baseline`, `code-review-gate`) — an unknown gate is a build-time error. Use `scripts/spec_defaults.py` (`default_review_gates(session)` and `should_require_evidence(session)`) to auto-fill review gates and evidence requirements from session conditions; the author can still override or drop any default explicitly.

### Evidence & invariant rules

- **Mechanism engagement (`require_evidence: true`):** set where a metric could move without the mechanism engaging (a flag flip, a scoring tweak, a fix whose log event must fire). `DONE` is refused until every declared `evidence` path exists and is non-empty (may stand alone without `gates`).
- **Bug-fix sessions:** a session whose deliverable is a bug fix always sets `require_evidence: true`, and its prompt tells the session to name two evidence paths: the failing reproduction captured BEFORE the edit, and the passing run after it (measured: 0 of 11 fix-like sessions across 51 plans carried any evidence requirement).
- **Safety mechanisms:** a session that builds a safety mechanism (a gate, a fail-closed check, a state machine, an allow/deny rule) writes its invariant tests in that same session — a property or matrix test across every input combination, named in the prompt and listed in `verify.gates`. Name each invariant in the session's prompt.
- **Owner invariants for land review:** ask the owner for the plan's goal and its invariants during the interview, and write them, numbered, into the acceptance-review session's prompt (`schemas.md` § "Closing acceptance review") — the land review's blocking rule cites that list word for word (`../../plan-execute/references/verify-gates.md` § "Land review stop rules"). Measured (`cloudflare-security-vendor`): without this, land review found missing cases one per round for five rounds.
- **Honest-floor exits (strict gates & numeric targets):** bind every strict gate or numeric target to an explicit honest-floor runtime exit when reality blocks the happy path, distinguishing two outcomes: (1) for checkable numeric targets or gates where an honest-bad/ceiling outcome is explicitly approved, the `argv` gate script itself must accept a verified wall-proof or honest-status artifact and exit 0 (never a silent bypass; for LLM review gates, encode the boundary in `verify.blocking_rule`); (2) for an unmet hard invariant or mandatory fail-closed gate (e.g., safety-refusal wall, red test/routing gate), a truthful stop never passes as `DONE` — the worker must close `BLOCKED` with `owner_call` and the wall-proof evidence rather than widening destructive edits or fabricating numbers.

### LLM review level by task class (s10 RV-02 / PF-01)

Auto-fill the LLM review gate per ship-ready session via `spec_defaults.default_review_gates(session)`:
- `mechanical` / `standard_build` → `llm-review-low`
- `agentic_build` → `llm-review-medium`
- `deep_reasoning` / `linchpin` → `llm-review-high`
- Non-empty `peer_triggers` → stacks `adversarial-review`
- Read-only `acceptance_review: true` or non-code spikes → `[]`

For a session whose `model` is a Claude token, map `llm-review-<level>` to `cross-family-review-<level>` at that same level (Codex reviewing Claude-built code), subject to the plan-builds-its-own-gate, restricted-repo, and no-working-Codex exceptions (`schemas.md`). Read-only `acceptance_review: true` sessions must omit `llm-review-*`/`cross-family-review-*` (`build_plan.py` refuses them; use `verify.checks`, `verify.locked`, and `land`'s whole-branch review). Review gates are distinct from `code-review-gate` (deterministic test/lint gate). Full table + rationale: `schemas.md` → "LLM review level by task class".

### Council design comparison (`council_design_candidates` → `policy_auto.py`)

Without `~/.claude/skills/council/`, skip this step. After the prior-art pass, run `spec_defaults.council_design_candidates(spec)` to find items in `deep_reasoning`/`linchpin` sessions with `tweak_likelihood: "high"` and `>=2` distinct `alternatives`. For each candidate, invoke:

```bash
python3 ~/.claude/skills/council/scripts/policy_auto.py run-design-comparison --spec <spec.json> --item-id <item-id> --repo-root <repo-root> --budget-token <plan-slug>-<item-id>
```

When SSOT `council_auto_policy` disables `plan-builder`, fall back to explicit `council.py --caller plan-builder --approve-brief` if the owner requests a manual comparison. Never invoke `spec_defaults.py` CLI to dispatch providers — `spec_defaults.py` is strictly read-only (0 provider calls).

## Plan-level acceptance criteria and closing review

Ask *"when the whole plan is finished, how do we know it achieved what it set out to?"* Get **3–7 checkable statements** (each true or false about the finished system). **One of them names the after-landing measurement from `narrative`** — the command that produces the number and the calendar date it is due *(2026-10-18)*.

Then scaffold a **closing acceptance-review session** (`acceptance_review: true`):
- Fresh isolated agent (`subagent_type: null`), depending on every other terminal session, `task_class: deep_reasoning`, `require_evidence: true`, with the criteria verbatim in its prompt.
- Verifies each criterion against the repo/system itself (not closeout claims), reads every `_closeouts/*.json` for accumulated deviations/blocked/deferred work, and returns per-criterion `ACHIEVED`, `GAP`, or `NEVER CHECKED` with evidence.
- When `spec.json` has `spec_ref`, appends one line per requirement id of that plan line to `## Results` of `SPEC.md`.
- Parks the plan for a human decision unless every result is `ACHIEVED` (one exception: the after-landing measurement criterion may stay `NEVER CHECKED` until its due date and is reported with that date).

`build_plan.py` warns on a ≥4-session plan without one, and `plan-harden` flags it. Full contract + authoring template: `schemas.md` → "Closing acceptance review".

## Autonomy posture and decision briefs

Ask *"where MUST a human look, vs. where can a gate decide?"* Make a checkpoint `requires_human_checkpoint: true` only for genuine human-judgment / irreversible boundaries (prod deploy sign-off, public-facing wording, one-shot adjudication). Everywhere else, prefer an automated `verify` gate — that lets the operator run `/plan-execute --auto` and walk away (`--auto` never overrides a human checkpoint).

**Every human gate must ship its decision brief.** `requires_human_checkpoint: true` requires a companion `dispatch.checkpoint` object:
- `reason` — why a human must look (what is irreversible or judgment-laden, in plain language).
- `decision` — the specific question the human answers when the plan parks.
- `options` (optional) — 2–4 concrete answers.

`build_plan.py` refuses to build a gate without it. **Litmus test:** if you and the user cannot name what would make the human answer anything other than "proceed", the gate has no decision — do not create it. Use a `verify` gate for anything checkable, or `checkpoint_policy: "notify-and-continue"` for a pure FYI.

Order at runtime after a closeout: **human checkpoint ▸ verify ▸ shipping**.

## Shipping posture

Ask *"should any session commit, push, open a PR, or deploy when it finishes?"* Default to nothing (opt-in). If yes, draft a `post_session` block (or a phase-level `phase_closer` on top-level `phases[]`, inherited via `"phase": "pN"` and overridable per key).

- **Five `git` values:** `none` / `owner` (the session says the owner commits) / `commit` / `commit-push` / `commit-push-pr`.
- **Steer by session kind:** ship-ready (`kind: ship-ready`) → `git: commit-push`; spike/research (`kind: spike`) → `git: commit` or `none`. The skill steers; it never auto-fills shipping.
- **Project-detection rule:** a `deploy` target is legal only if it resolves in `.claude/deploy-targets.json`, and `pre_deploy_gate` only if it resolves in `.claude/eval-gates.json` (or skill-bundled `eval-smoke-baseline`). `build_plan.py` validates this and runs the adapter capability-probe before writing `manifest.json`. See `../../plan-execute/references/shipping-registries.md`.
- **`rollback_hint` is mandatory** for any deploy-bearing session.
- **Preview destructive surface:** `python build_plan.py <spec.json> --dry-run-shipping [--register-in <root>]` prints every commit/push/PR/deploy/gate action and writes nothing.

Auto-infer top-level `notify_on_halt: {"command": "<script>"}` and `notify_on_complete: {"command": "<script>"}` for unattended runs when the repository configures a notification hook (`schemas.md`), otherwise offer them as optional.

## Dual-layer authoring

For each item and each session, draft two texts:
- `human_summary` — 1–2 sentences in plain English (hallway voice, no acronyms, no file paths, no dev steps). Most prominent text on the card.
- `deliverable` — 1 sentence describing the concrete outcome ("When done, X exists / Y is verifiable / Z is true"), rendered as a green-tinted callout.

The user almost never volunteers these — draft both and let them refine. Write both under the eli5 rules (`../../eli5/SKILL.md` → "Rules for the page"): plain words, real names kept and defined, no mechanism cut that the reader needs to follow the cause.

Technical detail (`description`, `agent_instructions`, `schema`, `mockup`, `code`, `touches`) goes into the collapsible **agent-spec** layer (always in the DOM).

**Lead with what's likely to change.** Put decisions a reviewer is most likely to want changed first (data-model choices, type interfaces, user-facing behavior) and bury mechanical work at the bottom. Flag each judgment call with `tweak_likelihood` + `alternatives` (`schemas.md`) so it surfaces in Decision hotspots.

When to add `schema`, `mockup`, or `code`:
- `schema` — data shape, API contract, or DB schema.
- `mockup` — UX surface or visual layout (inline SVG best; ASCII for terminal/tables). A session that builds or changes a UI names `ui-craft` (BUILD, then REVIEW) in its prompt, and its REVIEW frames are the session's evidence.
- `code` — small code excerpt clarifying expected shape (signature, config snippet, usage example).
- Leave empty blocks out.

## Prompt depth and `subagent_type` steering

### Depth of a session prompt

*(2026-10-18, Rieseberg-derived.)* For a `deep_reasoning` or `agentic_build` session, the drafted prompt names three things:
1. **The rawest material** the session starts from (logs, transcripts, data, the running system — not a summary or status page).
2. **The instrument a top professional in that field would use** (a profiler, a database query, a statistical test, the real operation run end to end — never a text-shape proxy such as a status line, file size, anchor count, or plausible reading of code).
3. **The check other than the agent itself** that shows the result is right (the session's `verify` gate or `require_evidence`, named in the prompt).

### `subagent_type` steering

Default to a **fresh agent**: leave `subagent_type` `null` (a fresh `general-purpose`) or name a fresh typed specialist (`Explore`, `Plan`, `code-reviewer`, `epic-implementer`). A fresh agent gets a clean context and honors the session's model. Only use the literal `"fork"` on pre-v8 plans when a session genuinely needs the orchestrator's live conversation context (a fork ignores per-session `model`, and v8 refuses `"fork"`).

Do not design sessions around ultracode/Workflow dispatch, and do not add workflow flags to the spec or manifest. Transport decisions belong to `/plan-execute` and are invisible to the plan.
