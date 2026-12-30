# Genericization rules

These rules bind each change that moves content from a private setup (`~/.claude`) into a
public repo. Apply them **before the first commit** with the content. A public repo ships
its full history, so a string removed later still leaks. Use them when you fork Gearbox or
contribute a change from your own setup. [HARNESS.md](docs/HARNESS.md) shows how an export
runs.

## Replacements

| Source content | Ships as |
|---|---|
| Client and customer names, and references to their data | `<your-confidential-corpus>` |
| Your knowledge-base or vault paths | a generic path (such as `~/your-vault`) |
| Real plan and project paths | an example path |
| Real `MISROUTES.md` entries | header and format only, **zero real rows** |
| Model ids, tiers and prices | dated **verify-before-use examples** ([ARCHITECTURE.md](ARCHITECTURE.md) §3) |
| Your user name and machine paths (`/Users/<you>/...`) | `~` or placeholders |
| The source commit SHA in `harness/SYNCED-FROM` | export date and pipeline version only |
| The `[mode-0600]` file list in `harness/scripts/deploy.pathspec` | `REPLACE_ME_*` placeholders |

## What the export changes

- The manifest's `scrub_rules` run on each text file in `harness/`.
- `CLAUDE.md` ships as `CLAUDE.md.template`. A placeholder replaces its routing digest,
  which holds private calibration data.
- `settings.json` keeps only `hooks` and `statusLine`. A hook ships only if each file that
  it names ships too.
- The script hash pinned in `scripts/prod-status-pinned.sh` becomes a placeholder.
- `harness/model-routing.yaml` is a copy of the public `claude/model-routing.yaml`, adjusted
  for Claude Code. The private policy never ships.
- Python bytecode and `private-never` entries do not ship.

The export copies only what the manifest lists as publishable. Keep credentials, session
transcripts, histories, caches, backups and runtime state out of it.

### Provenance: what the export stamps, and what it does not

`harness/SYNCED-FROM` carries **`exported_at` and `pipeline_version`, nothing else**. A
reader cannot resolve a private commit id. It would only link this repo to a private
history, again on each export.

The two fields are a closed allowlist. Any other key, or a value in the wrong form, fails
the scan and blocks the push. An allowlist also stops private facts that nobody expected.
The source revision goes to a private ledger
([scripts/README.md](scripts/README.md#provenance-split-by-tier)).

### `deploy.pathspec`: policy shape ships, deployment map does not

- `[live-state]`, `[settings-churn-keys]`, `[codex-target]` and `[codex-render]` ship real.
  They are generic patterns and standard paths. Without them, the exported classifier
  classifies nothing.
- `[mode-0600]` ships fictional. The real list shows which files hold credentials.

A placeholder file name would protect nothing. So `harness/scripts/gearbox` **refuses to
deploy** while a `REPLACE_ME_` entry remains.

The export writes the rest of the file from a template, so private comments cannot pass. An
unknown section stops the export.

## Drops

- All `epic-*` rows in the `agents:` block of `claude/model-routing.yaml`, and the checks in
  `claude/` that use them. That policy assigns no models to the epic-dev suite. The suite
  still ships in the harness, with `harness/epic-dev-assignments.yaml`.

## Exclusions (never ported)

- `evals/routing/{results,harness,probe,graders,tasks}`: eval data, outputs and graders.
  Only the README shape and the `MISROUTES.md` template ship.
- Each other private eval tree (`evals/<name>/**`), in full: reports, code and anything
  taken from transcripts.
- `.routing-guard.log` and other runtime logs.
- Anything that the scans match.

## How the scans decide

The export and the pre-push hook run the same scan code, over the **whole** repo and not
only `harness/`. No file is exempt from the second layer.

| Layer | What it reads | Fails on |
|---|---|---|
| 1. Secrets | files on disk | a `gitleaks` finding with `.gitleaks.toml` (`semgrep` if `gitleaks` is missing), or Python bytecode that Git does not ignore |
| 2. Blocked patterns | tracked files, and new files that Git does not ignore | a manifest `blocked_patterns` match, an unreadable file, an extra field in `SYNCED-FROM`, or a hook that names a missing file |
| 2b. Outgoing objects (push only) | new commit messages, authors and files | a blocked pattern, a forbidden commit trailer or new bytecode |

Layer 2 ignores case. It also reads UTF-16, percent-encoded, base64 and Claude project-key
forms of the text.

The result is `GREEN` only when each layer passes. It is `RED` on any finding, or when no
secret scanner is installed. `--allow-missing-scanner` gives `INCOMPLETE` instead of that
last `RED`. Such a run exits 0, but **you must not publish it**.

A secret scanner alone is not enough. `gitleaks` passes a document that names your client or
your home folder. Layer 2 catches those.

### Why the manifest lives outside this repo

The manifest holds the private values as data: the blocked patterns and the scrub rules. A
copy in a public repo would publish them. Only a fake example ships,
`scripts/sync-from-claude.manifest.example.json`. The script refuses a manifest inside the
repo. It also refuses an empty one or one with the wrong schema version.

## Leak defence (fail-closed)

Turn the hooks on once for each clone: `git config core.hooksPath .githooks`.

| Hook | What it blocks |
|---|---|
| `.githooks/pre-commit` | a `gitleaks` finding or staged Python bytecode. It needs the version pinned in the hook. |
| `.githooks/commit-msg` | session and co-author trailers |
| `.githooks/pre-push` | the three scan layers, and any top-level path that is not on its allowlist |

A missing tool blocks the action. It never skips the check. The pre-push hook needs
`GEARBOX_EXPORT_MANIFEST`, with no default. With no manifest, there is no push.

To add a top-level path, add it to `ALLOWED` in `.githooks/pre-push`. In a linked
`git worktree`, the shared hooks path can point to the main clone. Then push with
`git -c core.hooksPath=.githooks push ...`, and fast-forward the main clone after the merge.

### Why the gate is on `push`, not just `commit`

You can amend or reset a local commit. A push cannot be undone. A force-push only stops a
branch from pointing at the content. The fork network and the commit SHA can still reach it.

### Why CI cannot scan for identifiers

**A green CI run does not show that a change is free of private names.** The pattern list is
the list of names to keep private. To give it to GitHub Actions, even as a secret, would
upload it to the platform that publishes this repo. So CI does not run that scan.

CI runs structural checks, `gitleaks` for credentials, and a check of the hook files. The
local pre-push hook is the **only** gate for private names. A clone without the hooks has no
gate.

CI checks that the three hooks are executable and match `.githooks/CHECKSUMS.sha256`. A
change to a hook is then visible in review. After a real hook change, run:

```bash
shasum -a 256 .githooks/pre-commit .githooks/commit-msg .githooks/pre-push \
    > .githooks/CHECKSUMS.sha256
```

### Commit trailers: this repo carries none

No commit carries a `Claude-Session:` trailer, a session URL or a `Co-Authored-By:` trailer.
A session URL is a private identifier. A co-author line tells which model wrote the change.
Write a subject and a body that say what changed and why.

`commit-msg` refuses such a message. `pre-push` refuses to push one, also when the commit
was made without hooks.

### Rotate-on-leak

If something was published, rotate each exposed credential first. Then follow the
[leak-response runbook](docs/HARNESS.md#leak-response-runbook).

## Verification per port session

Before you commit ported content, search the staged diff for your own private identifiers:
client names, user name, vault name, real project paths, and `epic-` (dropped rows). Keep
the list **out of the repo**, in an ignored file or an untracked scan config. Never put real
identifiers in the tracked `.gitleaks.toml`, because that publishes them. Stop and fix each
hit.
