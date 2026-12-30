# Remote test runs (`cirun`)

Runs the tests of a repo on a fresh AWS machine through GitHub Actions, and returns the
verdict as an exit code. Your own machine stays free while agents work. It tests your
working tree as it is now, also before you commit.

| | |
|---|---|
| **Status** | Optional · experimental |
| **Platform** | macOS, Linux |
| **Needs** | `gh` (signed in), `gitleaks`, and a GitHub repo, best a **private** one: for a public repo it tests committed code only. The template uses [RunsOn](https://runs-on.com) machines in your own AWS account, which cost money. You can write another runner label in the workflow. |

## What you get

- `harness/scripts/cirun` and `harness/scripts/cirun*.py` — the command and its parts: `cirun init`, `cirun doctor`, `cirun`.
- `harness/scripts/cirun_template.yml` — the workflow that `cirun init` writes into your repo.
- `harness/docs/reference_cirun_contract.md` — the exact behaviour: exit codes, limits, what it refuses.

## Install

```bash
mkdir -p ~/.claude/scripts ~/.claude/docs
cp harness/scripts/cirun harness/scripts/cirun.py harness/scripts/cirun_template.yml \
   harness/scripts/cirun_{cost,init,judge,lib,only,remote,result,retry,reuse,scan}.py ~/.claude/scripts/
cp harness/docs/reference_cirun_contract.md ~/.claude/docs/
chmod +x ~/.claude/scripts/cirun
```

In each repo that you want to test remotely:

1. Type `~/.claude/scripts/cirun init`. It writes `.claude/cirun-targets.json` and the workflow.
2. Merge both files into the default branch.
3. Type `~/.claude/scripts/cirun doctor`. It names what is missing.

## Check it works

```bash
~/.claude/scripts/cirun doctor
```

Then `~/.claude/scripts/cirun` runs the tests. Exit code 0 is a pass, 1 is a failed test, 75 means that there is no verdict.

## Remove

```bash
rm ~/.claude/scripts/cirun ~/.claude/scripts/cirun.py ~/.claude/scripts/cirun_*
```

In each repo, delete `.claude/cirun-targets.json` and the workflow file.

## Cautions

- It pushes a snapshot of your working tree to a temporary branch of your repo. It
  refuses a snapshot in which `gitleaks` finds a secret, and uncommitted changes of a public repo.
- Each run costs money on AWS. You can set a monthly limit, which
  stops new runs of a session. It is not a hard limit for your bill.
