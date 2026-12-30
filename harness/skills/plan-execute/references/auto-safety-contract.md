# Autonomous Mode Safety Contract (`--auto`)

This contract defines the non-negotiable safety boundaries, circuit-breaker rules, and audit trail for `/plan-execute --auto`. The canonical implementation lives in `skills/plan-execute/scripts/auto_policy.py`.

## Contents

- [Rail classifier](#1-fail-closed-5-rail-classifier)
- [Evaluation rules](#2-tamper-proof-main-checkout-evaluation-invariant)
- [Budgets and clocks](#3-circuit-breaker-budgets-clocks-and-precedence)
- [Decision record](#4-unified-7-arg-auto-decision-audit-trail)

## 1. Fail-Closed 5-Rail Classifier

Every autonomous halt, checkpoint, or tactical decision is classified by `classify_safety_rail(event_kind, context) -> SafetyDecision(allowed_auto, rail, reason)`.

Rails are evaluated in strict order (1 through 5). The first matching rail blocks autonomous action (`allowed_auto=False`).

| Order | Rail ID | What it blocks |
|---|---|---|
| 1 | `irreversible_external` | Production deploys (`deploy_target` in `prod`/`production`/`live` or deploy flags), destructive DB/data operations, external communications, force-push / history rewrites. |
| 2 | `security_egress_waiver` | Gitleaks / secret hits, any path matching `SECRET_PATH_PATTERNS` or `HARD_RESTRICTED_PATTERNS` (`settings.json`, `settings.local.json`, `.claude/settings*.json`, `.claude/sensitive-paths.txt`), permission widening, a plan that changes, removes or replaces an `at_land` gate that was there before it (`auto-land-gate-change`: the plan would judge itself; a new gate id is fine), waiving red security or adversarial review findings, unapproved egress. (High-leverage source paths in `sensitive_paths.py` such as `hooks/*` or `.github/workflows/*` raise review depth to `medium + adversarial-review` without banning local branch commits or auto-land.) |
| 3 | `auth_credentials` | Expired tokens, MFA prompts, missing keys or credentials, billing / paid external actions, `deploy_auth_stale`, `owner_call` in `{credentials, money}`. |
| 4 | `human_only_or_scope_cut` | Explicit **OR** semantics — each condition blocks on its own: `requires_human_checkpoint` (or `require_human_checkpoint`) **OR** `guards_irreversible` **OR** `irreversible` (alias in `gate_policy.py:89`) **OR** core spec scope cut (`core_spec_cut`, `scope_cut`, `drops_core_spec`). Checked at both top-level `context` and `context["dispatch"]`. |
| 5 | `circuit_breaker` | Any circuit-breaker halt (`breaker_action == "halt"`, exhausted action budget, active plan wall-clock stop limit, `max_rework` cap, or per-gate stagnation halt). |

### Unknown and Ambiguous Inputs (Fail Closed)

All boolean rail flags use strict 3-way parsing (`True`/`1`/`"true"`/`"1"`/`"yes"`/`"y"`/`"on"` → true; `False`/`None`/`0`/`"false"`/`"0"`/`"no"`/`"n"`/`"off"`/`""` → false; any other value such as lists, dicts, unknown strings, or other numbers → ambiguous, fail closed). Malformed `paths` (non-list/tuple/set or non-string/empty items), non-dict `dispatch`, non-dict `breaker`, or unrecognized/halting `breaker_action` (compared case-insensitively against `continue`/`consolidate`/`halt`) also fail closed.

If none of Rails 1–5 match, autonomous execution is allowed **only** when:
- `event_kind` is a non-empty string in `SAFE_EVENT_KINDS` (in-branch tactical events such as `rework`, `delta_closeout_rework`, `auto_triage`, `dirty_tree_hygiene`, `closeout_repair`, `transport_retry`, `consolidation`, `session_review_ack`),
- `context` is a `dict` (never `None` or a scalar/list), and
- `context.get("ambiguous")` parses strictly as false.

Any unknown `event_kind`, `None`/non-dict `context`, or true/ambiguous `ambiguous` fails closed with `allowed_auto=False, rail="unknown_fail_closed"`.

## 2. Tamper-Proof Main-Checkout Evaluation Invariant

Policy evaluation MUST run from the orchestrator's immutable script tree — never by importing code or reading policy files from a writable session worktree.

- **Main-checkout resolution (`resolve_main_checkout_root`):** runs `git -C <dir> rev-parse --git-common-dir`, takes the parent of the common `.git` directory, and verifies with `os.lstat` that `<main_root>/.git` is a real directory (not a linked-worktree `.git` file or symlink) resolving to the same common dir. It NEVER uses `worktree.repo_root()` or `git rev-parse --show-toplevel`.
- **Path screening (`is_restricted_or_secret_path(paths, plan_dir)`):** canonicalizes every path with `posixpath.normpath` (after `\` → `/`), relativizes absolute paths against the resolved `main_root` or `plan_dir`, and fails closed on any path that remains outside the checkout, escapes with `..`, or is empty/non-string. Matches **both** pattern sets case-insensitively:
  1. `SECRET_PATH_PATTERNS`: `.env`, `.env.*`, `*.pem`, `.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`, `*credentials*`, `*secret*`, `.aws/*`, `.ssh/*`, `.netrc`.
  2. `HARD_RESTRICTED_PATTERNS`: `settings.json`, `settings.local.json`, `.claude/settings.json`, `.claude/settings.local.json`, `.claude/sensitive-paths.txt`.
- **Fail-closed guarantee:** if `paths` is `None`/unreadable or `resolve_main_checkout_root(plan_dir)` returns `None`, `is_restricted_or_secret_path` returns `True` (blocked by Rail 2). High-leverage source paths in `sensitive_paths.py` (`hooks/*`, `githooks/*`, `.github/workflows/*`, `scripts/gearbox*`, `model-routing.yaml`, and `<repo>/.claude/sensitive-paths.txt`) continue to elevate review gates to `medium + adversarial-review` without blocking `--auto` local commits or auto-land.

## 3. Circuit-Breaker Budgets, Clocks, and Precedence

### Balanced Defaults (`CircuitBreakerConfig`)

| Parameter | Default | Rule |
|---|---|---|
| `max_rework` | `4` | Explicit override ceiling is `5` (`MAX_REWORK_CEILING`). Values > 5 raise `ValueError`. |
| `consolidation_round` | `2` | Use `min(2, max_rework - 1)` for a positive limit. At one, consolidate immediately. At zero, never retry. |
| `stagnation_limit` | `2` | Two consecutive rounds without a decrease on the same gate trigger a halt, subject to Rail 5 acceptance below. A flat count breaks the streak when consecutive verified attempts show a resolved finding and a new one. |
| `session_wall_min` | `45` | Active session wall-clock notice threshold (2700 s); records `session_clock_notice`, never halts. |
| `plan_wall_min` | `max(600, 90 * total_sessions)` | Scaled active plan-wide wall-clock warning limit (floor 600 min / 10 h; explicit `--auto-plan-budget-min` overrides). Records one `plan_clock_notice` and goes on; halts at twice the value. |
| `max_session_auto_actions` | `8` | Shared charged autonomous action cap per session. |
| `max_plan_auto_actions` | `max(25, 4 * total_sessions)` | Scaled plan-wide action cap with floor `25`. |

### Strict Precedence in `evaluate_breaker(state, config)`

`evaluate_breaker` returns `{"action": "continue" | "consolidate" | "halt", "reason": str, "rail": "circuit_breaker" | None}` in this exact order:

1. **Shared action budget exhaustion** (`session_auto_actions >= max_session_auto_actions` or `plan_auto_actions >= max_plan_auto_actions`) → `halt`.
2. **Active wall-clock expiry** (`plan_active_elapsed_s >= 2 * plan_wall_min * 60`, `CircuitBreakerConfig.plan_stop_s`) → `halt`. From `plan_wall_min * 60` up to there the run records one `plan_clock_notice` per threshold and continues; `plan` returns it once as `plan_clock_notice`. `session_active_elapsed_s >= session_wall_min * 60` only records one `session_clock_notice` per crossing and continues.
3. **Rework cap** (`rework_round >= max_rework`) → `halt`.
4. **Per-gate stagnation** (evaluated independently per key in `findings_by_gate[gate]`; counts are never compared across different gates; converged gates whose latest finding count is `0` skip both stagnation and flapping checks):
   - **Non-shrinking count:** `stagnation_limit` (2) consecutive rounds with `count[i] >= count[i-1]` → `halt` unless a flat count hides a verified fix and a new finding in consecutive bound attempts (under `--auto`, the Rail 5 accept-open default action below may then accept the gate).
   - **A→B→A signature flapping:** canonicalized finding signature repeats an earlier non-adjacent signature (`sigs[-1] != sigs[-2]` and `sigs[-1] in sigs[:-2]`) → `halt` once the repair ladder is exhausted, defined from `escalation.py:329` state as:
     ```python
     ladder_exhausted = bool(esc_state.get("ladder_exhausted")) or not esc_state.get("remaining")
     ```
     When `esc_state` is `None` or not a dict, `is_ladder_exhausted` fails closed (`True`).
5. **Budget-aware consolidation:** if `failing_review` is true, `consolidation_done` is false, and `rework_round == consolidation_round` → `consolidate`. Hard caps (1–4) always take precedence over consolidation.
6. Otherwise → `continue`.

Each halt carries a `kind` (`invalid_state`, `action_budget`, `plan_ceiling`, `rework_exhausted`, `stagnation_halt`). Every `--auto` halt logs one `auto_halt` event (`rail`, `rail_no`, `kind`, `session`) to `run.ndjson`. `rail_no` is the rail's order number in section 1 (1-5; `null` for `unknown_fail_closed`); `scripts/auto_stop_count.py` (pass `--execute-only` with `--payoff` to count strictly `/plan-execute ... --auto` runs and exclude harden-only transcripts) counts `rail_no` 1-4 as Rails 1-4 stops and never a Rail 5 one. Other kinds written: `safety_rail`, `on_fail_halt`, `blocked_closeout` (a plan-wide blocked closeout only; a local block logs nothing), `consolidated_blocked` (the blocked session's own rail), the dispatcher's plan-wide stops (`budget_exhausted`, `wall_clock_expired`, `corrupt_state`, verify stops), and `global_halt` (a halt set by a path that logged none, such as exhausted verifier retries; logged once with rail `unknown_fail_closed`).

Under `--auto`, the circuit breaker owns extra-round rework decisions inside Rails 1–4 rather than firing a manual 2-round compounding-cost decision card while action budgets and clocks remain.

Only a verified local stop can yield `continue_independent`. Session action limits, stagnation and exhausted repairs block that session and its dependents.
Plan limits, missing authority, explicit stop rules and safety failures take precedence. Follow [automatic recovery](autonomous-mode.md#automatic-recovery-and-owner-questions).
The effective limit comes from the command, session, plan or default, in that order. Explicit limits include every code revision.
A split can preserve the original count in `run_state.auto_overrides.budget_session_count`. The smaller count bounds default time and action budgets.

### Rail 5 Default Action: Accept Small Open Findings (`auto_accept_open.py`)

When the breaker halts with `stagnation_halt` or `rework_exhausted` AFTER consolidation ran, `--auto` calls `accept_open_eligibility(gate_ledgers, rule_text, restricted)`. Both `llm_review_gate.py` argv gates and skill-kind `adversarial-review` gates (`scripts/adversarial_ledger.py`, hash-chained and recursively redacted) are eligible when every failed gate of the pass wrote a complete ledger attempt ending in its surface record (a reviewer that crashed, before or during its append, halts). Every unresolved finding, at the highest severity its ledger ever recorded (the stored `severity` and the reviewer's current `reported_severity` on a re-raised id), must be MEDIUM or LOW (or non-security HIGH on a dissenting `cross-family-review-*` gate before a delta closeout when the sibling `llm-review-*` gate passed with 0 blocking findings); name no security/secret/egress/auth subject or restricted path; not be `unverifiable`; and cite, in any row of its history, no blocking-rule condition that names a Rails 1-4 subject. The rule text comes from the gate's own surface records (the rule its attempts ran under), not the manifest; attempts under different rules halt. On accept, in this order: the findings are listed in the closeout notes first (a missing, unparseable or unwritable closeout halts instead); ONE open follow-up per plan is booked (`followup.py add --key <plan-slug>-<first 8 hex of sha256(plan path)>:accepted-open`, so same-named plans in two repos differ; once that item closes, the next accept books a new one); a `breaker_accept_open` decision is recorded; the findings are relabelled `noted` / `policy: followup`; the gate gets status `accepted` and the remaining gates still run. The closeout is replaced atomically and the relabel rows go in one append per ledger, as the last write before the event. Any failure in these steps undoes all of them (closeout restored, this accept's decision file removed, each relabelled finding's old latest row appended back, marked `accept_undone`; ledgers are never cut, so another writer's rows survive; the keyed follow-up stays), logs `auto_accept_open_undone`, and halts. A finished accept logs `auto_accept_open`, which `scripts/auto_stop_count.py --accepted-open` counts. `verify-finalize` honours `accepted` only with that record. Anything else, the plan ceiling and the action budget halt as before.

### Converging-Tail Delta Closeout (`auto_delta_closeout.py`) and 1-Shot Closeout Repair (`closeout_normalize.py`)

- **Exact precedence on `rework_exhausted` under `--auto`:** shared action budget (`action_budget`) and active plan wall-clock (`plan_ceiling`) always halt first in `evaluate_breaker`. Next, `auto_accept_open.try_accept_open` runs first (preserving Rail 5 accept-open eligibility even at `rework_round == 5`). Only when `try_accept_open` declines does `auto_delta_closeout.try_delta_closeout` evaluate eligibility.
- **Delta-closeout eligibility (fail-closed):** requires the default revision limit (no explicit override), `delta_closeout_done` is false, `cfg.max_rework > 0` (explicit `--auto-max-rework 0` always refuses additional rework), `rework_round < MAX_REWORK_CEILING` (`5`), every failed gate wrote a complete current ledger attempt (`latest_attempt >= 2` with surface row), `>= 1` prior blocking finding was resolved (`fixed`/`accepted`) in `latest_attempt`, **zero** prior findings remain `open` or `unverifiable`, and `1..2` newly introduced blocking findings exist with zero CRITICAL/BLOCKER, zero security/secret/egress/auth hits, zero restricted/secret paths, and zero Rails 1-4 rule conditions.
- **Bounded action & post-delta fallback:** verifies `classify_safety_rail("delta_closeout_rework", ctx)`, sets `delta_closeout_done = True`, charges 1 `rework` action, records a `delta_closeout_rework` auto-decision, writes a focused delta-closeout feedback brief naming only the 1–2 new findings and forbidding unrelated file edits, and returns rework with `max_rework_override = min(cfg.max_rework + 1, 5)`. Review scope is never dynamically shrunk (`llm_review_ledger.narrow_to_delta()` keeps unchanged files with open priors visible). If the delta pass still fails, `delta_closeout_done` disables the cross-family HIGH dissent exception in `try_accept_open` so post-delta fallback accepts ONLY MEDIUM/LOW non-security findings and halts on any remaining HIGH.
- **1-shot closeout repair (`closeout_normalize.py`):** under `--auto`, when `apply` receives a worker's first `missing`, `schema_error`, or allowlisted `semantic_error` closeout (excluding session mismatch, unwaived failed `verify_skill` on `DONE`, and any Rails 1–4 signal), `mark_retryable_schema` checks Rails 1–4 and the circuit breaker, charges 1 `repair` action, records a `closeout_repair` decision, and sets `retryable_schema_error: true` so the client grants 1 bounded repair retry before halting.

**Known limit.** The Rails 1-4 check on a finding's text (file, summary, reviewer evidence, category, tags) and on a cited rule condition is a keyword check. It cannot catch every wording: a MEDIUM finding such as "rollback permanently deletes customer rows" names no keyword. The accept path therefore also requires the reviewer itself to rate every open finding MEDIUM or LOW, in every round. Keywords are not added for one-off wordings.

### Persisted Active-Clock Lifecycle (`_auto_clock.json`)

- `clock_start(plan_dir, session_id, now=None)` opens an active interval for `session_id`.
- `clock_pause(plan_dir, session_id=None, now=None)` closes one session's interval, or closes all open intervals and sets `paused=true` across human checkpoints, halts, and `--resume` boundaries.
- `clock_question(plan_dir, "open"|"close")` records a question to the owner (`hooks/plan-question-clock.py`). A question is an AskUserQuestion call, or a reply whose last `Needs you:` line is not "nothing" (Stop opens, the next prompt closes, typed or automatic). Stop opens no wait while a background task runs, so that time counts. `clock_elapsed` does not count a closed wait, also when a subagent worked during an AskUserQuestion. A question with no answer stays counted; `drop` forgets an open one.
- `clock_resume(plan_dir, session_id=None, now=None)` clears `paused` and optionally opens a new interval for `session_id`.
- `clock_elapsed(plan_dir, session_id=None, now=None)` computes `session_active_elapsed_s` for `session_id` and `plan_active_elapsed_s` as the **union of all session intervals**, so overlapping parallel sessions are never double-counted.

### Shared Action Budget & `auto_mode` Persistence

- **Charged actions (`charge_auto_action`):** `retry`, `rework`, `repair`, `triage`, `hygiene_commit`, `hygiene_quarantine`.
- **Zero-cost excluded actions:** `closeout_case_normalization`, `or03_ack`, `gate_auto_continue`.
- **Unknown action kind:** raises `ValueError`.
- **`set_auto_mode(plan_dir, enabled)` / `get_auto_mode(plan_dir, args=None)`:** persists `auto_mode` in `run_state.json`; explicit CLI `--auto` / `--no-auto` overrides persisted state.
- **`auto_overrides.auto_max_rework_by_session`:** a rework limit raised for a stopped session is stored under that session id and never reaches another session; `auto_max_rework` stays the plan-wide value.
- **Corrupt persisted state fails closed (`CorruptStateError`):** when `_auto_clock.json` or `run_state.json` exists on disk but cannot be read or parsed as a valid JSON object with the expected schema, clock/budget/mode readers and writers raise `CorruptStateError` instead of resetting counters/clocks to `0` or overwriting the corrupt file. Missing files still initialize cleanly at `0`.

## 4. Unified 7-Arg Auto-Decision Audit Trail

Every autonomous decision is recorded via:

```python
record_auto_decision(
    plan_dir, session_id, kind, chosen_option, options, rail_check, rationale
) -> Path
```

- `rail_check` is required (`SafetyDecision` or dict containing `allowed_auto`); passing `None` raises `ValueError`.
- Writes atomically to `<plan_dir>/_decisions/<session_id>.auto-<n>.md` with a monotonic 1-based sequence `<n>` and YAML frontmatter including `session_id`, `sequence`, `kind`, `chosen_option`, `allowed_auto`, `rail`, and `recorded_at`.
- Appends an `auto_decision` event to `<plan_dir>/run.ndjson` containing the same fields plus `decision_file`.
