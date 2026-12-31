# HARNESS.md — how `harness/` is exported

This page is for maintainers: how to run an export, and what to do after a leak. To use the
harness, read [MODULES.md](MODULES.md) and [INSTALL.md](INSTALL.md).

`harness/` holds the skills, commands, hooks and scripts that Gearbox itself is built with. An export
script copies them from the source repo, which is private, removes personal data and scans the result.
[GENERICIZATION.md](../GENERICIZATION.md) says what it removes and how the scans decide.
[scripts/README.md](../scripts/README.md) lists the script options.

## The three tiers

| # | Tier | Where | Role |
|---|---|---|---|
| 1 | **Source** | a private repo, cloned to an edit clone (`~/your-private-harness`) | The source of truth. Each harness change starts here. |
| 2 | **Deploy target** | `~/.claude` on each machine | The running setup. It only fast-forwards from tier 1. Nobody edits it by hand. |
| 3 | **Public export** | this repo, `Autopsias/gearbox-routing` | A scrubbed copy of the publishable parts. Never a source for `harness/`. |

The direction is one way: tier 1 to tier 2, and tier 1 to tier 3. The next export removes
an edit made in `harness/` here. You maintain the other parts of this repo here.

## Run an export

1. Edit the private source clone.
2. Commit, push to the **private** remote, and deploy to `~/.claude`.
3. From this repo, run the export:

   ```bash
   scripts/sync-from-claude.py \
     --manifest /path/to/private/manifest.json \
     --source ~/your-private-harness \
     --private-commit <SHA you pushed in step 2> \
     --scan-report-out /tmp/scan-report.txt \
     --scan-status-out /tmp/scan-status.json
   ```

   Keep the source clone directly in your home folder, because relative symlinks resolve
   from its parent. The script does this, in order:

   1. Copies each `publish` and `scrub-then-publish` entry into `harness/`. If one source is
      missing, it copies nothing.
   2. Rewrites private content and drops hooks whose files do not ship.
   3. Copies the public `claude/model-routing.yaml` into `harness/`.
   4. Writes `harness/SYNCED-FROM` and builds `docs/CATALOG.md`.
   5. Scans the whole repo. Only on green, it records the source SHA in a private ledger
      ([Provenance](../scripts/README.md#provenance-split-by-tier)).

   It never commits or pushes. **Never weaken a scan to make it pass.** Fix the source file
   or the manifest. Then run the full export again.
4. Update the docs for each new or changed module:
   - Add a `### Changed (harness sync of YYYY-MM-DD)` section to `CHANGELOG.md`. Say in
     plain words what changes for a user. Use the date in `harness/SYNCED-FROM`.
   - Update the card in `docs/modules/`: use, install and remove lines (copy each new helper
     file) and cautions.
   - Make each hook entry in a card's JSON block equal the one in `harness/settings.json`.
   - Add a card for each new skill, command or agent, and a line in
     [MODULES.md](MODULES.md).
   - Keep private-only skills out, and say why if asked.

   Then run the checks:

   ```bash
   pytest scripts/test_docs.py scripts/test_install_module.py -q
   ```

5. Review the diff (`git status`, `git diff`). This is the human check.
6. Commit and push to `origin`, the public remote.

Steps 2 and 6 are the only pushes, each to a different remote.

## Add a manifest entry

The manifest is private and lives outside this repo.

1. Add one row to `entries[]`:
   `{ "path": "<path relative to ~/.claude>", "verdict": "publish" | "scrub-then-publish" | "private-never", "transforms": [...], "blockers": [...] }`
2. For `scrub-then-publish`, say how to rewrite the file. Add a `scrub_rules` entry scoped
   to the path. For a structural rewrite, add a function to `TARGETED_TRANSFORMS` in
   `scripts/sync_scrub.py`. The export stops if an entry has no rewrite.
3. Run the export again. A `publish` entry needs no change in this repo.

## Leak-response runbook

**A public repo ships its full history.** A later commit that removes a string does not
remove the leak. Clones, forks and GitHub caches can keep it. Treat it as exposed.

1. **Rotate the exposed secret first.** This is the only step that ends the exposure. A
   history rewrite does not.
2. **Find the scope.** `git log -p --all -S '<the leaked string>'` shows each commit that
   added or changed it, on each branch and tag.
3. **Rewrite history** with `git filter-repo` (preferred over `git filter-branch`) or BFG,
   then force-push. Tell each person with a clone to clone again, not pull.
4. **Ask GitHub Support** to remove the unreachable objects and purge the fork network. Until
   Support confirms, the old commits can still be fetched.
5. **If the leak is severe**, or a rewrite is not practical, delete and recreate the repo.
   This breaks each clone and fork link, which is a stronger guarantee than a force-push.
6. **Stop a repeat.** Add the pattern to the private manifest's `blocked_patterns`, and fix
   the scrub rule that missed it. Never add the string to the published `.gitleaks.toml`.

A name, a client or a home path cannot be rotated, and a rewrite hides it only in part.
Record it, and do step 6. Never just remove a leaked string in a new commit: it stays in
history while the latest version looks fixed.
