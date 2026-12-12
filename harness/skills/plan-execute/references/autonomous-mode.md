# Autonomous mode (`--auto`) and endurance

Loaded on demand — read this when the user passes `--auto`, or when a gate/deploy
will hold the loop open long enough that idle-blocking matters. Canonical safety
rules and circuit-breaker precedence live in [auto-safety-contract.md](auto-safety-contract.md)
(`scripts/auto_policy.py`); primitive-level contracts live in
[autonomous-execution-primitives.md](autonomous-execution-primitives.md).

## Contents

- [Automatic decisions](#--auto--5-rail-auto-decision-contract)
- [Circuit breaker](#balanced-circuit-breaker-replaces-2-round-cost-cards-under---auto)
- [Notifications](#per-gate-notify-and-continue-or-03--default-on-under---auto)
- [Automatic merge](#default-two-lane-auto-land----no-auto-land)
- [Blockers](#blocker-auto-triage-and-independent-branch-dag-continuation)
- [Flags](#cli-flags-summary---auto-surface)
- [Long runs](#endurance--long-gates-soak-windows-and-surviving-a-long-run)

## `--auto` — 5-rail Auto-Decision Contract

`--auto` is for "kick it off and walk away." It persists `auto_mode: true` in
`run_state.json` (explicit `--auto` / `--no-auto` on CLI overrides persisted state)
and grants YOU (the orchestrator) **tactical Option-1 self-decision authority** for
in-branch decisions inside 5 fail-closed safety rails.

**With `--auto`, execute Option 1 autonomously inside the 5 rails without stopping to ask:**
- `dispatch_next: false` closeout hints — treat as advisory, keep going.
- verify `rework` and round-2 whole-design consolidation — re-dispatch automatically inside the balanced circuit-breaker budget (no 2-round compounding-cost decision card).
- the gap between sessions — don't stop to ask "continue?" after each batch.
- dirty-tree hygiene (`auto_hygiene.py`), closeout case normalization, transport retries, and bounded land-review self-repair (up to 3 rounds).
- deterministic-telemetry-checked blocker `auto-triage` (`triage_depth <= 1` per session, plan cap `3`, via `PYBP requeue-blocked-for-triage`) and independent-branch DAG continuation.
- OR-03 `notify-and-continue` by default for allowlisted non-irreversible `session_review_ack` post-session checkpoints.
- default two-lane auto-land (`--no-auto-land` opts out, persisted across `--resume`).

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
2. **`security_egress_waiver`** — gitleaks/secret hits, `SECRET_PATH_PATTERNS` or main-checkout `sensitive_paths`, `settings.json` / permission widening, waiving red security/adversarial findings, unapproved egress.
3. **`auth_credentials`** — expired tokens, MFA prompts, missing keys/credentials, billing/paid actions, `deploy_auth_stale`.
4. **`human_only_or_scope_cut`** — explicit **OR** semantics: `requires_human_checkpoint` **OR** `guards_irreversible`/`irreversible` **OR** core spec scope cut (`core_spec_cut`/`scope_cut`/`drops_core_spec`).
5. **`circuit_breaker`** — shared action budget exhausted, active wall-clock cap reached, `max_rework` cap reached, or per-gate stagnation halt.

Unknown `event_kind`, malformed/ambiguous flags, or unreadable/corrupt persisted
state (`_auto_clock.json`, `run_state.json`) always **fail closed**.

## Balanced circuit-breaker (replaces 2-round cost cards under `--auto`)

During `--auto`, do **not** stop for a 2-round compounding-cost decision card while
budgets and clocks remain. Instead, follow `evaluate_breaker(state, config)` in
`scripts/auto_policy.py` (exact precedence in [auto-safety-contract.md §3](auto-safety-contract.md#3-circuit-breaker-budgets-clocks-and-precedence)):

| Bound | Default | CLI override / rule |
|---|---|---|
| Rework rounds | `4` (`auto_max_rework`) | `--auto-max-rework N` (ceiling `5`; `>5` rejected) |
| Round-2 consolidation | Round `2` | Failing review at round 2 emits `consolidate` (whole-design consolidation) when budgets and clocks remain |
| Per-gate stagnation | `2` non-shrinking rounds | 2 consecutive rounds with `count[i] >= count[i-1]` on the same gate halt, unless Rail 5 accept-open applies (after the round-2 consolidation, only MEDIUM/LOW open findings on an LLM review gate: gate status `accepted`, one follow-up keyed `<plan-slug>-<path hash>:accepted-open`; see auto-safety-contract.md); `A->B->A` canonical signature flapping halts once the escalation ladder is exhausted |
| Active session wall clock (notice only, `session_clock_notice`) | `45` min | `--auto-session-budget-min M` (pauses across checkpoints/halts/`--resume` via `_auto_clock.json`) |
| Active plan wall clock (the plan ceiling; halts, logs `auto_halt`) | `600` min | `--auto-plan-budget-min M` (union of parallel session intervals, never double-counted) |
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
or `--legacy-land` opts out. Under `--auto`, auto-land is on:
- **PR Lane:** opens a PR and merges via `scripts/merge_when_green.py` once every gate and required CI check passes.
- **Local Lane:** merges locally, gates the merged tree, and publishes.
- **Opt-out:** pass `--no-auto-land` (persisted in `run_state.json`, overrides `--auto` across `--resume`, and honored identically by `run.py land`, `run.py land-resume`, and standalone `land.py`) or `--no-auto`.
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
`--auto`, `--no-auto`, `--no-auto-land`, `--auto-max-rework <0..5>`,
`--auto-session-budget-min <min>`, and `--auto-plan-budget-min <min>`.

## Endurance — long gates, soak windows, and surviving a long run

Autonomy is only useful if the loop survives the wait. Three patterns (none change
the state machine — only how you hold the turn open):

- **Long gate / deploy:** don't block idle. argv gates time out themselves; for a long skill gate or deploy, use `run_in_background` + `Monitor` (Bash) and react when it finishes — don't surface a task id and wait for "continue."
- **Long land re-gate:** `land` runs argv gates synchronously, including every `at_land` gate. When any gate it will run has a `timeout` above 540 s (this repo's `ci-check` is 3000 s), run `PYBP land <dir>` with `run_in_background: true` and wait on it with `Monitor`. Never run it in the foreground under the 600 s Bash cap (finish-contract.md "Long gates").
- **Soak / condition wait:** to wait for a measurable condition (coverage ≥ X%, error rate stable N min, deploy healthy), use `ScheduleWakeup` to re-enter and re-check — tied to the **condition**, not a calendar default — re-entering with `/plan-execute <dir> --auto`.
- **Very long plan:** each session is a SUBAGENT, so your context accrues only closeouts, not the work. State lives on disk (`PLAN.html` + `run_state.json` + `_closeouts/` + `_verify_state/`), so a fresh `/plan-execute <dir> --auto` resumes across a compaction boundary. Nothing is held only in context.

For a run that must survive your **machine being closed**, use a cloud **Routine**
(`/schedule`) to invoke `/plan-execute <dir> --auto` on a cadence (min interval 1h;
no local-file access — the plan dir must be in the repo the routine checks out).
Keep genuine human checkpoints so it halts+notifies rather than steamrolling an
irreversible step.
