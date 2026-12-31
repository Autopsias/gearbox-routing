# Remote test runs (`cirun`)

Runs your tests on a fresh machine through GitHub Actions, so your own machine stays free.
It sends your code to GitHub and, if you choose, to a machine in your own AWS account.
These runs can cost money.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module remote-tests
```

| | |
|---|---|
| **Status** | Experimental |
| **Platform** | macOS, Linux |
| **Needs** | `python3`, `git`, `gh` (signed in), `gitleaks`, PyYAML or `ruby`, and a GitHub repo, best a **private** one. For AWS machines: [RunsOn](https://runs-on.com) in your own AWS account. |

## Use it

Set up the repo once (see [Install](#install)). Then, in the repo:

```bash
~/.claude/scripts/cirun
```

It tests your working tree as it is now, also before you commit. It leaves out new files
that git does not track, unless you add `--include-untracked`. The last line is the
result, for example:

```text
FAILED tests.test_cart::test_total
cirun: exit 1, tests_failed https://github.com/acme/shop/actions/runs/123
```

| You type | What happens |
|---|---|
| `cirun` | Runs the `default` target and waits for the result |
| `cirun --target unit -- -k cart` | Runs another target, with extra arguments for its command |
| `cirun --fresh` | Runs again, also when this code passed in the last 24 hours |
| `cirun doctor` | Names what is missing in the setup |
| `cirun status` | Shows the AWS cost of this month and your limit |

The script is at `~/.claude/scripts/cirun`. The table leaves out the folder.

## Exit codes

| Code | Meaning | What you do |
|---|---|---|
| 0 | Passed. The line says `reused` when an earlier pass of the same code counts | Nothing |
| 1 | A test failed | Fix it |
| 2 | Wrong call or wrong setup | Fix it |
| 3 | A newer run of the same branch and target replaced this one | Read the newer run |
| 70 | `cirun` itself crashed | Report the bug |
| 75 | No result | Run the tests on your own machine. `cirun` does not do this for you |
| 124 | The tests ran longer than the time limit | Treat it as a failure |
| 130 | You interrupted it | Nothing |

With exit 75, the line names the reason:

| Reason | What it means |
|---|---|
| `secret_in_snapshot`, `scanner_missing` | `gitleaks` found a secret, or `gitleaks` is not installed. Nothing left your machine |
| `public_dirty` | The repo is public and you have uncommitted changes |
| `snapshot_refused` | Your own `before_push` check, or the `only` list, refused |
| `not_private` | The separate test remote is not private |
| `workflow_missing`, `workflow_modified` | The workflow is not on the default branch, or your branch changed it |
| `push_triggers_workflow` | Another workflow can start on the temporary branch |
| `push_refused` | `git push` failed, for example in your pre-push hook |
| `cost_limit` | The AWS limit of the month is reached |
| `network`, `auth` | GitHub is not reachable, or `gh` is not signed in |
| `dispatch_lost`, `runner_unavailable`, `cancelled_external`, `no_result`, `sha_mismatch` | GitHub or the machine gave no usable result |

The [contract](../../harness/docs/reference_cirun_contract.md) has every limit and rule.

## Cautions

- **Your code leaves your machine.** `cirun` pushes a snapshot to a temporary branch,
  with your commits that are not yet on GitHub. It deletes the branch afterwards, but
  GitHub can still serve those commits by their id.
- **For a public repo, the pushed commits are public.** It tests committed code only and
  refuses uncommitted changes.
- **The secret scan is not a guarantee.** It refuses what `gitleaks` finds, and only that.
- **Each run on an AWS machine costs money.** The limit is $300 a month. Change it with
  `git config --global cirun.costLimit <dollars>`. It is not a hard limit for your bill.
- **The limit needs a recent cost figure.** Run `cirun status --refresh`. It asks AWS Cost
  Explorer, which costs $0.01. Without an answer from the last 3 days, nothing stops.
- **GitHub's machines use the Actions minutes of your account** in a private repo. When no
  minutes are left, the job does not start and `cirun` ends with exit code 75.

## Install

`./install-module remote-tests` does the whole install.

In each repo that you want to test remotely:

1. Pick the machine, and type one of these. Each writes `.claude/cirun-targets.json` and the workflow. It does not commit or push.
   - `~/.claude/scripts/cirun init --runner ubuntu-latest`: GitHub's own machine. No AWS account.
   - `~/.claude/scripts/cirun init --runner <label>`: your own GitHub runner with that label (Linux).
   - `~/.claude/scripts/cirun init`: a RunsOn machine in your AWS account.
2. Write the command that runs your tests in `.claude/cirun-targets.json`, at the target `default`
   (it starts as `make test`). Write your install steps in the marked place of the workflow.
3. Merge both files into the default branch.
4. Type `~/.claude/scripts/cirun doctor`. It names what is missing.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/scripts ~/.claude/docs
cp harness/scripts/cirun harness/scripts/cirun.py harness/scripts/cirun_template.yml \
   harness/scripts/cirun_{cost,init,judge,lib,only,remote,result,retry,reuse,scan}.py ~/.claude/scripts/
cp harness/docs/reference_cirun_contract.md ~/.claude/docs/
chmod +x ~/.claude/scripts/cirun
```

</details>

## Check it works

```bash
~/.claude/scripts/cirun doctor
```

Then `~/.claude/scripts/cirun` runs the tests. Exit code 0 is a pass.

## Remove

```bash
rm ~/.claude/scripts/cirun ~/.claude/scripts/cirun.py ~/.claude/scripts/cirun_*
```

In each repo, delete `.claude/cirun-targets.json` and the workflow file.

## Files

- `harness/scripts/cirun` and `harness/scripts/cirun*.py`: the command.
- `harness/scripts/cirun_template.yml`: the workflow that `cirun init` writes into your repo.
- `harness/docs/reference_cirun_contract.md`: the exact behaviour.
