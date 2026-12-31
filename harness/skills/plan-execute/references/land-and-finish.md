# Plan Execute — Land, Finish, Acceptance Review & Isolation

Deep procedures for closing a plan: `land`, `land-repair`, `finish`, closing `acceptance_review: true` reporting, worktree-isolated parallel groups, and plan-level git isolation (including the deploy seam).

## Contents

- [Closing acceptance review (`complete`)](#closing-acceptance-review-complete)
- [The `land` protocol](#the-land-protocol)
- [Two-lane land (default, contract §19)](#two-lane-land-default-contract-19)
- [`land-repair` and non-repairable parks](#land-repair-and-non-repairable-parks)
- [Long gates (>540 s timeout)](#long-gates-540-s-timeout)
- [The `finish` protocol](#the-finish-protocol)
- [The next plan](#the-next-plan)
- [Worktree-isolated parallel groups](#worktree-isolated-parallel-groups)
- [Plan-level git isolation and the deploy seam](#example-isolation-plan-and-the-deploy-seam)

---

## Closing acceptance review (`complete`)

A `complete` carrying `scope: session` answers only for the one named session while others are still open; once every session is terminal, `plan --session sNN` returns the whole-plan `land`/`finish`/`complete` action.

When any session's manifest entry carries `acceptance_review: true`:
1. Read its `_closeouts/<sid>.json` plus the evidence artifact it names, and lead your report with ITS verdict rather than a bare "plan complete".
2. Report each criterion's verdict (`ACHIEVED`, `GAP`, or `NEVER CHECKED`, with the evidence cited) and the path to its one-page report.
3. When the plan has a `spec_ref`, check the write-back itself: `SPEC.md` `## Results` must hold at least one line for each covered requirement id (the section only grows; the newest line decides, contract §8). If any line is missing, report it and do **not** report the plan as validated.
4. If the acceptance-review session ended `DEFERRED`/`WONTFIX`/`BLOCKED`, report the plan as complete but **not validated**.
5. When no session carries the marker, report completion as before and note that no plan-level acceptance review was authored (`../../plan-builder/references/schemas.md` § "Closing acceptance review").

### The `acceptance-closeout` gate (opt-in)

Without it, plan-execute checks only that the report file exists, so a review can close `DONE` over a failing criterion. A plan opts in by adding `"acceptance-closeout"` to its acceptance session's `verify.gates`: no registry entry, no flags. Do not add an `llm-review-*` gate to that session (`../../plan-builder/references/schemas.md` § "Closing acceptance review").

**Merge anyway (failed review).** A parked land whose output has `accept_with` holds a red review. The same answer is taken while a repair session is announced and has not started. When the owner chooses to merge with it, run `land-verify --decision verified-on-box --note "<their words>"`, then `land` again: the gates behind the review run, and a `pr-ready` answer is merged with `merge_when_green.py <pr-url>`. It never covers a red test.

**Owner waiver (land only).** When the owner accepts a gap (under `--auto`, a result that is only better than its goal needs no card: [rule](autonomous-mode.md#do-not-ask-when-the-pick-is-obvious-owner-2026-12-25)), put their words in a file and run `run.py land-waive <plan-dir> --criterion <N> --words-file <F>`, then `land` again. It records the words verbatim in `_evidence/acceptance-waivers.json`, which the land commits with the report, and keeps a second copy beside `land.json` under `.git`. The gate counts a waiver only when both copies agree, because every session can write in `_evidence/`; it is refused while a session runs. At land that criterion may be non-`ACHIEVED` and the closeout `PARTIAL`; the output says "pass by waiver". Every other rule holds, `BLOCKED` still fails, and a changed verdict word needs a new waiver. When no open gap is left, `land-waive` also marks the acceptance session `DONE` (`session_closed: true`), so nothing dispatches it again after the merge.

**Order.** At land this gate runs first and alone: when it fails, the land parks before any model review is asked. In the PR lane the reviews (`llm-review-*`, `cross-family-review-*`, a skill named `*review`) run next, before every other gate, and a failed one ends the round: its repair changes the tree, so a test result on the old one is void.

**Report format.** The report is `_evidence/acceptance-review.md` in the outer plan folder; the gate ignores the worktree's `_plans/` snapshot at session verify. It must END with a final block, with nothing after it:

```text
CLOSEOUT: DONE
C1: ACHIEVED — evidence: <text>
C2: INSUFFICIENT DATA (n=3)
```

- One `CLOSEOUT: DONE|PARTIAL|BLOCKED` line and one `C<n>:` line per criterion, in either order: exactly the prompt's criterion numbers, each once. Blank lines are allowed. Do not put the block in a code fence.
- Accepted words: `ACHIEVED`, `GAP`, `NOT ACHIEVED`, `NEVER CHECKED`, `INSUFFICIENT DATA`, `INSUFFICIENT DATA (n=<count>)`. The only suffix is ` — evidence: <text>` (or ` - evidence: <text>`). A leading list bullet, bold and backticks are ignored. Any other line that starts with `C<n>` or `CLOSEOUT` inside the block fails.
- `C<n>` lines earlier in the report, above other text, are ignored.
- Under `DONE`, every criterion must be `ACHIEVED`. An after-landing criterion may also be `NEVER CHECKED` or `INSUFFICIENT DATA`. A criterion is after-landing only when its text STARTS with `after-landing` or `after landing`, after its number and any emphasis. A later mention does not count.

**Criteria list in the session prompt.** The gate reads the section under an `Acceptance criteria` heading (a bare `Criteria:` line is not found).

- Number the criteria `1.`, `2.`, `3.` in order.
- The section ends only at a standard plan heading (`## Verification gates`, `## Implementation notes`, `## If you hit`, `## If you fail`, `## Post-session actions`, `## Closeout`) or at end of file.
- Inside it, a top-level bullet must start with `[HARDENED`. Other numbering or label styles (`1)`, `a.`, `AC-1`) fail.
- A criterion written as plain prose is not seen, so it is never checked.

**At session verify** the gate reads the closeout result, the report and the prompt. A `PARTIAL` or `BLOCKED` closeout passes unchecked.

**At land** the gate runs again and checks the acceptance session. It reads only the copies that record-plan committed into the candidate under `_plans/<plan-dir name>/`: `manifest.json`, the report and `sessions/<sid>.prompt.md`. It reads no closeout (closeouts are never committed), and its `inputs` line names the sha256 of the report and the prompt. The report must say `CLOSEOUT: DONE` and pass the same verdict rules. `CLOSEOUT: PARTIAL`, `CLOSEOUT: BLOCKED`, a missing line or a missing recorded file fails and names the acceptance session. Zero or several `acceptance_review` sessions also fail.

A retired (`WONTFIX`) acceptance session therefore fails at land unless a passing report is recorded. The owner remedy is one of two: complete a new review in that same session (`run.py redispatch <plan-dir> --session <sid> --reason ...`), or decide to remove the gate and record the reason.

**Limits.** The gate reads lines; it cannot prove the commands behind a verdict ran. At land it trusts the report's own `CLOSEOUT` line and cannot compare it with the closeout file.

## The `land` protocol

Every session is terminal and the plan runs on its own branch (schema v7+ or `begin --isolate`). Authority: `plan-isolation-contract.md` §4/§5 (carry-over/reservation/push-on-ack/lease renewal: §17; two-phase land: §18).

**Forbidden git commands:** nothing in this loop may run `git branch -f`, `git fetch --update-head-ok`, or `git update-ref refs/heads/<default>` (they corrupt the operator's checkout).

Run `PYBP land <dir>`. It merges the default branch into the plan branch, merges the plan into a detached land worktree, commits the plan record, and re-runs the plan's union of verify gates on the exact tree about to be pushed.

Under plan-level isolation, a session with no `post_session` git step needs no hand commit: when it becomes `DONE` (`apply`, `verify-finalize`, `ack-checkpoint`) the files its items declare in `touches` are committed on the plan branch, after every other `DOING` session has finished. Read `plan_commit` in that output: `failed` (a hook refused) and `left_uncommitted` files are yours to commit or discard before `land`, which still parks `plan-worktree-dirty` on them.

### Outcomes

- **`land-awaits-review`** — the last human gate before pushing to the default branch. Present `brief` verbatim (also in `LAND_NOTICE.txt`). The operator approves with:
  ```bash
  PYBP land-ack <dir> --note '<why>'
  ```
  `land-ack` checks the approved result still holds and pushes it in the same call:
  - `landed` — pushed and cleaned up (tears down plan worktree + local/remote branch). Run `PYBP plan <dir>` next → returns `finish`.
  - `land-awaits-review` with `moved` — anything other than runtime output (harvests) moved on main; ack is kept on record.
  - `land-locked` — another plan holds the lease; ack stays recorded; re-run `land`.
  - `land-running` — another process of this plan is running land; nothing recorded; re-run once it ends.
- **`land-reserved` and `land-locked`** — **NOT a STOP** (even under `--auto`). Another plan holds the repo lease or waits on its owner (`land-reserved` carries `reserved_by`, `reason`, `expires_at`, `retry_after_seconds`). Wait with `Monitor` (an `until` loop printing a line each pass, never `sleep N` then a check) until `expires_at` or the reservation file is gone, then re-run `land`, at most 3 times; after the 3rd, surface the brief and STOP.
- **`invoke-skill`** (skill-kind re-gate) — run that skill, judge its output, and record with `PYBP land-record <dir> --gate <id> --status passed|failed`, which continues the land in the same call (re-run `land` only if the answer says so).
  - Before invoking a review skill, write its brief by the **land review stop rules** (`verify-gates.md` § "Land review stop rules"): agreed `Blocking rule:` line, delta-only scope after a passed round, simplify-or-patch decision card after 2 failed rounds on one mechanism.
  - If `stale_cwd_pids` is non-empty (processes holding a deleted land worktree — Codex fails with "failed to load configuration"), stop only the ones your own earlier review started, never another session's, then invoke.
- **`kind: gate-on-box-verification`** — policy refusal (Codex-built plan, no Claude-verifier opt-in). Surface the brief and STOP; only a human answers with `PYBP land-verify <dir> --decision verified-on-box|blocked --note '<why>'` (continues the land in the same call). Never re-run `land` hoping it clears.
- **`kind: pr-merged-unexpected` with local gates red** — the PR merged on green CI but a local gate run on that same head failed (for example a load flake). Check `main` yourself, then the owner answers with `PYBP land-verify <dir> --decision verified-on-box --note '<what you checked>'` (the note is required); the land then closes. Here, only gates red on the merged head qualify.
- **`kind: pr-merged-unexpected` after a merge by hand** (no local gate run finished on the head, or commits came after the last checked one) — the same command, `land-verify <dir> --decision verified-on-box --note '<what you checked>'`. It needs every GitHub check on the merged head green; then the land closes.
- **`kind: land-environment`** — comes before any gate in a repo with `requirements-ci.txt`: `python3` on PATH is not a venv with pytest. Run the two commands its brief names.
- **Any other `land-parked`** (exit 1) — conflict, red/undecided gate, rejected push. Surface the brief and STOP; nothing was pushed or cleaned up.

## Two-lane land (default, contract §19)

Two-lane land is the default (owner decision; opt out to the legacy local path with `PLAN_EXECUTE_TWO_LANE=0` or `--legacy-land`; `PLAN_EXECUTE_TWO_LANE=1` and `--two-lane` remain accepted). Under `--auto`, **two-lane auto-land is ON by default** unless `--no-auto-land` (or `--no-auto`) is passed. `--no-auto-land` persists across `--resume` and is honored identically by `run.py land`, `run.py land-resume`, and standalone `land.py` parity.

The PR Lane opens a GitHub pull request and `scripts/merge_when_green.py` merges it; it runs when a `pull_request` workflow runs for the diff. Otherwise the Local Lane merges locally, gates the merged tree, then publishes. A land that started two-lane (`land.json` holds `lane`) continues two-lane on `land-resume` without the switch. A land that started on the old path stays there.

When `/plan-execute --auto` is active (and `--no-auto-land` is not set), pass `--auto` to `land` and `land-resume`: the PR Lane merges once every gate and required CI check is green, and the Local Lane publishes. Auto-land enforces:
- **Zero-exception provably-additive test-diff guard** (`scripts/auto_land_test_guard.py`) — refuses deleted/weakened tests or test-config tampering. A new test file may compute its defaults and its cases when the case list is provably not empty and carries no marks, and `docs/spec/` holds no tests. The first test setup of a repository still needs a person. `land-awaits-review` runs this check before the question: when its brief says `land-ack` refuses the merge, give the owner that reason and use the printed manual command after a yes.
- **Strict required-CI-check / unverified-success guard** (`scripts/auto_land_guards.py`) — refuses to merge without verified green required checks and enforces active plan wall-clock + 5-rail safety checks.
- **Bounded self-repair & transient retry** (`scripts/auto_land.py`) — up to 2 transient retries and up to 3 land-review self-repair rounds inside the 5 rails before parking.

Three outcomes exit 0: `landed`, `pr-ready` and `pr-queued`. `pr-ready` means no `--auto`, `--no-auto-land`, or a human checkpoint / on-box review holds the merge: report the pull request URL and STOP. A person merges it, or `PYBP land-resume <dir> --auto` does. When the message says that `--auto` refuses the merge (for example the test-diff guard), `land-resume` parks again: after the owner's yes, merge the pull request with the repo's own merge route, then run `PYBP finish <dir>`. `pr-queued` means the helper asked for a merge that GitHub has not done yet: report it and STOP. A merge queue parks `pr-not-merged` instead, since a queue merges onto a base no gate ran on: a person takes it out of the queue or accepts it. `plan` then answers `pr-ready` or `pr-queued` as well, never `land` again, so do not loop. Once the pull request is merged, run `PYBP finish <dir>`. On a two-lane land it only reconciles the merged pull request and reports `landed_sha`; while the pull request is unmerged it parks `not-landed`.

### Review carry and the publish slot (contract §19.10)

A **land lane** is where a land publishes: the PR land lane or the local land lane.

- **Review carry.** `PLAN_EXECUTE_PR_REVIEW_CARRY=on|shadow|off` (default `on`). When the default branch moves only in paths disjoint from the plan's, allowlisted LLM review passes carry over. Test gates and PR CI never carry. A force-reset path (workflows, hooks, rules, review and land code, dependency and config files) reruns every review. A land parks `base-moved` when uncarried restarts exceed 2 or total restarts exceed 5.
- **Publish slot.** `PLAN_EXECUTE_PUBLISH_QUEUE=1|0` (default `1`). After its checks pass, each publish takes a FIFO ticket (240 s, hard cap 300 s). `merge_when_green.py` and the local land lane push both join. The order is: `land_hold` clear, slot, harvest hold mutex (never under `repo_lock`), re-check, renew, merge.
- **Helper flags.** `merge_when_green.py --publish-plan <label>` names the ticket. `--publish-ticket <id>` is for a caller that already holds the head ticket.
- **Waiting.** A waiter bound to a base that moved leaves with `base commit moved`. A refused merge with "Base branch was modified" is also a `base-moved` restart.
- **Limits.** The slot stops merge collisions and harvest pushes inside a publish window. It does not cut base-moved CI restarts; the review carry cuts wasted reviews. One machine only: other hosts and the GitHub UI bypass it.
- **Rollback and view.** `PLAN_EXECUTE_PUBLISH_QUEUE=0` for one process; the file `<LAND_HOLD_DIR>/publish-queue.off` (default `~/.gearbox-state/land-holds`) for the machine; `python3 ~/.claude/scripts/_merge_publish_window.py --status <owner/repo>` to look.

## `land-repair` and non-repairable parks

Before issuing `land-repair`, `land` re-runs each red gate once, whole, on the same tree; a gate that passes on re-run is flaky and gets no repair.

**`land-repair`** (exit 1): every red gate is an `at_land` argv gate and passes on the base — this plan broke it. At most 3 rounds (`finish-contract.md`, "The `land-repair` directive"). Do 4 steps in order:
1. Run `PYBP add-session <dir>` from `add_session` (`--id`, `--title`, `--task-class`, `--gates` comma-joined, `--prompt`, optional `--infographic-group`, and each `new_items` entry as `--new-item '<json>'`) — OR if the directive carries `amend_session` (replaced an unstarted round), run `PYBP amend-session <dir> --session <sid> --prompt <prompt>` instead. If this fails, surface the error and STOP.
2. Fast-forward the plan branch by running `start.command`. If this fails, STOP before dispatch and surface `start.command` (`plan`/`begin` refuse with `blocked`, `reason: repair-start-pending` until the plan tree holds the candidate; if the refusal says the candidate no longer exists, run `PYBP land <dir>` for a new directive; if it says `REPAIR NOT NEEDED`, run the `retire-session` command it names).
3. Dispatch the new session like any other (`plan`, then `begin`).
4. Once terminal, re-run `PYBP land <dir>`.

### Non-repairable parks (surface brief and STOP)

`skill-gate-failed` — `adversarial-review` was recorded as failed (`land-record --status failed`), so the land parks at once without running later `argv` gates or fetching upstream. Fix the findings named in the brief's `result_file` on the plan branch, commit, and run `PYBP land <dir>` (the new commit produces a new gate key and triggers a fresh review; from round 2 onward, directives and park briefs open with `Land round N, M min since round 1.`).

- `gate-flaky` — red gate passed on re-run, or a held check is unresolved (fix/quarantine the named test if in a plan-changed file, or re-run `land`; a gate naming no test/file holds until the plan changes anything, or for a review gate until `_verify_state/land*.accepted.json` changes).
- `gate-inherited` — red on the base with the same failures.
- `gate-base-differs` — red on the base with different failures (compare both excerpts in the brief, fix the right side, re-run `land`).
- `repair-gate-unresolvable` — pull the registry into the root named in the brief, then re-run `land`.
- `repair-session-invalid`, `repair-exhausted` (3 rounds ran), `repair-same-failures`.
- `repair-not-needed` — green, but repair session is still `TODO` (run the `retire-session` command in the brief, then `land`).
- `repair-in-progress` — green, but repair session is still open (wait for it, then `land`).

## Long gates (>540 s timeout)

Whenever any resolved gate's `timeout` exceeds 540 s — or for `PYBP finish <dir>` (its CI wait can run 540 s) — run `verify-run`, `land`, `land-ack`, `land-record`, `land-verify`, or `finish` with `run_in_background: true` and wait on it with `Monitor` until it exits (in Code Mode's async REPL, omit `run_in_background: true` and `await` the Bash call instead). Never run it in the foreground under the Bash tool's 600 s cap.

## The `finish` protocol

Authority: `finish-contract.md`. Every plan ends here before `complete`.

Run `PYBP finish <dir>` with `run_in_background: true` and wait with `Monitor` (add `--no-wait` to check CI once instead of waiting up to 540 s; in Code Mode's async REPL, omit `run_in_background: true` and `await` the Bash call instead). `finish` saves `steps_done_at` once its git steps (record, leftovers, checkout) finish; a later `finish` with `steps_done_at` and no `finished_at` skips them and goes straight to CI.

- **`finish-parked`** (exit 1) — show `brief` verbatim and STOP:
  - Preflight, record push, `record-special-file` (remove the FIFO/socket/device file from the plan folder), or busy lease before git steps: nothing past the park was done.
  - `ci-save-busy` (top-level `park_reason`): git steps ran, only saving the CI result hit a busy lease. Once the named lease holder finishes, run `PYBP finish <dir> --no-wait`.
  - `finish-running` (top-level `park_reason`): another finish run of this plan holds its lock (read/wrote/pushed nothing). Wait for it to end, then run `PYBP finish <dir> --no-wait`.
- **`finish-superseded`** (exit 0) — another finish run or CI poll wrote state first; do NOT report this run's CI verdict. Follow the note's three cases:
  - Has `finished_at`: run `PYBP finish <dir> --no-wait` once to read the saved result.
  - Has `steps_done_at` and no `finished_at`: another run is polling CI; wait for it, or if dead re-run `PYBP finish <dir>`.
  - Has neither (plan was reopened): run `PYBP plan <dir>` and follow it.
- **`finished`** — report in plain words: record (committed/pushed), leftovers (unpushed commits, plan worktree/branch), checkout (fast-forwarded, or blocked + command), and CI verdict (`pending` + `PYBP finish <dir> --no-wait`, `unknown` + reason, `descendant`, `inherited`). If `finish_mode` is `report-only`, say nothing was pushed and give `PYBP finish <dir> --apply`. Then run `PYBP plan <dir>` → returns `complete`.

When `_plans_index.md` carries other plans' uncommitted rows and incoming commits add only rows the local file already holds in order, checkout saves a sha256-verified copy under `<git-dir>/finish-quarantine/<slug>/<attempt>/` with a JSON sidecar, fast-forwards, writes the local bytes back, and verifies bytes and mode (printing `kept your edits to _plans_index.md`, or reporting `kept_failed` with the quarantine path and restore command if another writer changed the file after the merge). Quarantine folders under `<git-dir>/finish-quarantine/` are kept for the owner to delete; no tool sweeps them.

## The next plan

A plan built from a line of a `SPEC.md` (it has a `spec_ref`) returns `complete` with `next_plan` (`scripts/next_plan.py`, read-only). The owner says one "go" per plan; you do the rest. Without `next_plan` in the output, skip this section. With `next_plan.error`, report it and stop.

**Show this, in this order:**

1. What this plan left open: each id in `gap` and `never_checked` with the reason from its `## Results` line in `SPEC.md`, and each id in `result_not_written` (the closing review wrote no line for it). If `status_in_spec` is not `done`, say that the closing review did not write it, and set it in the next plan's first commit.
2. `next.title` in plain words, what the owner gets from it (read its `covers` requirements in `SPEC.md`), and each line of `owner_first`: only the owner can do those. Name `earlier_open` plans that the list still holds before it.
3. One card with one pick: go, go with a change, or stop here. When the next plan builds on a `gap` id, the pick is to close that gap first. When it builds on a `never_checked` id, say so in the card, and put that check first in the next plan.

`next` is null: every later plan is done. Say so, name any `earlier_open` plan, and stop.

**The go is always the owner's, also under `--auto`:** `--auto` covers the plan it was given for, not the next one. Never start the next plan, and never write the owner's go for them.

**On go:**

1. Bring the finished work to where the next plan starts.
   - `main_behind` is set (a repo with no remote, and the plan ran in a second work folder): the work is on `has_the_plan` and not on `branch`. Run `argv`. When git refuses because the two branches differ, merge `branch` into `has_the_plan` in the folder of this session, run the plan's gates there, then run `argv` again. Never force it.
   - `main_behind` is null: with a remote, fast-forward the primary checkout from it. Without one, there is nothing to do.
2. Start `next_plan.command` in a fresh session. The prompt holds the command, the owner's go in their words, every id that this plan left open with its reason, and this: "after /plan-harden, run /plan-execute on the folder with --auto".
   - In Orca: `orca worktree create --name <repo>-<plan> --no-parent --base-branch <default branch> --agent claude --prompt '<prompt>'`. Read the new terminal once to see that the session works, then tell the owner its name.
   - Without Orca: give the owner the prompt as one block to paste into a new session.

## Worktree-isolated parallel groups

Authority: `parallel-group-contract.md` (v2, amended; wins on disagreement). This is members of ONE group sharing ONE plan branch (distinct from plan-level isolation below).

- **`begin <members>`** pins ONE base ref for the group, creates one worktree per member at `<repo>/.plan-worktrees/<group>/<sid>` on branch `plan/<group>/<sid>` (serially staggered, explicit start-point, `git merge-base` verified).
- **Members never commit;** `apply` commits each member's worktree onto its own branch serially as each closeout is accepted (avoids concurrent `.git/index.lock` races).
- **Per-member verify gates** run inside that member's worktree (`verify.gate_cwd`).
- **NEVER pass the Agent/Task tool's own `isolation: "worktree"` parameter** — barred by name (S02 measured it silently destroying agent output).
- **`begin <integration-session>`** checks all members are `DONE` and checks containment (did a member write to the shared tree?), then merges every member branch producer-first in manifest order. On conflict: aborts merge, marks integration `BLOCKED`, halts plan, prints conflicting files + branches + `git reset --hard <base>`. Never resolve such a merge yourself.
- Integration gates are a superset of the union of member gates and run on the merged tree.
- **Cleanup is explicit and last:** `PYBP worktree-cleanup <dir> --group <g>` after integration passes and commits (preserves any dirty/untracked/unmerged worktree). Read-only view: `PYBP worktree-status <dir> --group <g>`.
- **Containment is advisory** (`EnterWorktree(path=…)` is refused from subagents); integration detects violations. Both Claude and Codex harnesses honour isolation. Executable proof: `bash fixtures/worktree-parallel/run.sh`.

## Plan-level git isolation and the deploy seam

Authority: `plan-isolation-contract.md` and `plan-lifecycle.md` (`plans-status`, `plans-sweep`, `retire-plan`).

- **v7+ activation:** plans stamped `plan_schema_version >= 7` (`plan_version_gate.ISOLATION_MIN_SCHEMA`) automatically get their own branch + locked worktree at `begin` and reach the default branch via `land`. Override per run with `begin --isolate` or `begin --no-isolate` (`--no-isolate` wins; logged as `plan_isolation_gate`).
- **Concurrent isolated plans:** two isolated plans may run in one repo with no `--concurrent` flag (they share no working tree); REG-02 still fires when any active neighbour is non-isolated.
- **The deploy seam:** `/plan-execute` runs from the DEPLOYED tree (`~/.claude/skills/plan-execute/scripts/run.py`), while a plan editing `skills/plan-execute/**` writes to the SOURCE repo. **Never run `gearbox deploy` between the first and last session of a plan that edits `skills/plan-execute/**`** — swapping the deployed tree mid-plan breaks resume invariants for every subsequent session.
