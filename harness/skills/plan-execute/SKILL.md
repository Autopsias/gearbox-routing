---
name: plan-execute
description: The plan already exists — now run it. Use to execute, run, or resume a multi-session plan built by plan-builder (a `_plans/<slug>-<date>/` folder with a PLAN.html dashboard), dispatching each ready session to a subagent until a human-review checkpoint, a blocker, or completion. Trigger on any intent to carry out a finished plan — "run/execute the plan", "kick off the plan in <dir>", "run plan-execute on …", "go work through it automatically", "dispatch/execute the next session", or "continue/resume it" after an AWAITS_REVIEW checkpoint or blocker. Do NOT use to create, build, design, or draft a plan/roadmap/dashboard (that's plan-builder), nor for unrelated run/execute jobs (data ingestion, a morning briefing, resuming a chat).
allowed-tools: [Skill, Task, Workflow, Read, Write, Bash, TaskCreate, TaskUpdate, TaskList, Glob, Grep]
effort: medium  # orchestration is mechanical (the deterministic helper + dispatched subagents do the heavy work; per-session depth comes from the manifest's reasoning directives). Deliberately lower than the session default — delete to inherit. Verified honored in binary 2.1.170.
---

# Plan Execute

For Antigravity or Claude GLM, first read `~/.claude/references/plan-clients.md` and apply its execute instructions.


Orchestrates execution of a plan built by `/plan-builder`. **You (the main conversation) are the orchestrator.** You own every write to `PLAN.html` through `scripts/run.py`. Subagents do project work and return a structured closeout — they never touch plan files.

`PYBP` below means: `python "$HOME/.claude/skills/plan-execute/scripts/run.py"` (always `$HOME`, never `~` in a variable). `<plan-dir>` accepts the plan directory or its `PLAN.html`, and searches upward from cwd.

## Invocation forms

- `/plan-execute <plan-dir>` — run from the next ready session until checkpoint, blocker, or completion. **5-rail execution autonomy is default-ON** (`--interactive` / `--no-auto` opts out; durably logged via `auto_mode_source` in `run_state.json`), while external publication (branch `git push`, `gh pr create`, PR auto-merge, and local publish) still requires explicit `--auto`, plan-declared push/PR shipping, or bound `PYBP land-ack` (logged via `publish_authorized_by` in `$GIT_COMMON_DIR/plan-state/<slug>/land.json` and strictly post-publish `land_published` in `run.ndjson`). (Bare `/plan-execute` resolves `_plans_index.md` upward for the `**CANONICAL**` or newest row.)
- `/plan-execute <plan-dir> --auto` — explicitly authorizes both the **5-rail Auto-Decision Contract** and external publication (auto-land push/PR/merge/local publish): executes Option 1 for in-branch tactical decisions inside the 5 hard safety rails (audited to `<dir>/_decisions/<sid>.auto-<n>.md`), replaces 2-round compounding-cost stops with the balanced circuit-breaker (`--auto-max-rework` default 2, max 5, for the stopped session only after a halt; `--auto-session-budget-min` 45 (a notice, not a halt); `--auto-plan-budget-min` `max(600, 90 * total_sessions)` (warns there and goes on, stops at twice it; tell the owner a `plan_clock_notice` in `plan`'s JSON once); shared plan budget `max(25, 4 * total_sessions)`; Rail 5 `breaker_accept_open` takes small open findings; each halt logs an `auto_halt` event; `/plan-harden` is auto by default, `--interactive` restores its cards; the checkout is left clean after merge), defaults OR-03 `notify-and-continue` ON for non-irreversible `session_review_ack`, enables default two-lane auto-land (`--no-auto-land` opts out across `--resume`; `--interactive` / `--no-auto` forces execution autonomy off), and runs telemetry-checked `auto-triage` (`triage_depth<=1`, plan cap 3) + independent-branch DAG continuation ([references/autonomous-mode.md](references/autonomous-mode.md), [references/auto-safety-contract.md](references/auto-safety-contract.md)).
- `/plan-execute <plan-dir> --session sNN` — dispatch one named session.
- `/plan-execute <plan-dir> --resume` — continue past a **pre-dispatch** `AWAITS_REVIEW` gate (requires `--answer-file` or `--no-answer`) or a cleared halt. Does NOT approve a finished post-session checkpoint (use `ack-checkpoint`).
- `/plan-execute <plan-dir> --status` shows saved notices before the JSON. Only an explicit `halt.set=false` marks a notice as history. Current and uncertain stops retain the warning and name any closure record. Use `--status --all` for one line per plan.
- `/plan-execute <plan-dir> --clear-halt` — clear halt after fixing cause (2nd clear of same session requires `--cost-report`; 3rd review clear takes only `--exit accept|split|escalate`; `--answer-file F` passes owner words to the halted session's next attempt; [references/gates-and-lifecycle.md](references/gates-and-lifecycle.md)).
- `/plan-execute <plan-dir> --unsafe-lock` — override networked/cloud-sync filesystem lock refusal (P5).
- **Hand-run session:** `PYBP mark-done <plan-dir> --session sNN --commit <sha> [--note T] [--status DONE|WONTFIX]` records work the orchestrator did by hand (DOING then DONE on PLAN.html, commit in the note); it refuses an open verify gate or human checkpoint unless `--force --reason T`.
- **Lifecycle subcommands (`PYBP <cmd> <plan-dir> ...`):** `ack-checkpoint`, `redispatch`, `resolve-replan`, `add-session`, `amend-session`, `retire-session`, `record-refusal`, `requeue-blocked-for-triage`, `retire-plan` ([references/gates-and-lifecycle.md](references/gates-and-lifecycle.md), [references/plan-mutation.md](references/plan-mutation.md), [references/plan-lifecycle.md](references/plan-lifecycle.md)).

## The dispatch loop

**Automatic recovery takes precedence over the stop instructions below.** Read `recovery_limits` and `review_scope` before dispatch. When a review directive carries `review_base`, review the complete diff from that revision, including earlier batches. Follow `recovery.next`. On `continue_independent`, keep the failed session blocked, apply remaining sibling results and return to `plan`. On `report_blocker`, report the reason and budget once without a card. Never clear a halt, waive a check or grant another attempt to continue (one exception: an obvious exit under `--auto`, `references/autonomous-mode.md` "Do not ask when the pick is obvious"). For a real owner decision, record the displayed pick and actual reply with `owner_wait.py` as described in `references/autonomous-mode.md`.
On `format_retry: true`, reformat the same failed submission once. Preserve all findings, severity, evidence, rules and owner decisions. Return structured JSON through `verify-record --status failed` on the same revision. Do not edit code or repeat the review.
Under `--auto`, run `PYBP start-check <dir>` once before the first dispatch, show the result (its `merge_yes` questions in ONE card) and go on; a stopped merge with `early_answer` has the owner's words ([references/autonomous-mode.md](references/autonomous-mode.md)).

Repeat until `plan` reports `complete`, `land`, `checkpoint`, `replan`, `blocked`, or `halted`:

### 1. Check state

Run `PYBP plan <dir>` (with `--resume` / `--session sNN` as requested). Announce `plan_url` at every checkpoint and completion. ALWAYS say in your first reply when the plan folder you run differs from the path the owner gave, and open the new page: they watch the old one. When this session runs on Claude Opus or Fable, ALSO say once in that reply: "Sonnet at medium is enough to run a plan: type /model, pick Sonnet, press s (this session only)." Then go on; never wait for it. Leave the line out when the owner says that the plan is stuck. When `plan` or `begin` says another open session runs the plan, give the owner that message and STOP. NEVER cut the output of a `PYBP` command (no `head`, `tail` or slice): a warning such as `left_uncommitted` sits at the end. Act on `action`:

| Action | What you do |
|---|---|
| `halted` | Follow automatic recovery first. On a **terminal halt** (including exhausted verification or failed shipping), inspect `improve_handoff` from `run.py plan` (read-only shared evaluator, `Current conversation only` scope, zero `improve-scope` prompts, never clears halts or treats protected halts as technical retries; [references/learning-capture.md](references/learning-capture.md)), run the separate learning-capture pass on original plan inputs only, then STOP. Surface `halt.reason` + `halt.by_session`. If owner replies with words for the halted session, write verbatim to `<dir>/_decisions/<sid>.halt-<n>.md` and run `PYBP clear-halt <dir> --answer-file <file>` (add `--decision` if stuck). |
| `complete` | Inspect `improve_handoff` from `run.py plan` (plan-level only, never per-worker; explicit `Current conversation only` scope, zero `improve-scope` prompts, separate from durable writers; [references/learning-capture.md](references/learning-capture.md)), run the separate learning-capture pass on original plan inputs only, then report and STOP. When the output has `next_plan`, the report ends with what is open, the next plan and one card that asks for the owner's go; start that plan only after the go ([The next plan](references/land-and-finish.md#the-next-plan)). If any session has `acceptance_review: true`, lead with its per-criterion verdict (`ACHIEVED`/`GAP`/`NEVER CHECKED`) and verify `SPEC.md ## Results` write-back ([references/land-and-finish.md](references/land-and-finish.md)). Include one line stating whether `/improve` has already run in this session (e.g., `Retrospective: /improve not yet run in this session`). |
| `land` | Run `PYBP land <dir>` (background + `Monitor` if any gate timeout > 540 s). Stops at `land-awaits-review` (approve with bound `PYBP land-ack <dir> --note '...'` which also pushes). Handle `land-reserved`/`land-locked` via Monitor retry (max 3), `land-repair` via 4-step repair (under auto mode, rounds 1–3 carry `auto_authorized: true` and run without a compounding-cost card), `invoke-skill` (read `uncovered_data_files` before running the review; if `count > 0`, warn the owner with its `paths` and `fix`, never drop files from the surface) via `land-record` (continues `land` in the same call — never chain `&& land`), `gate-on-box-verification` via `land-verify`. After `landed`, re-run `plan` → returns `finish`. Full protocol: [references/land-and-finish.md](references/land-and-finish.md). Two-lane land (default since 2026-12-07; opt out with `PLAN_EXECUTE_TWO_LANE=0` or `--legacy-land`; `--two-lane` / `PLAN_EXECUTE_TWO_LANE=1` still accepted): external publication (branch `git push`, `gh pr create`, PR auto-merge, and local publish) requires explicit `--auto`, plan-declared push/PR shipping, or bound `run.py land-ack` (logged via `publish_authorized_by` in `$GIT_COMMON_DIR/plan-state/<slug>/land.json` and strictly post-publish `land_published` in `run.ndjson`; `--no-auto-land` or `--interactive`/`--no-auto` opts out; enforces zero-exception test-diff guard + strict required-CI-check guard + bounded land-review self-repair; `landed`, `pr-ready` and `pr-queued` exit 0, and `plan` never loops on `pr-ready`): [references/land-and-finish.md](references/land-and-finish.md#two-lane-land-default-contract-19). Review carry (`PLAN_EXECUTE_PR_REVIEW_CARRY=on|shadow|off`) and the post-CI publish slot (`PLAN_EXECUTE_PUBLISH_QUEUE=1|0`; `merge_when_green.py --publish-plan` / `--publish-ticket`; view the queue with `_merge_publish_window.py --status <owner/repo>`): same section. When a check of this plan moved to a later plan or was waived, ALWAYS say before the merge whether the change has an off switch; with none, say that every later deploy ships it, and offer to keep the pull request open. |
| `finish` | Run `PYBP finish <dir>` with `run_in_background: true` + `Monitor` (`--no-wait` for one-shot CI check; in Code Mode's async REPL, omit `run_in_background: true` and `await` the Bash call instead). Handle `finish-parked`, `finish-superseded`, and `finished` reporting, then re-run `plan` → `complete` ([references/land-and-finish.md](references/land-and-finish.md)). |
| `checkpoint` | Session is parked at `AWAITS_REVIEW`. With `early_answer` (the owner answered early): resume at once with `PYBP plan <dir> --resume --answer-file <that path>` and send no card. With `previous_answer`: when the question and its facts did not change, resume with those words and do not ask again (never for a delete, a send or a publish). Otherwise present `checkpoint_brief` as a decision (not a toll booth; open referenced files in Orca + summarize key points), then STOP. Record owner reply verbatim to `<dir>/_decisions/<sid>.md` and resume with `PYBP plan <dir> --resume --answer-file <file>` ([references/gates-and-lifecycle.md](references/gates-and-lifecycle.md)). |
| `replan` | Present `replan[]` brief verbatim with your recommendation filled in, then STOP. Apply pick (`amend-session`/`retire-session`/`redispatch`), then `PYBP resolve-replan` ([references/gates-and-lifecycle.md](references/gates-and-lifecycle.md)). |
| `blocked` | On `reason: repair-start-pending`, run the command in `message`. Under `--auto`, run telemetry-checked `auto-triage` (`triage_depth<=1`, plan cap 3, `PYBP requeue-blocked-for-triage`) when inside the 5 rails, and continue independent DAG branches ([references/autonomous-mode.md](references/autonomous-mode.md)). Otherwise run one learning-capture pass ([references/learning-capture.md](references/learning-capture.md)), surface the blocker, and STOP. |
| `verify-pending` | Run `verify-begin` → `verify-run`/`verify-record` → `verify-finalize`, then re-run `plan`. |
| `dispatch` | Proceed to step 2 with `batch`. If the payload carries `auto_commit_refusals` (secret or settings/policy files), ask the owner before dispatching those specific sessions; keep `--auto` on for all other sessions. |

Every payload also carries `blocked_items` and `ack_required` (post-session checkpoints: approve with `PYBP ack-checkpoint <dir> --session sNN`, never `--resume`).

When a run starts, also a resumed one, run `python3 ~/.claude/skills/plan-builder/scripts/prototypes.py check <plan-dir>` once. When it reports no records or no screen record and a session is still TODO, run `/plan-harden --prototypes --plan-file <plan-dir>/PLAN.html` before the first batch (owner decision). It is a warning, not a stop: when it cannot run, say so and go on.

### 2. Begin the batch

Run `PYBP begin <dir> --sessions <id...>` (add `--resume` if resuming from a halted plan). Acquires `.lock`, preflights anchors, flips sessions to `DOING`, enforces `executor_policy` + `gitleaks`/`.env*` egress guard fail-closed, and returns `batch[]` with per-member `backend`, `prompt_text`, `subagent_type`, `model_arg`, `reasoning`, `effort_mechanism` (`tier_agent` | `agent_definition` | `prompt_directive_advisory`), and `fallback_model`/`fallback_reasoning`. Details: [references/dispatch-and-routing.md](references/dispatch-and-routing.md).

When the payload has `machine_warning`, give the owner that line, then dispatch one member at a time (next one after the last returns). It never blocks.

### 3. Dispatch (ONE assistant turn)

**Private data:** before a member opens real private data (mail, personal or customer records), run `python3 ~/.claude/scripts/session_senders.py` once, read the hooks that it only counts, and ask about every program that can send the session text out in ONE card.

**Time limit (hard).** A member with `limit_cmd` is stopped at `deadline_epoch` (60 min per dispatch; `PLAN_EXECUTE_SESSION_LIMIT_MIN`, `0` = off). In the dispatch turn, run each member's `limit_cmd` with `run_in_background: true` (no Monitor). When one exits and that worker has not returned, `TaskStop` it (for a Workflow, the whole run; apply the members that returned). Record a no-result receipt for it, then dispatch it once more (`plan --session sNN`, `begin`; Crash recovery), naming what is on disk. A second limit stop of the same session means it is too big: STOP and put the split (`add-session` / `amend-session`) to the owner. `limit_cmd` also exits early with `SILENT` when the worker took no step for 20 minutes and none of its commands runs: do the same, but a second `SILENT` stop is a blocker to report, not a split.

First, from the **MAIN CONVERSATION**, arm the compaction brake (`--session "$CLAUDE_CODE_SESSION_ID"` is mandatory):
```bash
python3 ~/.claude/scripts/safe_point.py --session "$CLAUDE_CODE_SESSION_ID" --state hold --plan-dir <dir> --phase batch-<n> || true
```

**Task path** (codex members; a session whose prompt invokes a Skill mid-session; Workflow unavailable; or a 1-member claude batch when `PLAN_EXECUTE_CLOSEOUT_SCHEMA=off`; put >1 Task calls in one message):
- `subagent_type` = `member.subagent_type` (`tier-*`, `session-effort-worker`, or `"fork"`; omit only when `null`).
- `prompt` = `member.prompt_text` verbatim (never add/strip thinking lines).
- `description` = `member.dispatch_description` verbatim when non-null, else concise session label.
- `model` = the member's `model_arg` when it is non-null (normalized token: `sonnet`, `opus`, `haiku`, `fable`). **Honor it.** **When `model_arg` IS `null` and `subagent_type` is GENERIC — omitted, `general-purpose`, `Explore`, or `Plan` (never a `tier-*` agent, whose own frontmatter already pins a model, and never the literal `"fork"`, which always runs the orchestrator's model by design) — omitting `model` is ILLEGAL (RT-02).** Pass the SSOT's `fanout_policy.default_model` (`~/.claude/model-routing.yaml`; use `mechanical_shard_model` for a `mechanical` shard) as `model`. Never override an explicitly pinned `model_arg`, a `tier-*` agent, or a fork.
- **Announce name-first:** *"Dispatching '<title>' (sNN) on <model> · reasoning: <reasoning>"*. Use name-first everywhere the user reads a session reference.
- <!-- routing-ssot: vN (stamp with your own SSOT's revision) -->
  **Codex-backed members (`backend: "codex"`):** dispatch the returned two-layer wrapper `prompt_text` with `model` = `model_arg`; on `CODEX-DISPATCH-FAILED` re-dispatch once on `fallback_prompt_text` and set `degraded_from` (`quota_exhausted` or null fallback → STOP, never run on Claude). See [references/dispatch-and-routing.md](references/dispatch-and-routing.md).
- <!-- fallback-ladder-source: ~/.claude/model-routing.yaml providers.<name>.degrade (provider-scoped; see the plan-builder routing-ssot stamp) -->
  **Reactive model degradation:** on a real model access/entitlement error, re-dispatch on `fallback_model` @ `fallback_reasoning` (Claude ladder Fable → Opus → Sonnet @ `high`, never `xhigh`; GLM keeps `max`) and record `degraded_from`. **Precedence:** an escalated member carrying `on_dispatch_refusal` is NOT degraded — run `record-refusal` instead.
- **Sandbox (H8) & isolation:** subagents must not edit `<plan-dir>/`. For `isolation: "worktree"` members, dispatch normally — **NEVER pass the Agent/Task tool's own `isolation: "worktree"` parameter** (barred by name).

**Workflow path — DEFAULT for every batch with ≥ 1 `backend: "claude"` member when `begin` returned `closeout_schema`** (a 1-member claude batch too; Workflow available, no member invokes skills mid-session): run `PYBP record-receipt <dir> --session sNN --agent-id none --route workflow-start` for each member BEFORE the Workflow call (it prints an `attempt_id`), bind `const S = <closeout_schema, pasted verbatim>` ONCE in the script, then `parallel()` with one `agent()` each: `agent(prompt_text, {label: <id>, model: <model_arg, or — when it is null AND agentType is GENERIC (omitted / `general-purpose` / `Explore` / `Plan`) — the SSOT's `fanout_policy.default_model` (RT-02; never omit `model` on that combination, and never override an explicitly pinned `model_arg`, a `tier-*` agentType, or `"fork"`)>, agentType: <subagent_type — omit when null>, schema: S})`, the same `S` for every sibling. Siblings share a prompt-cache prefix only when model, effort, agent type, tools, working directory and schema all match. Wrap each validated JSON in `<plan-execute-closeout>` for `apply`. No `closeout_schema` in the payload (kill switch `PLAN_EXECUTE_CLOSEOUT_SCHEMA=off`) → the FALLBACK paragraph. A null `agent()` result → the no-result recovery. Human gates and `run.py` stay in the main conversation. Details: [references/dispatch-and-routing.md](references/dispatch-and-routing.md).

### 4. Record receipt and apply closeout

Wait for the final message (ignore "still running background work" notices). Write the final message to `/tmp/closeout-<slug>-sNN.txt`, then run:
```bash
PYBP record-receipt <dir> --session sNN --agent-id <id> [--transcript <path>] [--backend claude|codex] [--route workflow|task --attempt-id <the workflow-start id>]
PYBP apply <dir> --session sNN --output-file /tmp/closeout-<slug>-sNN.txt
```
A Workflow member's `<id>` is its `agentId` in `<transcriptDir>/journal.jsonl`; `--agent-id none` is refused on `--route workflow`.
Pass `--route` for every member, including one that returns no validated result (`--agent-id none --route workflow-no-result --attempt-id <id>`; recovery in [references/dispatch-and-routing.md](references/dispatch-and-routing.md)). If `apply` prints `"applied": false` with `"retryable_schema_error": true` (only under `--auto`, first attempt), preserve the original receipt and evidence, re-prompt that worker **once** with the returned `diagnostics` so it returns its actual `<plan-execute-closeout>` block (never fabricate a closeout or `verify_skill`), write the reply to the output file, and re-run `apply`; on a 2nd failure (or any `"applied": false` without `"retryable_schema_error": true`), finish applying any sibling closeouts in the batch, then surface `reason` and STOP. Transcript paths and telemetry details: [references/dispatch-and-routing.md](references/dispatch-and-routing.md).
- **Completion checks (every session, whether or not `verify_pending` is true):** `apply` (and `verify-finalize`) enforces the structural DONE-gate (`PS-01`). **Eval-deliverable check (`PS-02`):** every eval/benchmark/audit session must ship both one rendered one-pager (PNG/PDF/Artifact, data inline) and a decision card of at most three options — if its closeout does not obviously carry both, ask for them before treating the session as done. See [references/gates-and-lifecycle.md](references/gates-and-lifecycle.md).

### 5. Verify (if `verify_pending: true`)

Precedence after closeout: **human checkpoint ▸ verify ▸ shipping**. Run `PYBP verify-begin <dir> --session sNN`, execute `verify-run` / `Skill`+`verify-record` (fix rounds run review gates first; long gates >540 s run in background + `Monitor`; `QG-01` re-runs a failed test file once alone; `RV-02` prints surface size on first review), then `PYBP verify-finalize <dir> --session sNN`.
- On `rework`: re-dispatch through `begin` with `feedback_file` appended (v6+ climbs the SSOT ladder on repeated same-root-cause failure; >5 min since last turn uses a fresh agent; record dispatch refusals with `record-refusal`).
- On `indeterminate`: do NOT re-dispatch; fix cause and run `verify-begin … --resume`.
- **Automatic host-side Council failure diagnosis (`rework._gate_failed`):** runs host-side `stuck_council.run_host_diagnosis()` automatically (max 1/episode; `PLAN_EXECUTE_COUNCIL_AUTO=0` opts out) on two consecutive matching technical failures or post-consolidation review stagnation before a stagnation halt. Calls `council.py --caller plan-execute --one-shot` with a fresh `--budget-token` and cleared, minimal facts, then records the episode (`stuck_protocol.record_council_diagnosis`). Preserves the mandated research pass, 10-minute time limit, escalation ladder, and retry accounting. Never calls from the failing worker, invokes another executor, clears a halt, or bypasses verification. Excludes permission, authentication, missing-reviewer/indeterminate, policy, and `BLOCKED`-closeout failures.
- Full sub-loop, review-gate intent/scoping/2-pass rules, and escalation contract: [references/gates-and-lifecycle.md](references/gates-and-lifecycle.md) and [references/verify-gates.md](references/verify-gates.md).

### 6. Ship (if `post_session` is non-null)

Plan-declared shipping is pre-authorized (never re-ask). Verify and human checkpoints outrank shipping. Read [references/shipping-actions.md](references/shipping-actions.md) for the `ship-begin` → `ship-record`/`ship-run` → `ship-finalize` sub-loop.

### 7. Release and loop

Release the compaction brake from the MAIN CONVERSATION (`--state ok` with the same `batch-<n>`), then run `PYBP release <dir>` and return to step 1:
```bash
python3 ~/.claude/scripts/safe_point.py --session "$CLAUDE_CODE_SESSION_ID" --state ok --plan-dir <dir> --phase batch-<n> || true
```

## Key contracts (read before touching)

- **Route at dispatch (v8):** `begin` resolves unpinned v8 sessions from `model-routing.yaml`, enforces `verify.locked` hashes, and records transcript usage (`--no-route-at-dispatch` to turn off). See [references/dispatch-and-routing.md](references/dispatch-and-routing.md) and [references/route-at-dispatch-contract.md](references/route-at-dispatch-contract.md).
- **Worktree-isolated parallel groups:** managed structurally by `begin`/`apply`/`worktree-cleanup`; integration merges producer-first and runs the union of gates. See [references/land-and-finish.md](references/land-and-finish.md) and [references/parallel-group-contract.md](references/parallel-group-contract.md).
- **Plan-level git isolation (v7+) & deploy seam:** own branch + worktree through `land`/`finish`. **Never run `gearbox deploy` mid-plan** while executing a plan that edits `skills/plan-execute/**`. See [references/land-and-finish.md](references/land-and-finish.md) and [references/plan-isolation-contract.md](references/plan-isolation-contract.md).
- **External uv environments (locked sessions):** they live in `~/.gearbox-state/worktree-venvs`, one folder per plan session.
  Set `PLAN_EXECUTE_UV_VENV_ROOT` to move them; a root inside a temp folder is refused.
  `plan` removes a finished session's worker folder. Land and `retire-plan` remove a plan's folders. A busy plan prints a retry: `python3 scripts/plan_teardown.py --prune-plan-uv <plan dir>`.
  Old folders with no `owner.json`: `python3 scripts/plan_teardown.py --prune-unmarked-uv` lists them; add `--apply` to remove idle ones.
  A plan merged outside `land`: the daily janitor runs `--prune-merged-uv --apply` (pull request merged, folders idle for 2 days); for other plans it removes the worker folders of finished sessions.
  Rules and limits: [route-at-dispatch-contract.md §5](references/route-at-dispatch-contract.md#5-locked-checks-verifylocked).
- **Transport-error auto-retry (OR-01):** up to 3× full-jitter backoff (~90 s cap) ONLY for pre-commit-boundary transport errors (`scripts/transport.py`). See [references/transport-retry.md](references/transport-retry.md).
- **Crash recovery & Stop hook:** `DOING` with no closeout → re-run `--session sNN` (exception: after a null Workflow result AND a failed Task recovery, use the four Task-only recovery steps in [references/dispatch-and-routing.md](references/dispatch-and-routing.md), because a plain re-run selects Workflow again); `replayed: false` → re-run `apply`; interrupted verify/ship → [references/crash-recovery.md](references/crash-recovery.md). `hooks/turnend-guard.py` blocks ending a turn with orphaned `DOING` sessions.
- **Learning capture & focused review handoff (loop end):** On plan `complete` and any **terminal halt** (`blocked`/`halted`), `run.py plan` attaches `improve_handoff` via `scripts/improve_focus.py` (once per incident, `Current conversation only` scope, zero `improve-scope` prompts, never clearing halts or writing to durable stores; `PLAN_EXECUTE_IMPROVE_MODE=manual` bypasses auto). Keep ONE separate learning-capture pass on original plan inputs only ([references/learning-capture.md](references/learning-capture.md)). Zero qualifying learnings ⇒ write nothing.
- **Preconditions:** schema version ≥ 2 (`v1` refused); run from inside the project; never invoke `/plan-execute` from inside a dispatched subagent.

## Status semantics & failure handling

| Status | Meaning |
|---|---|
| `TODO` | Not yet dispatched |
| `DOING` | Subagent in-flight, or verify gates running |
| `DONE` | Fully complete (passed verify + structural DONE-gate) |
| `PARTIAL` | Some items done, or verify rework pending |
| `AWAITS_REVIEW` | Human checkpoint — pre-dispatch (`--resume`) or post-session (`ack-checkpoint`) |
| `BLOCKED` | Holds this branch. Follow `recovery.next`. |
| `DEFERRED` / `WONTFIX` | Terminal, skipped by loop |

| Failure symptom | `apply` / `verify` action | Orchestrator action |
|---|---|---|
| Missing / malformed / invalid closeout | `BLOCKED` + halt | Surface diagnostics; apply siblings; STOP |
| `result: BLOCKED` | `BLOCKED` + halt | Surface reason (`decision_brief`); STOP |
| `human_checkpoint_reason` | `AWAITS_REVIEW` (after verify) | Present decision; approve with `ack-checkpoint` |
| `plan_impact` (v3+) | Halt (`kind: replan`) | Present brief + recommendation; mutate; `resolve-replan` |
| Verify failed (budget left) | `PARTIAL` + `feedback_file` | Re-dispatch via `begin` (auto in `--auto`) |
| Verify failed (exhausted / `halt`) | `BLOCKED` | Follow `recovery.next`. Keep explicit halts in force. |

## References

- [references/dispatch-and-routing.md](references/dispatch-and-routing.md) — `executor_policy`, egress guard, effort enforcement, safe-point holds, Codex wrapper, reactive degradation, GLM, Workflow, `record-receipt`, v8 routing.
- [references/land-and-finish.md](references/land-and-finish.md) — `land`, `land-repair`, `finish`, long gates, `acceptance_review` reporting, worktree parallel groups, plan isolation & deploy seam.
- [references/gates-and-lifecycle.md](references/gates-and-lifecycle.md) — verify sub-loop, review-gate rules, upward escalation, PS-01/PS-02, checkpoints, `redispatch`, mutations, REPLAN, `clear-halt`, locking, notifications.
- [references/closeout-contract.md](references/closeout-contract.md) — closeout JSON shape with worked examples.
- [references/verify-gates.md](references/verify-gates.md) — full verification-gate contract, LLM/cross-family review gates, stop rules.
- [references/shipping-actions.md](references/shipping-actions.md) & [references/shipping-registries.md](references/shipping-registries.md) — `post_session` sub-loop and deploy/eval registries.
- [references/autonomous-mode.md](references/autonomous-mode.md), [references/auto-safety-contract.md](references/auto-safety-contract.md) & [references/autonomous-execution-primitives.md](references/autonomous-execution-primitives.md) — `--auto` 5-rail Auto-Decision Contract, balanced circuit-breaker, and Claude Code loop primitives.
- [references/plan-isolation-contract.md](references/plan-isolation-contract.md) & [references/plan-lifecycle.md](references/plan-lifecycle.md) — whole-plan isolation contract and registry commands.
- [references/parallel-group-contract.md](references/parallel-group-contract.md) — frozen `parallel_group` isolation contract (v2).
- [references/route-at-dispatch-contract.md](references/route-at-dispatch-contract.md) — schema v8 route-at-dispatch contract.
- [references/dual-harness-contract.md](references/dual-harness-contract.md) — Claude Code + Codex CLI dual-harness ADR.
- [references/plan-mutation.md](references/plan-mutation.md) — `add-session` / `amend-session` / `retire-session` rules.
- [references/failure-modes.md](references/failure-modes.md), [references/crash-recovery.md](references/crash-recovery.md), [references/transport-retry.md](references/transport-retry.md), [references/learning-capture.md](references/learning-capture.md).
