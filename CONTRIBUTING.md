# Contributing

Find your change in the table. Then set up, test, and open a pull request against `master`.
`harness/` is generated from a private source, so a direct change there is lost.

| You want to … | Change | Not |
|---|---|---|
| Change a skill, hook, command or script in `harness/` | Open an issue that describes the change | `harness/` |
| Improve a module page (module card) | `docs/modules/<name>.md` | `docs/CATALOG.md` |
| Change a line in the catalogue | `docs/catalog-lines.json`, then regenerate | `docs/CATALOG.md` |
| Update a model, price or effort level | `claude/model-routing.yaml`, with `/routing-update` | `harness/model-routing.yaml` |
| Change tiers, task classes or the resolver contract | Open an issue first | A pull request with no issue |
| Repair the installer, a guard or a doc | `install.sh`, `claude/`, `scripts/` or `docs/` | `harness/` |
| Report a security problem | Follow [SECURITY.md](SECURITY.md) | A public issue |

A pull request that edits `harness/` cannot be merged as is. CI fails a pull request that
changes `harness/` without a change to `harness/SYNCED-FROM`.

## Set up

Turn on the local hooks first. Git does not do this for you when you clone.

```bash
git config core.hooksPath .githooks
```

The hooks block a commit or push when they cannot run. They need:

- `gitleaks` 8.30.0, exactly that version.
- For each push, your own scan manifest, stored outside the repo. It lists the private
  strings that must not leave your machine.

```bash
cp scripts/sync-from-claude.manifest.example.json ~/gearbox-manifest.json
export GEARBOX_EXPORT_MANIFEST=~/gearbox-manifest.json
```

In the copy, replace `blocked_patterns` with your own strings, such as your user name.
The example strings match files in this repo, so they block your push.

Commit messages carry no trailers: no `Co-Authored-By:`, no `Claude-Session:`, no session
URL. Claude Code can add them, so check your message.
[GENERICIZATION.md](GENERICIZATION.md#leak-defence-fail-closed) explains each hook.

## Test

Install the Python tools, preferably in a virtual environment outside the repo.
Then run the one command that tests everything:

```bash
python3 -m pip install -e ".[dev]"
bash scripts/check.sh
```

It runs the routing guard, `ruff`, `mypy`, the unit tests of `claude/` and `scripts/`, a
selected part of the `harness/` tests, a dashboard test in `node`, and the repo inventory.
Without `gitleaks` or `node`, your machine skips the tests that need them. CI requires both.

Other tests in `harness/` come from the private source. Some need private files, macOS or
other tools, and can fail here.

If you change the installer or the routing digest, also install into an empty folder.
Never test on your real `~/.claude`, `~/.codex` or `~/.gemini/config`.

```bash
home=$(mktemp -d)
./install.sh --target-home "$home" --accept-example-profile
CLAUDE_HOME="$home" bash "$home/claude/scripts/verify-routing.sh" --full
```

For Codex or Antigravity, add `--platform codex` or `--platform antigravity` to the
install command.

## Write a module card

A module card is one file, `docs/modules/<name>.md`.
[git-safety](docs/modules/git-safety.md) is the example. Keep this order:

1. Title.
2. Lead: the first sentence says what the module does. `./install-module --list` shows only
   that sentence.
3. Install command: `./install-module <name>`.
4. Table with the rows **Status**, **Platform** and **Needs**. Keep **Needs** on one line.
5. `## Use it`
6. `## Cautions`: before the install steps, so that the reader sees them in time.
7. `## Install`
8. `## Check it works`
9. `## Remove`
10. `## Files`: a list with one line for each file or group.

The installer reads `## Install`:

- It runs the ```` ```bash ```` blocks. It runs only `mkdir`, `cp`, `chmod`, `cd` and `rm`,
  and prints other lines for the user to run.
- It merges the ```` ```json ```` blocks into `settings.json`. A hook entry must equal the
  one in `harness/settings.json`.
- It skips a block tagged `optional` and a line with a `# optional` comment, unless the user
  passes `--with-optional`.

Write full `harness/...` paths, never `cd harness`. Add a new card to
[docs/MODULES.md](docs/MODULES.md).

## Regenerate the catalogue

```bash
python3 scripts/build_catalog.py
```

It builds [docs/CATALOG.md](docs/CATALOG.md) from `harness/`, the cards and `docs/MODULES.md`.
Short lines for people go in `docs/catalog-lines.json`.

## What a pull request needs

- `bash scripts/check.sh` passes. While you work on docs, `pytest scripts/test_docs.py -q`
  is a quick check.
- A current `docs/CATALOG.md`.
- No personal names, private paths or client data. Follow [GENERICIZATION.md](GENERICIZATION.md).
- Model ids, prices and effort behaviour checked against the provider's current docs, never
  from memory ([METHODOLOGY](docs/METHODOLOGY.md) §2).
- For a provider profile: follow [METHODOLOGY](docs/METHODOLOGY.md) §2 and §4, and use
  `/routing-update`.
- For a policy change: a version bump and a changelog entry ([VERSIONING](docs/VERSIONING.md)).

## What CI checks

CI runs `scripts/check.sh`, an install into an empty folder, `gitleaks` and a check of the
hook files ([verify.yml](.github/workflows/verify.yml)).

**CI does not scan for private names or paths.** Only your local pre-push hook does
([why](GENERICIZATION.md#why-ci-cannot-scan-for-identifiers)).

A weekly job checks the dates of the example provider profiles. A failure means that a
profile needs `/routing-update`.

## Code of conduct

See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
