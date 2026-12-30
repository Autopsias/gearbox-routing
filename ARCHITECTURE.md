# How routing works

Gearbox picks a model and an effort level for each task. The choice comes from one
policy file that you can read and change: [`claude/model-routing.yaml`](claude/model-routing.yaml).

## The idea in one minute

1. You, or your agent, give the task one of five **classes**.
2. The policy gives each class a **tier** and an **intent**. A tier is how strong
   the model is. An intent is how much depth the task deserves.
3. The **provider profile** turns the tier into a model, and the intent into an
   effort level. You pick one provider at a time.
4. If the task fails twice for the same reason, you move one step up.

```mermaid
flowchart LR
  T[Task] --> C[Class]
  C --> P[Tier + intent]
  P --> M[Model + effort]
  M -- 2 failures, same root cause --> U[One step up]
  U --> M
```

These are the five classes with the shipped Anthropic profile:

| Class | Typical task | Tier, intent | Model, effort |
|---|---|---|---|
| `mechanical` | Rename, format, codemod, doc edit | `cheap_fast`, `light` | `claude-haiku-5-5`, `low` |
| `standard_build` | CRUD, wiring, templated feature | `workhorse`, `standard` | `claude-sonnet-5-6`, `medium` |
| `agentic_build` | Multi-file change, non-obvious bug | `workhorse`, `thorough` | `claude-sonnet-5-6`, `high` |
| `deep_reasoning` | Architecture, security, hard root cause | `frontier_reasoner`, `thorough` | `claude-opus-5-6`, `high` |
| `linchpin` | One-shot decision that you cannot undo | `frontier_reasoner`, `thorough` | `claude-opus-5-6`, `high` |

**Example.** A bug spans three files. That is `agentic_build`, so it starts on
`claude-sonnet-5-6` at `high`. It fails twice for the same reason. Each further
failure moves one step:

1. `claude-sonnet-5-6` at `xhigh`.
2. `claude-opus-5-6` at `low`, then `medium`, `high` and `xhigh`.
3. Then the resolver answers `exhausted`. The policy names two more steps for you
   to take yourself: a stronger "apex" model, then a second model as a reviewer.

The policy also suggests one step between effort and tier. A single advisor agent
writes a plan, and the stuck agent continues on its own model. The resolver does
not take that step for you.

The shipped values are examples. No measurement backs them. To set your own, read
[the method](docs/METHODOLOGY.md). The rest of this page is the exact rules.

## 1. Capability tiers (provider-neutral)

Task classes point at tiers, never at model ids.

| Tier | What it buys | Typical use |
|---|---|---|
| `cheap_fast` | The cheapest competent model | renames, formatting, codemods, doc edits |
| `workhorse` | A mid-price generalist with reliable tool use | CRUD, wiring, multi-file refactors |
| `frontier_reasoner` | The provider's strongest reasoning model | architecture, unclear tradeoffs, irreversible calls |

The five classes stay the same when you change provider or model:

```yaml
task_classes:
  mechanical:     { tier: cheap_fast,        effort: light    }
  standard_build: { tier: workhorse,         effort: standard }
  agentic_build:  { tier: workhorse,         effort: thorough }
  deep_reasoning: { tier: frontier_reasoner, effort: thorough }
  linchpin:       { tier: frontier_reasoner, effort: thorough }
```

Here `effort:` holds an **intent** (§2), not a provider's effort level. Each row
must stay on one line, because the scripts read it with patterns. A row may add
`min_tier: <tier>`, a floor for that class on escalation and degrade.

**Main session.** A session cannot change its own model or effort. The
`main_session` block therefore only recommends a setting, and you apply it with
`/model` and `/effort`. The shipped value is `frontier_reasoner` at `light`.

## 2. Effort is provider-specific behaviour, not a portable dial

**Effort levels do not translate between providers, and Gearbox ships no
equivalence table.** The controls differ in kind:

- **Anthropic `effort`** changes behaviour: thinking depth, number of tool calls,
  persistence and how literally the model follows instructions.
- **OpenAI `reasoning_effort`** and **Gemini `thinking_level`** mainly limit how
  deeply the model thinks before it answers.
- Level names, defaults and behaviour change between releases. Never write a
  mapping from memory. Check the provider's current docs.

So the neutral layer only says how much depth the task deserves:

| Intent | Meaning |
|---|---|
| `light` | Rote change. Correctness is cheap to check. |
| `standard` | Normal depth for the tier |
| `thorough` | Hard, long or high-stakes. Depth is worth the cost. |

Each profile translates the intent to its own control. Two intents may map to the
same level. A model that rejects the control maps every intent to `null`.

## 3. Provider profiles

Every provider-specific fact lives under `providers:`. `active_provider:` selects
one of them. A provider change never touches `task_classes:`.

```yaml
active_provider: anthropic        # the only line a provider swap edits

providers:
  <name>:
    calibration:                  # required
      status: researched          # or unresearched
      date: <ISO date>            # when these values were checked
      provider_version: null
      research_ref: <text>        # what backs the maps
    models:                       # tier -> model id
      cheap_fast:        <model-id>
      workhorse:         <model-id>   # two tiers may share one id
      frontier_reasoner: <model-id>
    effort:
      control: <name>             # effort | reasoning_effort | thinking_level
      map:                        # intent -> level, one line per tier
        cheap_fast:        { light: <lvl>, standard: <lvl>, thorough: <lvl> }
        workhorse:         { light: <lvl>, standard: <lvl>, thorough: <lvl> }
        frontier_reasoner: { light: <lvl>, standard: <lvl>, thorough: <lvl> }
    escalation:                   # or the literal: none
      trigger: <text>             # for people; the resolver never reads it
      effort_ladder:              # ordered levels per tier
        <tier>: [<lvl>, <lvl>]
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
      apex_model: <model-id>      # optional; the resolver never returns it
      invariants: [<text>]        # notes for people, not resolver logic
    degrade:                      # or the literal: none
      signals: [entitlement, unavailable]
      ladder: { <tier>: <tier> }
      floor: <tier>
      effort_on_degrade: { <tier>: <lvl> }
```

`effort.map` holds levels per tier, not per cell with its own date.
`calibration.date` dates the whole block.

**`degrade.signals` note.** `refusal` is not in the list by default. A refused
task goes to you, because a silent retry on a weaker model is refusal shopping.
Add `refusal` to a profile to opt in. The key is `signals:`, not `on:`, because
YAML 1.1 parsers read a bare `on` as the boolean `True`.

**`calibration.status`.** The drift guard fails when the active provider is
`unresearched`. The resolver does not check the status. The guard only warns when
`calibration.date` is more than 90 days old.

### Resolver contract (normative — the schema all profiles satisfy)

The resolver is stateless. It detects no failures and stores no position. You
report the signal and pass the current choice. One call gives one decision.

```python
resolve(task_class, active_provider, current=None, signal="none", ssot_path=None)
```

| Item | Rule |
|---|---|
| `current` | `None`, or `{"model_id": ..., "native_effort": ...}`: the result of the last call |
| `signal` | `none`, `failure`, `refusal`, `entitlement` or `unavailable` |
| Output | `{"model_id": ..., "native_effort": ...}`, or the string `exhausted` |
| Errors | An unknown class, provider or current model raises. So does a degrade signal that the profile does not list. |

**Baseline** (`signal="none"`): class, then tier and intent, then the tier's map.
A missing intent falls back to `standard`. An all-`null` map gives
`native_effort: None`, which means "do not set the control".

**Escalation walk** (`signal="failure"`):

1. Take the next level in the current tier's `effort_ladder`. With no current
   effort, take the first level.
2. If no level is left, or the current effort is not on the ladder, move up
   `model_ladder`. Enter the new tier at the **first** level of its ladder.
3. Skip a tier that resolves to the current model id, and any tier below the floor.
4. A current model below the floor skips step 1.

**Degrade walk** (`refusal`, `entitlement`, `unavailable`): follow
`degrade.ladder` and set the level from `effort_on_degrade`. A current tier at or
below the floor gives `exhausted`.

**Floor.** The floor is the higher of `degrade.floor` and the class's
`min_tier`. It overrides any ladder step, escalation or degrade. It does not apply
to the baseline, so `mechanical` still starts on `cheap_fast`.

**Scope.** Each new task starts from the baseline. A step up does not carry over
to the next task.

### Schema rules

- **Model ids are examples to verify.** Check ids, prices and effort behaviour in
  the provider's docs before you trust them.
- **Ladders are per provider.** The neutral layer assumes nothing about their shape.
- **Opt-out is explicit.** Write `escalation: none` or `degrade: none`. Then that
  walk returns `exhausted`. "A missing block is a validation error, not a
  default": the walk raises.
- **`standard` is the mandatory intent in every non-null effort map.** `light`
  and `thorough` are optional.
- **Every tier needs a map row.** A tier that rejects the control has an all-`null`
  row. A missing row raises, so `map: null` is not a usable placeholder.
- **Every profile covers every tier** that a task class uses, active or not. The
  drift guard checks this.
- **Change `calibration.date` when you change a `map` value.** No script checks this.
- **Escalate on evidence only.** `escalation.trigger` names something you can
  observe, such as two failures at one root cause. "It feels hard" is not a
  trigger. See [`docs/METHODOLOGY.md`](docs/METHODOLOGY.md) §3.

### The vendored resolver

[`claude/scripts/resolve_route.py`](claude/scripts/resolve_route.py) is the
reference implementation of this contract. It needs only the Python standard
library. [The integration guide](docs/INTEGRATION.md) shows how to call it. A
consumer that keeps its own copy of a ladder must have a guard that compares the
copy with the policy.

## 4. Anthropic profile — worked example (verify-before-use)

This is the shipped profile, without its comments and a few optional keys:

```yaml
providers:
  anthropic:
    calibration:
      status: researched
      date: 2026-12-30
      provider_version: null
      research_ref: "ILLUSTRATIVE PROFILE — not a calibration record. No measured result backs any value in this block. Model ids and prices checked against platform.claude.com (see date above); re-verify before use."
    models:
      cheap_fast:        claude-haiku-5-5
      workhorse:         claude-sonnet-5-6
      frontier_reasoner: claude-opus-5-6
    effort:
      control: effort
      map:
        cheap_fast:        { light: low, standard: medium, thorough: high }
        workhorse:         { light: low, standard: medium, thorough: high }
        frontier_reasoner: { light: low, standard: medium, thorough: high }
    escalation:
      trigger: "2 failures at the same root cause"
      effort_ladder:
        workhorse:         [medium, high, xhigh]
        frontier_reasoner: [low, medium, high, xhigh]
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
      apex_model: claude-fable-5-2
      apex_effort_ladder: [low, medium, high, xhigh]
    degrade:
      signals: [entitlement, unavailable]
      ladder: { frontier_reasoner: workhorse }
      floor: workhorse
      effort_on_degrade: { workhorse: high }
```

What follows from these values:

- `cheap_fast` has no effort ladder. A `mechanical` task that escalates goes
  straight to `claude-sonnet-5-6` at `medium`.
- `xhigh` is in the ladders and in no map row. No class starts on it.
- `max` is in no ladder. Only a person selects it.
- If `claude-opus-5-6` is unavailable, `deep_reasoning` degrades to
  `claude-sonnet-5-6` at `high`.
- `agentic_build` is already on the floor tier, so its degrade gives `exhausted`.

## 5. What deliberately does NOT exist

- **No effort equivalence table between providers.** See §2.
- **No neutral ladder shape.** Only the schema is neutral.
- **No fourth tier.** `agentic_build` shares a tier with `standard_build` and
  differs by intent. A fourth tier would fix one provider's price list into the
  vocabulary. Which tier a class uses is a measurement
  ([`docs/METHODOLOGY.md`](docs/METHODOLOGY.md) §2b).
- **No model ids in the neutral layer.** Ids live only in profiles.

## 6. Open questions

These are deferred until a real case needs them:

- Should `thorough` split into two intents, reasoning depth and persistence?
- Should there be a second axis for capability, such as long context or low latency?
- Where should the inclusion and tie-break rules for classes live? Today the
  routing block in `CLAUDE.md` or `AGENTS.md` carries the short cues.

## 7. The harness tree: wired hooks and platform limits

`harness/` is a synced copy of a working Claude Code setup. It is not part of the
routing schema. Its `settings.json` wires these hooks. Each command skips itself
when its file is missing.

| Event | Matcher | Hook | What it does |
|---|---|---|---|
| `Stop` | all | `turnend-guard.py` | Refuses to end a turn while a dispatched plan has unfinished work |
| `SessionStart` | all | `routing-cadence-check.py` | Reminds you to analyse routing outcomes |
| `SessionStart` | `compact` | `compact-policy.py session-start` | Restores context after a compaction |
| `SessionStart` | `startup` | `improve-nudge.py session-start` | Reminds you when the last full `/improve` is over 30 days old |
| `UserPromptSubmit` | all | `improve-nudge.py prompt` | Suggests `/improve` after the third pushback |
| `PostToolUse` | `Bash` | `improve-nudge.py finished` | Suggests `/improve` after a push, deploy or merge |
| `InstructionsLoaded` | all | `instructions-inventory.py` | Logs each instruction file a session loads |
| `PreToolUse` | `Agent` | `dispatch-audit.py` | Logs the model and effort of each subagent dispatch |
| `PreToolUse` | `Skill` | `skill-usage-log.py` | Logs each skill call |
| `PreToolUse` | all | `agent-elapsed-nag.py pre` | Reminds Claude to report cost after 30 minutes of a subagent or background task |
| `SubagentStop` | all | `agent-elapsed-nag.py stop` | Closes the timer of a finished subagent |
| `Stop` | all | `agent-elapsed-nag.py stopbg` | Drops timers of finished background tasks |
| `UserPromptSubmit` | all | `compact-policy.py prompt` | Applies the compaction policy |
| `PreToolUse` | `Bash` | `governor-hook.py` | Refuses a heavy test run that skips the `govrun` queue |
| `PreToolUse` | `Bash` | `git-tree-guard.py` | Blocks risky git commands on a shared tree |
| `PreSkillShellCommand` | `Bash`, `PowerShell` | `git-tree-guard.py` | The same check for shell commands that a skill runs |
| `PreToolUse` | `Bash`, `Write`, `Edit`, `MultiEdit`, `NotebookEdit` | `verify-state-guard.py` | Stops a dispatched agent from writing a plan's review record |
| `PreToolUse` | `Write` | `safe-refactor-advisory.sh` | Pauses a file split and offers the `safe-refactor` agent |
| `PreToolUse` | `CronCreate` | `followup-guard.py` | Refuses a session timer more than 6 hours ahead |
| `PreCompact` | `auto` | `compact-policy.py pre-compact` | Saves state before an automatic compaction |
| `PostCompact` | all | `compact-policy.py post-compact` | Re-orients the agent after a compaction |

The file also has entries for the hook of the Orca app, which do nothing outside
Orca. It sets the status line (`scripts/statusline.sh`).

Each hook belongs to a module. [`docs/MODULES.md`](docs/MODULES.md) links the card
with the files to copy, the settings entry and the removal steps. The
[agent janitor](docs/modules/agent-janitor.md) and the
[machine governor](docs/modules/govrun.md) cards list their platform limits.
