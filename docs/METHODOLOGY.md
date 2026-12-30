# Methodology: set the policy for your own work

This page shows how to decide which model and which effort each kind of task
gets. It starts with the procedure. Read
[how routing works](../ARCHITECTURE.md) first for the words tier, intent and
profile.

The shipped values are examples. Replace them with what you measure.

## The procedure

1. Sort your typical tasks into the five classes (§1).
2. Check your provider's current model ids and effort levels (§2).
3. Run your own tasks on each tier at each effort level. Record pass rate and
   cost per solved task (§2).
4. Cut each ladder where quality stops rising (§2a).
5. For each class, pick the cell that is good enough at the lowest cost (§2b).
6. Write the values and their evidence into the policy (§2).
7. Check the result, and review it on a schedule (§4).

```bash
bash claude/scripts/verify-routing.sh --core
```

## 1. Classify a task into a tier

Ask these questions in order:

| Question | Class | Tier, intent |
|---|---|---|
| Is the change rote and cheap to check (rename, format, codemod, dependency bump)? | `mechanical` | `cheap_fast`, `light` |
| Is it a build with a clear spec (CRUD, wiring, scaffolding)? | `standard_build` | `workhorse`, `standard` |
| Does it span files, need non-obvious integration or need real debugging? | `agentic_build` | `workhorse`, `thorough` |
| Is the judgment itself hard (architecture, security design, unclear tradeoff, a root cause that resisted two attempts)? | `deep_reasoning` | `frontier_reasoner`, `thorough` |
| Is it a one-shot decision that the rest of a plan rests on? | `linchpin` | `frontier_reasoner`, `thorough` |

If a task fits two classes, pick the higher one. One task that runs too high
costs little. A wrong low call can spread through a whole plan. If the same tie
comes back, change the class cues instead of deciding again each time.

The tier of `agentic_build` is the value to measure first. The shipped example
uses `workhorse`. On your models, `frontier_reasoner` can be the better answer.

`deep_reasoning` and `linchpin` resolve to the same model and effort in the
shipped policy. They differ in what you do around them, such as a second review.

## 2. Pick a `(tier, effort)` default for YOUR models

The policy ships four profiles: `anthropic`, `openai`, `gemini` and `zai`.

1. **Check the `models:` map.** Model ids change with each release. Read the
   provider's docs, not your memory. [`PROVIDERS.md`](PROVIDERS.md) says how often.
2. **Check the `effort:` map.** The three native controls differ in kind
   ([`ARCHITECTURE.md`](../ARCHITECTURE.md) §2). Do not copy a mapping from
   another provider or an older model.
3. **Run the grid.** Take tasks from your real work. Run every tier at every
   effort level. Record pass rate and cost per solved task for each cell.
4. **Record the finding.** Fill `status`, `date`, `provider_version` and
   `research_ref` in the profile's `calibration` block.

Do not use a vendor's claims or another team's grid. Both can be stale when the
provider ships a new model.

### 2a. Ladder saturation ("dead rungs")

Walk one tier from the lowest level up. Quality usually rises, then stays flat
while cost keeps rising. The level where it goes flat is the **saturation
point**. Each level above it is a **dead rung**: it costs more and is not
measurably better.

A provider may recommend its top level for agentic coding. That is not the same
as the last level that helps on your tasks.

End `escalation.effort_ladder` at the saturation point. A stuck task then moves to
a stronger model. It does not buy more of an effort that does not help. A level
above the cut stays available only when a person selects it.

For example, if `high` and `xhigh` score the same and `xhigh` costs half as much
again, end the ladder at `high`.

### 2b. Tier dominance (and inversions)

Now compare **across** tiers. One cell **dominates** another when it has higher
quality and lower cost per solved task. This happens because effort adds output
tokens, and a cheaper model that retries burns many of them. A stronger model at
a lower level can cost less per result.

Measure again after each major release. A new model at the old price can move a
whole class to another tier, although the task did not change.

If two intents map to the same level in one tier, check the map. It was probably
written for an older model that had a narrower useful range.

## 3. Treat effort as escalation, not a ceiling

The class default is where normal work starts. It is not a limit. The trigger to
go higher is **2 failures at the same root cause**. Do not go higher because a
task feels hard. Do not stay low to save money after the trigger fired. A
`mechanical` task that failed twice for one reason escalates like any other.

The policy's `escalation.ladder` sets this order:

| Step | Who takes it |
|---|---|
| 1. Raise effort one level | The resolver |
| 2. Ask one advisor agent for a plan. The stuck agent keeps its model. | You or your agent |
| 3. Raise the tier one step | The resolver |
| 4. Use the apex model, if the profile declares `apex_model` | You or your plan runner |
| 5. Ask a second model to review (`codex_peer`) | You or your agent |

Effort comes first because a tier costs more. Use a second model also for
architecture, irreversible or security-sensitive work.

The `effort_policy` block adds three rules:

- No class starts above `thorough`.
- At most one level above that, such as Anthropic's `xhigh`, is in the escalation
  ladder. It is in no `effort.map` row.
- The provider's top level is in no ladder. Only a person selects it.

The `zai` example is the exception to the last two rules. Its provider
recommends `max` for coding, so its map and ladder use `max`.

The apex model is not a tier. No class starts on it, and the resolver never
returns it. Use it only when the whole frontier ladder has failed.

**To lower a default, use a different test.** The question is "is the cheaper
setting no worse?", not "is the dearer one better?". Ties count as evidence, and
a weak eval pushes toward "no worse". Read
[ADR 0001](adr/0001-low-effort-non-inferiority.md) first.

**Degrade is separate.** It reacts to `entitlement` or `unavailable`, never to a
normal failure, and never goes below the floor. The rules are in
[`ARCHITECTURE.md`](../ARCHITECTURE.md) §3.

## 4. Run the retro → update loop

Calibration goes stale. Two skills close the loop:

| Skill | What it does | What it writes |
|---|---|---|
| `/routing-retro` | Reads recent transcripts and the misroute ledger. Finds tasks that ran too high or too low, cost outliers and wrong receipts. | Only an entry in [`MISROUTES.md`](../claude/evals/routing/MISROUTES.md), after you confirm it |
| `/routing-update` | Takes a new model, a price change, a deprecation or a retro finding. Researches it and proposes one changeset. | The policy, the version and `CHANGELOG.md`, after you approve |

Run `/routing-retro` after about a week or 30 sessions on new values. Run it at
once when a class feels wrong.

`/routing-update` stops unless a research tool is connected: Exa, Ref or
Perplexity. See [Dependencies & companions](INTEGRATION.md#dependencies--companions).

Make each change to a provider block through `/routing-update`. Otherwise the
version and the calibration history stop being reliable.

## 5. Add a brand-new provider

You add one `providers.<name>` block. You do not touch `task_classes:`, and you
do not change code. The exact schema is in
[`ARCHITECTURE.md`](../ARCHITECTURE.md) §3.

1. **Models.** Research the current lineup with a research tool. Give each tier
   one model id. Two tiers may share an id.
2. **Effort control.** Find the control's name and levels. Write in a comment
   what it changes: thinking depth only, or behaviour too.
3. **`effort.map`.** Write one line for each tier. `standard` is mandatory.
   `light` and `thorough` are optional. A model that rejects the control gets
   `{ light: null, standard: null, thorough: null }`. Never guess a level.
4. **Prices.** Under `prices.<name>`, give `in` and `out` per million tokens for
   each tier, with `as_of`, a `note` and a `source`. For cost reports, also add a
   `model_prices` row for each model id.
5. **Ladders.** Write `escalation` and `degrade`, or the literal
   `escalation: none` and `degrade: none`. A missing block is an error.
6. **Status.** Keep `status: unresearched` until steps 1 to 4 are done. No script
   can tell whether you did the research.
7. **Switch.** Set `active_provider: <name>`, render the routing block, then run
   the full check:

```bash
python3 claude/scripts/render-routing-digest.py
bash claude/scripts/verify-routing.sh --full
```

[`PROVIDERS.md`](PROVIDERS.md) covers the switch at install time and later. If
you need to edit the resolver to add a provider, first read the schema again.
