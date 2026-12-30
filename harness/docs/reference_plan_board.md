# Plan Board Reference

Plan Board is the cross-repo meta-planner CLI and local dashboard. It scans configured workspace roots at depth `0..2`, deduplicates Git worktrees by canonical common directory, classifies every plan into a 7-state lifecycle, schedules conflict-free parallel execution waves, and provides fail-closed closeout workflows.

## Commands

Run from this repo with `scripts/plan-board` or from any working directory with `~/.claude/scripts/plan-board` (deployed by `gearbox deploy`):

```sh
scripts/plan-board status
scripts/plan-board status --json
scripts/plan-board render
scripts/plan-board render --output ~/.gearbox-state/plan-board/index.html
scripts/plan-board open
scripts/plan-board open --output ~/.gearbox-state/plan-board/index.html
scripts/plan-board serve
scripts/plan-board serve --open --port 0
scripts/plan-board serve --port 8765 --output ~/.gearbox-state/plan-board/index.html
scripts/plan-board reconcile
scripts/plan-board reconcile --json
scripts/plan-board close <slug-or-path> --note "Merged in PR #123"
scripts/plan-board close <slug-or-path> --note "Verified obsolete" --force
scripts/plan-board supersede <slug-or-path> --by <replacement-ref> --reason "Replaced by v2"
scripts/plan-board supersede <slug-or-path> --by <replacement-ref> --reason "Replaced by v2" --force
```

Cwd-independent invocation (works from any directory):

```sh
~/.claude/scripts/plan-board status
~/.claude/scripts/plan-board serve --open
```

Global flags (accepted before or after any subcommand):

```sh
scripts/plan-board --roots ~/code --roots ~/projects status
scripts/plan-board status --cache-path ~/.gearbox-state/plan-board/cache.json
scripts/plan-board status --no-cache
```

- `--roots DIR`: repeatable workspace root override (defaults to `~/.gearbox-state/plan-board/config.json` `roots`, or `~/code`, `~/projects`, `~/src`, `~/orca/workspaces`).
- `--cache-path PATH`: override stat-signature cache file (default `~/.gearbox-state/plan-board/cache.json`).
- `--no-cache`: bypass persistent cache without reading or modifying it.

### Slug vs. Path Resolution for `close` and `supersede`

`close` and `supersede` accept a bare slug only when it matches **exactly one** canonical discovered plan across the active roots. If multiple plans share a slug across different repos, the CLI exits non-zero, lists every candidate canonical path, and requires an explicit `<plan-dir>` path — even when `--force` is passed.

### Local Server (`serve`)

`scripts/plan-board serve` binds strictly to `127.0.0.1` (default `--port 0` selects an ephemeral free port and prints the bound URL once). Mutating `POST` routes require same-origin `Host`, `Origin`, `Sec-Fetch-Site`, and an in-memory per-start CSRF token.

## 7-State Lifecycle

States are evaluated in strict precedence order (highest first):

1. `closed` — Terminal closeout marker (`<plan-dir>/CLOSEOUT.md` or `<plan-dir>/SUPERSEDED.md`), retired/abandoned worktree state, or all sessions terminal with no outstanding unlanded isolation claim.
2. `needs_closeout` — All sessions are terminal, but an isolation claim exists without a completed land+finish record (or sidecars are unreadable). Run `scripts/plan-board reconcile` to classify into `merged_zombie`, `unmerged_parked`, or `stale_abandoned`.
3. `in_flight` — Any session is active (`DOING`, `AWAITS_REVIEW`, `BLOCKED`, `PARTIAL`), partial progress exists (`0 < done < total`), halt is set in `<plan-dir>/run_state.json`, or a live host-aware `<plan-dir>/.lock` is held.
4. `harden_blocked` — Hardening ran and reported remaining blockers or `recommend_exit_now`.
5. `harden_stale` — `<plan-dir>/spec.json` changed after the last hardening pass.
6. `unhardened` — No valid hardening record in `<plan-dir>/spec.json` or `<plan-dir>/PLAN-HARDEN-SUMMARY.md`.
7. `ready` — Hardened with zero blockers and ready for wave scheduling.

## Wave Scheduling Rules

- Only `ready` plans with resolved dependencies and readable relations enter execution waves (`Wave 1`, `Wave 2`, ...).
- Plans in the same wave have **zero** pairwise conflicts:
  - **File-touch conflict**: two plans in the same repo touch overlapping paths or globs.
  - **Repo-level conflict**: two plans overlap on `target_repos` or target each other's primary repo.
  - **In-flight conflict**: any `ready` plan with a file or repo conflict against an `in_flight` plan starts at `Wave 2` or later. Any `ready` plan with an open (`!= closed`) `depends_on_plans` prerequisite — including `ready` or `in_flight` — stays in **Blocked Ready** (outside all waves) until that prerequisite is `closed`.
- Deterministic tie-break order: priority (`P0` < `P1` < `P2` ...), fewer sessions first, older `created` date, `slug`, `repo_id`, canonical root.
- Dependency cycles, missing/ambiguous dependencies, unknown/ambiguous `target_repos`, or unreadable `<plan-dir>/spec.json` place affected `ready` plans into **Blocked Ready** (or pause wave emission when `scheduling_unsafe` is set).

## `target_repos` and `depends_on_plans`

Declare cross-repo scope and ordering in `<plan-dir>/spec.json` (or `<plan-dir>/manifest.json` when `<plan-dir>/spec.json` is absent):

```json
{
  "target_repos": ["your-private-harness", "example-site"],
  "depends_on_plans": ["other-plan-slug", "example-site/upstream-plan"]
}
```

- `target_repos`: repo names (case-insensitive, optionally mapped via `repo_aliases` in `~/.gearbox-state/plan-board/config.json`) or canonical repo paths.
  - If several checkouts share a name, the board checks the approved `spec.json` and `manifest.json` for the same session, writable root and file.
    Only a ready plan with a current review and one matching checkout can use this evidence.
    The board keeps every matching checkout in conflict checks. This changes scheduling only. It grants no permissions and changes no aliases.
    Missing or conflicting evidence keeps the plan blocked.
- `depends_on_plans`: bare slug (resolved in the same repo first, then globally if unique) or `<repo>/<slug>`. Closed dependencies are already satisfied and do not block scheduling.

## Untracked Markers and `retire-plan`

`close` and `supersede` perform fresh (cache-bypassing) Git reconciliation and refuse to write if candidate tips are unintegrated or worktrees are dirty (unless `--force` is explicitly passed). When permitted, they atomically write `<plan-dir>/CLOSEOUT.md` or `<plan-dir>/SUPERSEDED.md` in `primary_plan_dir` only.

- The written marker file is **untracked** in the target repository's Git working tree; Plan Board never runs `git add` or `git commit`.
- If active worktree isolation (`<plan-dir>/_plan_worktree.json`, shared `<git-common-dir>/plan-state/<slug>/worktree.json`, or `<plan-dir>/.lock`) exists, the CLI prints the exact `python3 skills/plan-execute/scripts/run.py retire-plan <plan-dir> --reason=...` command for you to run when ready.

## Rollback / Undo

Close and supersede never rewrite Git history or mutate `<plan-dir>/manifest.json` or `<plan-dir>/PLAN.html`. To undo a closeout or supersede:

1. Delete the untracked `<plan-dir>/CLOSEOUT.md` or `<plan-dir>/SUPERSEDED.md` file.
2. Re-run `scripts/plan-board status --no-cache` (or `scripts/plan-board render`) to recompute the plan's state and wave placement.
