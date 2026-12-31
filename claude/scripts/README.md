# claude/scripts/

These scripts check and read the routing policy, `claude/model-routing.yaml`.

| Script | Purpose | Command |
|---|---|---|
| `verify-routing.sh` | Fails when the policy drifts from its rules | `bash claude/scripts/verify-routing.sh --full` |
| `render-routing-digest.py` | Writes the routing table into your instruction file | `python3 claude/scripts/render-routing-digest.py` |
| `resolve_route.py` | Turns a task class into a model and effort level | `python3 claude/scripts/resolve_route.py` (demo) |

The guard and the renderer fail closed. A policy violation and a tool crash (missing file,
bad policy file, broken markers, digest too large) both exit non-zero.

## `verify-routing.sh`

It checks that:

- `version:` is semver and `active_provider:` is valid.
- Each tier in `task_classes` resolves under each provider.
- The active provider is not `unresearched`.
- `resolve_route.py` imports and resolves each task class for each provider.
- With `--full`, the routing digest in `AGENTS.md` (or `CLAUDE.md`) matches the policy.

It warns, and does not fail, when a `calibration.date` is old. `--core` is the default and
skips the digest check. `--strict` makes an agent with no policy row a failure; this repo
ships no agent files. You can set `CLAUDE_HOME`, `SSOT`, `AGENTS_DIR`, `DIGEST_TARGET` and
`ROUTING_STALE_DAYS` (default 90).

## `render-routing-digest.py`

It fills the `{{resolve:<task_class>}}` placeholders of `model-routing.digest.md` with the
model ids and effort levels of the active provider. It writes the block between
`<!-- BEGIN ROUTING -->` and `<!-- END ROUTING -->` in `AGENTS.md`, or `CLAUDE.md` if there
is no `AGENTS.md`. `--check` reports drift and writes nothing. `--install` adds the block to
a file that has no markers. The block must fit in 40 lines and 1800 bytes.

## `resolve_route.py`

`resolve(task_class, active_provider, current, signal)` is the normative entry point
([ARCHITECTURE.md](../../ARCHITECTURE.md) §3). `escalate()` and `degrade()` are thin
wrappers. It keeps no state and uses only the standard library. With no arguments, it shows
the baseline, two escalation steps and one degrade step for each provider.

## Tests

`claude/fixtures/routing-guard/` holds broken policies that the guard must refuse.
`claude/fixtures/route-resolver/` holds the resolver tests. For the schema, see
[VERSIONING](../../docs/VERSIONING.md) and [ARCHITECTURE](../../ARCHITECTURE.md). For scrub
rules, see [GENERICIZATION](../../GENERICIZATION.md).
