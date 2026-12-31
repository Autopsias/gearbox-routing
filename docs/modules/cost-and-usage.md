# Cost and usage (`/cost-audit`, `/myusage-self-assessment`)

Shows what your Claude Code sessions cost and what to fix in your setup.
The scripts read records on your machine. Your agent reads their output, which costs tokens, and `/myusage-self-assessment` costs a lot.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module cost-and-usage
```

| | |
|---|---|
| **Status** | Experimental |
| **Platform** | Any with `python3`. Both read `~/.claude/projects/`. |
| **Needs** | `/cost-audit`: `~/.claude/scripts/model_prices.py` and a `~/.claude/model-routing.yaml` with a `model_prices:` block. Both: `~/.claude/references/shared/`. The Artifact tool for the one-page reports. |

## Use it

| You say | What happens |
|---|---|
| `/cost-audit`, or "how much are sessions costing" | Your agent measures the last 14 days: cost by model, cache hit rate, causes of cache rewrites, effort levels, cost of each skill. It compares with your saved baseline. You get one page and a decision card with at most 3 options. |
| `/myusage-self-assessment` | Your agent reads a digest of your session history with many subagents. For each repeated pattern it says: build a skill, add an automation, apply a fix, or do nothing. It appends the ranked list to `~/.claude/reflection-notes.md`. It builds and installs nothing. |

Only you can start `/myusage-self-assessment`. On the first `/cost-audit`, save the numbers as your baseline.

To run the cost measure without Claude:

```bash
python3 ~/.claude/skills/cost-audit/scripts/cache_effort_baseline.py 14
```

## Cautions

- **The dollar figures are API list prices.** On a subscription, they are not your bill.
- **Check `model_prices:` against the models you use.** A model with no row is left out and named on a `NOT PRICED` line, so the totals are low.
- **Reports can contain private text** from your session records. Read a report before you share it.
- **`/myusage-self-assessment` is expensive.** It runs its analysis on the strongest model you have.
- **The 14 days count files, not requests.** A file changed in that time counts all its requests, also older ones.
- **Claude Code deletes old transcripts.** The self-assessment looks at the last 60 days and skips temporary folders. Compare with the numbers of your last report.
- **One `/cost-audit` step names the folder `~/your-private-harness`.** Put a folder of yours there.

## Install

`./install-module cost-and-usage` does the whole install.
If you already have `~/.claude/model-routing.yaml`, copy only the `model_prices:` block from `harness/model-routing.yaml` into it.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/scripts ~/.claude/references
cp -R harness/skills/cost-audit harness/skills/myusage-self-assessment ~/.claude/skills/
cp harness/scripts/model_prices.py ~/.claude/scripts/
cp -R harness/references/shared ~/.claude/references/
cp -n harness/model-routing.yaml ~/.claude/model-routing.yaml    # -n: never replace your own
```

</details>

## Check it works

```bash
python3 ~/.claude/skills/cost-audit/scripts/cache_effort_baseline.py 14
python3 ~/.claude/skills/myusage-self-assessment/scripts/digest_sessions.py --pretty --out \
    /tmp/digest.json
```

The first prints cost, cache rewrites and effort levels. The second counts your sessions and uses no model.

## Remove

```bash
rm -r ~/.claude/skills/cost-audit ~/.claude/skills/myusage-self-assessment
rm ~/.claude/reflection-notes.md      # optional: the self-assessment log
```

## Files

- `harness/skills/cost-audit/`: the skill and its scripts. They must live at `~/.claude/skills/cost-audit/scripts/`.
- `harness/scripts/model_prices.py`: reads the price of each model from the policy file.
- `harness/skills/myusage-self-assessment/`: the skill, a digest script (`digest_sessions.py`), a report of auto-mode refusals and a safe append script.
