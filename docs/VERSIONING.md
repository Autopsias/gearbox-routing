# Versioning the routing policy

Read the `version:` field of `claude/model-routing.yaml` and `CHANGELOG.md` to see what
changed in the policy. The version is semver. The file also has a `last_reviewed:` date.

## What bumps what

| Bump | When | Examples |
|---|---|---|
| **MAJOR** | The provider-neutral vocabulary or schema changes in a way that can break a reader of the file | rename, add or remove a tier, intent level or task class; restructure `providers:`; change the resolver contract |
| **MINOR** | A provider calibration changes within the schema | swap a model id on a tier; change an effort map; change escalation or degrade ladder bounds; change a tier because of price; add a provider profile |
| **PATCH** | No change in behaviour | typo, comment, doc clarification, formatting |

The first public release of the policy is `1.0.0`. There is no `0.x` phase.

## Change the version

Put all of these in the same commit as the policy change:

1. In `claude/model-routing.yaml`, raise `version:` and set `last_reviewed:` to today.
2. Add an entry to `CHANGELOG.md`. Its heading names `v<version>`. The entry gives the date,
   the bump level, what moved (old → new) and one line of evidence: an eval, a price check or
   a provider announcement.
3. Update the policy version in the status line of `README.md`.
4. Render the routing digest in `AGENTS.md` again:

   ```bash
   python3 claude/scripts/render-routing-digest.py
   ```

5. Run `bash scripts/check.sh`.

A change in behaviour always has a new version and a changelog entry. The changelog follows
[Keep a Changelog](https://keepachangelog.com), newest first. Work that is not released yet
goes under `## [Unreleased]`.

[METHODOLOGY](METHODOLOGY.md) explains how to decide whether to change the policy.
