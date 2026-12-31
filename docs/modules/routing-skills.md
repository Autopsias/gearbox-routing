# Routing skills (`/routing-update`, `/routing-retro`)

Finds where your routing gave a task a model that was too strong or too weak, and changes the policy after your yes.
The routing policy is the file that says which model and effort each kind of task gets.
`/routing-update` looks up current provider data online before it proposes a change.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module routing-skills
```

| | |
|---|---|
| **Status** | See [Which copy](#which-copy) |
| **Platform** | Any |
| **Needs** | A routing policy (the [plan pipeline](plan-pipeline.md) or `install.sh` installs one). `/routing-update` also needs a research tool, such as an Exa, Ref or Perplexity MCP server. |

## Use it

The loop has three steps.

1. **`/routing-retro` reads your past sessions.** It says where the model was too strong or too weak for the task. It does not change the policy.
2. **You decide.** You accept or reject each proposal.
3. **`/routing-update` changes the policy.** It shows the exact old and new values and waits for your approval. Then it edits the files, raises the policy version and writes a changelog entry.

| You say | What happens |
|---|---|
| `/routing-retro` or "are we over-modeled" | A ranked report, each finding with a recommended action. It can add an entry to the misroute ledger after you confirm it. |
| "how much are sessions costing" | The same scan reports the cost of each session, from the prices in the policy. |
| `/routing-update` or "new model released" | It researches the change and writes a proposed changeset. You approve all, edit some, or abort. |
| "model deprecated" or "pricing changed" | The same flow, for that change. |

The misroute ledger is a list of tasks that got the wrong model.

`/routing-update` is the one that writes to your policy. `/routing-retro` writes only these:

- working files under `/tmp`;
- a misroute ledger entry, after you confirm it;
- in the `harness/` copy, a rejection record and a small `.last-aggregated` marker next to the outcome log.

## Which copy

This repo has two copies of each skill. They have the same names, so install one copy only.
`./install-module routing-skills` installs the `harness/` copy.
`install.sh` installs the `claude/` copy.

| | `claude/skills/` | `harness/skills/` |
|---|---|---|
| Choose it when | You use only the routing framework | You use the [plan pipeline](plan-pipeline.md) |
| Reads the policy at | `~/.claude/claude/model-routing.yaml`, or `claude/model-routing.yaml` in a clone of this repo | `~/.claude/model-routing.yaml` |
| `routing-retro` | One scanner script | Also reads the outcome logs of the plan pipeline and the [compaction policy](compaction.md), and renders an HTML report |
| `routing-update` | Run it in your clone of this repo, then run `install.sh` again | Some steps expect the source repo of the maintainers (see [Cautions](#cautions)) |

## Cautions

- **The `harness/` copy of `/routing-update` expects the source repo of the maintainers.** It edits, commits and pushes in `~/your-private-harness`. Read each path in the proposed changeset before you approve it.
- **One approval covers many files.** `/routing-update` then edits each routing file without more questions.
- **The shipped model ids and prices are dated examples.** See [`PROVIDERS.md`](../PROVIDERS.md).
- **Effort in a retro is often a guess.** Session transcripts do not record it, so the report labels it `inferred`.

## Install

`./install-module routing-skills` does these steps for you, for the `harness/` copy.

For the framework copy, do not run it. Run `install.sh` as [`INSTALL.md`](../INSTALL.md) says.
With `--claude-home "$HOME/.claude"` the skills land in `~/.claude/skills/`.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/hooks
cp -R harness/skills/routing-retro harness/skills/routing-update ~/.claude/skills/
cp harness/hooks/model_nudge_lib.py harness/hooks/model_nudge_table.json harness/hooks/shared_file.py ~/.claude/hooks/
cp harness/hooks/dispatch-audit.py ~/.claude/hooks/ && chmod +x ~/.claude/hooks/dispatch-audit.py
```

Merge this into the `hooks` block of `~/.claude/settings.json`:

```json
{"hooks": {"PreToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/dispatch-audit.py\"; [ -f \"$p\" ] || exit 0; { printf '%s %s %s start\\n' \"$(date +%s)\" \"${p##*/}\" $$ >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; \"$p\"; s=$?; { printf '%s %s %s end %s\\n' \"$(date +%s)\" \"${p##*/}\" $$ $s >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; exit $s", "timeout": 10}]}]}}
```

</details>

## Check it works

In a new session, type `/routing-retro`. It reads the policy and reports.
It asks before it adds anything to the misroute ledger.

## Remove

```bash
rm -r ~/.claude/skills/routing-retro ~/.claude/skills/routing-update
rm ~/.claude/hooks/dispatch-audit.py
```

Run `./install-module --remove routing-skills` first to take the hook out of `settings.json`.

## More on the `harness/` copy

### Rejected proposals

When you reject a proposal, record it:

```bash
python3 ~/.claude/skills/routing-retro/scripts/aggregate_outcomes.py --reject <proposal_id> \
    --reason "<why>"
```

It adds one line to `rejections.ndjson`, next to the outcome log. The retro then shows that case as `rejected`.
It offers nothing for it until enough new verified sessions arrive. A proposal to lower a model or effort also needs recent sessions that pass on the first try.

### Benchmark file

This copy can also read a file with benchmark results, through `--bundle-pin`.
That file is not in this repo, so leave the flag out. The report then uses your outcome log only.

### Follow-up fixes (trial)

```bash
python3 ~/.claude/skills/routing-retro/scripts/followup_fix.py <repo> [--days 60] [--ref \
    origin/main]
```

It lists plan commits whose lines a fix or revert changed within 7 days. It only reports.
Many of these pairs are not real defects, so do not judge a model by this number.

## Files

- `claude/skills/routing-retro/` and `claude/skills/routing-update/`: the framework copy.
- `harness/skills/routing-retro/` and `harness/skills/routing-update/`: the plan pipeline copy.
- `harness/hooks/dispatch-audit.py`: records the model and effort that each subagent dispatch asks for. The log is `~/.gearbox-state/routing/dispatch-audit.ndjson`. It never blocks a dispatch.
- `harness/hooks/model_nudge_lib.py`, `model_nudge_table.json` and `shared_file.py`: helper files.
