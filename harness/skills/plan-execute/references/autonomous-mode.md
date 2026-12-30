# Autonomous mode (`--auto`) and endurance

Loaded on demand — read this when the user passes `--auto`, or when a gate/deploy
will hold the loop open long enough that idle-blocking matters. Canonical safety
rules and circuit-breaker precedence live in [auto-safety-contract.md](auto-safety-contract.md)
(`scripts/auto_policy.py`); primitive-level contracts live in
[autonomous-execution-primitives.md](autonomous-execution-primitives.md).

## Contents

- [Automatic decisions](#--auto--5-rail-auto-decision-contract)
- [Check before the start](#the-check-before-the-start-and-early-answers)
- [Circuit breaker](#balanced-circuit-breaker-replaces-2-round-cost-cards-under---auto)
- [Notifications](#per-gate-notify-and-continue-or-03--default-on-under---auto)
- [Automatic merge](#default-two-lane-auto-land----no-auto-land)
- [Blockers](#blocker-auto-triage-and-independent-branch-dag-continuation)
- [Flags](#cli-flags-summary---auto-surface)
- [Long runs](#endurance--long-gates-soak-windows-and-surviving-a-long-run)

## `--auto` — 5-rail Auto-Decision Contract

**5-rail execution autonomy is default-ON** (`--interactive` / `--no-auto` opts
out; durably logged via `auto_mode_source` in `run_state.json`). Explicit
`--auto` / `--interactive` / `--no-auto` on CLI overrides persisted state.
Execution autonomy grants YOU (the orchestrator) **tactical Option-1
self-decision authority** for in-branch decisions inside 5 fail-closed safety
rails.

**External publication stays explicitly authorized:** implicit default-ON
execution autonomy does NOT authorize branch `git push`, `gh pr create`, PR
auto-merge, or local publish. External publication requires explicit `--auto`,
plan-declared push/PR shipping, or bound `run.py land-ack`, logged via
`publish_authorized_by` in `$GIT_COMMON_DIR/plan-state/<slug>/land.json` and
strictly post-publish `land_published` in `run.ndjson`.

**With `--auto`, execute Option 1 autonomously inside the 5 rails without stopping to ask:**
- `dispatch_next: false` closeout hints — treat as advisory, keep going.
- verify `rework`, budget-aware whole-design consolidation, and at most 1 converging-tail `delta_closeout_rework` pass — re-dispatch automatically inside the balanced circuit-breaker budget (no manual 2-round compounding-cost decision card while `--auto` budgets and clocks remain).
- the gap between sessions — don't stop to ask "continue?" after each batch.
- dirty-tree hygiene (`auto_hygiene.py`), closeout case normalization, 1-shot closeout repair (`retryable_schema_error` in `closeout_normalize.py` for `missing`, `schema_error`, or allowlisted `semantic_error`), transport retries, and bounded land-review self-repair (up to 3 rounds).
- deterministic-telemetry-checked blocker `auto-triage` (`triage_depth <= 1` per session, plan cap `3`, via `PYBP requeue-blocked-for-triage`) and independent-branch DAG continuation.
- OR-03 `notify-and-continue` by default for allowlisted non-irreversible `session_review_ack` post-session checkpoints.
- default two-lane auto-land when external publication is explicitly authorized (`--auto`, plan-declared push/PR shipping, or bound `run.py land-ack`; `--no-auto-land` opts out, persisted across `--resume`).

**Every autonomous decision MUST be audited:** `record_auto_decision(...)` writes
atomically to `<plan-dir>/_decisions/<sid>.auto-<n>.md` (monotonic 1-based `<n>`,
YAML frontmatter: `session_id`, `sequence`, `kind`, `chosen_option`, `allowed_auto`,
`rail`, `recorded_at`, plus options and rationale) and appends an `auto_decision`
event to `<plan-dir>/run.ndjson`.

### The 5 hard safety rails (fail-closed)

Evaluated in strict order 1→5 by `classify_safety_rail(event_kind, context)` in
`scripts/auto_policy.py` against the tamper-proof main checkout (never a linked
worktree's `.claude/sensitive-paths.txt`). The first matching rail blocks
autonomous action (`allowed_auto=False`) and halts:

1. **`irreversible_external`** — production deploys, destructive DB/data operations, external communications, force-push / history rewrites.
2. **`security_egress_waiver`** — gitleaks/secret hits, `SECRET_PATH_PATTERNS` or `HARD_RESTRICTED_PATTERNS` (`settings.json`, `settings.local.json`, `.claude/settings*.json`, `.claude/sensitive-paths.txt`), permission widening, a plan that changes, removes or replaces an `at_land` gate that was there before it (`auto-land-gate-change`: the plan would judge itself; a new gate id is fine), waiving red security/adversarial findings (one exception: [Do not ask when the pick is obvious](#do-not-ask-when-the-pick-is-obvious-owner-2026-12-25)), unapproved egress. (High-leverage source paths in `sensitive_paths.py` such as `hooks/*` or `.github/workflows/*` raise review depth to `medium + adversarial-review` without blocking local commits or auto-land.)
3. **`auth_credentials`** — expired tokens, MFA prompts, missing keys/credentials, billing/paid actions, `deploy_auth_stale`.
4. **`human_only_or_scope_cut`** — explicit **OR** semantics: `requires_human_checkpoint` **OR** `guards_irreversible`/`irreversible` **OR** core spec scope cut (`core_spec_cut`/`scope_cut`/`drops_core_spec`).
5. **`circuit_breaker`** — shared action budget exhausted, active plan wall-clock stop limit reached, `max_rework` cap reached, or per-gate stagnation halt.

Unknown `event_kind`, malformed/ambiguous flags, or unreadable/corrupt persisted
state (`_auto_clock.json`, `run_state.json`) always **fail closed**.

## The check before the start, and early answers

Under `--auto`, run `PYBP start-check <dir>` once, before the first dispatch. Show the
result and go on: it never stops a plan and you never wait for an answer. It names the
paths that AWS would not get, the full-suite gates that stay on this Mac, every
planned owner question and each yes that the merge will need (`merge_yes`, below).

When the owner answers a question early, write the words verbatim to a file and run
`PYBP start-check <dir> --answer sNN --answer-file F`. When a `checkpoint` or a parked
`plan` output has `early_answer`, that is the owner's answer to this checkpoint: resume
at once with `PYBP plan <dir> --resume --answer-file <that path>` and send no card. The
resume refuses another session's or plan's early answer, a changed session or answer,
and an early answer that a newer answer replaced; then ask again.

`.early.md` is a reserved file name. Only `start-check --answer` writes such a file, with
its record `.early.json`. A resume refuses every other `.early.md` file, also one with no
record, and `start-check --answer` takes no `.early.md` file as input. Give the owner's
own words in a file with another name, for example `_decisions/sNN.md`.

### Each yes that the merge will need (`merge_yes`)

`merge_yes` lists what the plan declares and what can stop its automatic merge: a protected
file, the list of checks, a test file, an acceptance criterion that nobody can prove before
the merge. It only asks earlier. It gives no yes, and every stop of the merge stays.

1. Put all its `questions` in ONE card in your first reply, then go on. Never wait for the answer.
2. When the owner answers, write the words verbatim to a file and run
   `PYBP start-check <dir> --answer <answer_id> --answer-file F`.
3. A merge that stops shows `early_answer` only when the owner was asked about every cause of
   the stop. Read that file. Only a clear yes to each cause counts. Then do what you do after a
   yes: `land --no-auto-land`, the merge route of the repository, `finish`. For a criterion, use
   the file as `--words-file` of `land-waive`; it refuses the file for a criterion that the
   owner was not asked about, or that somebody tested since.
4. No answer, an unclear answer or a "no" to one cause: send the card, as before.
5. In the end report, name each thing that you merged on an early yes, and each test that the
   plan removed or made weaker.

A session that did not get the answer itself proves the words with `owner_word.py` first.

## Do not ask when the pick is obvious (owner)

Owner: "we need to stop these stoppages for obvious choices you don't need me".

Under `--auto`, when you have a clear pick and no "still ask" item below applies,
take it, write it to `_decisions/`, report it, and send no card. This also covers
review faults that stay open after the last automatic round. Then put them on the
plan's follow-up list and close the session with `mark-done --force`; name this
rule and each fault in `--reason`. The gate stays recorded as not passed. All of
these must be true:

1. The complete test suite passed on the final build.
2. No open fault lets normal use lose data or show data to the wrong reader. A
   fault may go on the list when it needs a rare condition, has no case in the
   real data, or is also on the base.
3. A revert undoes the delivery.

This also covers faults that you fix by hand after the last repair round: have
Codex check those fixes and what they can break. Ask only if Codex leaves a
serious fault open. Example: a run stopped for a yes on fixes that
had passing tests, and the owner asked why.

**A goal that a better result misses** is an obvious pick too. Example:
the goal said "equal results", the old code stored 29 of 30 search entries and the
new code all 30, and the plan waited 6.6 hours. Take it only when each measured case
is equal or better and the report cites the numbers. Run `land-waive` with a words
file that holds the name of this rule, the goal line, both results and "The owner was
not asked"; NEVER write it as the owner's answer. Still ask when a case is worse or
not measured, or when work that the goal names was left out.

Say in the final report which faults stayed open, why you did not stop, and how
to undo the delivery.

**Still ask:** secrets; a fault that normal use can trigger and that loses or
exposes data; a step that cannot be undone; money or credentials; removal of
scope that the owner asked for.

## Balanced circuit-breaker (replaces 2-round cost cards under `--auto`)

During `--auto`, the circuit breaker owns extra-round decisions inside Rails 1–4: do **not** stop for a manual 2-round compounding-cost decision card while budgets and clocks remain. Instead, follow `evaluate_breaker(state, config)` in `scripts/auto_policy.py` (exact precedence in [auto-safety-contract.md §3](auto-safety-contract.md#3-circuit-breaker-budgets-clocks-and-precedence)):

| Bound | Default | CLI override / rule |
|---|---|---|
| Rework rounds | `2` (`auto_max_rework`; owner, 2026-12-28: of 936 sessions, 79% passed with up to 2 rounds, 34% with more) | After round 2, small faults go on the follow-up list ("Do not ask when the pick is obvious" above). ONLY a fault that loses or exposes data, or that lets a failed test count as passed, gets another round: raise the limit of that one session by 1. `--auto-max-rework N` (ceiling `5`; `>5` rejected). Given while a session is stopped, or after `clear-halt` until that session finishes, it applies to the session the command names, else to the stopped one; otherwise plan-wide. On `rework_exhausted`, Rail 5 accept-open runs first; if it declines with the default limit (never an explicit override), `max_rework > 0` and `rework_round < 5` and verified ledger convergence (all prior blockers fixed/accepted, zero open/unverifiable priors, 1–2 new non-CRITICAL/non-security/non-Rail-1-4 findings), `scripts/auto_delta_closeout.py` grants 1 focused `delta_closeout_rework` pass (`max_rework_override = min(max_rework + 1, 5)`). If that pass still fails, post-delta fallback disables the cross-family HIGH dissent exception and accepts only MEDIUM/LOW non-security findings |
| Round-2 consolidation | Round `2` | Use the earlier of round 2 and the last permitted repair. A limit of 1 includes diagnosis on the initial failure. Zero never retries. |
| Per-gate stagnation | `2` non-shrinking rounds | Two non-shrinking rounds on the same gate halt. At a flat count, verified resolution plus replacement breaks the streak. Stop unless Rail 5 accept-open applies (after consolidation, MEDIUM/LOW open findings on an LLM review or `adversarial-review` ledger gate, or non-security HIGH findings on a dissenting `cross-family-review-*` gate before a delta closeout when the sibling `llm-review-*` gate passed with 0 blocking findings: gate status `accepted`, one follow-up keyed `<plan-slug>-<path hash>:accepted-open`; see auto-safety-contract.md); `A->B->A` canonical signature flapping halts once the escalation ladder is exhausted. Before a stagnation halt, `rework._gate_failed` automatically executes host-side `stuck_council.run_host_diagnosis()` (max 1/episode; `PLAN_EXECUTE_COUNCIL_AUTO=0` opt-out) on 2 matching technical failures or post-consolidation review stagnation |
| One dispatch, wall clock (stops the worker, `--auto` or not; `SKILL.md` step 3) | `60` min | `PLAN_EXECUTE_SESSION_LIMIT_MIN` (`0` = off) |
| Active session wall clock (notice only, `session_clock_notice`) | `45` min | `--auto-session-budget-min M` (pauses across checkpoints/halts/`--resume` via `_auto_clock.json`) |
| Active plan wall clock (warns there, `plan_clock_notice`; the plan ceiling is twice it: halts, logs `auto_halt`; waits for the owner are not counted) | `max(600, 90 * total_sessions)` min | `--auto-plan-budget-min M` (union of parallel session intervals, never double-counted) |
| Shared action budget | `8`/session, `max(25, 4 * total_sessions)`/plan | Charged: `retry`, `rework`, `repair`, `triage`, `hygiene_commit`, `hygiene_quarantine`. Zero-cost: `closeout_case_normalization`, `or03_ack`, `gate_auto_continue`. |

**Verify + bounded rework run whether or not `--auto` is set** — a `verify` block buys
"don't ship trash"; `--auto` buys "don't babysit inside the 5 rails." When a run
finishes or halts unattended, the opt-in `notify_on_halt` / `notify_on_complete`
hooks fire a project command so you learn it ended without watching.

## Per-gate notify-and-continue (OR-03 — default-on under `--auto`)

~26% of April–May prompts were rubber-stamps (`proceed`/`yes`/menu letters) to gates
that ALWAYS got the same answer. Resolved fail-closed by `scripts/gate_policy.py`
on the allowlisted gate TYPES (`session_review_ack`, `bmad_elicitation_menu`):
- **Outside `--auto` (`auto_mode=False`):** opt-IN — `sessions[].dispatch.checkpoint_policy` defaults to `"block"` unless explicitly set to `"notify-and-continue"`.
- **Under `--auto` (`auto_mode=True`):** **default-on** — unset/`null` or `"notify-and-continue"` auto-continues allowlisted non-irreversible gates with a `gate_auto_continue` event in `run.ndjson` and a `notify_on_gate` (→`notify_on_complete` fallback) ping. Explicit `checkpoint_policy: "block"`, `requires_human_checkpoint: true`, or `guards_irreversible`/`irreversible` stay absolute blocks.

Full taxonomy + field reference:
[autonomous-execution-primitives.md](autonomous-execution-primitives.md#per-gate-autonomy-policy--block-vs-notify-and-continue-or-03).

## Default two-lane auto-land & `--no-auto-land`

Two-lane land is the default, with or without `--auto`; `PLAN_EXECUTE_TWO_LANE=0`
or `--legacy-land` opts out. External publication (branch `git push`, `gh pr create`,
PR auto-merge, and local publish) requires explicit `--auto`, plan-declared push/PR
shipping, or bound `run.py land-ack` — implicit default-ON execution autonomy parks
before publishing. Every authorized publish records `publish_authorized_by` in
`$GIT_COMMON_DIR/plan-state/<slug>/land.json` and emits `land_published` in
`run.ndjson` strictly after publication succeeds:
- **PR Lane:** opens a PR and merges via `scripts/merge_when_green.py` once every gate and required CI check passes.
- **Local Lane:** merges locally, gates the merged tree, and publishes.
- **Opt-out:** pass `--no-auto-land` (persisted in `run_state.json`, overrides `--auto` across `--resume`, and honored identically by `run.py land`, `run.py land-resume`, and standalone `land.py`) or `--interactive` / `--no-auto`.
- **Pre-publish guards:** zero-exception provably-additive test-diff guard (`scripts/auto_land_test_guard.py` — refuses deleted/weakened tests or test-config tampering), strict required-CI-check / unverified-success guard (`scripts/auto_land_guards.py`), transient retry (max 2), and bounded land-review self-repair (max 3 rounds).

## Blocker `auto-triage` and independent-branch DAG continuation

- **Blocker `auto-triage` (`scripts/auto_triage.py`):** when a session hits `BLOCKED` under `--auto`, inspect attempt-bound telemetry and run the 5-rail classifier (blocking prose or dirty secret paths fail closed). If safe and within `triage_depth <= 1` (at most 1 triage per session, plan cap `3`), dispatch Opus triage and recover via:
  ```bash
  PYBP requeue-blocked-for-triage <dir> --session sNN --mode amend-session|add-session [--prompt ...] [--remediation-json ...]
  ```
  This performs an audited `BLOCKED`→`TODO` transition without hand-editing `PLAN.html`.
- **Independent-branch DAG continuation (`scripts/auto_dispatch.py`):** a terminal `BLOCKED` session on one branch does not stall unrelated branches under `--auto` — ready sessions on independent branches keep dispatching while dependents of the blocked branch stay held. Plan-wide stop rails (Rails 1–3, Rail 5 plan cap, or plan-wide Rail 4) still halt the entire plan immediately.

## CLI flags summary (`--auto` surface)

All core loop commands (`plan`, `begin`, `apply`, `verify-*`, `land`, `land-resume`) accept:
`--auto`, `--interactive` / `--no-auto`, `--no-auto-land`, `--auto-max-rework <0..5>`,
`--auto-session-budget-min <min>`, and `--auto-plan-budget-min <min>`.
Set `PLAN_EXECUTE_COUNCIL_AUTO=0` to opt out of automatic host-side `stuck_council.run_host_diagnosis()`.

## Endurance — long gates, soak windows, and surviving a long run

Autonomy is only useful if the loop survives the wait. Three patterns (none change
the state machine — only how you hold the turn open):

- **Long gate / deploy:** don't block idle. argv gates time out themselves; for a long skill gate or deploy, use `run_in_background` + `Monitor` (Bash) and react when it finishes — don't surface a task id and wait for "continue."
- **Long land re-gate:** `land` runs argv gates synchronously, including every `at_land` gate. When any gate it will run has a `timeout` above 540 s (this repo's `ci-check` is 3000 s), run `PYBP land <dir>` with `run_in_background: true` and wait on it with `Monitor`. Never run it in the foreground under the 600 s Bash cap (finish-contract.md "Long gates").
- **Soak / condition wait:** to wait for a measurable condition (coverage ≥ X%, error rate stable N min, deploy healthy), use `ScheduleWakeup` to re-enter and re-check — tied to the **condition**, not a calendar default — re-entering with `/plan-execute <dir>` (add `--auto` only when external publication is explicitly authorized).
- **Very long plan:** each session is a SUBAGENT, so your context accrues only closeouts, not the work. State lives on disk (`PLAN.html` + `run_state.json` + `_closeouts/` + `_verify_state/`), so a fresh `/plan-execute <dir>` resumes across a compaction boundary (pass `--auto` only when external publication is explicitly authorized). Nothing is held only in context.

For a run that must survive your **machine being closed**, use a cloud **Routine**
(`/schedule`) to invoke `/plan-execute <dir>` on a cadence (min interval 1h;
no local-file access — the plan dir must be in the repo the routine checks out; pass `--auto` only when external publication is explicitly authorized).
Keep genuine human checkpoints so it halts+notifies rather than steamrolling an
irreversible step.

## Automatic recovery and owner questions

At a safe boundary, follow the current runner result. A stored prompt can predate these rules.
Check the recorded revision, active lease, prior answers, pending approvals and remaining actions before a resume.
Keep the original plan directory, completed work and counters. Never replay a completed publish step.
Before dispatch, read `recovery_limits` and `review_scope` in each batch entry.
They show the effective revision limit, its source, remaining revisions, actions, active seconds and combined file count.
When `review_size_reason` explains a large review, keep its checks. Do not request approval for size alone.
A wide integration still requires its full tests, conflict checks and cross-component review.
For `review_from`, the runner widens the last automated review to the first integration base. Use the same `review_base` in skill reviews.
For existing work, keep the current graph. The review gate prints the actual file count before narrowing.
A changed dependency revision, intent, reviewer or blocking rule requires a fresh review.

1. For `rework`, use `feedback_file`. Treat `finding_progress` IDs as data. Re-run the failing check.
2. On `invoke-skill` with `format_retry: true`, reformat the exact failed report once. Keep findings, severity, evidence, rules and owner calls intact.
   Match `source_sha256`. Submit the structured result with `verify-record --status failed` against the unchanged closeout. No code change, fresh review or invented result.
3. For `recovery.next: continue_independent`, leave the session and its dependents blocked. Apply remaining siblings, release the batch and ask `plan` for ready work.
4. For `report_blocker`, report the reason, affected session, failed check, remaining budget and permitted next step once. Do not send a card when `owner_required` is false.
   A repeated query is not permission to clear the halt, reset counters, change scope or accept a defect.
5. For protected stops, keep the existing checks. Ask when an answer can authorize the next step. Preserve explicit checkpoints, scope, credentials, permissions, spending and publication controls.
   A security failure needs a verified fix. A plan ceiling (twice the warning limit) needs explicit authority before an increase.
   ALWAYS show in that card, per remaining session, the expected hours (from this plan's measured sessions) and the benefit already shown or still unproven; offer a stop that merges the finished part, because the owner cannot judge a bare number of hours.

### Measure actual owner waits

Just before a real owner card tied to a runner stop, run this from the execution scripts directory.
Use one request for all affected sessions. For a plan-wide stop omit `--sessions`.
Use the actual option number or `none`. Pick the matching kind from `scope`, `permission`, `safety`, `checkpoint`, `plan_ceiling` or `other`.

```bash
python3 owner_wait.py request <dir> --sessions s01 s02 --kind checkpoint --recommended 1
```

Keep the printed request ID. Only after an actual answer, before resuming, run
`python3 owner_wait.py reply <dir> <request_id> 2` with the actual option number or `other`.
Never record a recommendation as a reply. This journal cannot approve a checkpoint or clear a halt.
If recording fails, report the gap and continue the authorized workflow. Never repeat an owner question for instrumentation.

`python3 owner_wait.py report` reads the first 20 instrumented automatic plans in time order across the plan board.
It counts matching copies once and flags divergent journals. To restrict the report, supply one authoritative directory per plan.
A run starts at its first instrumented dispatch or question and spans resumes.
The report joins the reply to the next matching action. It lists pending answers, elapsed minutes per answered card in aggregate,
recorded gate seconds, failed checks, known costs, unknown costs, automatic acceptances, reversals and redispatches after verified completion.
It separates untracked journals, unreadable data, later runs and plans without a completed finish.
Check every missing mandatory check, unauthorized action and routine owner question against its evidence. The target for each is zero.
An empty journal cannot prove that a question was never asked.

### See where the time of a plan went

`python3 wait_report.py <dir>...` (execution scripts directory, read-only) gives every part of the elapsed time a reason:
builds, gates, waits for a job, a timer, another session or the owner. It also says why a plan session started again, and lists the 10 longest waits.
It reads `run.ndjson`, then the Claude Code session named by `orchestrator` on the log rows and the Antigravity sessions that ran the plan.
It does not read Codex sessions. Time without a reason is `not known`. The wait for the owner is a lower limit, because work of any session of the plan wins over a wait.
A build is an upper limit: `begin` stamps the whole batch, so a session that waits for a free place counts as a build.
