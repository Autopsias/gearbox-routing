# Reviews beyond the health check

The procedures behind the `refactoring`, `over-engineering`, `performance`,
`trust-ladder` and `test-value` goals of [SKILL.md § Pick what to review](../SKILL.md#pick-what-to-review), and
the one summary every review run ends with. The health check scores what a
tool can measure; these reviews judge what only a reader can see. They are
read-only: they change nothing in the target repo except `.claude/health/REVIEW.md`. The exception is the `correctness` goal, which writes to its run folder under `~/.gearbox-state` and not to `REVIEW.md` ([correctness.md](correctness.md#6-report-hand-over-log)).

## Contents

- [Before any review](#before-any-review)
- [Evidence rule](#evidence-rule)
- [Refactoring](#refactoring)
- [Over-engineering](#over-engineering)
- [Performance](#performance)
- [Trust ladder](#trust-ladder)
- [Test value](#test-value)
- [Summary](#summary)

## Before any review

1. Run `git -C <repo> status --short` and note uncommitted work. A finding in a
   file that is being edited is stale by the time anyone reads it; name such
   files in the summary instead of reviewing them.
2. Read the project's own guidance: `CLAUDE.md`, `AGENTS.md`, `CONTEXT.md`,
   the ADR folder the guidance names (`docs/adr/`, `docs/adrs/`), and the
   linter, formatter and type-checker configs. Their rules and, above all,
   their ignores are deliberate choices.
3. Write a conventions brief of at most ten lines: the deliberate choices, the
   framework idioms that are not smells, and the paths that are out of scope
   (vendored, generated, build output, lockfiles, `_plans/`, `_evidence/`,
   fixtures). Every review agent gets this brief, so that it does not report a
   deliberate choice as a defect.
4. List the places where the repo already tracks debt: `docs/tech-debt/`,
   `AUDIT.md`, `TODO.md`, issues labelled as debt. A finding that one of them
   already records is reported as `tracked: <path>`, not as new.
5. Pin every review agent to `model: sonnet`, and make it read-only. Give it
   the [evidence rule](#evidence-rule) verbatim. When it starts agents of its
   own, tell it to run them in the foreground and wait for all of them.

## Evidence rule

A finding goes into the summary only when all of these hold:

- It cites `path:line` in the current tree and names the code.
- It states a concrete consequence: a wrong result, time lost on a path that
  runs often, code that can be deleted, or a change that must touch several
  named places.
- A claim that code is dead or unused carries grep proof across source, tests,
  scripts and docs, and allows for dynamic dispatch, framework conventions,
  exported public API and string lookups.
- A claim that code is slow names who calls it and how often (caller proof),
  and carries a label: `measured` (number, command, input size) or
  `suspected — measure with <command>`.

Fewer certain findings beat many plausible ones. Every finding that fails the
rule goes into the summary's dropped list with one line on why.

## Refactoring

The design half comes from the `improve-codebase-architecture` skill beside
this one: shallow modules (an interface nearly as complex as the code behind
it), one concept spread over many small modules, coupling that leaks across
seams, and code that is hard to test through its interface. The measured half
is the health check's `cq.*` rows (file size, function length, complexity),
when the health check ran in the same run.

1. Dispatch one agent (`general-purpose`, `model: sonnet`) with the brief and
   this task: "Read `<skill>/../improve-codebase-architecture/SKILL.md` in full,
   and the files it links. Run its step 1 (Explore) and step 2 (Present
   candidates) on `<repo>`. Stop after step 2: do not ask which candidate to
   explore, and do not start step 3. Run your Explore agents in the
   foreground and wait for every one of them before step 2. Return the
   numbered candidates in the step-2 format, with file paths. Change nothing."
2. Re-open the files that each candidate names. Drop a candidate whose files do
   not show the problem it describes.
3. The candidates go into the summary as options, not as fixes. When the user
   picks one ("explore candidate 2"), read the same `SKILL.md` and follow its
   step 3 on that candidate.

## Over-engineering

The quick scan is the `ponytail:ponytail-audit` skill from the ponytail plugin:
a one-shot, ranked list of what to delete, simplify or replace with the
standard library. It reads a sample of a large repo and gives no proof, so it
produces leads, not findings.

1. Dispatch one agent (`general-purpose`, `model: sonnet`) with the brief and
   this task: "Use the Skill tool to run `ponytail:ponytail-audit` on `<repo>`,
   limited to first-party source. Return its ranked lines unchanged." If the
   skill does not exist (the plugin is not installed), write "quick scan not
   available: ponytail plugin not installed" and go to step 3.
2. Check the top ten lines against the [evidence rule](#evidence-rule): re-open
   each file, and grep for callers of anything tagged `delete:` or `yagni:`.
   Mark each line `checked` or move it to the dropped list.
3. Offer the deep audit, `/declutter`, as an option in the decision card, with
   its cost in its own terms (one subagent per area shard, so a large app is
   expensive). Recommend it when three or more lines
   survive step 2, when the scan was not available, or when the scan says it
   covered only part of the first-party code: a clean sample of a large repo
   is not evidence that the repo is lean. When the user picks it, start
   `/declutter` with the Skill tool ([Summary](#summary), step 4).

## Performance

Runtime speed of the paths that users and jobs actually run. The test suite's
speed is not this review; that is the `test.*` checks and the
[test-speed ladder](../SKILL.md#test--ci-speed--the-ladder).

**No performance claim without a measurement.** A finding is `measured` or
`suspected — measure with <command>`, and the summary never states a speed-up
without a before and an after number.

1. **Read what is already measured.** Benchmark results in the repo
   (`.benchmarks/` from pytest-benchmark, `benchmarks/`, `asv` results),
   tracing or monitoring data that the project's guidance names, measurement
   files that its docs cite (often under a plan's `_evidence/`), and slow-query
   logs. Numbers from real use outrank any code reading. Write each number
   with its date, and check whether a fix landed after it
   (`git log --since=<date> -- <file>`): a number taken before a fix measures
   code that no longer runs. If a source cannot be reached (a tunnel is down,
   a dashboard needs a login), write its name and "not reached", and continue.
2. **Measure the cheap things in the main session.** Run commands that take
   seconds here, never in an agent: an agent that runs a long command stops
   after about 600 s with no output.
   - Python: import time of each entry package,
     `python -X importtime -c "import <package>" 2>&1 | sort -t'|' -k2 -n | tail -15`;
     start-up time of each console script, `/usr/bin/time -p <cmd> --help`,
     three runs, keep the median.
   - JS/TS: build time and bundle size, when the repo has a build script.
   - An existing benchmark suite, when one run takes less than two minutes.
   Record every number with its command and the machine load at the time
   (`sysctl -n vm.loadavg` or `uptime`); a busy machine inflates it.
3. **Map the hot paths.** List the entry points: HTTP routes, CLI commands,
   workers and jobs, MCP tools, scheduled tasks. Pick at most five hot paths:
   code that runs per request or per item, code that step 1 already shows as
   slow, and the flows the project's guidance calls core. Write each as a chain
   from the entry point to the places where it does I/O. Reading the whole repo
   does not scale; following the hot paths does, whatever the repo's size.
4. **Hunt along each hot path**, one agent per path, all in one message. Give
   each agent its chain, the numbers from steps 1–2, the brief, the evidence
   rule, the live values of the feature flags on its path, and this list. Take
   the live values from the deploy config (the production compose file, Helm
   values, `.env.example` names), not from the code defaults:
   - a database or network call inside a loop over results (N+1);
   - file, subprocess or HTTP work repeated per item that could run once or in
     a batch;
   - quadratic work: list membership or nested scans inside a loop over data
     that grows;
   - a blocking call inside async code;
   - unbounded growth: a cache, list or buffer with no limit, or a whole file
     read where streaming fits;
   - expensive setup repeated per call: a client or connection, a compiled
     pattern, a model or an index load;
   - heavy module-level work on the import path of an entry point;
   - a network call with no timeout, or a retry with no backoff;
   - a serialization round trip (dump, then parse) on the hot path.
   The agent reads the code on its path in full, reads outside it only to find
   callers, and runs no benchmark and no test suite.
5. **Verify in the main session.** Re-open every cited line. Drop a finding
   that is not on the named hot path, or that the code already handles (a
   cache, a batch, a documented decision). For the top three `suspected`
   findings, run a micro-measurement when one takes less than a minute
   (`python -m timeit` over a realistic input size, or a timed call against a
   local fixture); a result makes the finding `measured`.
6. **Hand off.** A measured hot spot goes to the sibling `diagnose` skill:
   follow its `SKILL.md`, whose performance branch sets a baseline, bisects
   and fixes it with a regression test. This review fixes nothing.

## Trust ladder

- **Correction** — something a repo has learned not to do, recorded as a rule, a memory note, a revert, a fix commit or a rework finding.
- **Trust ladder** — the four layers that can enforce a Correction, from strongest to weakest.
- **Graduation candidate** — a Correction the review proposes to move one or more layers down the ladder, with its smallest form and path:line evidence.

The four layers, strongest first. The ladder is drawn with the strongest layer
at the bottom, so "down" means toward layer 1:

1. **Shape** — the code's shape makes the mistake impossible (the file, flag or
   path it needs does not exist).
2. **Check** — a lint, test or hook catches the mistake whatever anyone reads.
3. **Guidance** — a rule, skill or memory note advises against it; it works only
   when a model reads it and obeys it.
4. **Review** — a human catches it while reading the diff.

The review asks of each Correction which layer enforces it today, and names the
few that could move down. The numbers come from a script; the placing is a
reader's judgement, checked against the files.

1. **Count.** Run `python3 <skill>/scripts/trust_ladder.py <repo> --json` and
   keep its report as the numbers: prose files and bytes, the check files, the
   rule lines (an imperative NEVER/ALWAYS that names a grep-able token) counted
   apart from narrative uses of "never", at most five graduation candidates
   ranked by recurrence, the lengths of `.complexity-exceptions`,
   `.file-size-exceptions` and `.function-length-exceptions` now and 30 days
   ago, fix and revert commits in 90 days, doc paths that do not resolve, and
   the verification base. It finds the
   memory folder as `~/.claude/projects/<slug>/memory`, where the slug is the
   resolved repo path with every character that is not a letter or digit
   replaced by `-`; pass `--memory-dir` to read another. A missing folder reads
   `null`, never 0. TODO density and the one-command verification loop are the
   health rows `hyg.todo-density` and `ai.verify-command`: cite those rows,
   never recount them.
2. **Read the correction record.** `CLAUDE.md` and `AGENTS.md` rules,
   `.claude/rules/`, the project's memory notes, the ADR folder (`docs/adr/`),
   the reverts and fix commits the script counted
   (`git log --since=90.days --format='%h %s'`), and, when the repo has
   plan-execute state, the rework findings in `_plans/*/_verify_state/*.feedback.md`.
3. **Place and propose.** Dispatch ONE read-only agent (`general-purpose`,
   `model: sonnet`). Give it the conventions brief, the
   [evidence rule](#evidence-rule) verbatim, the script's report, the
   paths from step 2, and the places that call the repo's check scripts
   (`.claude/commands/`, deploy and pre-push scripts, CI workflows), and this task: "Place each Correction on the layer that
   enforces it today. Then propose at most five Graduation candidates. For
   each give the layer it sits on, the layer it could move to, the smallest
   form (delete or restructure the thing the mistake needs; else a lint, test
   or hook; else a rule), and the `path:line` evidence for both the Correction
   and the place the new form would live. Prefer the Corrections that recur:
   a rule whose mistake also shows in the fix commits or rework findings.
   Change nothing." Rank by recurrence in the repo's own record, the script's
   ranking as the start: a rule whose mistake also shows in the fix commits or
   rework findings goes first. Every candidate carries its smallest check and
   its target layer.
4. **Verify.** Re-open every file a candidate names. Drop a candidate whose
   file does not show the Correction, or whose Correction a check already
   enforces (a candidate on layer 2 that is really on layer 2 moves nowhere).
   Three greps find the checks agents miss: every caller of the check script
   the candidate names (`grep -rn <script> .claude/commands scripts infra .github`);
   `git show --stat <fix commit>` for a regression test the fix already added;
   and the linter's selected rule families (a ruff `select` such as `ASYNC`).
   A recurrence counts only when the commit fixes the same mistake, not the
   same file or area.
5. **Autonomy readiness.** List the gates the repo has: the script's check
   files and verification base, and the health rows `ai.verify-command`,
   `ci.server-side-gate` and `ci.pre-commit` when the health check ran. Then
   measure two read-only GitHub signals (keep all GitHub requests here; leave
   local scorecard statuses and scores untouched):
   - **90-day human-review share.** Run
     `gh pr list --state merged --search "merged:>=<date 90 days ago>" --limit 500 --json number,author,reviews`,
     counting a pull request as reviewed when it has a review by someone other
     than its author who is not a bot. When `gh` is missing, unauthenticated or
     the repo has no remote, write "not measured", never 0%.
   - **Current branch rules vs pre-merge check results** (read-only; non-goals:
     reconstructing historical branch policies, identifying who bypassed a
     check, enforcing merges, or inferring the behavior of arbitrary workflow
     programs):
     1. **Resolve repo and default branch.** From `<repo>`, run
        `gh repo view --json nameWithOwner,defaultBranchRef` to resolve
        `<owner>/<repo>` and `<branch>`. If the host is unsupported or `gh`
        cannot access the repo, report "no data" with the reason and stop this
        subsection.
     2. **Read current branch policy (keep distinct from historical merge
        results and stamp the UTC query time).** Query:
        - the branch record `repos/<owner>/<repo>/branches/<branch>` (read its
          `protected` boolean);
        - classic branch protection
          `repos/<owner>/<repo>/branches/<branch>/protection`;
        - every active ruleset page: paginated
          `repos/<owner>/<repo>/rules/branches/<branch>` and paginated
          `repos/<owner>/<repo>/rulesets?includes_parents=true`.
        Inspect required status checks, their sources/apps, and relevant bypass
        limits. Check the branch `protected` boolean before treating a classic
        protection `404` as unprotected: a `404` alone proves nothing (for
        example, `protected: true` with `404` or `403` means access-limited or
        incomplete read, not unprotected). Distinguish confirmed absence from
        denied or incomplete access.
     3. **Sample recent default-branch merges (capped at 50).** Run
        `gh pr list --state merged --base <branch> --limit 50 --json number,baseRefName,headRefOid,mergedAt,statusCheckRollup`.
        Identify the project's documented expected check names (from
        `.github/workflows/` or project docs); do not treat arbitrary green
        jobs or optional checks as proof, and never let a passing optional
        check hide an unsuccessful expected check.
     4. **Evaluate exact head, check identity, and UTC completion time.**
        Handle both `CheckRun` (`completedAt`, `conclusion`) and legacy
        `StatusContext` (`createdAt`, `state`). Treat `statusCheckRollup` as
        a summary only: perform complete paginated enumeration for
        `<headRefOid>` whenever source/app identity is absent or unverified
        in the rollup (including all-success rollups), or whenever the rollup
        shows any `CheckRun` `completedAt` or `StatusContext` `createdAt`
        after `mergedAt`, any non-success state, or 100 or more contexts:
        - paginated `repos/<owner>/<repo>/actions/runs?head_sha=<headRefOid>`
          and paginated
          `repos/<owner>/<repo>/actions/runs/<run_id>/attempts/<attempt>/jobs`
          for Actions retries;
        - paginated
          `repos/<owner>/<repo>/commits/<headRefOid>/check-runs?filter=all` so
          earlier attempts are not omitted;
        - paginated `repos/<owner>/<repo>/commits/<headRefOid>/statuses` for
          legacy `StatusContext` history.
        Exclude results completed or created after `mergedAt` (post-merge
        passes do not prove pre-merge verification). For each expected check
        identity (source/app plus check name), determine the state at merge
        from the latest pre-merge attempt ordered by UTC `completedAt`
        (`createdAt` for `StatusContext`), breaking equal timestamps by the
        highest Actions run/attempt ID; if competing pre-merge attempts share
        no deterministic ordering, classify the check as `unknown`. A timely
        pre-merge retry that finishes `SUCCESS` at or before `mergedAt`
        supersedes an earlier failed attempt of the same check identity, while
        an unresolved non-success latest pre-merge attempt (such as `cancelled`
        or `failed`) stays non-passing. Classify each expected check as timely
        pass, `cancelled`, `failed`, `skipped`, `pending`, `missing`, or
        `unknown` (report any unresolved, truncated, expired, or unreadable
        history as `unknown`), and track optional-check skips separately.
     5. **Report.** Print the policy query UTC timestamp and current branch
        rules separately from the merge-sample counts: denominator, window
        (earliest to latest `mergedAt`), cap (`50`), timely passes, `cancelled`,
        `failed`, `skipped`, `pending`, `missing`, `unknown`, optional skips,
        read errors, and direct links to every exception.
6. **Old faults.** Also search the reviewed repo for places that still have a
   fault already repaired elsewhere: list
   the merged fixes of the last 60 days, group them by cause, and open three
   diffs of each cause to confirm it. For a cause with 3 or more fixes, search
   the code for places that still have the fault. Read only.
7. **Summary rows.** In [the summary](#summary), this review's section gives
   the counts from step 1 in one line each, the surviving candidates (layer
   now → layer proposed, smallest form, `path:line`), the autonomy-readiness
   lines (including the 90-day human-review share and, separately, the current
   branch rules and pre-merge check counts with denominator, window, cap, read
   errors, unknowns, optional skips and exception links), and the dropped
   candidates with one line on why. The section ends with the clean-up trend:
   each exception list's length now and 30 days ago ("none" for a missing file,
   never 0). **When no list shrank in 30 days, the decision card's first option
   is "Build a clean-up plan"** (a plan that works the old offenders down);
   otherwise the card leads with the top graduation candidate.

What this review does NOT do: it never designs the top-rung fix, and it changes
nothing in the repo. A candidate is a proposal. It lands through a plan in that
repo, which designs, builds and tests the new form.

## Test value

- **Lead** — a test the numbers point at. A lead is not a finding.
- **Own line** — a source line that exactly one test runs.

A test earns its place when it is the only thing that notices a defect. Agents
add tests faster than they add behaviour, so a suite grows tests that run the
same lines, assert on mocks, or name private functions and break on a refactor
that changes no behaviour. This review counts those and judges a few. It never
deletes a test.

1. Pick ONE suite: a test directory and the source it tests. On a repo with
   several, take the one with the most test lines and name the others as not
   covered.
2. Run the static half. It needs no install and takes seconds:
   `python3 <skill>/scripts/testvalue.py <tests-dir> --json`. It gives, per test
   file, the test functions, the mock or patch lines and the lines that reach a
   private name (`module._name`).
3. Measure per-test coverage when the suite is Python and runs. Write this file
   in the scratchpad, never in the repo:

   ```
   [run]
   dynamic_context = test_function
   data_file = <scratchpad>/.coverage_ctx
   source = <absolute source dir>
   omit =
       */test_*.py
       */conftest.py
   ```

   Then run the suite once, serially, with the repo's own interpreter or a
   throwaway one: `uv run --no-project --with coverage --with pytest coverage run
   --rcfile=<scratchpad>/cov.rc -m pytest -q -p no:cacheprovider <tests-dir>`.
   Coverage makes the suite slower, so run it from the main session with
   `run_in_background`, not in a subagent. When the suite is not Python, does
   not run, or needs services the session lacks, write "per-test coverage not
   measured: <reason>" and judge from step 2 alone.
4. Read the leads: `uv run --no-project --with coverage python
   <skill>/scripts/testvalue.py <tests-dir> --data <scratchpad>/.coverage_ctx`.
   It lists each test that owns no line, and the one test that contains all of
   its lines when one exists.
5. Judge at most ten leads, those with a containing test first, then the files
   with the most mock and private lines. Open the test AND the test that
   contains it, under the [evidence rule](#evidence-rule), and give one label:
   - `duplicate` — same call, same kind of assertion as the containing test;
   - `mock-only` — every assertion is on a mock (called, called-with), none on
     a result or a state;
   - `private` — it calls or patches a private name, so a refactor with no
     change in behaviour breaks it;
   - `keep` — same lines, different assertion (another input class, another
     error). Move it to the dropped list.
6. Report the numbers of steps 2 and 4 as measured, then at most five findings
   with `path:line`. The card offers the removal as `/declutter` on the test
   area, which removes a test only when coverage does not drop and the mutation
   result on the touched files does not get worse.

What this review does NOT do: it does not run mutation testing, and it does not
turn a count into a verdict. "N tests own no line" is a size of the question,
not a number of tests to delete.

## Summary

Every run that includes a review ends here, and gives one summary and one
decision card for everything that ran, including the health check.

1. Write `<repo>/.claude/health/REVIEW.md`, replacing the previous one:
   - a header: date, commit, the reviews that ran, and the health status: this
     run's verdict and score, or the last run's date and score from
     `history.jsonl` marked "not re-run";
   - one section per review, with its findings, each with `path:line` and its
     label, new findings first and `tracked:` ones after them;
   - the dropped list;
   - the decision card;
   - the cost: subagent tokens per review, taken from the agents' completion
     notices, and the wall time.
2. Reply in the chat in this order: the result in one sentence; the health
   status; at most five findings per review, strongest first; one decision card
   with at most three options, a marked recommendation, and what happens if
   the user does nothing; the path of `REVIEW.md`; the dashboard URL when the
   health check published one.
3. When the findings need more than one round of fixes, first check `_plans_index.md` in this checkout AND in the primary checkout / sibling worktrees (`git worktree list --porcelain`) for any active overlapping plan. When an active plan's goals match, recommend updating or merging into it first; otherwise offer `"Build a fix plan"` ([`--plan`](../SKILL.md#--plan)), taking the health rows and these review findings into one plan.
4. Fix nothing without a go-ahead. After it, send health findings through
   [fix routing](../SKILL.md#fix-routing--reuse-never-rebuild), refactoring
   candidates to step 3 of `improve-codebase-architecture`, performance to
   `diagnose`, correctness findings to a fix session through `diagnose` ([procedure](correctness.md#6-report-hand-over-log)), over-engineering to `/declutter --plan`, test-value findings
   to `/declutter --plan` limited to the tests area (start both with the
   Skill tool; the card showed the cost), and trust-ladder candidates to a plan in the target repo
   (`plan-builder`). Follow `improve-codebase-architecture` and `diagnose`
   through their `SKILL.md` files, as fix routing does for `flake-detective`. Claude cannot start a
   `user-invocable-only` skill itself, and the file works in every state.
5. When this run or a skill it started wrote a plan folder, end with one more
   card: run the plan now, or later. On "now", start `plan-execute` on that
   folder with the Skill tool. On "later", give the folder path.

