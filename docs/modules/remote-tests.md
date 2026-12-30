# Remote test runs (`cirun`)

Runs the tests of a repo on a fresh machine through GitHub Actions, and returns the
verdict as an exit code. The machine is GitHub's own, your own runner, or one in your AWS account. Your own machine stays free while agents work. It tests your
working tree as it is now, also before you commit.

| | |
|---|---|
| **Status** | Optional · experimental |
| **Platform** | macOS, Linux |
| **Needs** | `gh` (signed in), `gitleaks`, and a GitHub repo, best a **private** one: for a public repo it tests committed code only. For AWS machines: [RunsOn](https://runs-on.com) in your own AWS account. |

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

1. Pick the machine, and type one of these. Each writes `.claude/cirun-targets.json` and the workflow.
   - `~/.claude/scripts/cirun init --runner ubuntu-latest`: GitHub's own machine. No AWS account.
   - `~/.claude/scripts/cirun init --runner <label>`: your own GitHub runner with that label (Linux).
   - `~/.claude/scripts/cirun init`: a RunsOn machine in your AWS account.
2. Write the command that runs your tests in `.claude/cirun-targets.json`, at the target `default`
   (it starts as `make test`). Write your install steps in the marked place of the workflow.
3. Merge both files into the default branch.
4. Type `~/.claude/scripts/cirun doctor`. It names what is missing.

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
- GitHub's own machines use the Actions minutes of your account in a private repo. When no minutes
  are left, GitHub does not start the job, and `cirun` ends with exit code 75. The option
  `--runner ubuntu-latest` is new: its tests pass, but nobody ran it on a GitHub machine yet.
- Each run on an AWS machine costs money. You can set a monthly limit, which
  stops new AWS runs of a session. It is not a hard limit for your bill.
