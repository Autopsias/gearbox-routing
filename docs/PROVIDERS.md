# Providers and agents

Gearbox works with the models of four companies. You choose one when you install, and you can
[change it later](INSTALL.md#change-the-provider). The task classes stay the same. The model names
and the effort settings change.

## The models

| Provider | Easy, normal and hard work |
|---|---|
| `anthropic` | Claude Haiku 5.5 · Claude Sonnet 5.6 · Claude Opus 5.6 |
| `openai` | `gpt-6-luna` · `gpt-6.2-sol` · `gpt-6.3-astra` |
| `gemini` | `gemini-3.5-flash-lite` · `gemini-4-hydrogen` · `gemini-4-neon` |
| `zai` | `glm-5.3-flash` · `glm-5.3-flash` · `glm-5.4` |

Easy work is the class `mechanical`. Normal work is `standard_build` and `agentic_build`. Hard
work is `deep_reasoning` and `linchpin`. At Z.ai, easy and normal work share one model.

These are examples. We checked them on each company's own pages on 2026-12-30. The Z.ai
names had their last live test on 2026-11-27. Model names and prices change, so check them
before you rely on them. The full data is in
[`claude/model-routing.yaml`](../claude/model-routing.yaml).

With `anthropic`, there is one stronger model that is not in the table: Claude Fable 5.2. It gets
work only after a failure on Opus, or when you ask for it.

## Choose one

Try it first. This makes a new folder and does not change your setup:

```bash
./install.sh --accept-example-profile --provider openai
```

`--provider` is the company of the models. `--platform` is your agent. For example, OpenAI models
in Codex:

```bash
./install.sh --platform codex --provider openai \
  --target-home "$HOME/.codex" --accept-example-profile \
  --i-understand-this-mutates-live-home
```

[The command for each agent](INSTALL.md#2-install-it-for-real). Without `--provider`, you get the
usual one for your agent: `anthropic` for Claude Code, `openai` for Codex, `gemini` for
Antigravity.

To change it later, follow [Change the provider](INSTALL.md#change-the-provider). The change
is complete when the check says `PASS`.

## Which agent can use what

| Agent | What works |
|---|---|
| **Claude Code** | Everything. The author uses Gearbox in it every day |
| **OpenAI Codex** | The routing policy, the plan runner, and [Codex versions of 21 skills](MODULES.md#use-a-module-in-codex) |
| **Google Antigravity** | The routing policy and four skills, in the app and in the command line |
| **Claude Code on GLM models** | The plan runner can run a plan on Z.ai models, from a separate Claude Code setup (`~/.claude-glm`) |
| **Claude Code on Gemini models** | [A guide](../harness/docs/gemini-claude-code-setup.md) with a proxy. Experimental |
| **Another agent, or your CI** | The policy is a YAML file, and the resolver is one Python function. [Integration](INTEGRATION.md) |

Hooks, the status line and subagent files are functions of Claude Code. They do not work in
other agents.

## Effort is not the same everywhere

"High" at one company is not "high" at another. So the policy never compares them. It uses three
words of its own: `light`, `standard` and `thorough`. Each provider has a table that turns them
into its own levels. For `anthropic` they are `low`, `medium` and `high`.

| Provider | Its setting, and what it changes |
|---|---|
| `anthropic` | `effort`. All output: the thinking, the text and the number of tool calls. A low effort makes the agent do less, not only think less |
| `openai` | `reasoning.effort`. How long the model thinks before the visible answer |
| `gemini` | `thinking_level`. The limit for thinking. The model can use less. Do not send `thinking_budget` with it: the API refuses both together |
| `zai` | `reasoning_effort`. Thinking is always on. Z.ai recommends `max` for code, so only light work gets a lower level |

When a model has no such setting, its place in the policy file says `null`. Then send no setting.

## Keep the names correct

A wrong model name makes a route fail. An old price makes a cost estimate wrong. Check a provider when it brings a
new model, and at least four times a year:

1. Type `/routing-update` in your clone of this repo. It reads the pages of the company,
   shows the change, and waits for your yes.
2. Or do it by hand: correct `models:`, `effort.map` and `prices` for that provider, set
   `calibration.date` to today, and run the [check](INSTALL.md#check-it-later).

The check warns when a date is too old. In this repo, a weekly job also opens an issue.
Decide who does this in your team. If nobody does, the examples become old without a sign.

## Add another provider

You add data, not code. Read [the steps](METHODOLOGY.md#5-add-a-brand-new-provider) and
[the format](../ARCHITECTURE.md#3-provider-profiles).
