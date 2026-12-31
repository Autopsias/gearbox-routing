# Repo health (`/repo-health`)

Scores your whole repo from 0 to 100 and shows what to fix now and what can wait.
It covers security, code quality, tests, CI, AI readiness and hygiene, on a dashboard with history.
It fixes nothing without your go-ahead, unless you use `--fix-blocking` or set up the weekly job.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module repo-health
```

| | |
|---|---|
| **Status** | Stable — has its own tests |
| **Platform** | Any with `python3` and `git`. The scripts use the standard library only. |
| **Needs** | For the full set of checks: `gitleaks`, `semgrep` (or `bandit`), `ruff`, `pip-audit` or `npm audit`, `deptry`, `gh`. A missing tool skips its check. The security review needs a [skill that you add](#add-the-skills-that-are-not-shipped). To fix findings: the [code quality](code-quality.md), [test and CI](test-and-ci.md) and [support agents](support-agents.md) modules. |

**When to take which.** Take `/repo-health` for a score from fixed checks.
Take [`/repo-review`](repo-review.md) for a judgement of how well the repo serves its users.
Take [`/code-quality`](code-quality.md) only for large files, long functions and complexity.
Take [`/declutter`](code-quality.md) for a deep search for code that you can delete.

## What the result means

- **The score** goes from 0 to 100, per area and for the whole repo. A pass counts 1, a warning 0.5 and a fail 0.
  A blocking check counts twice. Checks that do not apply, or did not run, are not in the score.
- **BLOCKING** means fix it now. Examples: a live secret, a dangerous CI workflow, a vulnerable dependency, a failing test suite.
- **ADVISORY** means the fix improves the repo. It never blocks.
- **The verdict** is `AT RISK` when a blocking check fails. It is `NEEDS ATTENTION` when an advisory
  check fails or a blocking check did not run. Else it is `HEALTHY`.

## Use it

Only you can start it. Type the command in a git repo.

| You say | What happens |
|---|---|
| `/repo-health` | It runs the health, security and performance checks. It asks once which design reviews you also want. You get the verdict, the dashboard and one decision card. |
| `/repo-health health` | It runs the scored checks only. |
| `/repo-health refactoring` | It runs that design review and writes one summary and one decision card. |
| `/repo-health --fix-blocking` | Subagents repair the blocking findings. |
| `/repo-health --plan` | It turns the findings into one plan. This needs the [plan pipeline](plan-pipeline.md). |

The design reviews are:

- `refactoring`: modules that are hard to use, change or test.
- `over-engineering`: a quick scan for what can go. `/declutter` is the deep audit.
- `trust-ladder`: rules of the repo that could become automatic checks, and faults that remain in other places.
- `test-value`: which tests are worth keeping. It looks at mocks and test coverage.

`/repo-health correctness` proves one area of the repo with failing tests. It asks which area and costs about $2.
It runs only when you name it. `/repo-health all` does not include it.

## What it changes

- It writes `.claude/health/` in the repo: `scorecard.json`, `HEALTH.html`, `history.jsonl`, and `REVIEW.md` after a design review.
- It keeps a marker for the secrets scan inside `.git`, and can keep a separate git worktree for scans.
- It sends you `HEALTH.html` and can publish it as a Claude Artifact.
- It runs your test suite as one check. That can take minutes.

## The weekly keep job (off until you set it up)

`/repo-health keep` repairs your repos by itself. It takes a red main branch, security alerts,
dependency updates and code faults from issues. It opens a pull request for each repair.
It merges one only when ten conditions hold. For a code repair, one is a test that fails without it.
Another is a separate review of the change. It never deploys, and it never writes in a repo that is not on your list.

To set it up:

1. Install the [plan pipeline](plan-pipeline.md) and the [follow-up ledger](follow-ups.md). The job uses their files.
   It also uses PyYAML and `harness/scripts/doc_check.py`, which you copy to `~/.claude/scripts/`.
2. Copy the two example settings and write your own repos in them:

   ```sh
   cd ~/.claude/skills/repo-health
   cp -n keep-repos.example.json keep-repos.json
   cp -n keep-private.example.json keep-private.json
   ```

3. In `keep-private.json`, set `account` (your GitHub user) and `list_repo` (the repo whose
   default branch holds `skills/repo-health/keep-repos.json`). The job reads the list from that branch,
   so a session cannot widen it on your disk.
4. Give each repo the mode `pr-only` first. With `merge` the job may merge.
5. Type `/repo-health keep --dry-run`. It changes nothing. Read the report.
6. Let a weekly scheduler start `claude -p "/repo-health keep"`.

The file `~/.gearbox-state/keep/STOP` stops every merge. The full rules are in
`harness/skills/repo-health/references/keep.md`.

## Cautions

- **The default run includes a security review that needs a skill this repo does not ship.** [Add it](#add-the-skills-that-are-not-shipped).
- **It runs code of your repo** (tests and check commands). Do not use `--fix-blocking` on a repo that you do not trust.
- **A high score can hide checks that did not run.** Read the verdict and the pending rows.
- **The secrets-history scan reads only new commits after its first run.** A leak stays a fail until you remove
  the secret from the history. The scan stops after `REPO_HEALTH_SECRETS_CAP_S` seconds (default 900) and then shows `pending`.
- **An AWS runner gets your code when you configure one** (`suite_cirun_target` in `.claude/health/config.json`).

## Install

`./install-module repo-health` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/repo-health ~/.claude/skills/
```

</details>

## Check it works

```bash
python3 ~/.claude/skills/repo-health/scripts/health.py --help
```

It lists the subcommands, among them `collect`, `set`, `render` and `fix-routes`. Then type `/repo-health` in a git repo.

## Remove

```bash
rm -r ~/.claude/skills/repo-health
```

In each repo that you scanned, delete `.claude/health/` if you do not want its history.

## Add the skills that are not shipped

Put each skill in `~/.claude/skills/repo-health/vendor/<name>/` yourself:

- `security-review` from
  [getsentry/skills](https://github.com/getsentry/skills/tree/24fdb833b9e67670a027e3b482189100a69ff7f9/skills/security-review)
  (its references derive from OWASP text under CC BY-SA 4.0). The security review of the whole repo, `--deep`
  and the review of recent changes need it.
- `cloudflare-security-audit` from
  [cloudflare/security-audit-skill](https://github.com/cloudflare/security-audit-skill/tree/c1c8a8c1471069fb0e188eeaff69b8e8db6564a8/skills/security-audit)
  (MIT), only for a repo that you mark as exposed to the outside. It also needs Node. Without it, that audit
  stops at once, with a message about the "run contract".
- `supply-chain-risk-auditor` from [trailofbits/skills](https://github.com/trailofbits/skills), for the dependency risk check.

When you add a copy, also add its row to `vendor.json` (repo, path, pin).
If you do not, the `sec.vendor-pins` check refuses with exit 2.

## Files

`harness/skills/repo-health/` holds:

- `SKILL.md` and `references/`: the flow of a run, the check catalogue and the review procedures.
- `scripts/`: the collector (`health.py`), the renderer, the fix routes and the weekly job.
- `assets/template.html`: the dashboard template.
- `vendor/`: a pinned copy of Sentry's `gha-security-review` skill (Apache-2.0) for GitHub Actions.
