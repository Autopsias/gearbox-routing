# Session S05 — Closing Acceptance Review

You are executing **SESSION S05** as a subagent dispatched by `/plan-execute`.

## Plan location
The plan dashboard is at the sibling `PLAN.html` in this directory: `two-lane-land-carry-and-publish-queue-2026-12-08/`.
You do **NOT** edit PLAN.html — the orchestrator handles all state mutation.

## Items in scope
- **WI-02** — Independent closing acceptance review & payoff tracking: Independently runs every test, static check, and invariant probe against the finished branch and writes a single pass/gap verdict report before landing.

## Context bundle
For schemas, mockups, code excerpts, and agent instructions per item, read:
`sessions/s05.context.md` (sibling of this file).

## Work
Independently validate this entire plan against its 6 acceptance criteria and 4 owner invariants. Do NOT edit repo code — write only `_evidence/acceptance-review.md` and `_evidence/baseline-base-moved.txt` [HARDENED: plan-harden-full W12].

**Owner Invariants:**
1. Test gates (`code-review-gate`, `ci-check`, `full-suite-gate`, `land-tests`, `plan-execute-port-coverage`, and skill-kind `test-orchestrate` / `eval-smoke-baseline`) and GitHub PR CI are NEVER carried across any `origin/main` move.
2. Disjoint-path review carry-over fails closed on every force-reset path (CI workflows, `Makefile`, `conftest.py`, reviewer scripts/prompts, nested `CLAUDE.md`/`AGENTS.md`/`rules/**`, `githooks/**`, `settings.json`, `scripts/quality/**`, `model-routing.yaml`, eval-gate registries, lockfiles), commit+revert pairs that touch a force-reset or plan path (the per-commit range scan catches them even when the net diff is empty; a pair that touches only disjoint paths carries) [HARDENED: plan-harden-full V3], stale `gate_key`, `blocking_findings > 0`, overlapping plan paths, non-ancestor moves, or git/IO errors.
3. The FIFO publish-window ticket is acquired ONLY after CI settles green and legacy `land_hold` clears (or around `land_local._publish`; `--no-land-wait` skips only the legacy hold wait, AR4 [HARDENED: plan-harden-full V4]), never during build/review/CI wait, has a hard ceiling (`<=300 s`), separates waiter heartbeat from head-promotion TTL, reclaims expired/dead-PID/reused-PID/corrupt tickets automatically, treats `PermissionError` as alive, never makes a holder wait on itself, and always releases on exit/exception/park; the head holds the repo hold mutex for the window (taken after the slot, never under repo_lock); `land_hold(repo)` never lists a publish ticket; no merge follows a failed `renew_slot`.
4. Zero edits to the legacy single-lane land files (`land_carry.py`, `land_gate.py`, `land_regate.py`, `land_load.py`, `.claude/eval-gates.json`, `scripts/gearbox`), and `land_pr.py`/`land_local.py`/`scripts/merge_when_green.py` all stay `<=500 LOC`.

**Acceptance Criteria:**
1. **Disjoint-path carry engine proof:** `test_land_pr_carry.py` passes 100% with 0 skips across positive carry, all force-reset paths, commit+revert, stale `gate_key`, `blocking_findings > 0`, `test-orchestrate`/`eval-smoke-baseline` exclusion, overlap, non-ancestor, git-error fail-closed, and `shadow`/`off` modes.
2. **Post-CI FIFO publish-window queue proof:** `test_land_publish_queue.py` passes 100% with 0 skips across 3-contender FIFO ordering, head-promotion TTL, dead-PID/PID-reuse/`PermissionError`-alive/corrupt-JSON/skewed-TTL reclamation, self-token pass-through, fake-clock deadline, opt-out, and `check_lock_lifecycle.py` / `check_path_containment.py` clean.
3. **Two-lane E2E & regression proof:** `test_land_pr_carry_e2e.py`, `test_land_pr.py`, `test_land_local.py`, `test_land_route.py`, and `scripts/test_merge_when_green.py` pass 100% with 0 skips; `land_pr.py`, `land_local.py`, and `scripts/merge_when_green.py` all `<=500 LOC`.
4. **Legacy core isolation proof:** `git diff --name-only origin/main...HEAD` touches zero legacy single-lane land files (`land_carry.py`, `land_gate.py`, `land_regate.py`, `land_load.py`, `.claude/eval-gates.json`, `scripts/gearbox`).
5. **Docs, Codex parity & quality ratchets:** Presence check across all 5 doc/parity files, `doc_check.py --strict`, `make context`, `check_port_coverage.sh`, `test_cli_flags_documented.py`, `make lint sizes functions complexity types`, `check_lock_lifecycle.py --base origin/main`, and `check_path_containment.py --base origin/main` all exit 0.
6. **After-landing payoff measurement (due 2026-12-22):** After deploying this plan and observing >=3 concurrent two-lane lands in `_plans/*/run.ndjson`, audit `land_pr_carry` and `land_publish_queue` events to verify 0 wasted review re-runs on disjoint `main` moves and median publish-queue wait `<120 s` with 0 deadlocks. [HARDENED: plan-harden-full AR14, AR15] Two lands are concurrent when their CI-green-to-merge windows overlap. The audit also compares, against the pre-deploy baseline, base-moved restarts per land, CI rounds per land, and time from first CI green to merge; it counts every publish attempt from its `publish_outcome` (an attempt with no terminal outcome counts as unfinished and fails the criterion), and reports `manual` waits separately. [HARDENED: plan-harden-full W14-W17] The audit joins `publish_attempt_start` rows to terminal rows by `attempt_id` for BOTH lanes (`merge-when-green.jsonl` for the PR Lane and manual merges, `run.ndjson` adapter events for the Local Lane); it reports the number of carry-eligible base moves (disjoint moves where carry was possible), and zero eligible moves gives `INSUFFICIENT DATA` for the carry part even with >=3 concurrent lands; a confirmed failure (an unfinished attempt, a deadlock, a wasted review re-run on an eligible move) beats `INSUFFICIENT DATA`; `mutex_timeout` counts as a failed attempt to enter the window, separate from `unavailable`, which is the only outcome that counts as a merge that bypassed the window. Stays `NEVER CHECKED` until 2026-12-22 without parking the plan.

Read every `_closeouts/*.json`, run all commands directly against the worktree, verify `git status --short` is clean, and write `_evidence/acceptance-review.md`.

**Adversarial-review hardening (plan-harden-full AR13, AR14, AR11, AR12, AR1):**
- [HARDENED: plan-harden-full AR13] Score each Criterion 1-5 from its own command output. A NOT ACHIEVED verdict is a valid, honest result: write it with the failing output and the decision card; never write ACHIEVED to satisfy the deliverable.
- [HARDENED: plan-harden-full AR14] BEFORE scoring, run a read-only baseline over the existing `_plans/*/run.ndjson` and `~/.gearbox-state/merge-when-green.jsonl` for the 30 days before this plan's deploy: base-moved restarts per land, base-moved parks, review gate re-runs per land, CI rounds per land. Save it to `_evidence/baseline-base-moved.txt`. Then write a memory note for the 2026-12-22 Criterion 6 check and schedule it (a one-shot CronCreate or an Orca automation) and record which one holds it in the report.
- [HARDENED: plan-harden-full AR11, AR12, AR1] Criterion 1 cites `test_nested_rules_and_package_lock_reset_carried_reviews` and `test_disjoint_non_force_reset_commit_and_revert`; the publish-window criterion cites `test_publish_window_releases_mutex_at_deadline`, `test_publish_and_harvest_share_mutex_for_mixed_case_repo` and `test_acquire_deadline_while_queue_flock_is_held` by name and output.

**Verify round 1 (plan-harden-full V11, V13, V14, PM):**
- [HARDENED: plan-harden-full V11] The closeout status is DONE only when Criteria 1-5 are all ACHIEVED; otherwise it is PARTIAL (or BLOCKED when a criterion cannot be run). Criterion 6 may stay NEVER CHECKED before 2026-12-22.
- [HARDENED: plan-harden-full V13] Criterion 6 reports base-moved restarts per land as information: the publish slot does not aim to cut them (s04, AR15); its success measures are zero deadlocks, zero unfinished attempts and the wait median.
- [HARDENED: plan-harden-full V14] The write scope is `_evidence/acceptance-review.md` AND `_evidence/baseline-base-moved.txt`. For each baseline measure, name its source (`run.ndjson` restart events, gate events, `merge-when-green.jsonl` rows) and write `unavailable` where the pre-deploy logs cannot show it (for example time from first CI green to merge). The report records the baseline path and the schedule receipt (CronCreate id or Orca automation id). On 2026-12-22, fewer than 3 concurrent lands gives the verdict `INSUFFICIENT DATA (n=<count>)` and a follow-up check 14 days later, never ACHIEVED.
- [HARDENED: plan-harden-full PM] In the Criterion 6 audit, any `publish_outcome` of `unavailable` (the AR16 fail-open: a merge ran without the window) or `mutex_timeout` (a failed attempt to enter the window, reported as a separate count, W17) is a finding to report with its count.

**Verify round 2 (plan-harden-full W11):**
- [HARDENED: plan-harden-full W11] The plan verifier (`verify.py`) checks only that each evidence file exists; it cannot run a command. So the s05 reviewer MUST end `_evidence/acceptance-review.md` with one machine-readable line `CLOSEOUT: DONE|PARTIAL|BLOCKED` and one line per criterion `C<n>: ACHIEVED|NOT ACHIEVED|NEVER CHECKED|INSUFFICIENT DATA`, and `CLOSEOUT: DONE` is only valid when C1-C5 are all ACHIEVED. The closeout JSON status must equal the CLOSEOUT line. The s05 blocking rule refuses DONE otherwise.

**Verify round 3 (plan-harden-full X5, X7):**
- [HARDENED: plan-harden-full X5] KNOWN LIMIT: no executable gate enforces the CLOSEOUT rule. Gates resolve only from `.claude/eval-gates.json` or the skill's bundled `eval-gates.default.json`; this plan must not edit `.claude/eval-gates.json` (owner invariant 4). The blocking rule and the machine-readable lines are the control; an acceptance-closeout gate is a follow-up owner decision recorded in PLAN-HARDEN-SUMMARY.md.
- [HARDENED: plan-harden-full X7] The Criterion 6 audit counts wasted review re-runs from the `executed` field only (never the planned `rerun` list); a land whose event has no `executed` field counts as unmeasured and is reported, never counted as zero.

## Verification gates (run by /plan-execute, NOT by you)

This session **requires evidence**: your closeout MUST include an `evidence` array of paths to artifacts that PROVE the work engaged — e.g. an eval/metrics JSON, the saved output of a `grep -c <log-event>` (count > 0), a screenshot, or a command transcript. Write those files to disk (commit-safe locations), then list their paths. `DONE` is REFUSED until every listed path exists and is non-empty — a metric swing without log/grep proof of engagement does not count.
**Evidence contracts** — produce EVERY one of these named artifacts; the runner asserts each path exists and is non-empty before `DONE` is granted (list them in your closeout `evidence` array):
  - `_evidence/acceptance-review.md` (acceptance-report) — one verdict line per criterion (1-6) with cited command output or file:line; closeout status DONE only if Criteria 1-5 are all ACHIEVED, else PARTIAL/BLOCKED; baseline path and schedule receipt recorded; plus <=3-option decision card if any gap exists [HARDENED: plan-harden-full V11, V14]
  - `_evidence/baseline-base-moved.txt` (baseline) — one line per baseline measure with its source or `unavailable` [HARDENED: plan-harden-full W12]
- If a gate (or the evidence check) fails, you are re-dispatched with the failure attached (up to 2 rework attempts), then the session halts.
- Do NOT claim `DONE` unless you believe these checks will pass — a self-reported `DONE` that fails is the exact failure this catches. If you cannot make them pass, return `PARTIAL` or `BLOCKED` with the reason in `notes`.



## Implementation notes

Maintain a running implementation-notes log as you work. As much as a spec covers, there are always ambiguities and unknown unknowns — this log is your out to make a reasonable call and keep the human in the loop rather than stall or guess silently. Capture:
- Design decisions where the spec was ambiguous
- Intentional deviations from the item/spec, and why
- Tradeoffs considered and the reasoning for the choice made
- Open questions to confirm with the human later

Fold anything material from this log into the closeout's `human_summary`/`notes` fields below — the closeout is what the plan's history actually retains.

## If you hit an edge case not covered by the plan

Pick the conservative option, keep going, and record it — don't stall waiting for a human unless you're genuinely blocked. Record each deviation as one short line under an OPTIONAL `deviations` array in your closeout JSON (alongside `notes`) — this is how plan-vs-reality drift reaches the next session instead of evaporating. Omit the field entirely if you didn't deviate.

**An abort condition is not an edge case, and this paragraph does not apply to one.** If this session declares abort conditions or hard constraints, a hit on one **HALTS the run** — you close `BLOCKED` and report, **even when you are confident the constraint itself is wrong**. Say why you think it is wrong, in the `decision_brief`; that is exactly the report the operator needs. But rewriting, relaxing or replacing a hard constraint mid-run is the operator's call, never yours, and never justified by your fix being sound. A hard stop exists so that continuing does not depend on your judgement being correct — including the times it is. When you halt this way, `dispatch_next` is `false` and `human_checkpoint_reason` names the constraint, what it was guarding, and what you would do instead.

## If you fail twice at the SAME root cause — the stuck protocol

**Trigger:** two consecutive failed attempts whose error has the SAME root-cause signature (same error class and same message locus, ignoring paths, line numbers and whitespace). A *different* error on the second attempt is progress — keep going, the protocol does not fire. Repeating the same one means your model of the problem is wrong, and a third blind retry will not fix that.

This is not advisory. The orchestrator records a normalised failure signature and a consecutive counter for this session in `run_state.json` on every rework cycle; when the same signature repeats, the research pass below is injected into the feedback file your re-dispatch reads (`_verify_state/<session>.feedback.md`) and a `stuck_protocol_armed` event is written to `run.ndjson`.

**Action, in order:**
1. **One time-boxed research pass — 10 minutes, hard stop.** Look OUTSIDE this repository for this exact error class + locus. Tiered, first available wins, degrade gracefully: **Perplexity** (`mcp__perplexity-ask__perplexity_ask`) → **Exa** (`mcp__exa__web_search_exa`) → **Ref** (`mcp__ref__ref_search_documentation`). If a tier's MCP is not configured, drop to the next and say so; if none is available, the built-in web search counts. A pass that finds nothing is reported as "nothing found" — never silently skipped.
2. **Then exactly one of two things:** apply the fix, citing what the research changed about your diagnosis — or close `BLOCKED` carrying a `decision_brief` (below). Never silence the check, weaken the assertion, or retry blind.

This research pass is the rung between "retry" and "raise the model" on the standing escalation ladder. Do not jump past it to a model escalation.

**Review findings are different.** When a review gate sends the session back, first name the ONE design choice behind the findings (an allow-by-default rule, a list of known cases, a text match anywhere) and change it, with one negative test per bypass class, before you patch single findings. A web search does not find that flaw; the design question does.

## Closeout — return EXACTLY this block at the END of your final message

<plan-execute-closeout>
{
  "session": "s05",
  "result": "DONE",
  "items_completed": [
    "wi-02"
  ],
  "items_blocked": [],
  "notes": {
    "wi-02": "one-line outcome",
    "s05": "one-line session outcome"
  },
  "dispatch_next": true,
  "human_checkpoint_reason": null,
  "evidence": [
    "_evidence/acceptance-review.md",
    "_evidence/baseline-base-moved.txt"
  ]
}
</plan-execute-closeout>

Closeout contract:
- `result`: one of `DONE` (all items in scope completed), `PARTIAL` (some items completed, session needs continuation), or `BLOCKED` (cannot proceed; explain in notes)
- `items_completed`: list of item IDs in scope that are now finished
- `items_blocked`: list of item IDs in scope that cannot be completed; explain each in `notes`
- `notes`: object mapping each item ID (and optionally the session ID) to a one-line outcome
- `dispatch_next`: hint for orchestrator; true normally, false if you set a human checkpoint
- `human_checkpoint_reason`: null normally (the JSON value `null`, never the text `"null"`). Set it ONLY when a human must decide something specific — and then state the decision itself in plain language (what happened, what the options are, what you recommend), never just "please review". If you cannot name a decision, leave it null.
- `evidence` (only if this session requires evidence — see "Verification gates" above): a list of paths to artifacts that prove the work engaged. Each path must exist and be non-empty or `DONE` is refused.
- `deviations` (optional): array of strings, one per edge case where you deviated from the plan (conservative option chosen + why, one line each). Omit entirely if you didn't deviate — routine sessions should not generate noise.
- `review_base` (optional): ONLY if you shipped your work through PRs that are already merged into the default branch — the commit your first PR started from (the default-branch tip before your first merge). Without it the review gate sees an empty diff and the plan halts. Omit it when your work is uncommitted or on the plan branch.
- `decision_brief`: **REQUIRED when `result` is `BLOCKED`** (recommended whenever you set `human_checkpoint_reason`). "Stuck, please advise" is not a report — a blocked closeout without this is REFUSED and reworks like any malformed closeout. Shape: `{"attempts": ["what you tried", …], "findings": [{"source": "…", "takeaway": "…"}, …], "options": ["…"] (1-3), "recommendation": "…"}`. `findings` carries what the stuck-protocol research pass turned up, with its sources — if it genuinely found nothing, say so as a finding (`{"source": "none", "takeaway": "searched X and Y, nothing found"}`). At most three options, and name the one you'd pick. Add `"owner_call"`: why only the owner can answer, one of `authorization`, `money`, `credentials`, `taste`, `stuck` (the stuck protocol ran out, or an abort condition hit) or `wait` (then add `"wait_for"`: the date or event). If none fits, the choice is yours: decide it, write why in `notes`, and close DONE or PARTIAL, not BLOCKED. The brief is rendered into `HALT_NOTICE.txt`, so the operator sees the options and your recommendation without opening any file.

Claude Code dispatches: run a command that may exceed 600 s with `run_in_background` and read the Bash reply. If it says you will be notified when it completes, end your turn with no closeout and arm no Monitor (each Monitor line wakes you, and each wake you end sends the orchestrator a notice), then return the closeout after you wake; if it says the command is terminated when you give your final response, stay in your turn and wait with Monitor and an until-loop (`until <check>; do echo waiting; sleep 30; done`, which prints a line on each pass so the turn never goes 600 s with no output). `Monitor` is a deferred tool: load it with ToolSearch `select:Monitor` before the first call. Never `sleep N` followed by a check, Claude Code blocks that.

Slow evidence (a real repository's test run, a case measured in minutes): run it ONCE, at the end of the session or fix round, in the background, not after each edit. On a fix round, re-run it only when the fix touched the code that produces it, and say so in `notes`. Iterate on the fast unit tests in between.

The closeout block must be the LAST non-whitespace content of your message. Do not embed it inside markdown code fences (no triple-backtick wrap). HTML-escaping of note text is handled by the orchestrator.
