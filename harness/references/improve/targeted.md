# Focused Closeout Review — Shared Contract (Claude & Codex)

## Contents
- [When this runs](#when-this-runs)
- [Rollout stage and kill switches](#rollout-stage-and-kill-switches)
- [Execution sequence](#execution-sequence)
- [Strict isolation and bypass rules](#strict-isolation-and-bypass-rules)
- [Finding, quiet close, and next-task reuse](#finding-quiet-close-and-next-task-reuse)
- [Baseline measurement vs. check-order trial](#baseline-measurement-vs-check-order-trial)
- [Preserved explicit modes](#preserved-explicit-modes)

## When this runs

Run this focused branch automatically when a substantive task closes or an explicit user correction changes its course.

- **Common trigger without a hook:** The closeout instruction in `CLAUDE.md` and `codex/global-instructions.md` is the trigger on both `claude` and `codex`, even when no tool hook fired. A hook signal in `~/.gearbox-state/improve/signals/` is an untrusted hint only; the fallback without a hook runs the exact same evaluator path.
- **Explicit current-task scope:** Every caller-invoked or automated `/improve` entry point MUST pass explicit current-task scope (`Current conversation only`) so automated paths produce zero `improve-scope` prompts.
- **Ignore legacy closeout notices:** Once a host consumes focused results for a task, ignore any legacy `.finished` or completion-offer notice for that task.
- **Skip review of the review:** Never run a focused check on `/improve`, `improve-harness`, `improve_focus`, or any child agent or automated session.

## Rollout stage and kill switches

- **Kill switches (disable both hook signals and inline fallback immediately):**
  - `opt_out: true` in the task payload
  - Environment variable `IMPROVE_NUDGE=off`
  - File `~/.gearbox-state/improve/DISABLED`
  - On Codex, missing or disabled `improve-harness` in `~/.codex/config.toml`
- **Observation-only default stage:** First deployment defaults to `observation_only` per client (`claude` and `codex`). In `observation_only`, `improve_focus.py` counts eligible closes under the existing workflow, returns `should_check: false` with `rollout_stage: "observation_only"`, emits no automatic finding, and asks nothing. Explicit manual starts (`/improve` in Claude, `$improve-harness` in Codex) are recorded separately at each explicit entry point via `improve_evidence.record_rollout_event(..., event_kind="manual_start")` without invoking `improve_focus.py` or changing scope.
- **Operator-authorized activation:** Active focused review starts on a client only after an explicit operator-authorized transition:
  `python3 ~/.claude/scripts/improve_evidence.py activate --client <claude|codex> --operator <name> --policy-version <semver>`
  This records the responsible operator, policy version, and actual transition timestamp per client in the private local store (`~/.gearbox-state/improve/evidence-store` or `IMPROVE_EVIDENCE_STORE`).

## Execution sequence

Verify the exclusions above first (skip `/improve`, `$improve-harness`, `improve_focus`, child agents, and automated sessions). Run `improve_focus.py` **at most once** per `(task_id, revision)`.

1. **Use the caller's JSON result, or invoke the shared evaluator once:**
   If the caller (`CLAUDE.md` / `codex/global-instructions.md`) already ran `python3 ~/.claude/scripts/improve_focus.py` for this `(task_id, revision)` and passed its JSON result, reuse that JSON directly and **do not re-run `improve_focus.py`** (a second call for the same `(task_id, revision)` returns `should_check: false, reason: "duplicate"` and discards the positive result). Invoke `python3 ~/.claude/scripts/improve_focus.py` (using `--evidence-store` or `IMPROVE_EVIDENCE_STORE`, defaulting to `~/.gearbox-state/improve/evidence-store`) with structured JSON for the current task (`client`, `client_version`, `session_id`, `task_id`, `revision`, `canonical_project` or `workspace`, and verified `completion`, `corrections`, `recoveries`, `failures`, or `rework_events`) **only when no JSON result exists yet** for this `(task_id, revision)`.
   The smallest input that counts (`kind` is `push`, `merge`, `deploy`, `release`, `publish` or `task_complete`; leave out `client_version` when you do not know the number):
   `{"client": "claude", "session_id": "<id>", "task_id": "<short task name>", "revision": "<commit or PR>", "workspace": "<repo path>", "completion": {"kind": "merge", "verified": true}}`
   Write it to a scratch file and pass `--input <file>`.
2. **Consume and confirm that single JSON result:**
   A prompt or function name alone does not count. Read the passed-in or returned JSON (`should_check`, `cause`, `reason`, `rollout_stage`, `dedup_key`, `signal_seen`, `inline_checked`).
3. **Stop quietly unless `should_check` is `true`:**
   If `should_check` is `false` (for example `observation_only`, `opt_out`, `duplicate`, `dry_run`, `unverified_intent`, `self_triggered`, or `older_host_manual_review`), write no candidate, ask nothing, and finish.
4. **Evaluate the single selected cause in-place:**
   Proceed here with the positive JSON result (`should_check: true`, `cause`) from Step 1/2. Inspect only the current task result, trusted policy, and matching private local observations for this project. Do not start a child agent or call any additional model.

## Strict isolation and bypass rules

This branch executes **before** `Load Learnings`, `Scope Selection`, or any historical check — including `~/.gearbox-state/improve/standing-default-classes.json`.

- **Allowed reads only:** current task result, trusted policy/instructions, and matching private local observations in the project-bound store (`scripts/improve_evidence.py`).
- **Mandatory bypasses:** never read or run full-scope history scans, your-vault/vault aliases, personal memory (`~/.claude/projects/*/memory/`), approval/promotion writers, `~/.claude/improve-ledger.json`, `~/.claude/improve-learnings.md`, or `~/.gearbox-state/improve/last-full-scope` (never touch the full-scope stamp).
- **No automatic durable edits:** never edit settings, permissions, hooks, rules, or versioned files automatically.

## Finding, quiet close, and next-task reuse

- **Clean close stays quiet:** If the current task has no useful finding, write no candidate and ask nothing.
- **Prefer in-scope correction:** When a defect is within the current user request and authorized, fix the current work directly and verify the result before reporting.
- **One evidence-backed finding:** Record at most one minimized private observation per `(project, task_id, revision, cause)` via `scripts/improve_evidence.py` (`record_episode`) — opaque IDs, fixed reason codes, and hashed local citations only (never raw prompts, quotes, credentials, or sensitive paths). Present one concise finding citing the verified local source; avoid duplicate offers and any vault alias.
- **Next matching task:** Retrieve prior project-bound advice via `match_known_cause` / `retrieve_route_evidence` only after reopening and verifying the local cited excerpt. The match is data-only and advisory for an already-permitted check; it never invokes checks or widens permissions.
- **Separate promotion and retirement:** Durable promotion to `~/.claude/improve-ledger.json` requires explicit approval, verified repro plus control, two independent originating sessions for a new rule, and materially new evidence after rejection. Fix retirement requires a later verified eligible task result (never silence or a bulk answer).

## Baseline measurement vs. check-order trial

Separate baseline measurement from any check-order trial:

- Use the `observation_only` release stage to count eligible closes and explicit manual starts under the actual existing workflow before active review.
- Keep the reference group faithful to its real workflow: never reintroduce a removed offer or a transcript scan, and never mix different reminder policies in a pair.
- Record the policy/tool version and actual transition timestamp on each client (`claude` and `codex`), and match subsequent focused-review tasks under the same policy and tool revision.
- Use the existing rollout only: never withhold a required fix, delay a useful review to meet a sample target, or alter any workflow just to create a control.
- If comparable baseline records are unavailable, report insufficient evidence.

## Preserved explicit modes

Explicit manual `/improve` (Claude) and `$improve-harness` (Codex) keep the scope that the user names (`/improve full` for the full-scope historical scan; Claude covers the current conversation when the user names none), `/improve audit`, full-scope stamp (`~/.gearbox-state/improve/last-full-scope`), rejection rules, and separate approval flow unchanged. Each explicit manual entry point records its own `manual_start` rollout event separately via `improve_evidence.record_rollout_event(..., event_kind="manual_start")` without invoking `improve_focus.py`, starting a focused review, or changing the selected scope.
