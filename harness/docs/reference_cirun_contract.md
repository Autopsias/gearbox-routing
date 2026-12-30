# cirun contract

**Reader:** whoever builds or calls cirun and anyone debugging a remote test run. **What cirun is:** one command that runs a
repository's tests on a RunsOn AWS spot machine (RunsOn starts a fresh EC2 runner per GitHub Actions job) instead of on the loaded Mac, and returns
the verdict as an exit code. **Why it matters:** the Mac runs at load 25-75 while agents work; tests that leave it stop slowing every session. This
page fixes the interface before code exists. P1 to P19 are the probes listed near the end. **Changed:** marks a change to the plan's
starting proposal, with the reason. The soft cap rose from 250 to 300 lines to fit the round-2 rules. Words used below:
- **key**: the run slot. A newer call with the same key supersedes (cancels) the older one.
- **attempt**: one call of cirun. Its id is `<UTC yyyymmddTHHMMSSZ>-<6 random hex>`; it is never reused. "Newer" means a greater id in string
  order; section 6 step 1 makes that order equal to start order.
- **snapshot**: the commit cirun builds from the working tree without touching HEAD or the index.

## 1. Command line and input rules

```
cirun [--repo PATH] [--target NAME] [--key KEY] [--timeout S] [--include-untracked] [--fresh] [--json] [-- EXTRA_ARGS...]
cirun init   [--repo PATH] [--target NAME=COMMAND]... [--gate GATE=TARGET]...   (section 11)
cirun doctor [--repo PATH]                                                       (section 11)
```

Command-line inputs and the destination (section 6) are checked before any snapshot, push or network call. The target file is checked after the
snapshot is built and before the push (section 6 step 3). Either failure is exit 2. s02 builds cirun as your-private-harness scripts/cirun.py, deployed
to ~/.claude/scripts/cirun like govrun.

| Input | Default | Rule |
|---|---|---|
| --repo | current directory | Any path in a git working tree, linked worktrees included; cirun uses its toplevel. |
| --target | `default` | `^[A-Za-z0-9_-]{1,40}$` and a key of `targets` in the target file. |
| --key | derived (section 6) | `^[A-Za-z0-9_-]{1,40}$`. No `/`, no `.`: it becomes a ref segment and a directory name. Lower-cased on entry (AF1-3). |
| --timeout | target `timeout` | Integer 60-7200 seconds of test time per shard (section 2 says when the clock starts). Sent to the workflow as input `timeout` (AF1-1). |
| --include-untracked | off | Also put untracked, non-ignored files in the snapshot (section 6 step 2). |
| --fresh | off | Start a new run even when this code already passed (section 6 step 5b). For a caller that measures run time or looks for a flaky test. |
| --json | off | Print the section 2 JSON object on stdout instead of text. |
| -- ARGS | none | Appended to the target argv on every shard. Sent as `args_json`; at most 4096 bytes encoded. |

## 2. Exit codes, outcome table and output shape

| Code | reason values | Meaning | Caller action |
|---|---|---|---|
| 0 | `passed` | A valid result (section 5) with every shard exit 0. | Green. |
| 1 | `tests_failed` | A valid result with at least one shard exit != 0. | Red. Never fall back. |
| 2 | `usage`, `bad_target_file`, `bad_input`, `ambiguous_remote`, `untracked_needs_scanner` | The call or the repo setup is wrong (`bad_input` includes a `--repo` path that is not a directory, also with `--sweep`). | Fix it. No fallback. |
| 3 | `superseded` | A newer attempt with the same key cancelled this one. | No verdict. See section 9. |
| 70 | `internal` | cirun itself crashed (uncaught exception; EX_SOFTWARE). | Report the bug. No fallback. |
| 75 | listed below | The lane could not produce a verdict. | The ONLY code that may fall back (section 10). |
| 124 | `timeout` | A shard's tests started but gave no verdict before its deadline; cirun cancelled the run. | Red. No fallback. |
| 130 | `interrupted` | SIGINT or SIGHUP; cirun cancelled its run and deleted its ref. | No verdict. No fallback. |

Exit 75 reasons: `network` (gh or git cannot reach GitHub), `auth` (gh not logged in, token refused), `push_refused` (git push failed, including a
pre-push hook refusal; counted on its own by the run manager, s05), `workflow_missing` (no workflow file on the default branch, or dispatch answers
404/422), `workflow_modified` (section 4), `push_triggers_workflow` (section 4), `dispatch_lost` (no run with our branch and sha 60 s after
dispatch), `runner_unavailable` (a job stayed queued past its queue clock; cirun cancels the run), `cancelled_external` (run cancelled and no newer
attempt exists), `no_result` (the run ended but the result is missing, partial or malformed), `sha_mismatch` (summary sha or attempt is not ours),
`secret_in_snapshot` and `scanner_missing` (section 6), `public_dirty` (section 7), `not_private` (section 5, a separate remote), `snapshot_refused` (section 6 step 4b), `cost_limit` (section 12).

**Clocks, per job.** Queue clock: each shard job must start within 10 minutes of the run's creation, and the summarize job within 10 minutes of the
last shard job ending; overrun = 75 `runner_unavailable`. Test clock: each shard job, from its OWN start, has `timeout` + 300 s (setup, upload);
overrun = 124, whether the job is still running or already completed (cirun checks the completed job's start and end times, so a late shard never passes). The summarize job has 10 minutes from its start; overrun = 75 `no_result`. Queue time, for any job, therefore never produces 124.
**Changed (round 2):** one clock from the first job start let a later shard's runner wait turn into 124.

**Precedence**, first match wins: 2 from local checks (before any push) > 70 > 130 > 3 > 124 > 2 `bad_input` from the workflow > a valid result (0
or 1) > 75. A run whose conclusion is `cancelled` gives 3 when (a) this attempt's ledger file has `superseded_by`, (b) the key's ledger directory
holds a greater attempt id that really pushed (status `pushed`, `dispatched` or `running`, or a terminal one with `cleanup` `done` or `pending`; **Changed, AF1-8:** a newer attempt that never pushed did not cancel us), or (c) `git ls-remote origin 'refs/heads/cirun/<key>/*'` (P17: the glob lists that key only) shows a greater
attempt id. Otherwise 75 `cancelled_external`. **Changed (round 2):** `gh run list -b` matches an exact branch, so it cannot list a key's attempts.
A job that dies before its argv returns (setup failure, spot reclaim) writes no shard result, so the result is partial: 75 `no_result`, never 1.

**Output.** Text mode prints one line: `cirun: exit <exit>, <reason>[, <n> tests][, reused] <url or ->`; the url stays the last word, `govrun_overflow.py` reads it there. JSON mode prints one object for every exit; fields that do not apply are
`null`:

```json
{"exit": 1, "reason": "tests_failed", "key": "<run key>", "attempt": "20261201T130000Z-a1b2c3",
 "repo": "acme-org/example-repo", "sha": "<snapshot sha>", "run_id": 123, "url": "https://...",
 "failed": ["tests.test_x::test_y"], "no_report": [], "excerpt": "", "duration_s": 412.7,
 "duration_source": "runner", "passed": 42, "superseded_by": null, "cleanup": "done", "reused_from": null}
```
`duration_source` is `"runner"` when `duration_s` came from `summary.json` and `"client"` when it is the client wall-clock fallback; `passed` is the integer count of passed JUnit testcases across shard reports when `report: "pytest"`, else `null`.
`reused_from` is `{key, attempt, sha, finished}` of the earlier run when a pass was reused (section 6 step 5b); `run_id`, `url`, `duration_s` and `passed` are then that run's, and `sha` is this call's own snapshot.

## 3. Target file: .claude/cirun-targets.json (one per repository)

```json
{"version": 1, "workflow": "cirun.yml", "public": false,
 "targets": {"default": {"argv": ["make", "test"], "cwd": ".", "shards": 1, "timeout": 1800, "report": "none"},
             "unit": {"argv": ["uv", "run", "pytest", "-q", "tests/unit"], "cwd": "apps/api", "shards": 4, "report": "pytest"}}}
```

| Field | Required | Default | Rule (any breach is exit 2 `bad_target_file`) |
|---|---|---|---|
| version | yes | - | Must be 1. |
| workflow | no | cirun.yml | `^[A-Za-z0-9_.-]+\.ya?ml$`; the file under .github/workflows that cirun dispatches, looks runs up by, and compares (section 4). |
| public | no | false | JSON boolean; any other type is a breach. A hint only; see section 7. |
| targets | yes | - | Object; each name matches the target grammar. |
| argv | yes | - | Non-empty list of strings, run with no shell. |
| cwd | no | `.` | Relative to the toplevel; no absolute path, no `..` segment. |
| shards | no | 1 | Integer 1-8. Values above 1 require `report: "pytest"` (pytest-split divides the tests) or `sharded_by: "script"` (the target's own script divides its work). |
| sharded_by | no | `pytest` | `script` or `pytest`. `script` needs `report: "none"`: the workflow appends no shard arguments, and the argv reads its machine number and the machine count from the environment variables `I_SHARD` (1..N) and `I_SHARDS` (N), which the shard step already exports. The script must run every unit of work on exactly one machine, and must fail, never pass, when it cannot work out its share. cirun cannot check that: it sees only each machine's exit code, and a machine that returns no result is 75 `no_result`. **Changed (lane-07):** a `report: "none"` target could not be sharded. |
| timeout | no | 1800 | Integer 60-7200 seconds. |
| report | no | `none` | `pytest` or `none`; says how failed test ids are produced. **Changed (round 2):** nothing said who writes JUnit. |

**report.** `none`: the shard's exit code is the whole result; cirun reads no JUnit and `failed` is `[]`. `pytest`: argv must end in a pytest
call that passes trailing arguments to pytest (`uv run pytest ...`, `python -m pytest ...`). The workflow appends, in this order: the extra args,
`--splits N --group i` when shards > 1 (pytest-split, installed by the repo), then `--junitxml=$RUNNER_TEMP/out/junit-<i>.xml` (the `out` folder is what the shard uploads, so the file reaches cirun as `junit-<i>.xml`). The `make test`
example uses `none` because make does not forward pytest arguments.

cirun reads this file from the snapshot commit (`git show <sha>:.claude/cirun-targets.json`), the same bytes the workflow reads, so the two always
agree. Services (a database, for example) stay in the repo's own workflow: only it knows image pins and ports.

## 4. Workflow contract (each repository's .github/workflows/<workflow>)

**Changed:** two jobs, `shard` and `summarize`. The `prepare` job is gone: it started one more machine and cost about 27 s a run. The matrix now
comes from the `shards` input, and `PY_CHECK` runs in each shard before its command and again in `summarize`.
**Changed:** with one shard, the shard job writes and uploads `cirun-result` itself, with the same script (`PY_SUMMARY`), and `summarize` is
skipped: its machine cost about 35 s a run. When the only shard fails (a lost machine, a refused input), `summarize` runs as before.

Trigger `workflow_dispatch` only, with six string inputs. The workflow re-checks each one before any test runs; a breach makes the `summarize` job
write `{"error": "bad_input"}`, which cirun maps to exit 2 `bad_input` (section 5 says when it is checked).

| Input | Content | Workflow check |
|---|---|---|
| `target` | Target name. argv, cwd, shards, report come from the target file at the dispatched ref. | Target grammar and present in the file. |
| `args_json` | JSON list of extra args, `[]` when none. | `json.loads`; a list of strings; <= 4096 bytes. |
| `run_key` | The key. | Key grammar. |
| `attempt` | The attempt id. **Changed:** new input; binds the result to one attempt. | `^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$`. |
| `shards` | Decimal string `1`-`8`, used for the matrix. | Equals the target file's value. |
| `timeout` | Decimal string, the test seconds per shard cirun is enforcing. **Changed (AF1-1):** new input; the shard step stops its command at this value + 540 s (exit 124), and the shard job has 130 minutes in all (the summarize job: 10), so an abandoned run cannot bill for the 720-minute default. | Integer 60-7200. |

- `concurrency: {group: cirun-${{ inputs.run_key }}, cancel-in-progress: true}`. cirun lower-cases the key before it is used anywhere (**Changed, AF1-3**: GitHub compares groups without case, so `PlanA` and `plana` must be one run identity); the repository is the group's scope, so slug + lower-cased key is the identity.
- `permissions: {contents: read}` at top level. No repository secrets, no `secrets:` use.
- Runner: `runs-on=${{ github.run_id }}/${{ vars.CIRUN_RUNSON_SPEC || '<in-file default>' }}`, the label form verify.yml uses. **Changed:** the
  proposal named CI_RUNSON_SPEC; it does not exist. One new optional variable name, CIRUN_RUNSON_SPEC, in each repo.
  **Changed:** a repository can name another machine for its jobs, for example `ubuntu-latest` (section 11). Such a run costs nothing on AWS, so the cost limit (section 12) does not count or stop it.
- Injection guard: never interpolate `inputs.*` inside a `run:` script; pass them through `env:`.
- Runner credentials: the tests are arbitrary code, so read what the runner role can do before you run untrusted code. A public repo must not use this
  lane (section 7).
- **Trusted judge.** GitHub runs the workflow file AT the dispatched ref, so a local edit could change its own judge. After `git fetch origin`, cirun
  compares the blob of `.github/workflows/<workflow>` in the snapshot with the one on `origin/<default branch>`. Missing on the default branch: 75
  `workflow_missing`. **Changed:** the snapshot's blob is also accepted when it is any blob this path had on the first-parent history of that same
  ref (newest 50 commits that touched it), so a branch cut before a merge of the workflow is not refused. A git error or empty history refuses. A blob in
  `REVOKED` (scripts/cirun_judge.py) is refused even if it was on main: de658e42 and 38142951 are there, because after a spot rerun they can report a stale
  pass. A merge that fixes a wrong verdict in the workflow, changes what the reader needs, or changes the `workflow_dispatch` input names must add the older blobs to `REVOKED`. **Limit:** git does not record past tips, so a rebase merge, a multi-commit push or a fast-forward to a branch that merged main can put a middle version on this history. Squash or `--no-ff` every pull request that edits the workflow. Anything else: 75 `workflow_modified`, so a branch that edits the workflow is tested locally. The input checks, the JUnit and
  shard parsing and the summary.json writer live INLINE in that workflow file: no repo script, no local action (`uses: ./...`), no local reusable
  workflow. Outside actions are pinned by commit sha. **Changed (round 2):** a judge in a repo script came from the snapshot, unchecked.
- **Push-trigger check.** Before pushing, cirun reads every `.github/workflows/*.yml` and `*.yaml` in the snapshot and PARSES it (PyYAML when importable, else ruby's YAML; neither, or a file that does not parse, is 75 `push_triggers_workflow`, because safety cannot be shown). **Changed, AF1-4:** parsed YAML replaces a text grep, so `on: push`, `on: [push, create]` and the mapping form all count (YAML 1.1 reads the key `on` as boolean true; both are handled). An `on` with `create` or `delete`, or a `push` trigger that would match `cirun/<key>/<attempt>`, stops cirun with 75 `push_triggers_workflow`. A push trigger matches unless it has only `tags`/`tags-ignore` filters, or a `branches` list (GitHub glob rules, `!` negation in order) that matches no `cirun/...` name, or a `branches-ignore` that excludes it. `paths` filters count as matching. Fixture tests in scripts/test_cirun_checks.py cover the list form, tag-only, negation and ignore cases. P5 and P19: today every push trigger filters to main/master and no file has create or delete.

## 5. Result artifact `cirun-result`

Each shard job, only after its argv returns, uploads `shard-<i>.json` `{"i": 1, "exit": 0, "duration_s": 400.1}` and, for `report: "pytest"`,
`junit-<i>.xml` when pytest wrote it. A final `summarize` job (with one shard: the shard job) uploads one artifact `cirun-result` with those files plus
`summary.json`:

```json
{"exit": 1, "failed": ["tests.test_x::test_y"], "no_report": [], "duration_s": 412.7, "sha": "<github.sha>",
 "attempt": "20261201T130000Z-a1b2c3", "run_attempt": 1, "shards": [{"i": 1, "exit": 1, "duration_s": 400.1}], "error": null}
```

**Checks, in order.** (1) summary.json parses, else 75 `no_result`. (2) `error` is `"bad_input"`: exit 2 `bad_input`; the attempt still runs
cleanup (section 6 step 11) and ends with ledger status `error`. **Changed (round 2):** this 2 comes after a push, so it cannot be "before any side
effect". (3) `sha` equals the pushed sha and `attempt` equals ours, else 75 `sha_mismatch`. (3b) `run_attempt` equals the run attempt cirun read from `gh run view`, else 75 `no_result`. (4) `shards` has exactly one entry for each i in
1..N with an integer `exit`, else 75 `no_result`. (5) For `pytest`: a shard with exit 0 must have a parseable `junit-<i>.xml`, else 75
`no_result` (pytest was told to write it, so its absence means the target did not run as declared). A shard with exit != 0 and no parseable JUnit
(the command failed before pytest wrote it, for example `uv run` could not build the environment) is listed in `no_report` (**2026-12-25:** also a shard that left no result beside a red one, and for `report: "none"` a red shard whose failed ids are not all of its failures: none named, 200 named (the cap), or `Interrupted:` in its log. So land never repeats only the tests that ANOTHER shard named); it adds no id to `failed`, and
the verdict is still 1. Passing all five checks is a **valid result**.

**Spot reruns (s03).** RunsOn reruns a spot-interrupted job, so one run can have `run_attempt` > 1. upload-artifact v4+ refuses a second upload under one name in one run (its README: "Artifact names must be unique ... or else you will encounter conflict errors"; `overwrite: true` replaces an artifact), so the workflow names each shard artifact `shard-<i>-<run_attempt>`, writes `run_attempt` into summary.json and replaces `cirun-result` with `overwrite: true`. **No stale pass.** The summarize job has only `contents: read`, so it cannot ask GitHub which shard jobs were carried forward. It uses `needs.shard.result` instead: when every shard job ended `success`, a shard's result is the artifact of its highest attempt (a shard that passed in attempt 1 is not rerun); otherwise only artifacts written by the current run attempt count, so a shard that was rerun and left no result is a missing shard and cirun exits 75 `no_result`. A prepare job that died before validation leaves `ok` empty: the summary then has no shards and `error: "prepare_failed"` (75 `no_result`); `bad_input` is written only when `ok` is exactly `false`. A shard whose JUnit is truncated keeps its exit and is listed in `no_report`; a passing pytest shard still needs a readable JUnit. **cirun's side.** It asks `gh run view` for `attempt` and `startedAt` on every poll, so a run that goes back to queued or in progress is waited on. `createdAt` is not reset by a rerun, so the queue clock of an attempt above 1 starts at `startedAt`. A red test does not fail the job, so a failed run conclusion means an infrastructure fault: cirun waits `RERUN_WAIT_S` (180 s; RunsOn Fleet checks for an interrupted run every 2 minutes, runs-on.com/configuration/spot-instances/) for a rerun before the failed attempt counts, unless this attempt's own summary already reports red tests (then it does not wait). It records `run_attempt` in the ledger and accepts a summary only when its `run_attempt` equals that. "Already red" means the summary is complete (every shard present) and at least one shard exited non-zero; a summary with missing shards is an interruption, so cirun waits the full window. **Known limits.** (1) The 180 s figure comes from the RunsOn docs; the repo only shows the label form `runs-on=<run_id>/...` and the role `runs-on-EC2InstanceRole`, not which RunsOn mode (for example Fleet) our install uses, so whether it applies here is not known. (2) A late rerun of an old run can cancel a newer run with the same key (`cancel-in-progress` is keyed by run_key only); no client guard closes it, so do not rerun old cirun runs by hand.

`exit` is 0 only when every shard exit is 0; cirun reads it from the shard entries, not from `failed`. `failed` lists `<classname>::<name>` for each
JUnit testcase with a `failure` or `error` child, sorted, no duplicates. The id is for reading: it is the JUnit classname (dotted module path) plus the test name, not a pytest node id, so do not pass it back to pytest. Targets with `report: "none"` (`test`, `land-tests`, `session-gate` and `check` in your-private-harness) pass extra arguments straight to their argv (make or bash), not to pytest.

**Log lines (lane-04, owner decision C1).** A shard that exits non-zero also writes two fields into its `shard-<i>.json`, taken from its own output, which the shard step still echoes to the job log: `excerpt`, three bounded parts, cleaned and with no line twice: the `GATE_RESULT=` lines (the last 10; at most 1000 characters), the failure lines (the last 200 lines that start with `FAILED`, `FAILEDID <suite>` or `ERROR`, also after an optional `[name] ` prefix such as the session gate's; at most 2000 characters), and the LAST lines of the whole output (at most 60 lines, the rest of the 4000 characters), so a failure in a format nobody listed (`make check` output, exit 127) still shows its text. Terminal colour codes are removed before any match; each line is cut at 300 characters; a part over its budget drops its OLDEST lines. `cuts` (two line counts) says where the parts end. `failed`, for `report: "none"` targets only, is the last 200 test ids from `FAILED <id>` / `ERROR <id>` / `FAILEDID <suite> <id>` lines that name a pytest node (`path::test`; a parameter may hold spaces and brackets, and ends at the first `]` that is followed by ` - ` or the end of the line) or a `.py` file; an id seen again moves to the end, and ids are collected apart from the excerpt (a log record such as `ERROR    app:x.py:4 msg` is no id). cirun joins the shard excerpts with a `shard <i>:` prefix; each shard with an excerpt gets an equal share of the 4000 characters, prefix included, cut by the same three parts (1/4, 1/2, the rest of the share) with `cuts`, each part keeping its newest lines. If the shard step's pipe reader dies, it closes the pipe so the command ends with EPIPE and does not block for ever. For `report: "none"` the run's `failed` list is these ids, so a red `test` or `land-tests` run names its tests; for a failure that is not a test (`GATE_RESULT=fail ... failed=lint-size`) `failed` stays `[]` and the lines are in `excerpt`. cirun prints `excerpt` after the FAILED lines, returns it in `--json` output as `excerpt` (a string, `""` when there is none), and `remote_gate` puts it in the gate output of a direct red run (exit 1, 2, 70, 124) under `log from the AWS run:`, BEFORE the `failed:` ids (the readers that cut a long output keep its end: `land_repair` the last 1500 characters and 40 lines, `land_gate` 4000, `verify` 8000, so the ids go last), cleaned (printable ASCII and newline only, at most 4000 characters) with `| ` before EVERY line; the lines that hold `GATE_RESULT=` (at most the newest 1000 characters of them) are quoted LAST, after the other lines, because cirun puts them first and the readers keep the end (a red run with `failed` empty, such as `lint-size`, has its cause only there). The prefix is needed because `land_flaky`, `land_load` and `land_repair` read lines that start with `FAILED` from the gate output, and the excerpt holds only some of the failed tests (`failed` is the full list): unprefixed, `land_flaky` would hold only those and forget the others. The quoted text reaches `_verify_state/<session>.feedback.md`. Known limit, accepted by the owner (Y1): when a background process of the target keeps the output pipe open, its later output can push the cause out of the excerpt, and an unfinished line keeps only its last 300 characters; the exit code is not affected. The text is data from a test run: the workflow and cirun both replace every character outside printable ASCII and newline with `?` and cap it again, and it never reaches a shell. The command a target runs, its time limit and the exit meaning are unchanged: the shard exit is still the command's own exit code.

## 6. Key, destination and dispatch flow

**Default key:** `sha1(toplevel + "\0" + branch + "\0" + target).hexdigest()[:12]`; `branch` is `git branch --show-current`, or `detached`. The NUL
stops "a"+"bc" colliding with "ab"+"c". **Destination.** The git remote is `origin`, or the one that `git config cirun.remote` names (**Changed (2026-12-27, owner decision B1)**: a repository whose merges stay on the Mac keeps a private test copy under its own name, with a `DISABLED://` push URL, so that no plan merges there and no branch starts from it; cirun alone pushes to it, by its fetch URL, and only while GitHub says `private`, else 75 `not_private`; read `origin` below as that remote). cirun reads the raw config (`git config --get-all remote.origin.url` and `remote.origin.pushurl`, which is `url` when unset; P18: a plain `get-url` hides a second push URL, and raw values are not changed by `url.<base>.insteadOf`). **Changed, AF1-2:** the fetch URL and the push URL must each be exactly one URL and both must parse to the same GitHub slug `owner/repo` (compared without case; P12). No `origin`, more than one URL of either kind, two different slugs, a non-github.com host or an unparseable URL is exit 2 `ambiguous_remote`. Every gh call passes `-R <slug>`; visibility, dispatch,
polling, cancel and cleanup all use that one slug.

Flow (private repo; section 7 changes step 2 for public ones). The key lock is `flock` on `<ledger dir>/<key>/.lock`, held only while ledger files
are read or written.
1. Check command-line inputs and destination (section 1). Under the key lock: take the attempt id from the current UTC second; if it does not sort
   after every attempt id already in the key directory, wait for the next second. Create the attempt's ledger file, status `pushing`.
   **Changed (round 2):** ids taken under the lock make "newer" mean "started later", whatever order the later checks finish in.
2. Snapshot: `IDX=$(git rev-parse --path-format=absolute --git-path index)` (a linked worktree's index lives under the main repo's
   `.git/worktrees/<name>/`, P15); copy IDX to a temp file; with `GIT_INDEX_FILE=<tmp>` run `git add -u` (`git add -A` with --include-untracked),
   `git write-tree`, then `git commit-tree <tree> -p HEAD -m "cirun <key> <attempt>"`; delete the temp index. Write `sha` into the ledger now, before
   any push, so a crash later still allows the lease delete. P6, P6c, P15: HEAD, index bytes and `git status --porcelain -uall` are unchanged, in
   the worktree and in the main checkout. Default mode holds modified, deleted and staged-new files and omits untracked ones.
3. Read the target file from the snapshot and check it (section 3): a breach is exit 2 `bad_target_file`. Nothing is pushed yet; the snapshot is
   an unreferenced local object that `git gc` removes.
4. `git fetch origin`, then the trusted-judge and push-trigger checks (section 4).
   4b. **Added: what may leave.** Two optional top-level keys of the target file, read only
   from the default branch (`scripts/cirun_only.py`), so a branch cannot widen its own limit. `only`: a list of folders and files; `!*.md` keeps the files with such a path here. The snapshot is made
   again with these, the target file and the workflow, and with NO parent commit, so no other file and no history leaves. `before_push`: a command of
   the repository (its own data check). It runs in the top folder with the sha of the finished snapshot as its last argument, also for uncommitted
   changes that no commit check has read yet. An exit that is not 0, or a command that cannot start, is 75 `snapshot_refused`. A tree that has one of
   the keys while the default branch has not is refused too. A wrong value is exit 2 `bad_target_file`. Step 5 then scans the new commit.
5. Secret scan: when `gitleaks` is on PATH, run `gitleaks git --redact --log-opts="<sha> --not --remotes=origin"`, which covers every commit
   the push makes newly reachable, unpushed ancestors of HEAD included (P16: the old `HEAD..<sha>` range missed a token in an unpushed parent; the new
   range found it). A finding is 75 `secret_in_snapshot`. With --include-untracked and no gitleaks: exit 2 `untracked_needs_scanner`. Without
   gitleaks, default mode stops with 75 `scanner_missing` before any push, so a caller runs locally. The tree under test never chooses what the scan
   forgives: `.gitleaks.toml` and `.gitleaksignore` come from the default branch, an inline allow comment does not count, and
   `--text` shows files that `.gitattributes` marks binary. `--diff-merges=remerge` shows what a merge commit adds (`scripts/cirun_scan.py`). So a new pin counts only after it is merged. Deleting a ref later does NOT delete its objects on GitHub: a pushed secret stays
   fetchable by sha.
   5b. **Added (2026-12-28, `scripts/cirun_reuse.py`): a passed run counts once for the same code.** It comes before step 6, so a hit never cancels a
   run of this key that still works. These parts must all be equal: repository, git tree id of `<sha>` (never the commit id), target definition, extra
   arguments, shard count and the repository variable CIRUN_RUNSON_SPEC. The time limit is not a part. All run keys of the repository are searched.
   **Rule: every attempt of every other run that can be about this code must be accounted for; one that is not starts a new run.** A record is left out only when it is
   a reuse, when it ended with no verdict before cirun knew a run, or when undamaged `parts` (their hash is `parts_sha256`) are about other code. Of the rest, the newest verdict (exit 0, 1 or 124, by
   `finished`) decides; an unclear record counts as a verdict. It is used only when every field says so: exit 0, `passed`, no failed or missing tests,
   equal parts, ended at most 24 hours ago, `passed` above 0 for `report: "pytest"`, and GitHub still shows that run as a success for the recorded
   `sha` and `run_attempt`. Then GitHub is asked about each other run, whatever its age (one list of the newest 100, one of the newest 1000 when more than 10 are
   still missing, then one call per run). GitHub shows only the latest attempt. The run is accounted for when that attempt ended before the pass started, by
   GitHub's times. `finished` does not prove that order, because it is the time at which cirun read the result. So a red run or a timeout that did not end
   before the pass started always starts a new run. Any other run is also accounted for when the latest attempt is the one that the record says passed, or
   when it is the first one after that and has no verdict (cancelled, or it still works and the record says so too). With no verdict in the record, attempt 1
   is that first one. So these start a new run: a run that someone started again, a run that ended after cirun lost it, a run with
   `no_result`, and a cancelled attempt 3 after a recorded attempt 1, because attempt 2 can be red. Then the ledger is read again. A record that is new or changed
   gets the same check, until a reading shows nothing new; after 5 rounds a new run starts. A record that was in one reading and is not in the next starts a
   new run too, also when only the sweep moved it. A reuse never extends the 24 hours. A record or an answer that is missing or
   cannot be read starts a new run, and the message names a damaged file. Records are read for 32 days, because GitHub can start a run again up to 30
   days after its first start (docs.github.com, "Re-running workflows and jobs"). A hit exits 0 `passed` with the old url and writes its own record.
   **Limits:** not seen are a variable of a whole GitHub organization, a run from another computer (its ledger is there), a run whose id cirun never
   learned, and a run whose record an older cirun deleted (until 2026-12-28 the sweep did that after 24 hours). Packages that the workflow installs without
   a fixed version can change within the 24 hours.
6. Supersede: under the key lock, every attempt file of this key with a SMALLER attempt id, a non-terminal status and a live pid gets
   `superseded_by: {key, attempt, sha}` (ours) written into ITS file, the only field one attempt writes into another's file. Release the lock; `gh
   run cancel` each one's run_id if set; send its pid SIGTERM. An attempt never marks or cancels a newer one (**AF1-5**): only ids smaller than ours are touched, ids are taken in start order under the lock, and each cancel names the older attempt's own run id (or its exact branch and sha), never the key.
7. Ownership check, under the lock: if our own `superseded_by` is set, go to step 11 and exit 3. Otherwise push: `git push origin
   <sha>:refs/heads/cirun/<key>/<attempt>` with hooks on, never --no-verify. The ref is new per attempt, so no force push. Status `pushed`.
8. Ownership check again, then dispatch: `gh workflow run <workflow> -R <slug> --ref cirun/<key>/<attempt> -f target=... -f args_json=... -f
   run_key=<key> -f attempt=<attempt> -f shards=N -f timeout=T` (T = `--timeout` or the target's; AF1-1). Find the run with `gh run list -R <slug> -w <workflow> -b cirun/<key>/<attempt> -e
   workflow_dispatch -c <sha> --json databaseId,headSha,url,status` (P10; the full attempt branch, so an exact match is right here). The URL gh
   prints (P2, unverified live) is only accepted if its run's headSha equals ours. Status `dispatched`, with run_id and url.
9. Wait: `gh run view <id> -R <slug> --json status,conclusion,jobs,createdAt,startedAt,attempt` every 15 s, on the section 2 clocks; status `running` at the first job start.
10. Verdict: `gh run download <id> -R <slug> -n cirun-result`, run the section 5 checks, map with section 2. On 124 or 75 `runner_unavailable`,
    cancel the run first.
11. Clean up own ref only: `git push --force-with-lease=refs/heads/cirun/<key>/<attempt>:<sha> origin --delete refs/heads/cirun/<key>/<attempt>`
    (P11: refused when the ref moved). Success: `cleanup: "done"` (`"not_needed"` when nothing was pushed). Failure: `cleanup: "pending"` (hooks run on a delete push too, so a refusing pre-push hook lands here), one
    stderr line, and the exit code and verdict stay as they are; the sweep retries. Write the terminal ledger fields. **Changed (round 2):** a
    failed delete had no outcome.

A superseded attempt, on SIGTERM, finds `superseded_by` in its own file, cancels its run (looked up as in step 8 if run_id is not yet written), does
step 11 and exits 3. SIGTERM without `superseded_by` is treated as SIGINT: cancel, step 11, exit 130.

**Cleanup guards (review round, s02).** (a) Step 11 runs with SIGINT, SIGTERM and SIGHUP ignored, so a second Ctrl-C or the supersede SIGTERM cannot leave the ref on origin or the ledger non-terminal; the terminal ledger is always written. (b) Every exit other than 0 and 1 (the run ended) after a successful push first cancels the run, including 75 `network`, `dispatch_lost` and 70; if the cancel fails and the run is still queued, in progress or cannot be looked up, the ref is NOT deleted and `cleanup` is `pending` (the sweep renews the cancel). (c) After a refused push, an `ls-remote` that fails is an unknown state: `cleanup` is `pending`, never `not_needed`. (d) gh flags are given in gh's order: `gh run list -R <slug> -w <workflow> -b ...`.

## 7. Public-repository rule

The check runs between steps 1 and 2. Public = HEAD's target file (`git show` of `.claude/cirun-targets.json` at HEAD) says `public: true` OR `gh api repos/<slug> --jq .visibility` says public (the slug from section 6, so the check matches the
push destination). If GitHub cannot answer: 75 `network` or `auth`. For a public repo cirun never builds a snapshot:
- A dirty tree (`git --no-optional-locks status --porcelain`, so the caller's index is never refreshed or rewritten; non-empty, untracked included, ignored excluded) is 75 `public_dirty`: the caller runs locally and
  uncommitted work never reaches a public ref.
- A clean tree uses HEAD itself as `<sha>` and pushes it to `cirun/<key>/<attempt>`; steps 3-11 apply unchanged.

## 8. Run ledger `<state>/cirun/<slug>/<key>/<attempt>.json`

`<state>` is `~/.machine-governor`, or `GOVRUN_STATE_DIR` when set (P9). `<slug>` is `owner__repo` lower-cased and `<key>` is lower-cased, so two repositories or two spellings of a key never share a directory or a lock (**Changed, AF1-3**). One file per attempt, so no attempt overwrites another's record. Writes are
read-modify-write under the key lock, then temp file plus rename.

| Field | Type | Null | Written |
|---|---|---|---|
| key, attempt, target, repo (slug), remote_name (`origin`, or `cirun.remote`), toplevel, branch | string | no | create |
| pid, created, session_id | int, ISO-8601 UTC, string | session_id only (no CLAUDE session) | create |
| pid_start | string (`ps -o lstart=` of pid) | yes (records written before it never get signalled) | create |
| deadline | ISO-8601 UTC | no | create = created + 20 min (snapshot, scan, push, dispatch, first queue); at `running` = first job start + 10 min + timeout + 300 s + 20 min |
| sha | string | yes until step 2 | step 2, before the push |
| run_id, url | int, string | yes until found | `dispatched` |
| status | string | no | every transition |
| superseded_by | {key, attempt, sha} | yes | by the newer attempt (step 6) |
| exit, reason, finished | int, string, ISO | yes until terminal | terminal |
| failed, no_report, duration_s | list, list, float | yes | terminal, only when a valid result exists |
| errors | list of strings | yes | terminal: each GitHub or git error of the attempt in order, the retried ones included; for `push_refused` the end of git's output (often the repository's own pre-push check). Passwords in addresses are hidden |
| run_attempt | int | yes | when the run completes: the GitHub run attempt whose summary cirun accepts (spot reruns raise it above 1) |
| parts | {repo, tree, target, args, shards, runson} | yes (records written before 2026-12-28 are never reused) | step 5b, for each attempt that gets there; `runson` is `""` when the variable is not set and null when GitHub gave no answer |
| parts_sha256 | string | as `parts` | with `parts`: SHA-256 of their JSON with sorted keys; `parts` that do not fit it prove nothing |
| reused_from | {key, attempt, sha, finished} | yes | terminal, only for a reuse |
| cleanup | `done`, `pending`, `not_needed` | yes until step 11 | step 11; the sweep moves `pending` to `done` |

Status moves only forward: `pushing` -> `pushed` -> `dispatched` -> `running` -> one terminal value. Any non-terminal status may jump straight to a
terminal one. Terminal values: `passed` (exit 0), `failed` (1), `superseded` (3), `timeout` (124), `unavailable` (75, reason set), `error` (2 or
70), `interrupted` (130), `swept` (exit null, reason `swept:<last status>`). A **live** attempt = non-terminal status AND pid alive AND the pid's current start time equals `pid_start` (a recycled pid counts as dead; a record without `pid_start` is never signalled).

## 9. Supersede and the 24-hour sweep

**Superseded callers.** cirun does not follow the newer run. A caller that gets 3 may re-run once. plan-execute gates (s04) pass `--key` =
`sha1(toplevel + "\0" + session_id + "\0" + target)[:12]`, so two plan sessions never supersede each other; only a session's own re-run supersedes it.

**Sweep**, run at every cirun start and by the reaper (s05). The automatic sweep at every cirun start, local and remote, is skipped when `GOVRUN_STATE_DIR` is set, so test
runs never cancel real runs or delete real refs; an explicit `cirun --sweep` always runs (it works on the repository it is called in and on every ledger under the state directory).
- Local, non-terminal attempt whose pid is dead and whose deadline passed: if its run (run_id, or the step 8 lookup when only `sha` is set) is
  queued or in progress (or cannot be looked up), cancel it and leave the file for the next sweep; a ref whose run has not ended is never deleted. Once no run is queued or
  in progress, lease-delete the ref with the recorded sha (step 11 form) and set status `swept`. **Changed, AF1-6:** when that delete fails, the attempt still ends as `swept` (exit null, reason `swept:<last status>`) with `cleanup: "pending"`, so the next rule retries it; a ref already gone counts as deleted; an attempt with no `sha` never pushed and gets `cleanup: "not_needed"`.
- Local, terminal attempt with `cleanup: "pending"`: first look at its run; **Changed, AF1-7:** if the run is still queued or in progress (or cannot be looked up), cancel it again and keep the ref (a pending cancellation is renewed, not raced); otherwise retry the lease delete at any age; success sets `done`. A terminal file is deleted only when
  `finished` is more than 24 h ago and `cleanup` is not `pending`. **Changed:** only a reuse and an attempt that ended with no verdict before cirun knew a run are
  deleted. Every other record, also one without `parts`, moves to `<key>/old/` for 32 days, because step 5b needs it. No other reader looks there.
- Remote, for `git ls-remote origin 'refs/heads/cirun/*'`: the age comes from the timestamp in the attempt segment of the ref name (push time;
  ls-remote gives no dates, commit dates lie for public HEAD pushes). A ref is deleted only when it is older than 24 h AND `gh run list -b <ref
  branch>` shows no run in progress or queued, using the lease form with the sha ls-remote returned. 24 h exceeds the largest possible attempt
  (20 min + 10 min + 7200 s + 300 s + 20 min, about 2 h 55 min), so a live run is never swept.

## 10. Local-fallback rule

**Changed (2026-12-27, owner decision A1):** a `network` or `auth` error is not an answer yet. cirun repeats the same call every 15 s for about
2 minutes (visibility, `git fetch`, dispatch, run lookup, status polls), then 75 stands as before. Why: all 5 such errors came at a call that is
safe to repeat, 2 of them cancelled an AWS run that was working, and two plan checks then ran here for 134 and 62 minutes. A dispatch is repeated only
after a lookup finds no run; the workflow's concurrency group cancels an older twin. A missing `gh` fails at once.
**Changed (2026-12-27, owner decision C1):** once the run exists, its status polls and the download of its result wait up to 30 minutes for the
connection; the calls before that keep 2 minutes. Why: at 11:01 that day the 2 minutes ended, and the run had passed at 10:59.

Only exit 75, or a caller preflight that shows the lane cannot reproduce the local run, may trigger a local run, and the caller logs the `reason`.
**Changed (2026-12-02, plan ci-off-the-mac s04):** the fallback runs the caller's OWN gate argv and cwd (from its gate registry), once, in its
checkout. It never reads `argv` or `cwd` from the target file, which belongs to the tree under test. It runs through `govrun -- <argv>`, so it
queues for the Mac's slot, unless that argv calls govrun itself. The checkout may hold untracked files the snapshot left out; that difference is
accepted because the local run sees the more complete tree.
A target `argv` never calls govrun: it runs on AWS, where there is no slot.
The one exception to "every other code is final": a gate with `remote_rerun_local` runs its local argv once after exit 1; the local run decides, and both results are recorded.
`stdout` and `stderr` of that result are the local run's alone, because the gate's `expect` is checked against them and an AWS link must not satisfy it. The AWS status and link are in `run_url`, `remote_exit` and `reason`; a fallback's reason is in `reason` and `note` (`<why>: ran locally`), both logged in `gate_remote`. The AWS failed ids and excerpt are not copied into that result.

## 11. One template, one installer, one check 

**One template.** scripts/cirun_template.yml is the workflow every repository uses. Everything in it is the judge (sections 4 and 5: input checks, shard runner, summary) and is
byte-equal in every repository, except the machine of the jobs (`runs-on:`) and two stretches that belong to the repository: the shard job's `services:` (between its `timeout-minutes` line and `strategy:`) and the setup
steps (between the checkout and the step "Run the target"). There are no marker lines, because your-private-harness's own .github/workflows/cirun.yml had none and its blob must not change: a changed blob
stops every run until it is on the default branch. test_cirun_init.py proves the template, given that file's two stretches, makes the file byte for byte.

**`cirun init --repo PATH [--runner LABEL] [--target NAME=COMMAND]... [--gate GATE=TARGET]...`** writes three things and prints a diff of each change before it writes:
1. `.github/workflows/cirun.yml`: the template, with the repository's own two stretches kept when the file exists. A changed block is never overwritten; a stale judge part is refreshed. A file with no recognisable repository part is refused (exit 2, nothing written).
2. `.claude/cirun-targets.json`, only when absent: one `default` target (`make test`), the one that `cirun` runs without `--target`, or one target per `--target NAME=COMMAND` (run with `bash -c`, report `none`: a build or an acceptance check, not pytest).
3. For each `--gate`, three lines in `.claude/eval-gates.json`: `remote`, `remote_timeout` (the target's timeout) and `remote_pin` (the target's argv and cwd), inserted after the gate's opening line; the rest of the file is untouched. A gate that already declares `remote` is left alone.
`--runner` names the machine: `ubuntu-latest` (GitHub's own), the label of your own runner, or `aws` (RunsOn, the default). A refresh without `--runner` keeps a label that is not RunsOn's.
It never commits and never pushes. It prints the default branch of origin (read from origin, so `master` works) because the workflow only counts once it is on that branch. A gate without `remote` keeps the local run (test_a_gate_without_remote_does_not_touch_cirun).

**`cirun doctor --repo PATH`** prints one line per check (`ok`, `MISSING` or `unknown`): targets valid; workflow on origin's default branch; its judge part equal to the template; gitleaks (installed by the workflow and on PATH here); all jobs name the same machine (and which one); the repository block reads no `secrets.`;
every gate with `remote` has a `remote_pin` equal to its target. It does one `git fetch origin <default branch>` and writes nothing else. Exit 1: something is MISSING. Exit 4: nothing missing, but a check could not be read (origin unreachable). Exit 0: all ok.
The RunsOn app's access to the repository cannot be read from here: that line (only for a repository on RunsOn) is always `unknown` and advisory (it does not change the exit code); a green run is the proof.

## 12. The AWS cost limit (cirun_cost.py)

**This is a stop for session runs, not a hard limit for the bill.** Merge runs and CI go on, so the month can pass the limit.

- **Limit:** $300 a month. Only the owner raises it: `git config --global cirun.costLimit <dollars>`.
- **`cirun status`** prints the month so far, a straight-line forecast, the three largest causes (repository and workflow) and the limit.
- **`cirun status --refresh`** asks AWS Cost Explorer (cost tag `stack=runs-on`). A question costs $0.01, so it asks at most once in 20 hours. A failed call keeps the old answer. $0 counts as no data, because the tag can be off. Nothing else in cirun asks AWS. The gate runner calls it before a gate goes to AWS, with a limit of 10 seconds.
- **Month so far:** the saved answer, plus an estimate for the runs that this Mac started since then (number of runs x median price of a run in that repository). Cost Explorer is about one day late, so the runs of yesterday and today count. A new month starts at zero.
- **Starts:** `<state>/cirun_cost/state.json`. An attempt writes a reservation before it reads the sum. It becomes a start when GitHub accepts the run, and is removed when there is no run. A reservation older than 30 minutes does not count.
- **Kind of run:** the gate runner sets `CIRUN_RUN_KIND` to `land` (session id starts with `land:`) or `session`. No value counts as `session`.
- **Faults:** a saved record that is not as written is dropped, so a damaged answer counts as no data. A failed write never changes a refusal and never fails a run. The sum is rounded to a millionth of a dollar before it is compared.
- **Warnings** are lines on stderr that start with `cirun: warning:`. The gate runner prints them again, because it captures cirun's stderr.
- **At 80%:** one warning a day. **At 100%:** every run that is not `land` exits 75 `cost_limit`, before it cancels an older run and before it pushes, and section 10 runs it here. A reused pass costs nothing and is looked for first.
- **No saved answer, or one older than 3 days:** no stop, one warning a day.

## Probes

P1 gh 2.103.0 (latest 2.106.0). P2 `gh workflow run` help says it prints the run URL "if available"; not seen live (no paid dispatch), and step 8 does
not rely on it. P5 all push triggers filter to main/master. P6, P6c snapshot leaves HEAD, index bytes and porcelain
identical; tracked mode omits untracked files, -A adds them. P9 `~/.machine-governor` exists. P10 `gh run list` has `-b`, `-c SHA`, `-e`, `-w`, `-R` and
headSha/headBranch fields. P11 scratch remote: lease delete with a wrong sha refused ("stale info", exit 1), right sha deleted (exit 0).
P13 gitleaks 8.30.0: -A snapshot with a fake token found 1 leak (exit 1); tracked-only snapshot
clean (exit 0). P14 no `cirun/*` refs on either remote today. P15 linked worktree: index resolves to `.git/worktrees/linked/index` (`.git/index` is
absent there); the snapshot left HEAD, index bytes and porcelain identical in the linked worktree and in the main checkout. P16 a fake token in an
unpushed parent commit: `HEAD..<snap>` scan clean (exit 0), `<snap> --not --remotes=origin` scan found 1 leak (exit 1). P17 `git ls-remote origin
'refs/heads/cirun/k1/*'` listed the two k1 attempts and not k2 or k1x. P18 after `git remote set-url --add --push` twice, `--all` printed 2 URLs
while plain `get-url --push` printed 1. P19 no workflow in either repo has create or delete triggers; every push trigger has a branches filter.

## Changes after review

Gate 1 (both reviewers FAIL): (1) immutable attempt id, per-attempt ref, summary sha/attempt check; (2) exit table completed (70, 130, external
cancel, partial results, SIGTERM, JSON for every exit); (3) destination always `origin`, `-R <slug>` everywhere; (4) per-attempt ledger with types
and transitions; (5) input tables for CLI, target file and workflow; (7) untracked files excluded by
default, gitleaks scan, refs do not erase objects; (8) trusted judge on the workflow blob; (9) sweep from ref-name age, lease delete; (10) exact
fallback cwd and argv; (11) `superseded_by` and per-session plan keys; (12) `push_refused` as its own reason, hook unchanged.

Round 3, owner decision AF1, built and tested in s02 (scripts/cirun.py, cirun_lib.py, test_cirun.py, test_cirun_checks.py):
1. `--timeout` is a validated workflow input (sections 1, 4, 6 step 8). 2. Fetch and push URL resolve to one slug, else `ambiguous_remote` (section 6).
3. Identity = slug + lower-cased key for ledger path, concurrency group, sweep (sections 4, 8). 4. Parsed-YAML trigger check (section 4).
5. Only a greater attempt id may mark or cancel an older one (section 6 step 6). 6. Sweep outcome when the lease delete fails (section 9).
7. Cleanup retry renews a pending cancel before deleting (section 9). 8. External cancel vs superseded: a newer attempt counts only if it pushed (section 2).
Build notes: the run is found with `gh run list` (step 8), the printed URL is not read; a public dirty tree stays 75 `public_dirty` (the caller then runs locally); test hooks `CIRUN_POLL_S` (poll seconds, default 15).

Round 2 (Claude 12/12 fixed with 5 new findings; Codex FAIL):
- A. New target field `report` (`pytest` or `none`); the workflow appends extra args, shard args, then `--junitxml`; shards > 1 need `pytest`;
  `no_report` lists failed shards that wrote no JUnit; example fixed (sections 3, 5).
- B. Newer-attempt check uses the ledger directory and `git ls-remote origin 'refs/heads/cirun/<key>/*'`, not `gh run list -b` (section 2, P17).
- C. Attempt ids taken under the key lock in start order; only newer cancels older; ownership re-checked before push and dispatch (steps 1, 6-8).
- D. Queue and test clocks per job; queue time never gives 124 (section 2).
- E. Index path from `git rev-parse --git-path index`; linked-worktree probe P15 (step 2).
- F. Push-trigger check over every snapshot workflow, new 75 reason `push_triggers_workflow` (section 4, P19).
- G. Secret scan covers `<sha> --not --remotes=origin` (step 5, P16).
- H. `sha` recorded before the push; cleanup failure keeps the verdict, sets `cleanup: "pending"`, sweep retries (steps 2, 11, section 9).
- I. Workflow `bad_input` checked right after summary.json parses, runs cleanup, ledger `error`; precedence says which 2 (sections 2, 5).
- J. One push URL or exit 2 (P18); target file checked after snapshot, before push; `public` is a boolean; `superseded_by` holds key; sweep never
  deletes a ref whose run has not ended, and the whole sweep skips under GOVRUN_STATE_DIR (sections 1, 3, 6, 9).
- K. Judge logic inline in the workflow file, outside actions pinned by sha (section 4).
