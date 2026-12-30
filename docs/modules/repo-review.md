# Repo review (`/repo-review`)

Reviews a whole repo and changes nothing in it. It starts with the user of the repo: it tries
one real task and one failure, then reports what is good, bad and ugly, with a list of
actions in order of effect. You choose the reviewers: the model of your session, a list of
models, or one model of each vendor. Each reviewer works alone and never sees the replies
of the others.

| | |
|---|---|
| **Status** | Optional · stable — has its own tests |
| **Platform** | Any with `python3` and `git`. Python standard library only. |
| **Needs** | Nothing for a review by your own session. For other reviewers: a `model-routing.yaml` (step 1 of the [install](../INSTALL.md) puts it in place) and the signed-in command line of each vendor (`claude`, `codex`, `agy`). `gitleaks` 8.20 or later: without it no file goes to another reviewer. Optional: a web search MCP server, to check for current versions. |

## What you get

- `harness/skills/repo-review/SKILL.md` — the seven steps, from the choice of reviewers to the list of actions.
- `harness/skills/repo-review/references/` — the scoring rules, the rules for evidence, and the choice of models.
- `harness/skills/repo-review/scripts/repo_inventory.py` — counts folders, manifests, CI commands, agent files, tests that nothing runs, and broken links. It never runs code of the repo.
- `harness/skills/repo-review/scripts/review_run.py` — asks the chosen models, one after the other, each in a fresh read-only session.
- `harness/skills/repo-review/evals/` — cases that measure if a review finds known faults.

## Install

`install.sh` installs it with the routing framework ([`INSTALL.md`](../INSTALL.md)). To copy it by hand:

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/repo-review ~/.claude/skills/
```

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

## Cautions

- **Another vendor's reviewer reads files of your repo.** When the check of the repo finds
  no sensitive content, every vendor of your policy file is allowed. Nothing goes out before you
  confirm the list of reviewers. Run `--preflight` first, and choose `Current model` to
  stay with one vendor.
- Three reviewers cost three full reviews. They run one after the other, so it is also slower.
- In a repo that you trust, it runs quick checks that the repo defines (tests, linters). In
  another person's repo it reads only, unless you approve a command.
- `scripts/test_review_*.py`: 8 tests need a policy file with four Claude tiers. With the
  three-tier example policy they are skipped.
