---
name: plan-execute
description: Run or resume an existing multi-session plan directory from Codex — dispatch each ready session with `codex exec`, ingest its closeout, honour checkpoints and halts; not for building a plan (that is plan-builder).
---

# Plan Execute (Codex harness)

The plan already exists. **You are the orchestrator** — the interactive `codex`
session the operator is typing into. You own every write to `PLAN.html`, and you
own it only through `run.py`. Sessions you dispatch do project work and return a
`<plan-execute-closeout>` block; they never touch plan files.

Run the returned `codex exec` command. Pass its `-o` file directly to `run.py apply`.
Read `~/.claude/skills/plan-execute/references/dual-harness-contract.md` before changing dispatch behavior.
`PYBP` means `python3 ~/.claude/skills/plan-execute/scripts/run.py`.

## Preconditions — check these before you start, not at first dispatch

1. **Launch mode.** Check the current permissions. Respect the runner's refusal
   when `CODEX_SANDBOX` is set. Do not change permissions or retry outside the
   sandbox to get past a refusal. Report the exact constraint and pending session.

2. **Scan the tree that will actually dispatch.** The `egress` field describes
   the checkout hosting this orchestrator; by the time it prints, Codex has
   already read that checkout. The hard dispatch guard refuses a tree whose
   content trips `gitleaks`, or which holds a `.env*` file, unless
   `model-routing.yaml` carries
   an unexpired `content_scan_allowlist` entry for that one file, or an
   `egress_opt_ins` entry for the whole repo. A missing `gitleaks` on PATH
   refuses too — install it, do not route around it.
   **The two rules scan different surfaces.** `.env*` is matched over the whole
   tree, git-ignored files included. The content scan covers the *reviewed
   surface* only — git-tracked plus untracked-not-ignored, minus
   `__pycache__`/`*.pyc`; a non-git tree is scanned whole. Git-ignored build
   output is deliberately out of scope: on a real 16 GB plan repo the full-tree
   version took 6 min 5 s and produced 826 findings, every one inside `dist/` or
   `_workspace/`, on a repo with zero real secrets. Scoped, the same check is
   ~3 s. If a secret really is in build output it is also in the source that
   produced it, and that source *is* scanned.
   `plan --harness codex` prints the checkout verdict on turn one:

   ```json
   "egress": {"root": "…", "restricted_hit": null, "opted_in": false}
   ```

   For an isolated plan it also prints `dispatch_egress: {"status":
   "gated_at_begin", "plan_worktree": "…"}`. Proceed to `begin`, which creates
   and scans each actual dispatch worktree before constructing a command or
   changing session state. Without `dispatch_egress`, the checkout is the
   dispatch tree, so a non-null `egress.restricted_hit` without opt-in means STOP.

3. **The shared `run.py` must be current.** If step 1 of the loop dies with
   `unrecognized arguments: --harness`, the deployed `~/.claude` tree predates the
   dual-harness change. Fix it at the source — `~/.claude/scripts/gearbox deploy`
   — never by editing the deployed copy or by dropping the flag.

4. **The plan's working tree must be a git repository.** `codex exec` refuses to
   run anywhere else — `Not inside a trusted directory and --skip-git-repo-check
   was not specified` (measured, codex-cli 0.145.0). The dispatch exits non-zero
   with **no** `-o` file, which classifies as a dispatch failure below and would
   burn the fallback rung for a reason no model change can fix. Real plans live
   in real repos; a throwaway fixture tree needs a `git init` first.

5. **Schema version.** The plan must be schema-version ≥ 2 (`plan_schema_version`
   in `manifest.json`). v1 plans are refused — rebuild with plan-builder.

---

## The loop

**Automatic recovery takes precedence over the stop instructions below.** Read `recovery_limits` and `review_scope` before dispatch. When a review directive carries `review_base`, review the complete diff from that revision, including earlier batches. Follow `recovery.next`. On `continue_independent`, keep the failed session blocked, apply remaining sibling results and return to `plan`. On `report_blocker`, report the reason and budget once without a card. Never clear a halt, waive a check or grant another attempt to continue. For a real owner decision, record the displayed pick and actual reply with `owner_wait.py` as described in `~/.claude/skills/plan-execute/references/autonomous-mode.md`.
On `format_retry: true`, reformat the same failed submission once. Preserve all findings, severity, evidence, rules and owner decisions. Return structured JSON through `verify-record --status failed` on the same revision. Do not edit code or repeat the review.
Under `--auto`, run `run.py start-check <plan-dir>` once before the first dispatch, show the result and go on (`~/.claude/skills/plan-execute/references/autonomous-mode.md`).
Repeat until `plan` reports `complete`, `checkpoint`, `blocked`, or `halted`.
Use `--harness codex` on the commands shown with that option. Shared commands such as `apply` do not need it.

### 1. Check state

```bash
python3 ~/.claude/skills/plan-execute/scripts/run.py plan <plan-dir> --harness codex [--resume] [--session sNN]
```

JSON `action`:

| action | What you do |
|---|---|
| `halted` | Follow automatic recovery first. For a protected stop, surface `halt.reason` and `halt.by_session`. Resume only after the cause is resolved. When the owner replies with words for the halted session, write the reply verbatim to `<plan dir>/_decisions/<sid>.halt-<n>.md` (n = the next clear number) with your file-writing tool, then run one `run.py clear-halt <dir> --answer-file <that file>` call (add `--decision` when the session is stuck); the words reach that session's next attempt once. |
| `replan` | A session's closeout carried `plan_impact` — it learned something that invalidates work the plan has not done yet. Present the `replan[]` brief verbatim (invalidated sessions · reason · amend/retire/proceed) with YOUR recommendation, STOP. See "The REPLAN gate" below. |
| `complete` | Every session terminal (a `complete` with `scope: session` answers only for the one named session while others are still open). If any session's manifest entry carries `acceptance_review: true`, the closing review reports each covered requirement id as ACHIEVED, GAP or NEVER CHECKED, and writes at least one line per covered id into the `## Results` section of SPEC.md (the section only grows, so a re-run adds lines; the newest line decides); if a line is missing, report it and do not report the plan as validated. Run the learning-capture pass (below), report, STOP. When the output has `next_plan`, end the report with what is open, the next plan and one question for the owner's go, also under `--auto`; on go, follow `~/.claude/skills/plan-execute/references/land-and-finish.md` "The next plan". |
| `land` | Every session is terminal and the plan runs on its own branch. Run `run.py land <dir> --harness codex`. `land-awaits-review`: show the `brief` verbatim, STOP; the operator approves with bound `run.py land-ack`, and that same command pushes the approved result (`landed`), or returns `land-awaits-review` with a `moved` field when anything but runtime output moved on main, or `land-locked` (ack kept, re-run `land`), or `land-running` (nothing recorded, re-run it once the other run ends). `land-reserved` and `land-locked`: NOT a STOP. Another plan holds the lease or waits on its owner (`land-reserved` carries `reserved_by`, `reason`, `expires_at`, `retry_after_seconds`); use the long-command procedure below to wait until `expires_at` or until the reservation is gone, re-run `land`, at most 3 times, then surface the brief and STOP. Any other `land-parked`: surface the brief, STOP. `landed`: run `plan` again: it returns `finish`, which owns bringing the checkout to the landed commit. See "Landing and finishing" below. **Two-lane land (default, contract §19).** Two-lane land is the default (opt out with `PLAN_EXECUTE_TWO_LANE=0` or `--legacy-land`; `PLAN_EXECUTE_TWO_LANE=1` and `--two-lane` remain accepted). External publication (branch `git push`, `gh pr create`, PR auto-merge, and local publish) requires explicit `--auto`, plan-declared push/PR shipping, or bound `run.py land-ack` (logged via `publish_authorized_by` in `$GIT_COMMON_DIR/plan-state/<slug>/land.json` and strictly post-publish `land_published` in `run.ndjson`; `--no-auto-land` persists across `--resume` and is honored by `land`, `land-resume`, and `land.py`; `--interactive`/`--no-auto` opts out of execution autonomy). The PR Lane opens a GitHub pull request and `scripts/merge_when_green.py` merges it when a `pull_request` workflow runs for the diff; otherwise the Local Lane merges locally, gates the merged tree, then publishes. A land that started two-lane (`land.json` holds `lane`) continues two-lane on `land-resume`. When explicit `--auto` is active (without `--no-auto-land`), pass `--auto` to `land` and `land-resume` (with `--harness codex`): PR Lane merges once gates and required CI checks are green (enforcing the zero-exception test-diff guard, strict required-CI-check guard, and bounded land-review self-repair up to 3 rounds), and Local Lane publishes. Three outcomes exit 0: `landed`, `pr-ready` and `pr-queued`. `pr-ready` means no explicit `--auto`, `--no-auto-land`, or a human checkpoint / on-box review holds the merge: report the PR URL and STOP (a person merges it, or `run.py land-resume <dir> --auto` does). `pr-queued` means a merge queue holds it: report it and STOP. `plan` answers `pr-ready` or `pr-queued`, never `land` again. Once merged, run `run.py finish <dir>` (while unmerged it parks `not-landed`). Review carry (`PLAN_EXECUTE_PR_REVIEW_CARRY=on|shadow|off`) and the post-CI publish slot (`PLAN_EXECUTE_PUBLISH_QUEUE=1|0`; `merge_when_green.py --publish-plan` / `--publish-ticket`; `_merge_publish_window.py --status <owner/repo>`) apply under Codex too; test gates and PR CI never carry: `~/.claude/skills/plan-execute/references/land-and-finish.md`. |
| `finish` | The plan is done but not yet reported. Run `run.py finish <dir> --harness codex`. See "Landing and finishing" below. |
| `checkpoint` | With `early_answer` (the owner answered early): resume at once with `plan --resume --answer-file <that path>`, no card. Else a human must decide: see "Checkpoints" below, STOP after presenting. |
| `blocked` | A session is BLOCKED or has unmet deps. With `reason: repair-start-pending`, read `message`: it holds the command to run. Under `--auto`, run telemetry-checked `auto-triage` (`triage_depth <= 1`, plan cap `3`, recovery via `run.py requeue-blocked-for-triage`) when inside the 5 safety rails, and continue independent DAG branches while dependents of a blocked branch stay held. Otherwise surface it and STOP (`no ready sessions but work remains` means deps or a checkpoint are holding the graph — say which). |
| `dispatch` | Go to step 2 with the listed `batch`. |

Announce `plan_url` (present on every payload) so the dashboard is never
something the operator has to hunt for.

### Landing and finishing (the `land` and `finish` rows above)

**Land carry-over, reservation, push-on-ack and lease renewal:** `references/plan-isolation-contract.md` §17 (R6) says when a main move keeps a land's answers and review passes, how an owner stop keeps the land's turn, how `land-ack` pushes, and how a running land keeps its lease.

**`land-repair`** (exit 1): the re-gate is red, every red gate is an `at_land` argv gate, and each passes on the base, so this plan broke it. At most 3 rounds. In order: (1) run `run.py add-session <dir>` from `add_session`: `--id <sid> --title <title> --task-class <task_class> --gates <gates, comma-joined> --prompt <prompt>`, plus `--infographic-group <infographic_group>` when not null, and each `new_items` entry as `--new-item '<json>'` — but when the directive carries `amend_session` (land replaced a round whose session never started and is already in the plan), run `run.py amend-session <dir> --session <sid> --prompt <prompt>` from it instead; (2) fast-forward the plan branch by running `start.command`; (3) dispatch the new session like any other (`plan`, then `begin`); (4) once terminal, re-run `land`. If step 1 fails, surface the error and STOP. If step 2 fails, STOP before dispatch and surface `start.command`; `plan` and `begin` refuse the added session (`blocked`, `reason: repair-start-pending`) until the plan tree holds the candidate, and if the refusal says the candidate no longer exists, run `land` for a new directive; if it says land went green without the session (`REPAIR NOT NEEDED`), run the `retire-session` command it names. Land first re-runs each red gate once, whole, on the same tree; a gate that then passes is flaky and gets no repair. Parks that a repair cannot help (`gate-flaky`: every red gate passed on its re-run, or the gates are green but a held check is unresolved, so fix or quarantine the named test or re-run `land`, but only fix or quarantine when the test lives in a file the plan changed, and a gate whose output names no test or file holds until the plan changes anything; `gate-inherited`: red on the base with the same failures; `gate-base-differs`: red on the base with other failures, so the brief shows both excerpts and does not say who broke it; `land-environment`: before any gate, in a repo with `requirements-ci.txt`, the `python3` on PATH is not a virtual environment that resolves pytest, so run the two commands the brief names; `repair-gate-unresolvable`, `repair-session-invalid`, `repair-exhausted`, `repair-same-failures`, `repair-not-needed`: green, but the repair session is still TODO, so run the `retire-session` command the brief names, then `land`; and `repair-in-progress`: green, but the repair session is still open, so wait for it, then `land`): surface the brief and STOP.

**Long gates.** When a gate's `timeout` exceeds 540 s, or for `run.py finish <dir>` (its CI wait can run 540 s), run `run.py verify-run ...`, `run.py land <dir>` (or `land-ack`, `land-record`, `land-verify`, which also run the gates) or `run.py finish <dir>` through `exec_command` with an early yield, keep the `session_id` it returns, and resume with `write_stdin` (empty input) until the command completes. Read the output, and report a failure rather than waiting past it. Never run such a step in one blocking call.

**`finish`**: run `run.py finish <dir> --harness codex`, with `--no-wait` to look at CI once. On `finish-parked` (CLI exit 1), show the `brief` verbatim and STOP (`record-special-file` means a pipe, socket or device file sits in the plan folder: the operator removes it, then re-runs). A park at preflight, at the record push, on `record-special-file` or on a busy lease before the git steps did nothing past the park. A `ci-save-busy` park (top-level `park_reason`, never a preflight reason: the lease was busy only when the CI result was saved) comes after the git steps ran: the record may be pushed and the checkout fast-forwarded, only the CI result was not saved. Its brief names the lease holder; once that holder has released the lease, run `run.py finish <dir> --harness codex --no-wait`, which skips the git steps and goes straight to CI. A `finish-running` park (top-level `park_reason`) means another finish run of this plan holds its run lock: this run read, wrote and pushed nothing; wait for that run to end, then run `run.py finish <dir> --harness codex --no-wait`. On `finish-superseded` (CLI exit 0), another finish run (a newer generation) or another CI poll wrote the state first and this run wrote nothing: show its note and do NOT report this run's CI verdict as the plan's result. The note names one of three cases, read from the saved state. It has `finished_at` (the note says a newer run saved its result first): run `run.py finish <dir> --harness codex --no-wait` once to read it. It has `steps_done_at` and no `finished_at` (the note says a newer run has not saved its CI result yet): another finish run did the git steps and is polling CI; wait for the finish run you started, and if none is running it died, so run `run.py finish <dir> --harness codex`. It has neither (the note says the plan was reopened): `begin` reopened the plan, or a newer finish run stopped before its git steps; run `run.py plan <dir> --harness codex` and follow it, and a re-run of `finish` is safe. A run superseded at its start (another run of this plan changed `finished_at`, `steps_done_at` or `generation` after this run read them) resets nothing and runs no git step; a run superseded at its steps checkpoint skips the CI poll. On `finished`, report in plain words the record, the leftovers, the checkout result and CI's verdict, including `pending` (re-run `finish <dir> --no-wait`), `unknown`, `descendant` (CI tested a later commit) and `inherited` (the base had the same failures). A `report-only` result pushed nothing: say so and give `finish <dir> --apply`. There is no `finish-pending` action. Only then run `plan` again, which reports `complete`. `finish` saves `steps_done_at` once its git steps are done; a later `finish` with `steps_done_at` and no `finished_at` skips them and goes straight to CI. A stopped `finish` resumes at the CI check, not at its git steps. A remote plan branch land's cleanup kept (`{"kept": "<reason>"}`) is retried by `finish` once per finish run that reaches its leftovers step; if it is still kept after a finished apply-mode `finish`, give the exact `git push --force-with-lease=refs/heads/<branch>:<tip> <remote> :refs/heads/<branch>` the brief names, instead of promising another retry. The brief names the `git fetch` and `git merge-base --is-ancestor` check to run first; if the tip cannot be read it gives `git ls-remote` first, and if the branch is already gone it says so and gives no command. A retry that finds the branch `not-pushed` is recorded as `already-gone`. Authority: `references/finish-contract.md`.

### 2. Begin the batch

```bash
python3 ~/.claude/skills/plan-execute/scripts/run.py begin <plan-dir> --harness codex --sessions s01 [s02 …]
```

This acquires the lock, flips each session to `DOING`, and returns one member per
session. **Every** member is `backend: "codex"` under this harness. Fields:

- `dispatch_cmd` — the exact command to run. Run it **verbatim**. Never edit the
  `-m`, `-c model_reasoning_effort`, `--sandbox` or `-o` flags, and never inline
  the session prompt yourself. The prompt file it reads on stdin (`< …`) already
  carries a short digest of medium-severity-or-worse findings other sessions of
  THIS plan got flagged for — built from every OTHER session's
  `_verify_state/<sid>.findings.ndjson`, newest first, capped at 12 findings, empty
  when the plan has none. You never build or edit this yourself; it rides along
  in the file `run.py` already wrote.
- `last_message_file` — where `-o` lands the session's final message.
- `codex_model` / `codex_effort` — announce these, session named by its `title`
  with the id riding inside: *"Dispatching 'Price-sync spike' (s02) on
  gpt-5.6-terra · reasoning_effort: max"*. Use the same name-first form wherever
  the user reads a session reference — a wall of bare sNN ids is illegible.
- `codex_shell_grant` — how far this session's sandbox was opened, from the plan's
  own `dispatch.codex_shell` declaration (`null` = the default, nothing added).
  **Announce it whenever it is non-null**, and say the `danger-full-access` case
  out loud: that dispatched session runs **unsandboxed**. Do not add, remove or
  "tidy" the `--sandbox` / `-c sandbox_workspace_write.*` flags — `run.py` already
  refused an unsandboxed session no human gates, and editing the command is how
  that refusal gets bypassed. A session whose plan declares nothing and whose work
  needs a writable root outside the repo, network, or a nested `codex exec` will
  FAIL inside the sandbox — that is a plan bug to report, not a flag to add here
  (contract § 4.5).
- `translated_from` / `effort_fidelity` / `translation` — the honesty pair. See
  "Translation receipts" below.
- `fallback_cmd` / `fallback_last_message_file` / `fallback_model` — the
  one-shot degradation target. `null` means the ladder is exhausted.
- `executor_family: "openai"`, `verifier_family: "anthropic"`,
  `verifier_mode: "on_box_human"`.

There is **no** `prompt_text`, `model_arg`, `subagent_type` or `wrapper_prompt`
in a codex member. Those belong to the Claude-side two-layer wrapper, which does
not exist here.

`begin` can also refuse the whole batch rather than dispatch:

- **`fork` pin → BLOCKED.** `dispatch.subagent_type: "fork"` means the session
  needs the orchestrator's live conversation context, which `codex exec` reading
  a prompt file cannot reproduce. Surface it; the operator runs that session from
  Claude Code, or drops the pin. Never re-dispatch it as an ordinary session.
- **Barred session → `action: "checkpoint"`.** A `linchpin` task class, a
  `peer_triggers: [irreversible_change]`, or `dispatch.guards_irreversible` is
  **allowed** to run on Codex — but not without a human saying so. `begin` flips
  it to `AWAITS_REVIEW` and returns a ready-written brief in
  `checkpoint_briefs`. **Nothing in the batch dispatches** while the operator
  decides. Present the brief, end your turn. A second
  `begin --harness codex --sessions sNN` on a session already at
  `AWAITS_REVIEW` dispatches it.
- **Unroutable** (missing prompt file, no SSOT route, restricted tree) → exit 1,
  session `BLOCKED`, plan halted, nothing dispatched. Surface the reasons and
  STOP. It never silently falls back to a Claude model.

`begin` output to act on: `machine_warning` means the machine is overloaded. Tell the owner that line and run one member at a time; it never blocks. A member with `limit_cmd` has a hard time limit (60 min per dispatch; `PLAN_EXECUTE_SESSION_LIMIT_MIN`, `0` = off). The Codex session itself is not told the limit. Start `limit_cmd` as its own `exec_command` session next to the dispatch and poll both. When it exits first, stop the dispatch process, then run the session once more, naming what is on disk. A second limit stop of the same session means it is too big: STOP and put the split to the owner.

### 3. Run each dispatch command in the foreground

**Serial by default** — one `dispatch_cmd` at a time, in the foreground, capturing
stdout+stderr:

```bash
<dispatch_cmd> > <plan-dir>/_codex/<sid>.<stamp>.stderr.txt 2>&1
```

Backgrounding two agents into one shell buffer costs you per-dispatch visibility
and interleaves their output. Plan graphs are rarely wide; `begin` already hands
you the whole batch at once, so parallelism is a shell detail you can adopt later
if a plan's batches are genuinely wide.

### 4. Record the receipt, then apply the closeout

After each attempt, record the receipt before applying the closeout.
Use the actual attempt’s `last_message_file` (the fallback file for a retry).
The adjacent events file supplies usage. Without it, report unavailable usage.
The stream does not attest the served model. Label it `requested`.

```bash
python3 ~/.claude/skills/plan-execute/scripts/run.py record-receipt <plan-dir> --session sNN --agent-id <sNN> --backend codex --transcript <last_message_file>.events.jsonl
python3 ~/.claude/skills/plan-execute/scripts/run.py apply <plan-dir> --session sNN --output-file <last_message_file>
```

**The `-o` file IS the closeout file.** Pass it directly. `apply` extracts the
last `<plan-execute-closeout>` block, validates it (schema + semantic), persists
`_closeouts/<sid>.json` write-ahead, then atomically rewrites the affected
`<article>` blocks in `PLAN.html`.

Classify from `(exit code, file)` — **never** from the model's prose:

| Observation | Classification | Action |
|---|---|---|
| exit 0, file contains a closeout | normal | `apply` it |
| exit ≠ 0, file missing or empty | dispatch failure | `grep -E 'entitlement\|unavailable\|cli_version_rejected\|quota_exhausted'` the captured stderr; re-dispatch **once** on `fallback_cmd` (its own `fallback_last_message_file`), and add `degraded_from` to the closeout you hand to `apply`. `quota_exhausted`, or a null `fallback_cmd`, is **NO-CODEX**: surface and STOP. Never re-run the session on a Claude model to rescue it. |
| exit ≠ 0, file **contains** a closeout | completed, non-zero tail | `apply` it — the session finished and a later shell step failed |
| exit 0, file present, no closeout block | missing closeout | `apply` it **as-is**. It blocks the session and halts; that path is correct. |
| timeout / killed | same as missing closeout | `apply` whatever the file holds |

**Never write, repair, or synthesise a closeout.** This is the rule that keeps
the two harnesses from disagreeing about what a session claimed. Under `--auto`,
if `apply` exits 1 with `"applied": false` and `"retryable_schema_error": true`,
preserve the original receipt and evidence, re-prompt that worker **once** with
the returned `diagnostics` so it returns its actual `<plan-execute-closeout>`
block (never fabricating a closeout or `verify_skill`), write the reply to the
output file, and re-run `apply`. On a 2nd failure — or any `"applied": false`
without `"retryable_schema_error": true` or an explicit `recovery.next` — surface the `reason`, finish applying
any sibling closeouts in the batch so their work isn't lost, then STOP.

Never substitute inline work for a dispatch. A missing output file blocks the
session with `missing_dispatch_receipt`. Preserve the original attempt’s evidence.

### 5–7. Verify, ship, release

Unchanged from the Claude harness — every one of these is pure Python and touches
no Claude Code tool.

- **Verify.** If `apply` reports `verify_pending: true` the session is still
  `DOING`; a self-reported `DONE` does not count. Run
  `verify-begin` → `verify-record` / `verify-run` → `verify-finalize`. On a
  `invoke-skill` directive, invoke that skill here in your own session and record
  the outcome. Contract:
  `~/.claude/skills/plan-execute/references/verify-gates.md`.
  - **Quality-gate re-run (QG-01):** `session-quality-gate.sh` re-runs a failed test file once, alone. A pass alone is named `FLAKY UNDER LOAD` and passes; a failure alone fails; a collection error is never re-run.
  - **Size check (RV-02):** on a review gate's first attempt, `review_size_check.py` prints the surface's changed lines against `LIMIT_LINES`. It only prints while `ENFORCE = False`.
  - **Automatic host-side Council failure diagnosis (`rework._gate_failed`):** runs host-side `stuck_council.run_host_diagnosis()` automatically (max 1/episode; `PLAN_EXECUTE_COUNCIL_AUTO=0` opt-out) on two consecutive matching technical failures or post-consolidation review stagnation before a stagnation halt. Calls `council.py --caller plan-execute --one-shot` with a fresh `--budget-token` and cleared, minimal facts, then records the episode (`record_council_diagnosis`). Preserves the mandated research pass, time limit, escalation, and retry accounting. Never calls from the failing worker, invokes another executor, clears a halt, or bypasses verification; excludes permission, authentication, missing-reviewer/indeterminate, policy, and `BLOCKED`-closeout failures.
  Note `verifier_mode: "on_box_human"` — a review-class gate is verified on-box
  by you or the operator; do **not** start a Claude process to verify it unless
  the operator has explicitly elected one. Deterministic gates (tests, argv) are
  family-neutral and need nothing special.
- **Ship.** If `apply` returns a non-null `post_session`, run the
  `ship-begin` → `ship-record`/`ship-run` → `ship-finalize` sub-loop before
  releasing the lock. Contract:
  `~/.claude/skills/plan-execute/references/shipping-actions.md`.
  Plan-declared shipping is pre-authorized — do not re-ask.
- **Release.** `run.py release <plan-dir>`, then back to step 1.

Precedence after a closeout: **human checkpoint ▸ verify ▸ shipping**.

---

## Checkpoints — how the human gate is honoured here

Honouring a checkpoint inside Codex is exactly: **print the decision brief and
end your turn.** No tool, capability or feature flag is needed — *stopping* is
the mechanism.

1. `plan` returns `action: "checkpoint"` (or `begin` returns one for a barred
   session, already flipped to `AWAITS_REVIEW`).
2. For a `plan` checkpoint, flip it yourself:
   `run.py checkpoint <plan-dir> --session sNN --harness codex`.
3. Present the brief as a **decision, not a toll booth**: one short paragraph of
   background (what just finished, what this session will do — from the
   session's `human_summary`/`deliverable`), then `reason` (why the gate
   exists), then `decision` as a direct question with its `options`, then what
   `--resume` does after they answer. Never reduce it to *"sNN awaits review —
   run `--resume`"*. If the brief is `null` (a legacy manifest), derive the
   background from `human_summary` + `deliverable` + `post_session` and say the
   plan predates decision briefs.
4. **End your turn.** The operator answers in the TUI.
5. Next turn, record the answer and resume. Any reply, including "proceed", is the
   answer: write it verbatim to `<plan-dir>/_decisions/<sid>.md` with your
   file-writing tool (never a shell echo), then:
   ```bash
   python3 ~/.claude/skills/plan-execute/scripts/run.py plan <plan-dir> --harness codex --resume --answer-file <plan-dir>/_decisions/<sid>.md
   ```
   Use `--no-answer` only when the owner explicitly declined to answer. A bare
   `--resume` past this checkpoint refuses. An answer to a halt goes in the same call that
   clears it (`clear-halt --answer-file`) and never satisfies this checkpoint. This covers only the pre-dispatch
   checkpoint on `plan --resume`: `ack-checkpoint`, `ship-begin --resume` and a
   by-name `begin --sessions` record nothing.

**Even in the degenerate case** — someone drives this loop from non-interactive
`codex exec`, where no human can answer — `plan` returns `checkpoint`, nothing
dispatches, and the run stops with the session parked at `AWAITS_REVIEW` for a
human to find. A checkpoint that cannot be answered becomes a stop, never a
silent pass.

### `AWAITS_REVIEW` has two flavors — `--resume` clears only one

- **Pre-dispatch gate** — a `TODO` session gated before it runs (including the
  barred-session gate above). `--resume` dispatches it for the first time.
- **Post-session park** — the session already closed `DONE` and was parked by its
  closeout's `human_checkpoint_reason`. `--resume` must NOT touch it (re-running
  finished work re-trips the same gate, forever). Approve it instead:

```bash
python3 ~/.claude/skills/plan-execute/scripts/run.py ack-checkpoint <plan-dir> --session sNN
```

That flips the session to `DONE`, logs `checkpoint_approved`, and is idempotent.
`plan` tells the flavors apart from the recorded closeout, excludes a
post-session park from the ready set even under `--resume`, and carries
`ack_required: [sNN]` on every action so a pending ack is impossible to miss.

To deliberately re-run a finished session (new facts invalidated its output):

```bash
python3 ~/.claude/skills/plan-execute/scripts/run.py redispatch <plan-dir> \
  --session sNN --reason "what changed"
```

`--reason` is required, dependents are cascaded by default (opt out with
`--allow-stale-dependents`, which records the acceptance), and the prior
closeout/verify/shipping records are archived as `<sid>.rN.<ext>`.

After either command, run `plan` **without** `--resume` to continue. Both commands
— and `begin` — refuse while the plan is halted (`begin --resume` overrides,
exactly as `plan --resume` does). This behaviour is identical in both harnesses.

To change the plan's SHAPE mid-run — never by hand-editing `PLAN.html` or
`manifest.json`, which provably corrupts the page:

```bash
run.py add-session    <plan-dir> --id s21 --title "…" \
  --new-item 'ext-07|extraction|Backfill' --depends-on s20 --model Opus --reasoning high \
  --gates llm-review-high --blocking-rule "(1) …"   # the reviewer reads only this field
run.py amend-session  <plan-dir> --session s21 --depends-on s19 --prompt "…"
run.py retire-session <plan-dir> --session s21 --reason "…" [--cascade|--drop-dependency]
```

All three re-render through plan-builder's own renderer (never a second
assembler), write every surface in ONE journalled transaction that any later
command replays if it was interrupted, and append a line to `_changelog.ndjson`
**and one dated row to the rendered "Plan changes" section of `PLAN.html`**
(`redispatch` and a REPLAN resolution write there too). `amend-session` is
TODO-only. `retire-session` refuses while live dependents exist — `WONTFIX`
counts as done to the dispatcher, so they would otherwise run without their
input. Identical in both harnesses.

### Project verification and blocked work

Follow the project check in the dispatch prompt. For `verify_skill` results,
waivers and legacy runs see `~/.claude/skills/plan-execute/references/gates-and-lifecycle.md`.
When the stuck protocol ends in `BLOCKED`, preserve the complete `decision_brief`
(including `owner_call` on schema 9). Present the recommendation and the evidence.

### The REPLAN gate

On a plan stamped `plan_schema_version >= 3`, a closeout may carry
`plan_impact: {"invalidates": ["s07","s08"], "reason": "…"}`. Ids are validated
against the manifest — an unknown id is a closeout **semantic error** (BLOCKED +
halt), never a silent drop. The session keeps its own result; the PLAN halts with
`halt.kind == "replan"` and `plan` returns `action: "replan"` plus a brief with
exactly three options and an empty `recommendation` slot for you to fill.

Apply the operator's pick with `amend-session` / `retire-session` / `redispatch`
— those pass through a replan halt, because they are its cure — then record it:

```bash
run.py resolve-replan <plan-dir> --session sNN --decision amend|retire|proceed --reason "…"
```

`amend` and `retire` are refused until the change log shows the amendment
actually landed. Precedence: a closeout carrying BOTH `human_checkpoint_reason`
and `plan_impact` parks on the human checkpoint first; `ack-checkpoint` raises the
REPLAN afterwards. Plans below schema v3 ignore the field entirely. Identical in
both harnesses.

### Worktree-isolated parallel groups — both harnesses

A group whose members declare `dispatch.isolation: "worktree"` is managed by
the orchestrator for either harness. `begin` creates or reuses one
`git worktree` per member and returns `worktree`, `worktree_branch`, and
`isolation` in the dispatch payload.

For a Codex member, run the returned `dispatch_cmd` **exactly as emitted**. It
already starts with `cd <member-worktree> &&`; its effective prompt and
`--output-last-message` receipt are inside the ignored
`<member-worktree>/.plan-worktrees/codex/` directory, so the
`--sandbox workspace-write` root matches the checkout. Do not substitute a
shared-tree `codex exec`, move the receipt, or write a closeout by hand. Apply
the receipt path emitted in the member payload.

The integration session is intentionally different: it has no member
worktree. After all producer members are DONE, `begin` merges their branches
producer-first and dispatches integration from the shared checkout. A failed
preparation, merge, or containment check blocks before dispatch; never bypass
that refusal by removing the isolation declaration in flight.

`worktree-status` and `worktree-cleanup` are pure filesystem/git reads — they
work from either harness for **inspecting or cleaning up**
worktrees a run of the same plan directory left behind:

```bash
python3 ~/.claude/skills/plan-execute/scripts/run.py worktree-status <plan-dir> --group <g>
python3 ~/.claude/skills/plan-execute/scripts/run.py worktree-cleanup <plan-dir> --group <g>
```

Full rules: `~/.claude/skills/plan-execute/references/parallel-group-contract.md`
(contract v2, amended) — read it before touching any plan that declares
`parallel_group`, isolated or not.

---

## Translation receipts

Read `translation` from each member. Report any dropped agent type, model
translation, effort clamp, flat mapping or increase by class or escalation.
Distinguish the requested profile from verified usage. See `dual-harness-contract.md`
for the meaning of `effort_fidelity` and the calibration waiver.

## Route at dispatch — the openai lane (plan schema v8)

The rules live in `~/.claude/skills/plan-execute/references/route-at-dispatch-contract.md`; where this text disagrees, the contract wins. A plan below schema 8 dispatches as before.

- `--harness codex` makes the active provider `openai`. `begin` resolves an unpinned v8 session from the routing file for `openai`, freezes that class default for the escalation generation, and prints the pick in its receipt. The receipt's `effort_mechanism` is `codex_cli` here: effort rides `-c model_reasoning_effort=`.
- An authored `model`/`reasoning` pair on v8 is an override: set both or neither, with `why_model`, recorded `pinned_override`. It skips the floor check when it names a model on another provider. A required `task_class` adds no Codex eligibility.
- A path in `verify.locked` is hashed at `begin`; `verify-begin` re-hashes it and the protected test-configuration set before any gate. A change fails the attempt as `LOCKED_CHECK_EDITED`.
- Each attempt records usage: the standard `codex_cmd` runs `codex exec --json` with stdout redirected to `<last_message_file>.events.jsonl` (the `-o` file is still the only source of the message; probed on codex-cli 0.158.0), so pass that file: `--transcript <last_message_file>.events.jsonl`, or skip the call and usage lands `unavailable` with `model_ran_source` `requested`. The parser sums `turn.completed` events. A codex attempt has no served model id, so its cost stays `null`. Cost per dispatch path: `claude -p` records the reported cost; an Agent-tool or Workflow dispatch now records a real cost (`cost_source` `model_prices`), because `model-routing.yaml` v31 carries `cache_write_5m` / `cache_write_1h` rates and cache-creation tokens bill at the 5m rate, or at the 1h rate for the share the transcript splits out as `ephemeral_1h_input_tokens`; a codex attempt records token usage from its `--json` log but `cost_usd` stays null (the stream names no served model and `model_prices` has no GPT rows).
- Off switch and rollback: `begin --no-route-at-dispatch`, or `PLAN_EXECUTE_ROUTE_AT_DISPATCH=0`. An unpinned v8 session is then refused. A v8 plan must not run under `~/.claude-glm` until that copy has `SUPPORTED_MAX_SCHEMA` of 8 or more.

---

## Crash recovery

Everything is filesystem state and survives you dying: the `.lock` pidfile,
`_closeouts/<sid>.json` write-ahead, `run.ndjson`, `_verify_state/`,
`_shipping_state/`.

- **`DOING` with no `_closeouts/<sid>.json`** — the dispatch never returned.
  Read `run.ndjson` for the most recent `codex_dispatch` event for that session;
  it carries `last_message_file`, `fallback_last_message_file`, `codex_model`,
  `codex_effort` and `dispatch_cmd`. If either file exists and holds a closeout,
  `apply` it. If not, re-dispatch with `begin --harness codex --sessions sNN`.
  Do NOT delete `_codex/` while sessions are in flight — those files are also
  the dispatch receipts `apply` checks, and without them a real closeout can no
  longer be applied.
- **`_closeouts/<sid>.json` with `replayed: false`** — the closeout was captured
  but the HTML edit died mid-way. `apply` is safe to re-run and completes it.
- **`DOING` + replayed closeout + a `_verify_state/<sid>.json` not `passed`** —
  an interrupted verify. `verify-begin … --resume`.
- **`_shipping_state/<sid>.json` with a `failed` step** — fix the cause,
  `clear-halt`, re-run; finished steps are skipped.

The last-message files live in `<plan-dir>/_codex/` precisely so this recovery
works: on the Claude side a wrapper relayed the content into a transcript, but
here you hold only the path, in your context. `run.ndjson` is the durable copy.

---

## Autonomous mode (default-ON) — 5-rail Auto-Decision Contract

Identical across Claude and Codex harnesses. Canonical contract:
`~/.claude/skills/plan-execute/references/auto-safety-contract.md` and
`~/.claude/skills/plan-execute/references/autonomous-mode.md`.

- **Default-ON execution autonomy & flags (on `plan`, `begin`, `apply`, `verify-*`, `land`, `land-resume`):** 5-rail execution autonomy is **default-ON** (`--interactive` / `--no-auto` opts out; durably logged via `auto_mode_source` in `run_state.json`). External publication (branch `git push`, `gh pr create`, PR auto-merge, and local publish) requires explicit `--auto`, plan-declared push/PR shipping, or bound `run.py land-ack` (logged via `publish_authorized_by` in `$GIT_COMMON_DIR/plan-state/<slug>/land.json` and strictly post-publish `land_published` in `run.ndjson`). Other flags: `--no-auto-land` (disables auto-land; persists across `--resume`), `--auto-max-rework <0..5>` (default `4`, ceiling `5`; after a halt applies to the stopped session only), `--auto-session-budget-min <min>` (default `45`, notice only), `--auto-plan-budget-min <min>` (default `max(600, 90 * total_sessions)`).
- **Option-1 tactical authority inside 5 fail-closed rails:** under `--auto`, execute Option 1 autonomously for in-branch tactical decisions unless one of the 5 rails blocks: (1) `irreversible_external`, (2) `security_egress_waiver` (tamper-proof main-checkout path screening), (3) `auth_credentials`, (4) `human_only_or_scope_cut` (explicit OR: `requires_human_checkpoint` OR `guards_irreversible`/`irreversible` OR core spec scope cut), (5) `circuit_breaker`. Every autonomous decision is logged atomically to `<plan-dir>/_decisions/<sid>.auto-<n>.md` and `run.ndjson`.
- **Balanced circuit-breaker (replaces 2-round cost cards inside budget):** `auto_max_rework=2` default (explicit `--auto-max-rework` up to `5`, only for a fault that loses or exposes data, or that lets a failed test count as passed), whole-design consolidation before the last allowed repair, per-gate stagnation halt (2 rounds without verified progress + post-ladder `A->B->A` canonical signature flapping) unless Rail 5 accept-open applies (after consolidation, MEDIUM/LOW open findings on an LLM review gate, or non-security HIGH findings on a dissenting `cross-family-review-*` gate when the sibling `llm-review-*` gate passed cleanly; `breaker_accept_open` eligibility: gate status `accepted`, one follow-up keyed `<plan-slug>-<path hash>:accepted-open`), active wall clocks in `_auto_clock.json` (`45` min session = `session_clock_notice` only; `max(600, 90 * total_sessions)` min plan ceiling halts), one `auto_halt` event in `run.ndjson` per `--auto` halt, `/plan-harden` auto by default (`--interactive` restores the cards), and a clean checkout after merge, and scaled shared action budget (`8`/session, `max(25, 4 * total_sessions)` plan-wide).
- **OR-03 default-on under `--auto`:** allowlisted non-irreversible `session_review_ack` post-session checkpoints default to `notify-and-continue` under `--auto` (explicit `checkpoint_policy: "block"`, `requires_human_checkpoint`, and `guards_irreversible`/`irreversible` stay absolute blocks).
- **Blocker `auto-triage` & independent-branch DAG continuation:** telemetry-checked `auto-triage` (`triage_depth <= 1`, plan cap `3`) recovers eligible blocked sessions via `run.py requeue-blocked-for-triage <dir> --session sNN --mode amend-session|add-session ...`; unrelated DAG branches continue dispatching while dependents of a terminally blocked branch stay held.

---

## Learning capture & focused review handoff

On plan `complete` and any terminal halt (`blocked`/`halted`), `run.py plan --harness codex` attaches `improve_handoff` via `scripts/improve_focus.py` (once per incident, `Current conversation only` scope, zero prompts, halts stay in force, never enters durable writers; `PLAN_EXECUTE_IMPROVE_MODE=manual` bypasses auto). Run ONE separate orchestrator learning-capture pass on original plan inputs only: `~/.claude/skills/plan-execute/references/learning-capture.md`. Zero qualifying learnings ⇒ write nothing.

---

## Status semantics

| Status | Meaning |
|---|---|
| `TODO` | Not yet dispatched |
| `DOING` | Dispatch in flight, OR verify gates running |
| `DONE` | Fully complete |
| `PARTIAL` | Some items done; needs another dispatch |
| `AWAITS_REVIEW` | Human checkpoint — halts the loop |
| `BLOCKED` | Holds this branch. Follow `recovery.next`. |
| `DEFERRED` / `WONTFIX` | Terminal, skipped by the loop |

---

## References (shared with the Claude harness — read, do not copy)

- `~/.claude/skills/plan-execute/references/dual-harness-contract.md` — the settled contract this file implements. Authoritative.
- `~/.claude/skills/plan-execute/references/auto-safety-contract.md` — 5-rail fail-closed safety contract, circuit-breaker precedence, and `_decisions/<sid>.auto-<n>.md` audit trail for `--auto`.
- `~/.claude/skills/plan-execute/references/autonomous-mode.md` — `--auto` tactical authority, default two-lane auto-land, `auto-triage`, and endurance rules.
- `~/.claude/skills/plan-execute/references/parallel-group-contract.md` — worktree-isolated parallel groups (contract v2, amended); its harness-neutral M3 rules are normative.
- `~/.claude/skills/plan-execute/references/closeout-contract.md` — the closeout JSON shape.
- `~/.claude/skills/plan-execute/references/verify-gates.md` — the verify sub-loop and gate contract.
- `~/.claude/skills/plan-execute/references/shipping-actions.md` — the `post_session` sub-loop.
- `~/.claude/skills/plan-execute/references/failure-modes.md` — every failure state and its recovery.
- `~/.claude/skills/plan-execute/references/learning-capture.md` — the end-of-run memory pass.
