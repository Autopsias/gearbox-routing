# What each part sends, and where

Gearbox has no server, no account and no telemetry. It is files on your computer.

This can leave your computer:

1. **What your agent already sends.** Claude Code sends your conversation to Anthropic, Codex
   to OpenAI, Antigravity to Google. Gearbox does not change this.
2. **What some modules send to one more company.** You install these modules one by one:
   [modules that send content](#modules-that-send-your-content-to-another-company).
3. **What goes to your own accounts**, for example a branch to GitHub:
   [modules that use your accounts](#modules-that-use-your-own-accounts).
4. **Search words**, from the parts that do [research on the web](#parts-that-search-the-web).

If a client or an employer sets rules for your code, read the first table before you install.

## Modules that send your content to another company

| Module | What it sends, to whom, and what happens first |
|---|---|
| [Adversarial review](modules/adversarial-review.md) | Your change or your plan **→ OpenAI, through Codex.** It does not ask. The command is your yes. |
| [Plan pipeline](modules/plan-pipeline.md), with review checks | The change of a session, or the plan **→ OpenAI, through Codex.** It refuses a project with a secret or a `.env` file. Without Codex the check waits for you. |
| [Grilling](modules/grilling.md), when adversarial review is installed | Your plan, in the last step **→ OpenAI, through Codex.** Nothing asks you. |
| [Council](modules/council.md) | Your question and the files that you name **→ the company of each guest: Anthropic, OpenAI, Google.** `gitleaks` must find no secret, and you approve the text. When you set `council_auto_policy` to on, some commands ask one guest without you. |
| [Repo review](modules/repo-review.md), with other reviewers | Files of your repo **→ each company that you pick.** A check for secrets, then you confirm the list. |
| [Decision memos](modules/memo-loop.md) | Your memo **→ OpenAI, through Codex, or a chat app where you paste it.** The command is your yes. |
| [Office trust layer](modules/trust-layer.md) | Excerpts of your document **→ the company of the reviewer model.** It masks sensitive values. By default, it does not send whole sensitive files. |
| [UI design and review](modules/ui-craft.md) | Screenshots of your page **→ OpenAI, through Codex.** Nothing asks you. To keep it with Claude only, ask for a review without Codex. |
| [Explainers](modules/eli5.md) and [summaries](modules/tldr.md) | The page and the source passages behind it, for the review by a second model **→ the company of that model.** Only for a page that you share with others. Say "just for me" to skip it. |
| [NotebookLM](modules/notebooklm.md) | Each source that you add **→ Google.** The command is your yes. |
| [Video creator](modules/video-creator.md), with `edge-tts` voices | The spoken text **→ Microsoft.** Choose a local voice to keep the text on your computer. |

## Modules that use your own accounts

| Module | What it does | Where |
|---|---|---|
| [Remote test runs](modules/remote-tests.md), also through the [machine governor](modules/govrun.md) | Copies the code of a repo that you set up for it to a test machine | GitHub, or your own AWS account. Can cost money |
| [Test and CI](modules/test-and-ci.md), [plan pipeline](modules/plan-pipeline.md) | Pushes branches and opens pull requests | Your GitHub repo |
| [Repo health](modules/repo-health.md), [cost reports](modules/cost-and-usage.md), [explainers](modules/eli5.md) | Can publish the report as a page | Your Claude account, private until you share it |
| [Follow-up ledger](modules/follow-ups.md) | One email a day, off until you set it up | Your own AWS account |
| [Run Board](modules/run-board.md) | Reads pull requests and test runs. The coordinator is a paid model run | GitHub, and Anthropic |

## Parts that search the web

The research parts send search words, not files: `/routing-update`, `/worth-adopting`,
`/jev-fit-scan`, `/rust-migration-review`, `/plan-harden`, and the subagents `digdeep`,
`aws-cost-calculator` and `aws-service-researcher`. They use the search tools that you
connected to your agent, for example Exa, Ref or Perplexity. A search question can name
your project. Tell the agent when it must not.

## Parts that stay on your computer

- **The routing policy.** `install.sh` copies files. The resolver reads one file.
- **`install-module`.** It copies files into `~/.claude` and edits `settings.json`. With `--agent`, it
  also writes to `~/.agents/skills` or `~/.codex/skills`.
- **The guards and hooks**: git safety, compaction policy, small hooks. The machine governor
  too, until you set up remote test runs.
- **The status line.** It reads what Claude Code gives it.
- **Mac care and the agent janitor.**

`scripts/update.py` gets the newest version from GitHub, and only when you add `--apply`.

## What Gearbox writes

| Where | What |
|---|---|
| `~/.claude/` | The parts that you install |
| `~/.gearbox-state/` | Local logs and state: hook times, the queue, usage |
| `_plans/` in your repo | Your plans, with the prompts and the results |

Reports about usage and cost read your past sessions. They can contain private text, so look
at a report before you share it.

## How to send less

- **Client names, for Council and Repo review:** put one name per line in
  `~/.claude/client-names.txt`. A text with such a name then goes to no other company. Use one
  word in plain letters: `tyrell` also finds “Tyrell Corp”. To allow a company to read that
  client, add a line to `client_model_approvals` in `~/.claude/model-routing.yaml`.
- **The other modules do not know your clients.** Adversarial review, plan reviews, memos and
  UI reviews send what you give them. Do not use them for a client that forbids it.
- **No second company for your code or text:** do not install Codex or the modules of the first
  table. The plan pipeline is the exception, and it needs both of these: tell it to use only your
  tests as the check, and add `--no-harden` to `/plan-builder`. Your own accounts and web searches
  are separate, as the two sections above say.
- **A module you do not trust yet:** run `./install-module --dry-run <name>` and read its files.
  All of it is plain text.
