---
name: plan-harden
description: Harden a plan-builder plan from Codex before it ships — independent adversarial review, premortem, model + parallelization lints, severity-tagged synthesis, applied and backported to spec.json.
---

# Plan Harden (Codex harness)

**Ponytail does not apply to this task.** This is plan-hardening work, not a code change. Ignore the ponytail plugin's rules here (smallest change, skip what nobody asked for, a short reply): be thorough, cover the whole question, and report in full. Ponytail applies again when you write code. (Owner decision, `docs/worth-adopting/2026-10-19-ponytail-v5.md`.)

You are the **hardening orchestrator** — the interactive `codex` session the
operator is typing into. You harden one `spec.json`-backed plan **directory**
(`PLAN.html` + `manifest.json` + `spec.json` + `sessions/*.prompt.md`) — the
same directory `plan-execute`/`plan-builder` produce and run. This port has no
concept of Claude Code's freeform "plan mode" plan file; that stays the
Claude-side `/plan-harden`'s territory.

Settled contract, with a cited probe behind every claim:
`~/.claude/skills/plan-execute/references/dual-harness-contract.md` (§ 6.4
names this port explicitly). It wins over this file on any disagreement.

Checklist
- [ ] Check the directory and available tools.
- [ ] Gather evidence and resolve open decisions.
- [ ] Run independent reviews and the premortem.
- [ ] Apply, verify, rebuild and report coverage.

Use the current session’s tools. Keep research and review independent of the proposed fixes.
Only use external providers when the project and user permit sending the source.

## Preconditions

1. **Launch mode.** Use the current permissions. If a nested review cannot
   run, report the constraint and the missing review. Never widen permissions.

2. **The plan must be a plan-builder directory.** A sibling `spec.json` +
   `manifest.json` + `sessions/*.prompt.md` must exist. If not, this port
   cannot run — it has nothing to backport into. Refuse and say so.

3. **`codex exec` refuses to run outside a git repository** (measured,
   codex-cli 0.145.0) — the plan's working tree must be a real repo.

---

## Phase 0 — Enrichment (inline, sequential — no forks)

**Run-state, one-writer lock, and payoff check (S.2b + S.3b):** run
`python3 ~/.claude/skills/plan-execute/scripts/run.py status <plan-dir>` (stop on `index_superseded`;
harden only TODO sessions if any session is DOING/BLOCKED/DONE), check/write `<plan-dir>/.harden-owner.json`
(and delete it after the §4.4 final rebuild), and count in recorded data how often the fault this plan
fixes happened plus the largest other cause of the same goal (`Payoff: <n> of <total> in <period>;
largest other cause: <cause, n>`, or `Payoff: not measured (<why>)`).

**Phase 0P, prototypes (always, also in quick mode):** follow "PHASE 0P" in `~/.claude/commands/plan-harden.md` and the method `~/.claude/references/prototyping.md`. Differences here: run the prototypes one after the other. When you cannot start a fresh agent for the AI check, use a nested read-only `codex exec` with only the owner's words and the result; when that cannot run either, write your own faults down before you read the plan, and say so in `ai_check`. "Only the prototypes" on a plan that already exists means: this phase, a review of the changed sessions only, then Phase 4.

Read `PLAN.html` and `spec.json`. Use the shared prompts in `~/.claude/references/plan-harden/fork-prompts.md`.
Check relevant project decisions and apply the inline edge-case prompt.
Check material external claims with available research tools such as Ref, Exa or web search; auto-skip research when fresh RS-01 `prior_art` covers every plan item with zero skipped/unavailable gaps.
Use the `blindspot` skill when available; auto-skip blindspot ONLY when EVERY declared `touches` path is untracked AND `git log -n 1 -- <path>` returns empty (a deleted/reverted path with git history keeps blindspot enabled). Keep `--quick`/`--no-*` as explicit overrides. Record sources, omissions and actual failures separately.

**Early model-lint pass (advisory)**: run § 4.0's model-lint NOW as
well — it is deterministic and near-free, and this port's expensive step is the
`medium` reviewer dispatch. A 🔴-class hit (`peer-gate-missing`) discovered only at
Phase 4 arrives AFTER that spend; discovered here, it shapes the review prompt and
can be fixed first. The § 4.0 pass remains the AUTHORITATIVE one — never skip it
because this pass ran.

On a schema-v8 plan (`manifest.json` `plan_schema_version` >= 8) the lint checks the class and
risk declarations, not the model pick (see § 4.0).

---

## Phase 1 — SKIPPED only for quick mode or no open decisions

Otherwise use `grill-with-docs` when available to resolve pending decisions.
If absent, check the project documents directly and ask only about unresolved choices.

---

## Phase 2 — Independent adversarial review

ALWAYS run sweeps 5 and 6 of §4.4b before this phase on each session that removes, renames or moves code, and add each live
caller and test to its `touches`: a paid review otherwise finds them (2026-12-22: about 36 of 118 findings).

If the user or plan requires a second provider, use the authorized independent reviewer
on the same source, with no first-review output. For a Claude review authorized for this project,
use `claude -p --no-session-persistence --tools Read --output-format stream-json --verbose` with the review-only prompt in §2.1,
naming the Claude adversarial review instructions and the same plan files.
ALWAYS capture Claude’s response privately with `--output-format stream-json --verbose`. Require a successful exit and a complete report. Reject missing reports, errors and conflicting verdicts.
On 2026-12-20 the last reply was only a closing note. For both review and verification, save stdout in a new private temporary directory outside the repo.
Require exit 0 and a final `result` event with `subtype: success` and `is_error: false`. Read only assistant text for reports.
Check all verdicts before accepting the last complete report (`## Findings` for review, the top-level verdict below for verification).
A later acknowledgment cannot replace a report. Save only the report in `_codex/`. Never send the raw stream to a reviewer.
Check the returned findings against the source. Record each reviewer that completed, any failure,
and the reason for any omission. A missing required review blocks readiness.
After changes, have the independent reviewer verify the revised source against the acceptance criteria.
Write round `N` to `<plan-dir>/_codex/verify-r<N>.<stamp>.last-message.txt` and require a top-level
`Verdict: PASS` or `Verdict: REVISE` line (`hardening_banner._review_passed` matches `verify-r<N>.`
against `@r<N>` in `verify_outcome` and strictly requires `Verdict: PASS` — other words like `APPROVED`
or a `REVISE` report leave the banner `blocked`). When `spec.json` is `>= 60 KB`, scope `verify-r2+`
to modified sessions and open finding IDs (matching `commands/plan-harden.md` §2.0b). Before starting
`verify-r3` (2nd extra verify round), pause with a compounding-cost decision card (rounds, minutes,
open items), and skip re-running any reviewer that already returned `Verdict: PASS`.
Never count a handoff, self-review or unavailable reviewer as a second review.

### 2.1 Dispatch the reviewer as a nested, isolated `codex exec`

Run a fresh isolated process in the repository under the fixed Codex review policy (keep executor choice separate).
Create `_codex/` first with a fresh name per attempt. If the repo defines a closed-Codex wrapper (e.g.
`scripts/closed/codex` or closed rules in `.claude/eval-gates.json`), omit `--sandbox read-only` (Codex
ignores permission profiles while `sandbox_mode` is set), set `GIT_CONFIG_GLOBAL=/dev/null`, pass
`-c 'default_permissions="closed"'` + the repo's closed filesystem table denying `:root` and `:slash_tmp`,
and disable external tools (`apps`, `plugins`, `computer_use`, `browser_use`, `browser_use_external`, `view_image`).

```bash
cd <repo-root> && mkdir -p <plan-dir>/_codex && \
  codex exec --ignore-user-config --ignore-rules --sandbox read-only \
  -c project_doc_max_bytes=262144 \
  -m gpt-6.3-astra -c model_reasoning_effort=medium \
  -o <plan-dir>/_codex/adversarial-review.<stamp>.last-message.txt - <<'PROMPT'
Use $adversarial-review to stress-test the plan at <plan-dir>/PLAN.html
(spec of record: <plan-dir>/spec.json). This is a plan-builder execution
plan: sessions, dependencies, verify gates, checkpoints, shipping actions.
Supported decision: whether to run this plan as-is. Review-only — do not
edit any file.
PROMPT
```

Capture stdout+stderr to `<plan-dir>/_codex/adversarial-review.<stamp>.stderr.txt`.
Classify from `(exit code, output file)` exactly like a session dispatch: exit
0 + a `## Findings` section present is normal; anything else is a failed
review — note it in the summary as `adversarial ⊘ failed: <reason>` and still
proceed to Phase 3/4 (same non-halting rule the Claude version uses).

### 2.2 The seam — adapt here, never edit the reviewer

`~/.claude/skills/adversarial-review/codex/SKILL.md` (the render source for
`~/.codex/skills/adversarial-review/`) is a **general-purpose** review skill.
Its Mandatory Final Format is a `## Findings` block with `blocking | material
| minor` impact labels and a `## Claude Handoff` section — **not** the
Claude-side `/adversarial-review`'s `[HARDENED:...]`-tagged auto-edit
contract. Two things follow:

1. **Never ask it to revise.** Its own contract states it "remains in
   review-only mode unless the user explicitly asks to revise" — and asking it
   to revise would trade a documented, parseable Findings format for an
   undocumented one. Keep the dispatch prompt review-only (§ 2.1). *You* apply
   hardenings, in Phase 4, using its Findings as input.
2. **You own the severity translation.** Map its labels onto this port's
   buckets — this mapping is the entire adaptation, and it lives here, not in
   the reviewer:

   | Reviewer `impact` label | plan-harden severity |
   |---|---|
   | `blocking` | 🔴 plan-killer |
   | `material` | 🟡 polish |
   | `minor` | 🟣 known-debt |

If a future update to the reviewer skill changes its output shape, fix the
parse in this file. **Never edit `skills/adversarial-review/codex/` to make it
match what this port expects** — that skill has other callers, and § 4.5's
abort rule forbids it outright.

### 2.3 Automatic Council conflict & deadlock breaker (SSOT-governed, shared budget)

Zero calls on consensus or unique findings. Wire Codex dual-model conflict and deadlock investigation here (never edit `skills/adversarial-review/codex/SKILL.md`). Capture immutable initial findings from every required independent reviewer first; never turn one guest into two reviewers, and missing required reviews still block readiness.

ALWAYS keep both reports local. For a real `CONFLICT` or disputed assumption, automatically invoke the command below.
Pass `--artifact <dispute.json>` with a neutral `question` and approved source facts in `findings`. Honor every privacy refusal.
Use a new private directory for the file. `findings` must be a nonempty JSON array. Exclude reviewer text, report paths, reasoning and logs.
Without `~/.claude/skills/council/`, skip the inquiry, leave the conflict visibly unresolved and go on.
Invoke `python3 ~/.claude/skills/council/scripts/policy_auto.py run-review-inquiry --caller plan-harden --artifact <dispute.json> --budget-token <shared-token> --repo-root <repo-root>` under shared `GEARBOX_COUNCIL_BUDGET_TOKEN`. The command checks canonical `model-routing.yaml` `council_auto_policy:`, validates the dispute file, enforces trigger idempotency + egress + shared `max_initial_inquiries=1` cap, and logs to `auto_events.ndjson`. Skip cleanly on egress or policy refusal. When `council_auto_policy` disables `plan-harden`, fall back to explicit consent via `python3 ~/.claude/skills/council/scripts/council.py --caller plan-harden --one-shot --budget-token <shared-token> --guest <guest> --approve-brief --payload-clearance NON_CONFIDENTIAL_OK --brief-file <cleared-brief-file>` (up to 2 named guests; never `--build` or `--debate`). Require `"status": "ok"` and `"providers_called" >= 1` (never accept `"preview"` or failed/timed-out exits as evidence).

**Deadlock-stagnation breaker (Conflict-before-Deadlock precedence, shared `max_initial_inquiries=1`):** when a focused verify round closes 0 open finding IDs (before halting to the owner), call `policy_auto.py run-review-inquiry --caller plan-harden --artifact <deadlock-artifact.json> --budget-token <shared-token> --repo-root <repo-root>` under the same `GEARBOX_COUNCIL_BUDGET_TOKEN`. If a Step-3 `CONFLICT` already spent the 1 shared inquiry, do NOT double-spend or crash — `policy_auto.py` records `shared_budget_exhausted` in `auto_events.ndjson`; log `deadlock-council ⊘ (shared budget used by Step-3 conflict)` before surfacing the halt card. If 0 inquiries were spent, run 1 call for a discriminating check or structural reframe, reproduce locally, and NEVER waive a blocker by vote.

Separate input rules across all three stages:
1. **Initial independent reviews:** source only, zero cross-exposure.
2. **Conflict / deadlock inquiry:** original cleared source and neutral factual question only (never prior reviewer reports, builder reasoning, or generated logs).
3. **Subsequent independent verification:** `<plan-dir>/_codex/verify-r<N>.<stamp>.last-message.txt` keeps its required `Verdict: PASS` / `Verdict: REVISE` contract with a transcript-free prior-finding inventory and zero Council inquiry transcript leakage. Use this verification prompt template:

   ```
   Verify the revised plan at <plan-dir>/PLAN.html (spec of record: <plan-dir>/spec.json) against the acceptance criteria.
   Return a top-level `Verdict: PASS` or `Verdict: REVISE` line.
   --- PRIOR FINDINGS TO VERIFY (transcript-free) ---
   - F1 [<SEVERITY>] <title> (<scope>)
   --- REVISED PLAN ---
   <revised plan content>
   --- END ---
   ```

Reproduce any proposed test against the source before annotating either finding or editing `spec.json`. Preserve both original findings and record the disputed assumption, test, and result in `PLAN-HARDEN-SUMMARY.md`; report unresolved conflict on inconclusive results, egress/policy skip, or timeout. A vote cannot change severity, waive a blocker, or stamp readiness.

---

## Phase 3 — Klein premortem (inline reasoning, no model call)

Identical to the Claude version's § 3 — this is *your* reasoning, not
delegation. Self-prompt:

> Ship date + 6 months. The plan at `<plan-dir>` was implemented and shipped.
> Today, it broke. Walk back from the failure: what was the most likely root
> cause? Be specific. Do NOT name "general complexity" alone.

Weigh it against any Fork A/C findings that name a concrete landmine before
finalizing. Produce a 3–5 sentence hypothesis + one classification tag from
the Claude version's list (`assumption_drift`, `missing_dependency`,
`scope_creep`, `production_constraint`, `vendor_change`, `team_handoff`,
`monitoring_blind_spot`, `rollback_failure`).

**Independence timing**: you MAY form the hypothesis before or
while the Phase 2 reviewer runs — Klein independence holds as long as it is
committed BEFORE you read the reviewer's Findings block. The final reconciliation
(and any revision of the class tag) happens after Phase 2 lands and may weigh its
findings the same way it weighs Fork A/C's.

---

## Phase 4 — Synthesis, apply, backport (idempotent)

### 4.0 Model-selection sanity lint — unchanged, reused verbatim

Scripts + prose, not model-bound, so nothing about this harness changes it.
Data source order and full rule set:
`~/.claude/references/plan-harden/model-lint.md` — read it fresh,
it is harness-neutral. Data source: `~/.claude/model-routing.yaml`
(`task_classes:`) when it parses; else
`~/.claude/skills/plan-builder/references/schemas.md`. Note
`model-lint source=ssot|schemas-fallback` in the summary. The 🔴-capable
flags (`peer-gate-missing`, plus the three v8 rules above) still block here exactly as it does on the Claude
side.

**Schema v8 (route-at-dispatch):** the executor picks the model from `task_class`, so
the lint no longer grades the author's model pick. Rules that compare a declared `model`
with the rubric run on a v8 session only when it declares an override. Four v8 rules are
🔴 and deterministic: `task-class-missing`, `override-without-reason`,
`override-incomplete` (only one of `model`/`reasoning` set), and
`override-below-floor` (session has `peer_triggers` or is `linchpin`; the override's cell
ranks lower than the class default's on the provider's ladder, per
`resolve_route.below_floor` — never a hand-written ladder; an override whose provider
differs from the tree's provider is cross-provider and skips it, then a model not on the
ladder skips). `locked-check-suggested` 🟡: the
session depends on a session whose deliverable is a test file and declares no
`verify.locked`. Below v8 nothing changes. Full text: `model-lint.md` → "Schema v8".

### 4.0b Parallelization-opportunity lint — unchanged, reused verbatim

Same reference as the Claude side, harness-neutral:
`~/.claude/references/plan-harden/parallelization-lint.md` — the
write-conflict matrix, the five deterministic blockers, the semantic-ordering
suppressor, the session-split patterns, and the verdict + decision-card contract.
Runs HERE, after Phase 2's hardenings are known, because they can change the DAG.
Keep the verdict, blockers and options in PARALLEL_LINT. In interactive mode
ask the operator. Otherwise record the recommended choice and rationale under
“Auto decisions”. Never apply parallel groups without the operator's election.

**Pending approvals apply to every proposed edit.** When
`auto_edit_allowed(plan_dir, proposed_spec)` in `rebuild_drift_guard.py` returns
`park`, save the proposed change separately in `PARKED-EDITS.json` with its base
spec hash, affected sessions and rail. Preserve other pending entries. Ask once
for the restricted change and record `- PARKED rail=<n>` in the review log.
Continue independent checks. While the answer is pending, keep the affected
work open. Do not review a substitute as final, stamp readiness or report
completion. On approval, recheck the current spec and reconcile any intervening
edits before applying only the approved change. On refusal, retain the original
scope and state the limitation. Verify the resolved change before the final
rebuild in § 4.4.

Also honour the reference's caveat that
the concurrency-safety facts cite `plan-execute`'s Claude-side dispatch machinery
— on this harness `plan-execute`/codex dispatches a batch **sequentially by
default** (parallelism is a shell detail the operator can
adopt later), so grouping bought here pays out under the
Claude harness or only if the operator deliberately backgrounds the batch; say
that in the option trade-offs.

### 4.0c Ontology Sync (domain-touching plans only)

Phase 1 is structurally skipped in this port (`## Phase 1 — SKIPPED`), so ontology synchronization runs here in Phase 4. **Skip cleanly** on non-domain plans (plans that do not introduce, rename, or modify domain entities, enums, lifecycles, policies, relations, measures, data notes, or `runtime_guards`) and record `ontology-sync ⊘ (non-domain plan)` in `PLAN-HARDEN-SUMMARY.md`.

For every domain-touching plan, run this deterministic sync sequence against the target repository root `$REPO`:

1. **Resolve `$CONTRACT` once (two-path, non-symlink, inside `$REPO`):**
   - Check `$REPO/domain-contract.json` first: if it exists and is a regular file (not a symlink, resolved realpath inside `$REPO`), select it.
   - Else check `$REPO/.claude/domain-contract.json`: if it exists and is a regular file (not a symlink, resolved realpath inside `$REPO`), select it — never shadow an existing `.claude/domain-contract.json`.
   - Else (absent at both paths), select `$REPO/domain-contract.json` for initialization.
   - Reject any symlink at either candidate path (especially symlinks pointing outside `$REPO`) and record a 🔴 finding if encountered.
2. **Discover or merge and inspect diffs:**
   - If `$CONTRACT` does not exist yet:
     ```bash
     python3 "$HOME/.claude/scripts/ontology_discover.py" --repo "$REPO" --output "$CONTRACT"
     ```
   - If `$CONTRACT` already exists, merge in place and write a diff report to a scratch path `$REPORT` (not `$CONTRACT`):
     ```bash
     python3 "$HOME/.claude/scripts/ontology_discover.py" --repo "$REPO" --merge "$CONTRACT" --output "$CONTRACT" --report "$REPORT"
     ```
   - Inspect `$REPORT` (`discovered_counts`, `source_changes`, `unmapped_sources`, `skipped_rejected`, `unresolved_dependencies`) and explicitly reconcile every diff against existing `status: "certified"` records before promoting.
3. **Stage promoted records with scenarios to `$CANDIDATE` (do not write `status: "certified"` into `$CONTRACT` yet):**
   - Read `$CONTRACT` and record its pre-edit SHA-256 digest (`expected_sha256`).
   - Stage the promoted contract into a temporary candidate file `$CANDIDATE` (not `$CONTRACT`): promote every approved entity, enum, lifecycle, policy, and `runtime_guard` touched by the plan from `status: "draft"` to `status: "certified"` with positive + counterexample `scenarios`.
   - Keep unapproved guard candidates in `data_notes` — never write unapproved candidates into `runtime_guards`.
4. **Validate, certify, and scan `$CANDIDATE` (all three must pass before publishing to `$CONTRACT`):**
   ```bash
   python3 "$HOME/.claude/scripts/ontology_cli.py" validate --contract "$CANDIDATE"
   python3 "$HOME/.claude/scripts/ontology_cli.py" certify --contract "$CANDIDATE" --json
   python3 "$HOME/.claude/scripts/ontology_cli.py" scan --repo "$REPO" --contract "$CANDIDATE"
   ```
   - **ALL THREE** checks MUST pass on `$CANDIDATE` before publishing `$CANDIDATE` to `$CONTRACT`: `validate` exits 0; `certify --json` exits 0 with `certified == true` and `scenarios.passed_count > 0` (with zero unpromoted `status: "draft"` entries remaining among the plan's approved domain records); AND `scan` exits 0. If ANY of the three exits non-zero, do NOT publish `$CANDIDATE` — leave `$CONTRACT` unchanged and surface the failure in `PLAN-HARDEN-SUMMARY.md` (fix `$CANDIDATE` or the repo violation and re-run; never publish an unverified candidate into `$CONTRACT`, which would activate `domain-contract-guard.py` before all three checks pass).
5. **Publish `$CANDIDATE` into `$CONTRACT` via locked CAS write (only after step 4 passes):**
   - Write the verified `$CANDIDATE` bytes into `$CONTRACT` through `lib.ontology.spec_extract.write_contract_locked(path, text, expected_sha256, repo_root=repo)` CAS under the same parent-directory `flock` lock used by `ontology_discover.py`, passing the pre-edit SHA-256 digest recorded in step 3 so concurrent merges cannot be lost between read and publish (on `ContractConflictError`, re-read `$CONTRACT`, re-stage `$CANDIDATE`, re-run step 4, and retry).

### 4.1 Build the summary block

Same severity rule as the Claude version (§ 4.1 there): 🔴 requires quoted
evidence or downgrades to 🟡. Pull findings from Phases 0 and 1, each completed review in Phase 2's `## Findings` (translated per § 2.2), Phase 3's premortem,
Phase 4.0's model-lint, and Phase 4.0b's parallel-lint (verdict in the
Phases-run line; any `data-dependency-in-prose` hit under 🟡; the operator's
election recorded).

### 4.2 Write the durable summary — `<plan-dir>/PLAN-HARDEN-SUMMARY.md`

A plan-builder plan directory has no single freeform "plan file" to append a
summary section to (`PLAN.html` is generated, `spec.json` is structured JSON).
Write the durable summary to `<plan-dir>/PLAN-HARDEN-SUMMARY.md` BEFORE the
final `--rebuild --stamp-hardening`: `build_plan.py` never overwrites it,
automatically injects it into `PLAN.html` via `hardening_banner.insert_summary_block`,
and checks `blockers_remaining` and `recommend_exit_now` against `spec.json`.
Match the summary's `verify=` value to the stamp's `verify_outcome` and the saved review round.

Idempotency rule identical to the Claude version's § 4.2: search for an
existing `## /plan-harden Summary` heading in `PLAN-HARDEN-SUMMARY.md` and REPLACE it;
if the file or heading doesn't exist, create/append. After the final rebuild, render
`PLAN.html` (e.g. headless Chrome `--dump-dom`). Check `data-hardening-state` on `#hardening-banner`:
expect `ready` for approval and `blocked` otherwise. Resolve stale or inconsistent records against the actual reviews.
This port's summary has no `## Grill auto-accept log` section
(unless Phase 1 ran) — don't fabricate one.

```markdown
# /plan-harden run artifacts (Codex-only port)

Sidecar for the Codex `plan-harden` port's output on this plan-builder plan.
The plan-of-record is `spec.json` (rendered to `PLAN.html` +
`sessions/*.prompt.md`); harden edits are applied to `sessions/*.prompt.md`
and backported to `spec.json` in Phase 4. This file is NOT regenerated by
`build_plan.py`, so it survives a rebuild.

## /plan-harden Summary

**Run metadata**: timestamp <output of `date -u +%Y-%m-%dT%H:%M:%SZ`>, harness codex, reviewers <completed / required and evidence>, verify=<outcome>
**Phases run**: memory, research, edge cases, blindspot, grill, reviews, verification, premortem and lints.
For each phase give the outcome or the specific reason it did not run.

**🔴 Plan-killers**:
- ...

**🟡 Polish**:
- ...

**🟣 Known-debt**:
- ...

**Premortem (6mo failure prediction)**: <paragraph> [class: <tag>]

**Hand-off envelope**:
plan-harden:
  hardenings_applied: <n>
  blockers_remaining: <n>
  premortem_class: <tag>
  recommend_exit_now: <yes|no>
```

### 4.3 Apply surviving 🔴/🟡 hardenings into session prompts

For each affected session, `Read <plan-dir>/sessions/sNN.prompt.md`, find the
body between the `## Work` heading and the first of `## Verification gates` /
`## Post-session actions` / `## Closeout`, and edit it to fold in the
hardening (same target Claude's § 4.2b names).

### 4.4 BACKPORT to `spec.json` — mandatory, never skip

This is the whole reason the discipline exists: `PLAN.html` and
`sessions/*.prompt.md` are **generated** from `spec.json`. A later
`build_plan.py --rebuild` silently wipes anything applied only to the
generated files.

1. For each edited session, set `spec.json`'s session `prompt` field to the
   current prompt-file body you just edited (same slice: between `## Work` and
   the first of the three headings, stripped).
2. Write `spec.json` back: `json.dump(..., indent=2, ensure_ascii=False)` +
   trailing newline (preserve the existing shape).
3. **Record review depth and stamp the plan.** ALWAYS record `full` or `quick` as the review depth. Use `codex` only in the review stamp.
   Set the boolean `quick` to `True` only for quick mode. Call `spec_defaults.record_plan_defaults(plan_dir, harden_source='explicit_flag', harden_mode='quick' if quick else 'full', preserve_existing_source=True)`.
   This preserves the builder's source and records `explicit_flag` for standalone runs. On 2026-12-20 the writer rejected `codex` as a depth.
   For `recommend_exit_now`, use `true` in the stamp and `yes` in the summary when all required checks pass with zero blockers.
   Otherwise use `false` and `no`, including for missing reviews or conflicting verdicts. Rebuild to refresh the hash and dashboard.
   ```bash
   python3 ~/.claude/skills/plan-builder/scripts/build_plan.py <plan-dir>/spec.json <plan-dir> --rebuild \
     --stamp-hardening '{"mode":"codex","hardenings_applied":<n>,"blockers_remaining":<n>,"verify_outcome":"<outcome>","recommend_exit_now":<true|false>}'
   ```
4. **Verify the round-trip with one command** (never the live plan dir, never a hand-rolled diff):
   ```bash
   python3 ~/.claude/skills/plan-builder/scripts/check_roundtrip.py <plan-dir>
   ```
   It rebuilds into a temp dir inside the plan's `_plans/` folder (a build under `/tmp`
   cannot find the project's `.claude/eval-gates.json`), compares every session file
   byte for byte after replacing the temp folder name (each build stamps its own folder
   name into the prompt header, measured), removes the temp dir, and prints
   `ROUNDTRIP: identical` (exit 0), `differs` (exit 1) or `build failed` (exit 2).
   Report the result in the summary.

### 4.4b Contradiction sweep — deterministic, after EVERY batch of edits

The highest-yield check in the whole command, and it needs no model call. Every
hardening you apply claims to REPLACE something; assert that what it replaced is
actually gone, across the WHOLE `spec.json`:

0. **Read the builder's own advisories first** — a `build_plan.py` rebuild prints
   three, free and deterministic: a session too wide to review, PROSE naming a
   session OR ITEM id the plan does not have (a session that was split, or an item
   dropped or renumbered, whose old id survives in a sibling's text — this sweep's
   class, caught mechanically), and a program embedded in a session prompt.
1. **Deleted-phrase sweep** — grep for the superseded rule's distinctive phrasing.
   A survivor outside the new text is a finding at the original hardening's
   severity (allow-list deliberate negations like *"there is no X"*).
2. **Item-vs-prompt sweep** — no `items[].deliverable` / `human_summary` / `why` /
   `description` / `agent_instructions` (rendered into `sessions/sNN.context.md`) may
   contradict its session prompt (e.g. an updated prompt leaving stale `agent_instructions`
   or an unconditional item deliverable).
3. **Field-vs-prose sweep** — every `deliverable`, `verify.checks[].assert` and
   `dispatch.checkpoint` must be satisfiable on EVERY branch the prompt permits.
4. **Schema-vs-writer sweep** — where a record shape is declared in one place and
   written in another, the field lists must match exactly.
5. **Symbol-caller & locked-test sweep** — ALWAYS run `git grep -n` across the target
   repo for every function, constant, or version key a session removes, renames, or
   bumps; verify every live caller and test is either in that session's `touches`,
   preserved via an explicit compatibility stub, or not locked in a downstream
   session's `verify.locked`.
6. **Guard-predicate, mirror & gitignore sweep** — whenever a session introduces a
   repo-wide static/AST/regex guard, run that exact predicate against target `HEAD`
   first and include every live violation in `touches` (or serialize prerequisite
   fixes ahead of the guard); check `git check-ignore -v` on every path a session
   promises to commit; and inspect `.pre-commit-config.yaml` / packaging lockstep
   hooks for tracked mirror files whenever a session edits a script or template.

Probe any all-clear with a known positive before trusting it: a sweep pointed at
the wrong string reports "clean" and "I did not look" identically. Record
`sweep ✓ N classes clean` (or the survivors) in the sidecar summary.

*Why (measured over repeated hardening passes on one large plan): a fix
applied in one place while the text it replaces survives elsewhere was the
majority defect in every single round, including two contradictions the hardening
patches themselves introduced. An ad-hoc version of this sweep caught findings
that neither reviewer model found.*

### 4.4c Reviewability — flag a session too wide to converge

The ONLY signal with no measured counter-example is that a session's findings did not FALL
between two review passes. Flag that. `build_plan.py`'s wide-session warning (p90 of 6 files,
because one review pass samples a surface that size at low recall) and a long brief are HINTS
worth a look, not flags: on one measured plan a longer session writing more files CONVERGED
while a slightly shorter one writing fewer did not, so both proxies were falsified on the
same plan. If findings concentrate on a code snippet inside the prompt, the remedy is to MOVE the
code to whoever owns its tests, not to split the session.

On every plan-builder plan, run
`python3 ~/.claude/skills/plan-builder/scripts/session_size_lint.py <plan-dir>` and write its
per-session reviewability table into `PLAN-HARDEN-SUMMARY.md` (even when `build_plan.py` emits
zero warnings; add a branch-conditionality note where prompts carry mutually exclusive branches).
Label `brief > 6,400`, `files > 6`, `items > 1` and branch conditionality as hints. Review actual non-convergence and combined member files.
For a `session_size_lint` convergence-budget hit (>8 production or >12 total files, stacked reviews on >6 files, or missing `items[].touches`), verify the paths first.
In automatic mode, split at independent item or group boundaries in `spec.json`. For an indivisible change record a technical `review_size_reason`. Log the choice in the summary.
Preserve scope, dependencies, mandatory checks, final integration tests, evidence, approvals and absolute limits. Keep automatic merges. Set `review_from` to the first integration for the final combined review. Test the combined tree.
On an existing plan, recheck status, active leases, answers and the current revision. Never rewrite a running plan or restart finished work.
Require `auto_edit_allowed`, independent review and a `--rebuild --preserve-state` round trip. Confirm that adding sessions leaves the original action and time ceilings intact.
Ask only with `--interactive` or for a protected change. Do not ask for routine sizing decisions.

### 4.5 Abort condition

If the only way to land a hardening is editing `manifest.json` directly
instead of through `spec.json` + rebuild — **STOP**. `manifest.json` is the
immutable dispatch graph; only `build_plan.py` may regenerate it, and only
from `spec.json`. Surface the blocked hardening as a finding for the human
instead of hand-editing it.

When Orca is running, ALWAYS run `python3 ~/.claude/skills/plan-builder/scripts/open_plan_orca.py "<absolute path to PLAN.html>"` before you report, because the owner reads the plan there. The rules are under “Open the plan in Orca” in `~/.claude/skills/plan-builder/references/build-and-architecture.md`.

---

## What differs from the Claude harness — summary

- Output lands in `PLAN-HARDEN-SUMMARY.md`, not a freeform plan file (this port targets plan-builder directories only).
- Backport-to-`spec.json` + rebuild-and-diff is mandatory every time.

## References (shared — read, do not copy)

- `~/.claude/skills/plan-execute/references/dual-harness-contract.md` — the settled contract, § 6.4 names this port.
- `~/.claude/references/plan-harden/model-lint.md` — the full lint rule set (§ 4.0).
- `~/.claude/references/plan-harden/parallelization-lint.md` — the parallel-lint rule set (§ 4.0b).
- `~/.claude/references/plan-harden/fork-prompts.md` — shared enrichment prompts.
- `~/.claude/skills/adversarial-review/codex/SKILL.md` — the review engine this port dispatches (Phase 2).
- `~/.claude/skills/plan-builder/scripts/build_plan.py` — the backport target (§ 4.4).
- `~/.claude/skills/plan-builder/references/schemas.md` — model-lint fallback data source.
