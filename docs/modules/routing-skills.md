# Routing skills (`/routing-update`, `/routing-retro`)

`/routing-update` researches a model change (a new model, a price change, a
deprecation) against live provider docs and updates the routing policy in one
approved change. `/routing-retro` reads past sessions and reports where the
routing did not fit the work. It never changes the routing policy. It writes
working files (scan output and a report under `/tmp`; the harness version also
keeps a small `.last-aggregated` bookkeeping file next to the outcome log), and
it adds an entry to the misroute ledger only after you confirm it.

| | |
|---|---|
| **Status** | Optional · see "Which copy" |
| **Platform** | Any |
| **Needs** | The routing policy. `/routing-update` needs one research MCP server (Exa, Ref or Perplexity); without one it stops instead of guessing. |

## Which copy

This repo has two copies of each skill. Install one copy or the other, never
both: they have the same names.

| | `claude/skills/` (installed by `install.sh`) | `harness/skills/` |
|---|---|---|
| Reads the policy at | `~/.claude/claude/model-routing.yaml` after `install.sh`; `claude/model-routing.yaml` in a clone of this repo | `~/.claude/model-routing.yaml` |
| `routing-retro` | One scanner script. Works from any project. Writes only to the misroute ledger, after you confirm. | 23 scripts. Also reads the outcome logs that the [plan pipeline](plan-pipeline.md) and the [compaction policy](compaction.md) write. Also records a proposal you reject (see below). |
| `routing-update` | Run it in your clone of this repo; then run `install.sh` again. | Needs the plan pipeline. Some steps assume the original author's deploy tool. |

## Rejected proposals (`harness/` copy)

When you reject a proposal that `routing-retro` offers, record it:

```bash
python3 ~/.claude/skills/routing-retro/scripts/aggregate_outcomes.py --reject <proposal_id> --reason "<why>"
```

It adds one line to `rejections.ndjson`, next to the outcome log. It refuses an id that the retro does not offer today. The retro then shows that cell as `rejected` and offers nothing for it until new evidence arrives: as many new verified sessions as opened the proposal. For a proposal to lower a model or effort, the newest 24 sessions of that cell must also pass on the first try at least 90% of the time. Without this record, the same proposal came back at every retro.

## Follow-up fixes (trial)

`routing-retro` has one extra report that is a trial and not a signal:

```bash
python3 ~/.claude/skills/routing-retro/scripts/followup_fix.py <repo> [--days 60] [--ref origin/main]
```

It pairs each plan-session commit (`feat(<slug>): sNN session work`, older than 7 days) with fix, revert or hotfix commits in the next 7 days that change or delete lines the session commit added. It finds them with `git blame` on the fix's parent. It only reports. It changes nothing and writes nothing.

## Install

**If you use only the routing framework**, `install.sh` installs these skills
for you ([`INSTALL.md`](../INSTALL.md)). With `--claude-home "$HOME/.claude"`
they land in `~/.claude/skills/`, and Claude Code offers them in the next
session.

**If you use the plan pipeline**, take the harness copies instead:

```bash
mkdir -p ~/.claude/skills ~/.claude/hooks
cp -R harness/skills/routing-retro harness/skills/routing-update ~/.claude/skills/
cp harness/hooks/model_nudge_lib.py harness/hooks/model_nudge_table.json harness/hooks/shared_file.py ~/.claude/hooks/
cp harness/hooks/dispatch-audit.py ~/.claude/hooks/ && chmod +x ~/.claude/hooks/dispatch-audit.py
```

The harness `routing-retro` needs the `dispatch-audit.py` hook. The hook records
the model and effort that each subagent dispatch asks for, in
`~/.dyno/routing/dispatch-audit.ndjson`, and `/routing-retro` reads that log. The
hook never blocks a dispatch. `./install-module routing-skills` adds this to
`~/.claude/settings.json` for you. By hand: merge this into the `hooks` block.

```json
{"hooks": {"PreToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/dispatch-audit.py\"; [ -f \"$p\" ] || exit 0; { printf '%s %s %s start\\n' \"$(date +%s)\" \"${p##*/}\" $$ >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; \"$p\"; s=$?; { printf '%s %s %s end %s\\n' \"$(date +%s)\" \"${p##*/}\" $$ $s >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; exit $s", "timeout": 10}]}]}}
```

## Check it works

In a new session, type `/routing-retro`. It reads the policy and reports. Apart
from its working files under `/tmp` and the bookkeeping file, it writes only to
the misroute ledger, and only if you confirm an entry.

## Remove

```bash
rm -r ~/.claude/skills/routing-retro ~/.claude/skills/routing-update
rm ~/.claude/hooks/dispatch-audit.py
```

Run `./install-module --remove routing-skills` first to take the hook out of `settings.json`.

## Cautions

- The `harness/` copy can also read a signed file with benchmark results. That
  file is not in this repo, so leave out `--bundle-pin`: the report then uses your
  own outcome log only.
- `/routing-update` edits several routing files after one approval. It bumps
  the policy version and writes a changelog entry.
- The shipped model ids and prices are dated examples. See
  [`PROVIDERS.md`](../PROVIDERS.md).
