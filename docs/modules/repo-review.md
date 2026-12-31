# Repo review (`/repo-review`)

Tells you what is good, bad and ugly in a repo, and what to do first, and changes nothing in it.
If you choose other reviewers, other vendors read files of your repo and can bill you.
Nothing goes to them before you confirm the list.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module repo-review
```

| | |
|---|---|
| **Status** | Stable — has its own tests |
| **Platform** | Any with `python3` and `git`. Python standard library only. |
| **Needs** | Nothing for a review by your own session. For other reviewers: a `model-routing.yaml` (step 1 of the [install](../INSTALL.md) puts it in place) and the signed-in command line of each vendor (`claude`, `codex`, `agy`). `gitleaks` 8.20 or later: without it no file goes to another reviewer. Optional: a web search MCP server, to check for current versions. |

**When to take which.** Take `/repo-review` for a judgement of how well the repo serves its users and agents.
Take [`/repo-health`](repo-health.md) for a score and a dashboard from fixed checks.
Take [`/code-quality`](code-quality.md) only for large files, long functions and complexity.
Take [`/declutter`](code-quality.md) for a deep search for code that you can delete.

## Use it

| You say | What happens |
|---|---|
| `/repo-review` | It asks who reviews and how hard they think, then starts after you confirm. |
| "give me an honest read on this repo" | The same. |
| "audit agent readiness" | The same review. It also reports how well a coding agent can work in the repo. |

You get a short verdict, a scorecard with seven areas, the good, the bad, the ugly and a list of actions
in order of effect. It tries one real task of the repo's user and one failure. At the end it asks which items you want.

## Before anything is sent

1. A local check prints for each vendor `allowed` or `refused`. For a refusal it prints the opt-in entry to add.
2. It asks who reviews: your current model, models that you choose, or one model of each vendor.
3. It asks for the thinking level.
4. It shows the recipients, their order and the billing note. You pick `Start review`, `Change choices` or `Cancel`.
5. It packs the files to send. It leaves out `.git`, `.env*`, credential folders, private keys, logs and transcripts.
6. Before each reviewer, it scans the repo and the bytes to send for secrets and confidential terms.

When the scan finds nothing, every vendor of your policy file is allowed. A repo with a `.env*` file,
a secret or a confidential term is restricted. Then an outside reviewer needs an opt-in entry that has not expired.
`zai` is then always refused. If the check itself fails, nothing is sent.

Each reviewer works alone, one after the other, and never sees the replies of the others.
In a run with no person to answer, only your current model reviews.

## Cautions

- **Another vendor's reviewer reads files of your repo.** The scan for secrets is not a promise that nothing
  private is left. Run `--preflight` first, or choose `Current model` to stay with one vendor.
- **It knows your clients only from your list.** Put one name per line in `~/.claude/client-names.txt`.
  A repo with such a name is then restricted. [Council](council.md) reads the same file.
- **Each extra reviewer costs a full review.** They run one after the other, so the run is also slower.
- **In a repo that you trust, it runs quick checks that the repo defines** (tests, linters).
  In another person's repo it reads only, unless you approve a command.
- **Some of its own tests need a policy file with four Claude tiers.** With the three-tier example policy
  they are skipped.

## Install

`./install-module repo-review` does the whole install. `install.sh` also installs it with the routing
framework ([install](../INSTALL.md)). Without `--target-home`, `install.sh` writes to a new scratch folder.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/repo-review ~/.claude/skills/
```

</details>

## Check it works

```bash
python3 ~/.claude/skills/repo-review/scripts/repo_inventory.py . --format markdown
```

It prints an inventory of the current repo. With a `model-routing.yaml` in place, this shows
which vendors may review the repo:

```bash
python3 ~/.claude/skills/repo-review/scripts/review_run.py . --preflight
```

Then type `/repo-review` in a git repo.

## Remove

```bash
rm -r ~/.claude/skills/repo-review
```

## Files

- `harness/skills/repo-review/SKILL.md`: the seven steps.
- `harness/skills/repo-review/references/`: the scoring rules, the rules for evidence and the choice of models.
- `harness/skills/repo-review/scripts/repo_inventory.py`: counts folders, manifests, CI commands, agent files,
  tests that nothing runs and broken links. It never runs code of the repo.
- `harness/skills/repo-review/scripts/review_run.py`: asks the chosen models, each in a fresh read-only session.
- `harness/skills/repo-review/evals/`: cases that measure if a review finds known faults.
