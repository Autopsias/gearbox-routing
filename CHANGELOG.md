# Changelog

All notable changes to the Gearbox routing policy and framework. Format follows
[Keep a Changelog](https://keepachangelog.com); versioning rules are in
`docs/VERSIONING.md`.

## [Unreleased]

### Added (Windows with WSL 2, 2026-12-31)
- **Gearbox runs on Windows with WSL 2.** [The first steps on Windows](docs/INSTALL.md#on-windows) are in the
  install guide.
- Each change now runs through the same checks [on a Windows machine](.github/workflows/windows.yml), in
  Ubuntu in WSL 2.

### Added (modules in every agent, 2026-12-31)
- **`./install-module --agent codex`, `antigravity` or `other`** installs a module for that agent.
  Codex gets the 21 skills that have a Codex version. Each other skill and command gets a short file in
  `~/.agents/skills`, the folder that Codex, Antigravity, Cursor, Gemini CLI, GitHub Copilot and
  OpenCode share. All agents use one copy of the files.
  [Details](docs/INSTALL.md#modules-in-each-agent)
- **The first plan in Codex or Antigravity** has [its own section](docs/FIRST-PLAN.md#in-codex-or-antigravity).

### Changed (what the guides say about Gearbox, 2026-12-31)
- **The [README](README.md)** says what you can achieve with Gearbox, and in which agent, before it says how
  it works. [Get started](docs/GETTING-STARTED.md) now starts with a skill that works in every agent.
- The guides and the module pages speak of your agent, not only of Claude Code. What works only in Claude
  Code says so.

### Fixed (plan pipeline, 2026-12-31)
- The [plan pipeline](docs/modules/plan-pipeline.md) now installs the file that Antigravity and Claude
  Code on Z.ai models read before they run a plan. It was missing.

### Added (Linux jobs, and the page of the Run Board) (harness sync of 2026-12-31)
- **Scheduled jobs run on Linux too.** The jobs of [Run Board](docs/modules/run-board.md#scheduled-jobs),
  [agent janitor](docs/modules/agent-janitor.md) and [follow-ups](docs/modules/follow-ups.md) use
  systemd timers on Linux and launchd on macOS. The commands are the same.
- **`/coordinate` works without Orca.** A running `/coordinate` session takes the answers that you
  give on the page to the sessions that asked. [What Orca adds](docs/modules/run-board.md#with-orca).
- The README shows the [building](docs/modules/run-board.md#your-plans-as-a-building): the plans of a project as
  floors, and its requirements as blocks.
- **New look of the Run Board pages and of the plan page.** The [Today page](docs/modules/run-board.md#the-today-page)
  starts with the coordinator and its buttons. Your tabs are cards, and each plan opens on the
  same page. The page of a plan (`PLAN.html`) has the same look. Run Board also
  shows your older plans in it, and does not change their files.
- **The page of a project shows its prototypes:** the result of each one, and a button that opens it.
- **Two buttons for a requirement that failed:** mark it for the next plan, or start a session for it.
- **The Follow-ups page** groups the checks by date, and shows apart the ones that repeat and
  the ones that you can probably drop.
- `modules_only` in `fleet.config.json` stops notices about parts that you did not install. New
  setups have it. In an older `fleet.config.json`, add `"modules_only": true`.

### Changed (2026-12-31)
- **The README** says first what Gearbox is, then shows a run where a check refuses “done”.
- **Each module page** gives its cautions before the install steps, and its list of files at the end.
- Commands and tables that were cut on a normal screen or on a phone are now complete.
- The guides now say the same about an own policy file, about Linux, and about what leaves your computer.

### Fixed (2026-12-31)
- The daily clean-up of [Repo tidy](docs/modules/repo-tidy.md) removed no finished worktree on a
  computer without Orca. Now it does, and an Orca that does not answer still stops it.

### Changed (all guides and module pages, 2026-12-30)
- **New [README](README.md) and [documentation index](docs/README.md).** The first page says what
  Gearbox does, shows it, and gives the first install in three lines.
- **New guides:** [your first plan](docs/FIRST-PLAN.md), [what each part sends](docs/PRIVACY.md) and
  [troubleshooting](docs/TROUBLESHOOTING.md), sorted by the message that you see.
- **All module pages have one form:** what it does, what you say, how to check it, how to
  remove it, and its cautions.
- **[The list of all parts](docs/CATALOG.md)** has one plain line for each part and says who
  starts it, you or Claude.

### Added (safer updates, 2026-12-30)
- `./install-module` saves a copy of each file that it changes, in `~/.claude/gearbox-backups/`.
  Before, an update replaced a file that you had edited, without a copy.
- **[Council](docs/modules/council.md) and [Repo review](docs/modules/repo-review.md)** read the
  names of your clients from `~/.claude/client-names.txt`. An update keeps this file. If you typed
  names into `client_names.py` or `review_packet_policy.py`, move them to the new file first.
- **[Plan pipeline](docs/modules/plan-pipeline.md)**: the normal install now has the Codex review
  scripts and the method for prototypes. Before, a review check could not start without the
  optional parts.

### Fixed (guides and checks, 2026-12-30)
- The weekly staleness job reported success when the check failed. It now opens the issue.
- A plan run says `routing v2.11.0`, not `routing vNone`.
- The label "You are here" on a plan page is readable in dark mode.
- A trial install inside the clone no longer blocks `scripts/update.py`.
- The project page of the [Run Board](docs/modules/run-board.md) opens at once with the last facts and
  reads new ones behind the page.
- New tests: each link to a heading works, and each routing example in the README equals the policy.

### Added (two tools that now work for each user, 2026-12-30)
- **[Open plans](docs/modules/plans-tidy.md)** (`/plans-tidy`), a new module: one numbered order and
  one local page for the open plans of all your repos. `plans_scan.py --init <folder>` finds the
  plans that you already have. It works with or without the Orca app.
- **[Remote test runs](docs/modules/remote-tests.md)**: `cirun init --runner ubuntu-latest` uses
  GitHub's own machines, and `--runner <label>` your own runner. AWS is now one choice of three, and
  the AWS cost limit counts only runs on AWS.
- **[Run Board](docs/modules/run-board.md)**: one page for each project, with its plans, its
  requirements and what waits for you.

### Fixed (2026-12-30)
- **[Plan pipeline](docs/modules/plan-pipeline.md)**: a fresh install could not run or show a plan
  (`FileNotFoundError: … merge_when_green.py`, since 2026-12-12). The card now copies all files that
  the pipeline loads, and a test builds and reads a plan from an installed copy. If you installed it
  earlier, run `./install-module plan-pipeline` again.

### Added (eight new modules, 2026-12-30)
Parts that were private until now. Each has a module card, and nothing starts by itself:
you install a module, and each scheduled job is a separate step.
- **[Council](docs/modules/council.md)** (`/council`): asks Claude, Codex and Gemini the
  same brief and compares the replies.
- **[Spec builder](docs/modules/spec-builder.md)** (`/spec-builder`): writes a vision, a
  brief, requirements, an architecture or a business case with you.
- **[Video creator](docs/modules/video-creator.md)** (`/video-creator`): makes a narrated,
  fact-checked video from a text or a topic.
- **[Run Board](docs/modules/run-board.md)** (`run-board`, `fleet`, `/coordinate`): local
  pages for what waits for you, plans, test runs, repos and money.
- **[Follow-up ledger](docs/modules/follow-ups.md)** (`/followups`): dated checks that
  outlive the session that made them.
- **[Remote test runs](docs/modules/remote-tests.md)** (`cirun`): runs a repo's tests on a
  fresh AWS machine. It costs money in your own account.
- **[Repo tidy](docs/modules/repo-tidy.md)** (`/repo-tidy`): finds what is not merged or
  left behind. A daily job that deletes finished worktrees is a separate step.
- **[Mac care](docs/modules/mac-care.md)** (`/mac-disk-audit`, `/mac-load-audit`,
  `memory_guard.py`): finds what fills or slows a Mac.

New in existing modules:
- **Repo health**: the weekly keep job, which repairs your repos through pull requests. It
  is off until you write two settings files.
- **Engineering skills**: `/mcp-review`. **Test and CI**: `/ci-speed`.
- **Trust layer**: two scripts that can ask a guest model of another vendor.

### Changed (routing policy v2.11.0 and `/repo-review`, 2026-12-30)
- **`/repo-review` is the author's present version.** You now choose which models review the
  repo, and it starts from what the repo's user wants to do. There is one copy, in
  `harness/skills/repo-review`; `install.sh` installs it from there. **Another
  vendor's reviewer reads your files**, so it asks for the list of reviewers first.
- **`claude/model-routing.yaml` → v2.11.0 (MINOR: new blocks).** `council_auto_policy` is off,
  and `client_model_approvals` is empty. No tier, model, effort or price moved. The updater
  keeps your own policy file, so copy the two blocks if you want them.
- `/plan-execute`: when the machine is overloaded and several sessions start together, each
  session's time limit counts from its own start. `session_scan.py` also reads Antigravity sessions.
- `harness/settings.json` wires the follow-up timer guard. It does nothing until you install
  the [follow-up ledger](docs/modules/follow-ups.md).
- The [agent janitor](docs/modules/agent-janitor.md) card now copies its two own jobs by name.
  Before, it copied the whole `launchd` folder.

**Not in this repo**
- The skills for the author's employer and clients, the author's writing voice, voice
  memos and private notes.
- `/clean-my-ai-harness` (no licence found) and three security skills of `/repo-health`
  that other projects wrote. Get those from their own projects.

### Changed (routing policy v2.10.0, 2026-12-30)
- **`claude/model-routing.yaml` → v2.10.0 (MINOR: model ids).** Each value was
  checked against the vendor's own pages on 2026-12-30. Anthropic:
  `claude-sonnet-5-6` / `claude-opus-5-6` replace `claude-sonnet-5-5` /
  `claude-opus-5-5` at the same prices. The default effort of Sonnet is now
  `medium` (it was `high`), so set the effort yourself. The 5.5 price rows stay, so
  old transcripts are still priced. OpenAI: `gpt-6.3-astra` replaces
  `gpt-6.2-astra` at the same price. Gemini and Z.ai: no change.
  No `task_classes` row or `effort.map` value moved. The new block
  `executor_policy.verification` says which vendor reviews a plan session.

### Changed (harness sync of 2026-12-30)
This sync carries the private harness changes from 2026-12-12 to 2026-12-30.

**Look at these before you update**
- **`agent-janitor` deletes session scratch folders after 2 days** (it was 14).
  Folders with git work that is saved nowhere else keep the 14 days. It now also
  deletes old pytest folders, old test homes, unused Docker build cache and
  bytecode of folders that no longer exist.
- **`govrun` has two slots of 4 workers** (it had one). The second slot opens only
  when enough memory is free. Its card says how to go back to one slot.
- **Two built-in trials of the plan tools are now off.** They gave some build
  sessions a lower effort level to collect evidence. One of them was on in earlier
  versions. Set `"active": true` in
  `harness/skills/plan-builder/references/build-canaries.json` or
  `harness/skills/plan-execute/references/live-splits.json` to use one.
- **Another vendor's model now reviews each plan session.** The `llm-review-*` gates
  of `/plan-execute` send work that Claude wrote to the Codex CLI. Before, Claude
  reviewed its own work. The updater keeps your own policy file, so copy the block
  `executor_policy` from `claude/model-routing.yaml` into it. Without that block, or
  without the Codex CLI, each of these reviews stops and waits for you.
- **No client is approved for a second vendor by default.** To let another vendor's
  model read a client's content, name the client and the vendor in
  `codex_peer.data_sensitivity_guard.client_model_approvals`.

**Plans**
- `/plan-builder` asks first which doubts need a small prototype
  (`harness/references/prototyping.md`), and warns when a session is too large or
  when another open plan changes the same files.
- `/plan-execute` checks a commit before it makes it, reviews before it runs the
  tests, stops a review after two repair rounds by default, and names every failed
  test. It can close a plan that a person merged by hand, saves files before it
  cleans a worktree, and prints where the time of a plan went.
- `/plan-execute --auto` lists before the first session each yes that the merge will
  need, so you can answer once. It also reports a worker that stopped working.
- `/plan-execute` warns before each session when the main branch changed the same
  files. It needs `harness/scripts/plan_board/` (two git helpers).
- A failed check that comes back twice no longer stops a plan when an optional part
  is absent.
- `/plan-execute` can run plan sessions on Google Antigravity (`agy`). It reads the
  provider `google` in `harness/model-routing.yaml`: the public Gemini profile, with
  the workhorse model as the cheap tier, because `agy` offers no Flash-Lite. If you
  keep your own `~/.claude/model-routing.yaml`, copy that profile into it.
- `harness/scripts/session_senders.py` names the services that can see a session's
  text. The runner reads it before a session opens private data.

**Reviews and reports**
- `/repo-health` measures which past faults a check would have caught, uses the size
  limits that a repo sets for itself, and reads the proof that a repo's own `verify`
  skill leaves.
- `/worth-adopting` can read an X post (`x_source.py`).
- `/tldr` and `/routing-update` now have their style files and scripts, which were
  missing in earlier versions.
- `/tldr` checks its fact sheet, `/trust-review` checks the premises of its digest,
  and `/cost-audit` shows what each skill run costs.
- `/improve` reads the whole session with `session_scan.py`, also after a
  compaction. Its hook now only writes signal files, and prints one line at session
  start when the last full run is more than 30 days old.
- `merge_when_green.py` refuses a merge when the base branch changed a file of the
  pull request after its CI run started, or when a plan's own checks failed.

### Changed (harness sync of 2026-12-12)
- Update installed routing profiles with `python3 scripts/update.py --apply --i-understand-this-mutates-live-home`.
  The updater keeps each profile's provider and routing policy.
- Include `/improve` and its Codex version `$improve-harness`, the GLM bridge, domain contracts and state machine audits.
- Restore missing dependencies for job management, compaction, and pull request checks.
- Recognize `requirements.lock` during repository reviews. Check for weaker assertions when reviewing Rust migrations.
- Refresh the Codex skill sync and add checks for Antigravity and Claude with GLM.
- Add the UI review agent. Update the module instructions for retired agents and the audio hook.
- Refresh the hook commands for the governor, plans, routing, refactoring and elapsed time checks.

### Changed (harness sync of 2026-11-30)
- **`PLAN.html` hardening readiness banner (`plan-builder` + `plan-harden`).**
  Every built or rebuilt `PLAN.html` now renders a 4-state readiness banner at
  the top of `<main>` above the status card: green (`Hardened · Ready to
  execute`), amber (`Hardened · Edited since hardening`, detected via canonical
  `spec_sha256`), red (`Hardened · Blocked`), or neutral (`Not yet hardened`).
  `build_plan.py --stamp-hardening '<json>'` stamps the `hardening` metadata
  into `spec.json` and copies it into `manifest.json`; older plans without the
  field fall back to parsing sibling `PLAN-HARDEN-SUMMARY.md`.
- Updated `harness/commands/plan-harden.md`, `harness/skills/plan-harden/codex/SKILL.md`,
  and `harness/skills/plan-builder/references/schemas.md` to stamp hardening
  metadata on the final rebuild.

### Changed (harness sync of 2026-11-29)
- Dropped three dead surfaces from the export: `harness/hooks/gearbox-drift-warn.sh`
  (expired), `harness/hooks/skill-eval-hook.ts` (not wired) and
  `harness/commands-archive/` (four retired commands). Remove your own copies if
  you installed them.
- The sync adds the `trust-run` Office fixture test and a table of contents in its
  `_evals.md`, so `scripts/check_inventory.py` no longer allowlists any file.
- `harness/hooks/verify-state-guard.py` now allows fixture writes under `/tmp`.

### Changed (export pipeline)
- `scripts/sync-from-claude.py` is split into `sync_scrub.py` (rewrites) and
  `sync_scan.py` (scan layers). The private provenance ledger row is now appended
  only after every scan is green. The exported policy's `consumers:` paths and
  the exported `CLAUDE.md.template` render command now name installed paths; both
  are in the 2026-11-29 harness sync below.

### Changed (routing policy v2.9.0, 2026-11-28)
- **`claude/model-routing.yaml` → v2.9.0 (MINOR: model ids and prices).** Each
  value was checked against the vendor's own pages on 2026-11-28. Anthropic: the
  apex example moves to `claude-fable-5-2` ($8 / $40), with a new price row (the
  `claude-fable-5-1` row stays so old transcripts are still priced). OpenAI:
  `gpt-6.2-sol` / `gpt-6.2-astra` replace `gpt-6.1-sol` / `gpt-6-astra`, also in
  `orchestrator_lane`. Gemini: `gemini-4-hydrogen` / `gemini-4-neon` replace
  `gemini-3.8-flash` / `gemini-3.1-pro-preview`; neither takes `minimal`.
  No `task_classes` row or `effort.map` value moved.
- **Staleness warning after 90 days.** `verify-routing.sh` now defaults
  `ROUTING_STALE_DAYS` to 90 (was 180), in line with the quarterly re-check that
  `docs/PROVIDERS.md` asks for.

### Changed (routing policy v2.8.0, 2026-11-27)
- **`claude/model-routing.yaml` → v2.8.0 (MINOR: model id).** The Z.ai example
  frontier tier moves from `glm-5.3` to `glm-5.4`. The ids were probed live on the
  vendor's Anthropic-compatible endpoint: there is no `glm-5.4-flash`, so the
  flash tiers stay on `glm-5.3-flash`.

### Changed (harness sync of 2026-11-28)
This sync carries the private harness changes from 2026-11-20 to 2026-11-28.
The routing policy (`claude/model-routing.yaml`) does not change.

- **CLAUDE.md export:** `harness/CLAUDE.md` is now exported as
  `harness/CLAUDE.md.template` (with internal marker comments stripped) so
  Claude Code does not auto-load it inside this repository. See
  [reference docs](docs/modules/reference-docs.md).
- **Skill hygiene and plan pipeline:** oversized skill files were split into
  focused reference docs with tables of contents, broken internal links were
  fixed, and `plan-execute` / `plan-builder` gained review-size, touch-guard,
  and land-regate helper modules.
- **General commands:** `harness/commands/improve.md` was removed from the
  export after `/improve` was promoted to a private skill. See
  [general commands](docs/modules/general-commands.md).

### Changed (harness sync of 2026-11-19)
This sync carries the private harness changes from 2026-11-18 to 2026-11-19.
The routing policy (`claude/model-routing.yaml`) does not change: it is an
example file, and its OpenAI ids stay examples.

- **routing-retro:** a proposal you reject is now recorded
  (`aggregate_outcomes.py --reject <id> --reason "..."`, into
  `rejections.ndjson`). The cell reads `rejected` until new evidence arrives,
  and a rejected downgrade also needs its newest 24 sessions at 90% or more
  first-try passes. See [routing skills](docs/modules/routing-skills.md).
- **CLAUDE.md:** a decision card now gives each option's outcome on today's
  data (for a threshold: when it would fire), not only the fault.
- **Codex runs:** the pin in the adversarial-review command, the memo-loop
  critique guide and the plan verify-loop reference moves from `gpt-6.1-sol`
  to `gpt-6.2-sol` (needs codex-cli 0.170.0). `codex_supervised.py` gains
  `--service-tier fast`; Codex drops a tier the account's plan does not offer,
  with one warning line.
- **plan-execute, Codex sessions:** a session pinned to `gpt-5.6-sol` is now
  refused as retired, never rerouted. Re-pin it with
  `plan-execute amend-session <PLAN_DIR> --session <SID> --model <M>`: `gpt-5.6-luna`
  for mechanical or standard builds, `gpt-5.6-terra` for an escalated build, and
  `gpt-6.2-sol` for judgement work, which is the lane default.
  See [plan pipeline](docs/modules/plan-pipeline.md).
- **plan-execute, review accept file:** when you accept a review finding on
  record (`_verify_state/<session>.accepted.json`), write the file after the
  session's closeout. The gate now warns on the convergence line when the file
  is older than the last closeout, because a dispatched session could have
  written it. It only warns; nothing is blocked.
- **repo-health:** the secrets-history check now starts each scan from a record
  this clone keeps inside `.git`, not from the committed `history.jsonl`, so a
  commit cannot move the start of the range. A fresh clone has no record and
  still starts from `history.jsonl`. See [repo-health](docs/modules/repo-health.md).
- **worth-adopting:** step 1 makes the run's worktree from `origin/main`, so a
  local checkout that is behind cannot miss an earlier run in the ledger.

### Changed (harness sync of 2026-11-18)
This sync carries the private harness changes from 2026-11-12 to 2026-11-18.
The routing policy (`claude/model-routing.yaml`) does not change. Each item
below is also in the module card that it names, in `docs/modules/`.

- **plan-execute:** answer a halted session by writing your reply to
  `_decisions/<session>.halt-<n>.md` and running `clear-halt --answer-file`;
  the session's next attempt starts with your words. The second clear of the
  same session needs `--cost-report`, and the third clear of a review halt takes
  only `--exit accept|split|escalate`. A closeout that arrives as bare JSON or
  HTML-escaped is now read. A land keeps your answers and the review passes
  when the default branch moved only in live-state or machine-churn files, a
  running land renews its lease, and the push happens in the same step as
  `land-ack`. A new git hook, `harness/githooks/pre-push`, makes a push to the
  default branch wait up to 300 s while a land pushes. See
  [plan pipeline](docs/modules/plan-pipeline.md).
- **turnend-guard hook:** it refuses a reply that says "Needs you: nothing"
  beside work the reply calls open, and a "Needs you" line that asks a decision
  but names no pick.
- **agent-elapsed-nag hook:** it also tracks background `Bash` commands, through
  a new `Stop` entry. The entry is in the [small hooks](docs/modules/small-hooks.md) card.
- **routing-cadence-check hook:** it prints one line when your last
  whole-history usage review is more than 30 days old.
- **repo-health:** the secrets-history check scans only the commits since the
  last scan and stops after 900 s as `pending`. The verify-command check fails
  when the test command cannot start. An unattended run never ends its turn
  while a background command runs.
- **worth-adopting:** the ledger is read and written only through
  `scripts/wa_ledger.py`. The skill looks for where an idea applies above the
  target repo, and `scripts/youtube_source.py` saves a video as a text source.
- **routing-retro:** a new trial report, `followup_fix.py`, lists the fix,
  revert and hotfix commits that follow each plan-session commit.
- **cost-audit and myusage-self-assessment:** `/cost-audit` trials one living
  report page. The usage digest counts only interactive sessions, skips
  temporary eval checkouts, and reports auto-mode refusals by reason.
- **trust-review:** the builder is `opus` and the reviewer is `sonnet` by
  default, and you can change the pair.
- **agent janitor:** a Codex broker counts as one process, and one with a
  missing working folder counts as dead.
- **codex_supervised:** Codex runs start with the Ref `Plans` MCP server off,
  because a read-only run had published repo details through it.
- **Git-safety rule:** it now says to read `origin/main` before you answer about
  the code, to fast-forward your checkout after a merge, and never to hide the
  output of `git commit`.

### Fixed (export)
- **Janitor install:** `agent_janitor.py` imports `janitor_codex_broker.py`, which
  the export did not copy, so the janitor failed to start. All three missing
  helpers are now exported (`janitor_codex_broker.py`, `improve_ask_picks.py`,
  `dyno_paths.py`), and the install lines in the cards copy them.
- **Quality checks:** `scripts/quality/check_types.py` was missing since
  2026-10-17, so `test_quality_checks.py` could not load.
- **Docs check:** `scripts/test_docs.py` now fails when `CHANGELOG.md` has no
  entry for the date of the last sync.

## [1.1.0] - 2026-11-12

### Added
- **Office trust layer:** new module `modules/trust-layer.md`. It ships `trust-run`,
  `trust-review` and the seven office sub-skills (`travel-class-router`,
  `office-source-packet`, `office-update`, `document-doctor`, `deck-architect`,
  `evidence-map`, `workbook-doctor`) together. Experimental. A second model reviews
  the file in a fresh context. Provider packs let you bind your own notes tool;
  the owner's private pack is not published.

### Changed
- **memo-loop:** its hand-off to `trust-run` now works, because `trust-run` is in the
  harness. It still works without it.

### Changed (harness sync of 2026-11-12)
This sync carries the private harness changes from 2026-11-09 to 2026-11-12.
The routing policy (`claude/model-routing.yaml`) does not change.

- **repo-health:** it is now the one front door for whole-repo reviews. Its design
  reviews are `refactoring`, `over-engineering`, `trust-ladder` and a new
  `test-value` review. `test-value` counts mocks and reach into private names per
  test file, measures per-test coverage on one suite, and judges at most ten tests
  that own no line of their own. A new `test.parallel-safety` check runs the suite
  in random order and in two workers, twice each, before you parallelise it.
- **declutter:** Claude can now start it, not only `/declutter`. It is the deep
  tier of the repo-health over-engineering review.
- **`/coverage`:** it ranks uncovered code by risk and covers the top gaps with the
  fewest tests, extending an existing test first. A coverage percent is a reading,
  not a target.
- **Job-governor hook:** its message now says to run heavy tests with
  `govrun --max-wait 0` in the background. Without `--max-wait 0`, an interactive
  job gives up after 120 s and exits 75, which is a queue timeout, not a test failure.
- **Git-safety rule:** a delete that is made reversible first (a saved patch, or a
  move to a kept folder) needs only a normal confirmation.
- **Export:** `scripts/sync-from-claude.py` now rebuilds `docs/CATALOG.md` after
  each sync, so a changed skill description cannot leave the catalogue stale.
- **Docs:** the catalogue now opens with every skill, command and hook grouped by
  what you want to do, under each module with its `./install-module` line. The
  README opens with a "Find what you need" table. The trust layer moves to
  "Review and decisions" in the module index. Short lines written for people
  come from `docs/catalog-lines.json`, so the skill descriptions Claude reads
  stay unchanged; the build fails if that file names a part that does not exist.

### Fixed (trust layer, before release)
- **evidence-map:** a packet source link under the confidence threshold is now held
  as a candidate for approval, not asserted as support.
- **evidence-map:** the gap review now sees a superseded packet source, not only a
  superseded workbook source.
- **office-update:** only an unchanged claim with a stable identity keeps its prior
  verdict. A new claim always goes back to review.

### Changed (harness sync of 2026-11-09)
This sync carries the private harness changes from 2026-10-31 to 2026-11-09.
The routing policy (`claude/model-routing.yaml`) does not change.

- **plan-builder:** `PLAN.html` is now state-first. A status card (percent
  done, the next session, open decisions) comes first; finished sessions and
  every TODO session after the next one fold to one row; the Operating Manual
  moves to the end. A BLOCKED session is always "next", because plan-execute
  stops on it. A request to "plan the repo-health fixes" now reads
  `repo-health/references/fix-plan.md` first.
- **repo-health:** `--plan` turns the report into one plan-builder plan.
  `references/accepted-risks.md` and `scripts/accepted.py` record risks you
  accept, so they stop failing the score. Red now means blocking only; an
  advisory failure is amber. Probes report the repo, not the probe folder, and
  quote the manifest folder in their commands. Deeply nested JSON is refused
  before the parser, which crashed the interpreter.
- **plan-execute:** new shared helpers `untrusted_block.py` (one fence for
  outside text put in a prompt), `latest_by_key.py`, `land_env.py`,
  `finish_repair.py`, `transcript_find.py` and `receipt_cmd.py`, each with
  tests. An unlabelled inline fix is refused. A resumed builder is charged
  only for its new work. `land` checks `python3` first, gives its probe 30 s,
  and no longer blames the base branch for its own failure. When land parks
  because a gate is also red on the base, both gate excerpts in the message
  are now fenced as data, like every other gate-output site.
- **routing-retro:** the decision card no longer offers options that went
  stale.
- **eli5, tldr:** labels fit a phone screen; the brief has a fixed stylesheet.
- **improve:** a triage prompt (`references/improve/triage-prompt.md`); the
  question check skips API-request lines.
- **worth-adopting:** reads every named reference before a verdict.
- **Pre-commit hook (`harness/githooks/pre-commit`):** runs `ruff` on the
  staged Python files, so a lint error stops the commit instead of a CI run.
- **Weekly drift script:** also asks each vendored skill (`vendor.json`) if
  upstream released new content.
- **Rules:** a timer ends a turn only when no other step toward the goal can
  run now; an eval or benchmark first proves it separates one known
  difference and prints its error, skip and at-cap counts beside the score;
  the watchdog note about background commands is corrected.

### Added (harness sync of 2026-11-09)
- **ui-craft** skill, with a new card ([UI design and review](docs/modules/ui-craft.md)).
  It designs and reviews any UI on Stageshow's rules. This repo does not ship
  Stageshow: `scripts/fetch_vendor.sh` downloads the pinned commit from
  `benjitaylor/skills` and refuses it if its tree hash differs, because some
  of Stageshow's artwork is not MIT.
- **`/improve` nudge** (`harness/hooks/improve-nudge.py`,
  `harness/scripts/improve_digest.py`): offers `/improve` at your third
  pushback, at session start when the last run is old, and once after a push,
  merge or deploy, with hints from a short Sonnet read of the session. Optional
  part of the [general commands](docs/modules/general-commands.md) card.
- **Usage logs** in the [small hooks](docs/modules/small-hooks.md) card:
  `skill-usage-log.py` (one line per skill call) and
  `instructions-inventory.py` (one line per loaded instruction file).

### Known limit
- `harness/skills/plan-execute/scripts/land_env.py` prints a setup command
  that uses the fixed folder `/tmp/ci-venv`. On a machine shared with other
  users, someone else could create that folder first. Use it only on a
  single-user machine, or edit `VENV` to a folder only you can write to.

### Fixed (harness test suites in this copy)
- `harness/hooks/dispatch-audit.py` and its self-check now ship. The harness
  `routing-retro` loads it, so its compaction report failed without it. The
  [routing skills card](docs/modules/routing-skills.md) now installs and wires it.
  It now exits 0 with no output. Before, it answered every Agent call with
  `permissionDecision: "allow"`, which skips your permission rules for that call.
- Tests that pin the original setup's routing policy or plan history now skip in
  this copy, which ships an example policy: 4 in plan-builder, 34 in plan-execute
  (46 with their variants). Each skip names its reason. The suites now pass here:
  plan-builder 159, plan-execute 1706, routing-retro 185.

### Added (simpler install)
- **`./install-module`** installs harness modules by name from their cards:
  `--list`, `--dry-run`, `--with-optional`, `--remove`, `--claude-home`. It
  copies the files, merges the hook entries into `settings.json` after a
  backup and never twice, runs only `mkdir`/`cp`/`chmod`/`cd` and `rm` inside
  the Claude home, and prints every other card step for you to run.
  `--remove` takes out only its `settings.json` entries and prints the card's
  delete steps.
- **`scripts/test_install_module.py`** installs every module into a scratch
  folder in CI, checks that installed Python files find their imports, that a
  second install changes nothing, that removal restores `settings.json`, and
  that each card's hook entry equals the one in `harness/settings.json`.
- README and INSTALL show the shortest commands: `./install.sh
  --accept-example-profile` to try the routing framework, and
  `./install-module <name>` for modules.

### Fixed (module cards found by the new install test)
- **govrun** did not install `govrun_cores.py`, `govrun_queue.py` and
  `govrun_python_m.py`, so the installed wrapper could not start. Its hook
  entry was also out of date (15 s timeout, pre-filter, `onFailure: block`).
- **plan-pipeline** did not install `resolve_route_demo.py`, which
  `resolve_route.py` imports.
- **small-hooks** hook entries now match the exported settings (file check,
  `*` matcher).
- Every hook fragment on a card is now a complete JSON object that you can
  merge as it is.

### Added (harness export 2026-10-29 and docs for new readers)
- **`docs/CATALOG.md`**: every skill, command, subagent and hook in `harness/`,
  one line each, with how you start it and its module card.
  `scripts/build_catalog.py` builds it from the files, and `scripts/test_docs.py`
  fails when it is out of date.
- **README**: who Gearbox is for and not for, what it costs to use, what is in
  the box, and what using each main module looks like.
- **New module: executive summaries (`/tldr`)**. It turns long sources into a
  one-page brief that puts the decision first, with a check that every number
  comes from its claim list.
- **Harness refresh** from the private source: the job governor's shared queue
  and core budget (`govrun_queue.py`, `govrun_cores.py`, `govrun_python_m.py`),
  `safe_json` and sensitive-path review in plan-execute, the exposed-repo route
  in repo-health, and fixes in the review gate, land, routing-retro and hooks.

### Fixed (docs)
- The repo-health card now says which third-party skills `--deep` needs that
  this repo does not ship, and how to add them.

### Fixed (trust review follow-up: should-fix items)
- **32 doc statements corrected against the code** across README, ARCHITECTURE,
  GENERICIZATION, INTEGRATION, METHODOLOGY, PROVIDERS, the routing guard README,
  the routing skills and 12 module cards: the guard's real modes and checks
  (default `--core`, `--strict` separate, no stamp or runtime-override check),
  which plan-harden lint flags block, how `run.py` uses the resolver, the
  `stuck` vs `stuck_after_escalation` actions, the staleness job, Exa's
  `agent_run`, and side effects several cards called "none".
- `claude/model-routing.yaml` → v2.7.1 (PATCH: comment only): the epic-dev suite
  ships under `harness/`; only its rows are dropped from this policy.

### Fixed (trust review of the public docs)
- **Plan escalation works in the exported harness.** `harness/model-routing.yaml`
  now names the Anthropic and Z.ai models with Claude Code's Task tokens
  (`haiku`, `sonnet`, `opus`, `fable`), the names plan-execute dispatches and
  escalates by. The export copied the public policy with vendor ids, so the
  runner found no rung and silently dispatched every session as authored; Z.ai
  sessions also lost their model. The export script now writes the tokens and
  stops if the expected lines are not there.
- **`--uninstall` restores only what `install.sh` backed up.** The installer now
  records every backup and every new file in `claude/.gearbox-install-ledger`.
  Uninstall used to copy back every `.bak-*` file anywhere under the target,
  other tools' backups included, and could restore a `CLAUDE.md` backup that
  already held the routing block.
- **Exit `2` now means nothing was written.** The installer renders `CLAUDE.md`
  on a scratch copy before its first write, so broken `ROUTING` markers refuse
  the run up front instead of after the files were copied.
- **A symlink to `~/.claude` under another name** now needs the live-home
  opt-in like the real path.
- **`/cost-audit` prices long Haiku 5.5 requests right.**
  `claude/model-routing.yaml` → v2.7.0 (MINOR: price data): the
  `claude-haiku-5-5` price row gains a `long_prompt` row. A request over
  100,000 prompt tokens bills whole at $0.50 / $2.50 per MTok. Per-dispatch
  plan costs still use the short rate, because a dispatch total cannot be split
  by request size. Known issue: the exported `routing-retro` scanner
  (`harness/skills/routing-retro/scripts/retro_scan.py`) expects the private
  flat `prices:` layout and stops on this repo's per-provider `prices:` block.
- **`/test-orchestrate` and the other chains call `/commit-orchestrate`** (and
  `/test-orchestrate`, `/ci-orchestrate`); they called underscore names that
  do not exist.
- **Docs corrected against the code:** the provider switch renders `CLAUDE.md`
  before the check; the installer's keep-or-replace rule for an installed
  policy; removal advice no longer deletes whole folders; the janitor's real
  limits (it refuses an oversized run) and its fourth delete path; Node.js for
  `/adversarial-review`; the safe-refactor hook has no approval step; the
  author-specific dangling-reference gate is no longer installed by default;
  and the leak runbooks no longer tell you to put a leaked identifier in the
  published `.gitleaks.toml`.

### Changed
- **`claude/model-routing.yaml` → v2.6.0 (MINOR: model ids).** Every example
  profile moved to the lineup current on 2026-10-09, checked against each
  vendor's own pages: Anthropic `claude-haiku-5-5` / `claude-sonnet-5-5` /
  `claude-opus-5-5` (Haiku 5.5 now takes the effort dial); OpenAI
  `gpt-6-luna` / `gpt-6.1-sol` / `gpt-6-astra`; Gemini `gemini-3.5-flash-lite` /
  `gemini-3.8-flash` / `gemini-3.1-pro-preview`; Z.ai ids unchanged. Tier
  prices updated to match. The resolver test for a tier with no effort dial now
  runs on the fixture profile.
- **README rewritten around what Gearbox offers.** Six areas with equal
  weight (routing, plans, review, repo health, session safety, cost), a "Works
  with" section for providers and harnesses (Claude Code, Codex CLI, any agent
  or CI job), the current models, and starting sets of modules. New page:
  [`docs/PLAN-FRAMEWORK.md`](docs/PLAN-FRAMEWORK.md) explains how a plan is
  built, checked and run.

### Added
- **Harness files that other harness files named but the export did not ship
  (2026-10-09):** the `govrun` enforcement hook and its parser
  (`hooks/governor-hook.py`, `hooks/governor_parse.py`), the test-gate
  discovery script for `/usertestgates` (`lib/testgates_discovery.py`), the
  git-safety playbook and the rules rationale (`docs/`), the front-door
  routing table (`SKILL-UNIFICATION-ROUTING.md`), the rubric's
  dangling-reference check (`skills/.s08-verify-dangling-refs.sh`),
  `scripts/improve_ask_classes.py`, `scripts/doc_check.py`,
  `scripts/gearbox-codex.py` and `epic-dev-assignments.yaml`.
- **Modular docs (2026-10-09).** A new install guide (`docs/INSTALL.md`)
  covers the routing installer step by step, including update and removal.
  A module catalogue (`docs/MODULES.md`) and 30 module cards
  (`docs/modules/*.md`) say, for each harness module, what it does, what it
  needs, the exact copy commands, the `settings.json` entries, how to check
  it, how to remove it, and what it does without asking. The README is
  shorter and starts with what you get. A docs check
  (`scripts/test_docs.py`, run in CI) fails on a broken relative link, on a
  card path that does not exist, and on a harness part that no card names.
- **Second harness refresh: new skills, hooks and scripts (2026-10-09).**
  - **Skills:** `adversarial-review`, `codex-skill-sync`, `cost-audit`, `eli5`, `janitor-status`, `janitor-stop`, `jev-fit-scan`,
    `memo-loop`, `mods`, `plan-harden`, `repo-health` and `worth-adopting`.
  - **Hooks:** guards that stop risky git and plan-state commands
    (`git-tree-guard.py`, `verify-state-guard.py`, `turnend-guard.py`), a nag
    for long-running agents, a routing-cadence check, and a context-compaction
    policy (`compact-policy.py` and its helpers). The agent janitor's session-end
    hook ships unwired: you opt in to it.
  - **Scripts:** the agent janitor, a machine governor (`govrun`) that queues
    heavy test runs, a code-quality ratchet (`scripts/quality/`), a supervised
    Codex runner, a memory-budget check, `model_prices.py` (prices by served
    model id), the status line script, and the harness's own route resolver.
  - **A rule** on keeping LLM reviews, gates and dispatched agents efficient.
  - **`harness/model-routing.yaml`** is now a copy of the public
    `claude/model-routing.yaml`, made by the sync script, so plan-execute and
    routing-retro find the policy and resolver where they look for them.
  - **Platform limits.** The agent janitor runs only on macOS (launchd,
    macOS `ps` and `lsof`), kills orphaned agent processes and deletes old temp
    files and Codex session logs without asking. `govrun` keeps its slot locks
    under your home directory (`~/.machine-governor`, or `GOVRUN_STATE_DIR`).
  - **Docs.** `ARCHITECTURE.md` §7 lists every hook `harness/settings.json`
    wires and links to the janitor's module card
    (`docs/modules/agent-janitor.md`), which holds the opt-in settings snippet
    for the session-end hook. The
    README has a short "What is new in the harness" section. `install.sh` is
    unchanged: it installs the routing policy only.

### Fixed
- **Dead references in the harness (2026-10-09).**
  - `/parallel` and `/user-testing` moved to `harness/commands-archive/`: the
    subagents they call were retired.
  - The retired `--loop` mode (its runner script was deleted in June) is gone
    from `/ci-orchestrate`, `/code-quality` and `/test-orchestrate`.
  - The `--strategic` modes now use subagents that exist
    (`ci-strategy-analyst`, and `general-purpose` for the docs step).
  - `/commit-orchestrate` no longer has `--skip-hooks`, which skipped the git
    hooks.
  - Every hook entry in `harness/settings.json` now checks that its file
    exists, so a deleted hook file no longer causes an error.
  - The safe-refactor hook names the `safe-refactor` agent; it pointed at a
    `/safe-refactor` command that does not exist.
  - The memo critic uses the current Codex model, `write-a-skill` counts 17
    rubric criteria, and a project-folder regex in `/improve` works for any
    user name.
  - A stale `harness/docs/reference_user_agents_and_commands.md`, left behind
    by an older export, is removed.
- **Wrong facts in the docs.**
  - `ARCHITECTURE.md` §1 put `agentic_build` on the frontier tier; the policy
    file puts it on `workhorse`.
  - `docs/HARNESS.md` said `~/.claude` is the copy you edit; the private
    source clone is, and `~/.claude` only fast-forwards from it.
  - The install examples in `docs/PROVIDERS.md` failed without
    `--accept-example-profile`.
  - `docs/INTEGRATION.md` said the routing guard checks `run.py`; only the
    harness copy of the guard does.
  - The README linked a release checklist that is not published.
  - `install.sh --help` described `--uninstall` wrongly.
- **`install.sh` now registers the two routing skills.** It put
  `routing-update` and `routing-retro` under `<home>/claude/skills/`, where
  Claude Code does not look for skills, so `/routing-update` and
  `/routing-retro` never appeared. They now go to `<home>/skills/`. The retro
  scanner finds the policy in either layout, and its skill calls the scanner
  through `${CLAUDE_SKILL_DIR}`, so it works from any project.
  `/routing-update` says to run it in a clone of this repo. A test
  (`scripts/test_install.py`) holds the new layout. An older install keeps
  its `<home>/claude/skills/` copies; delete them by hand.
- **Two security fixes in the refreshed harness.** `jev-fit-scan` deep mode
  no longer gives its judge web access, and it wraps all fetched web text in
  marked untrusted-data blocks that the agents are told never to obey. The
  agent janitor now refuses to delete anything under a scratch folder that
  another user owns or can write, which closes a symlink-swap attack on its
  cleanup.
- **`test_openai_deep_reasoning` passes.** It expected `medium` while the policy
  has always said `high` (`deep_reasoning` is `thorough`). The policy is the
  authority, so the test changed. CI now runs pytest on `claude/` and
  `scripts/`, so a failing test can no longer sit unseen.

### Changed
- **`claude/model-routing.yaml` → v2.5.0 (MINOR: prices).** Anthropic prices
  re-checked on 2026-10-09 against platform.claude.com/docs/en/about-claude/pricing.
  `claude-sonnet-5` corrected to $2/$10 (the planned $3/$15 rise was
  cancelled), and `model_prices` gains rows for `claude-opus-5-5`,
  `claude-sonnet-5-5` and `claude-haiku-5-5`, so `/cost-audit` prices current
  models instead of listing them as `NOT PRICED`.
- **`claude/model-routing.yaml` → v2.4.0 (MINOR: a new provider profile and
  additive blocks; no `task_classes` row moved).** Five lessons from a private
  deployment's history, written without its calibration data:
  - **`effort_policy`:** effort is a default plus escalation. At most one
    escalation-only rung sits above the standing map, and an optional apex model
    (`escalation.apex_model`) is reached only after the frontier tier's whole
    ladder has failed.
  - **`orchestrator_lane`:** a second vendor's model for independent review,
    named once; the peer lane points at it.
  - **`providers.zai`:** an effort-steep example profile next to the other three.
  - **`model_prices` and `cost_accounting`:** cache writes are billed above the
    input rate, so cost estimates must count them.
  - **ADR 0001** (`docs/adr/0001-low-effort-non-inferiority.md`): how to test
    whether a cheaper default effort is "no worse", and why a small, tie-heavy
    task set cannot answer it.

### Changed
- **`harness/` refreshed from the private deployment (2026-10-08).** Seven
  weeks of work on the plan runner (`/plan-execute`), the plan builder, the
  routing skills and the agents. What a reader will notice:
  - **Plan isolation.** Each plan now runs on its own git branch, in its own
    worktree under `.plan-worktrees/`, so two plans can run in one repo
    without editing each other's files. The rules are in
    `skills/plan-execute/references/plan-isolation-contract.md`.
  - **A land stage.** When every session is done, `land` merges the plan
    branch back to the default branch, runs the gates again on the merged
    tree, and can repair a failure before it pushes. `finish` then checks
    that the whole plan record reached the default branch and reports CI's
    verdict (`references/finish-contract.md`).
  - **Gates are judged on their output.** A gate can declare an `expect`
    pattern, and it passes only when its output matches, not on exit code
    alone. A review gate passes only on a verdict with no blocking finding.
    A review scope that matches zero files fails instead of passing.
  - **Per-session review scope.** A session can declare `review_scope`, so
    its review reads only the paths it owns, even while another plan is
    live in the same repo.
  - **Gate timing.** Every gate run is logged with its duration, and
    `harness/skills/plan-execute/scripts/gate_durations.py` prints runs, median and longest time per
    gate and repo.
  - **New tier agents.** `tier-opus-low`, `tier-opus-xhigh`, `tier-opus-max`,
    `tier-sonnet-low` and `tier-sonnet-max` bind more model and effort
    pairs. `session-effort-worker` runs a session at the caller's own effort
    when no tier agent fits. A `general-purpose` agent replaces the built-in
    one so that it gets an effort of its own instead of copying the
    session's.

### Changed
- **`claude/model-routing.yaml` → v2.3.0 — the shipped EXAMPLE grid was
  deliberately DE-CALIBRATED (MINOR: example-profile shape only, no vocabulary
  or schema change).** The previous revision published a grid that read like a
  measured result: specific tier pins, truncated effort ladders, and a
  narrative explaining what a re-measurement had found. That is calibration
  data, and `claude/` is contractually the home of *illustrations*, not
  calibration. What shipped instead:
  - **The grid is now explicitly an illustration**, with a banner saying so and
    a statement that a real calibration would likely move at least two of its
    rows. `agentic_build` sits back on `workhorse`;
    `main_session.advisory_default_effort` sits back on `light`.
  - **Effort ladders are shown UNTRUNCATED**, running to the provider's exposed
    rungs. That is the naive starting point, not a recommendation — the comment
    now says so, and points at the procedure for finding your own saturation
    point.
  - **The methodology moved to `docs/METHODOLOGY.md` §2a/§2b** as two named,
    reusable effects with detection procedures — *ladder saturation* (your last
    useful effort rung is often below the one the vendor recommends) and *tier
    dominance* (a calmer pricier tier can win on both accuracy and cost per
    solved task, and this relation INVERTS across provider generations).
    Written as hypotheticals; no measured cell survives anywhere in the repo.
  - The lesson is unchanged and is the whole point: **do not inherit anyone's
    grid.** Run `/routing-update` and the §2 sweep on your own task mix.

### Added
- `claude/model-routing.yaml`, the routing policy SSOT: provider-neutral
  `task_classes:` (`{ tier, effort }`), a `providers:` block with fully
  researched `anthropic` / `openai` / `gemini` example profiles (models,
  effort maps, escalation/degrade ladders, prices — all dated
  verify-before-use examples), `escalation:` / `degradation:` / `codex_peer:`
  / `fanout_policy:` neutral policy blocks, an illustrative `agents:` snapshot,
  and a `consumers:` registry of files that bind to it.
- `claude/skills/routing-update/` — research-gated skill that regenerates
  provider profiles, bumps `version:`, and appends a CHANGELOG entry through
  one operator-approved changeset; hard-stops without a connected research
  tool rather than asserting model facts from memory.
- `claude/skills/routing-retro/` — read-only retrospective over recent
  sessions and `claude/evals/routing/MISROUTES.md` for over/under-modeling
  and cost-outlier signal.
- `docs/METHODOLOGY.md` — task classification, the retro → update loop, and
  the add-a-provider procedure.
- `claude/scripts/resolve_route.py` (S09) — the vendored, provider-neutral
  stateless resolver: `resolve(task_class, active_provider, current, signal)`
  is the one normative entry point (ARCHITECTURE.md §3); `escalate()`/
  `degrade()` are thin convenience wrappers over it. stdlib-only regex
  parsing of the SSOT (no PyYAML), matching the house rule already used by
  verify-routing.sh / render-routing-digest.py / retro_scan.py. Hardened via
  a dual-model adversarial review (2026-07-05, Claude + Codex) that found and
  fixed: a malformed effort map silently dropping the effort dial instead of
  raising, an escalation ladder that could step below the absolute floor on a
  misordered `model_ladder`, a missing `escalation:`/`degrade:` key silently
  treated the same as the explicit `none` opt-out, and an unrecognized tier
  name silently defaulting instead of raising in floor comparisons.
  `claude/fixtures/route-resolver/` carries its unit tests (resolve for each
  example provider, an escalation rung sequence, a degrade step, the
  no-declared-ladder path, and regressions for every review finding above).

### Changed
- ARCHITECTURE.md hardened via dual-model adversarial review (2026-07-05): added
  normative stateless resolver contract (typed caller signals, ladder walk order),
  required `calibration:` profile field with `unresearched` = hard error when active,
  split degrade `on:` taxonomy (refusal surfaces to operator, not auto-rerouted),
  tier-aliasing rule, per-class `min_tier` floors, guard-verified mirror requirement,
  and a deferred-open-questions section.
- `ARCHITECTURE.md` §3 Schema rules + `docs/METHODOLOGY.md` §3: named the
  dev-cost decision rule explicitly — the escalation trigger is
  evidence-gated (2 failures at the same root cause), never cost-blind;
  cheap-tier-first is a reason to try cheap and fail fast, never a reason to
  skip the escalation ladder once the evidence bar is met. Doc-only
  clarification of existing behavior, no schema/resolver change.
- `docs/INTEGRATION.md`: added "(e) Optional — a pre-origin correctness
  gate," documenting a third-party pre-commit/pre-origin tool
  ([no-mistakes](https://github.com/kunchenguid/no-mistakes)) as an
  optional, never-installed-by-`install.sh` companion, same graceful-no-op
  framing as the existing codex-peer-lane entry.
- `harness/`: added the manifest-driven export tree (skills, commands,
  hooks, scripts, rules, agents, docs) synced from the private `~/.claude`
  deployment via `scripts/sync-from-claude.py`, plus `docs/HARNESS.md`
  documenting the two-tier private→public workflow, the scrub/scan
  pipeline, and how to add a new manifest entry.

### Changed
- `claude/model-routing.yaml` **2.0.0 → 2.1.0** (MINOR — escalation ladder
  re-bound + fan-out policy additions, within the existing schema; 2026-07-10):
  - `escalation.ladder` gains a **`consult_advisor`** rung as step 2 (between
    `raise_effort_one_rung` and `raise_tier_one_rung`) — a single-dispatch
    frontier_reasoner+light advisory agent reads a stuck worker's state and hands
    back a plan while the worker continues at its own tier, a cheaper middle rung
    than raising the tier. Per-executor-tier nudge calibration added under
    `providers.anthropic.escalation.advisor_nudge` (Anthropic-measured: +7pp on
    cheap_fast at ~turn 2, no effect on workhorse, negative on frontier_reasoner).
    Evidence: Anthropic advisor-tool doc, beta `advisor-tool-2026-03-01`.
  - `fanout_policy` gains three advisory keys: `shard_floor_cost` (over-splitting
    adds coordination overhead that eats tier savings — CMA plan_big_execute_small
    cookbook, principle 2), `quarantine_least_privilege` (untrusted-content readers
    get read-only toolsets, never high-privilege actions — cookbook principle 4),
    and `workflow_agent_model_inheritance` (an omitted per-dispatch tier silently
    inherits the frontier main-session tier — the mechanism behind a real ~30-agent
    fan-out cost incident).
  - Digest escalate bullet re-rendered to include the advisor rung
    (`raise effort → advisor → tier → second-model peer`). `task_classes`,
    provider maps, prices, and agent pins unchanged.

## [1.0.0] - 2026-07-05

### Added
- Initial architecture: capability-tier vocabulary (`cheap_fast` / `workhorse` /
  `frontier_reasoner`), abstract effort *intent* labels (`light` / `standard` /
  `thorough`), provider-profile schema with per-provider effort maps and
  escalation/degrade ladders (`ARCHITECTURE.md`).
- Versioning scheme and this changelog (`docs/VERSIONING.md`).
- Genericization/scrub rules for porting from the source deployment
  (`GENERICIZATION.md`).
- Repo skeleton: `claude/{skills,scripts,evals/routing,fixtures/routing-guard}`,
  `docs/`.
