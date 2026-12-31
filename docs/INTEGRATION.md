# Integration: use the policy in your own tool or CI

Your tool reads [`claude/model-routing.yaml`](../claude/model-routing.yaml) or
calls the resolver. Do not copy the routing rules into your code, because a copy
drifts without a warning.

## The shortest example

From the root of this repo, run the demo. It needs only Python.

```bash
python3 claude/scripts/resolve_route.py
```

This is the Anthropic part of its output:

```text
=== anthropic ===
  baseline agentic_build -> {'model_id': 'claude-sonnet-5-6', 'native_effort': 'high'}
  escalate x1            -> {'model_id': 'claude-sonnet-5-6', 'native_effort': 'xhigh'}
  escalate x2            -> {'model_id': 'claude-opus-5-6', 'native_effort': 'low'}
  degrade (unavailable)  -> exhausted
```

In a CI step or a script, ask for one class:

```bash
python3 -c 'from claude.scripts.resolve_route import resolve
print(resolve("agentic_build", "anthropic"))'
```

```text
{'model_id': 'claude-sonnet-5-6', 'native_effort': 'high'}
```

## 1. The packaged resolver — the reference escalation/degrade path

This is the exact call shape:

```python
from claude.scripts.resolve_route import resolve

decision = resolve(
    task_class="agentic_build",
    active_provider="anthropic",  # or openai, gemini, zai, or your own profile
    current=None,                 # the last result, after the first call
    signal="none",                # none | failure | refusal | entitlement | unavailable
    ssot_path=None,               # None reads ../model-routing.yaml next to the script
)
print(decision)
# {'model_id': 'claude-sonnet-5-6', 'native_effort': 'high'}
```

After `install.sh`, the script is in `<target-home>/claude/scripts/`. Add that
folder to `sys.path` and import `resolve_route`.

The module also has two wrappers around `resolve()`. They hold no ladder logic.

| Call | Same as | Extra argument |
|---|---|---|
| `escalate(task_class, active_provider, current, reason=None)` | `signal="failure"` | `reason` is text for your logs. It changes nothing. |
| `degrade(task_class, active_provider, current, signal="unavailable")` | `signal=signal` | `signal` selects the walk. The profile must list it. |

Handle these results:

| Result | Meaning |
|---|---|
| A dict | Use `model_id`. If `native_effort` is `None`, do not set the effort control. |
| `"exhausted"` | No step is left, or the profile opted out. Stop or ask a person. |
| `RouteResolverError` | The policy is malformed, a name is unknown, or the profile does not list the degrade signal |
| `ValueError` | The signal is not one of the five values |

The resolver decides what the next step is. You decide whether to take it. Pass
the real class to `escalate()` and `degrade()`, because a class can set its own
floor with `min_tier`. The walk rules are in
[`ARCHITECTURE.md`](../ARCHITECTURE.md) §3, "Resolver contract".

The tests are in [`claude/fixtures/route-resolver/`](../claude/fixtures/route-resolver/README.md).

## 2. One consumer that mirrors the ladder in code: the harness's `run.py`

The `plan-execute` skill keeps its own static copy of the degrade ladder in
`harness/skills/plan-execute/scripts/run.py`. It asks the resolver only for
escalation steps and provider translation.

```python
# shortened excerpt: the dicts are keyed by provider and must stay literals
_FALLBACK_LADDER = {
    "anthropic": {"fable": "opus", "opus": "sonnet"},
    "zai": {"opus": "sonnet"},
}
_DEGRADE_EFFORT = {  # keyed by TARGET model, per provider
    "anthropic": {"opus": "high", "sonnet": "high"},
}
```

A copy is safe only with a guard. `harness/scripts/verify-routing.sh` reads
`run.py` as text, without running it. It fails when these dicts differ from the
policy's `degrade:` blocks. The guard of the routing part,
`claude/scripts/verify-routing.sh`, does not run this check.

Do not write your own copy. Call the resolver.

## 3. The rubric binding — `plan-harden`'s model-selection lint

`plan-harden` checks a plan before it runs. One of its checks compares each
session's model and effort with the policy. The only link is this sentence in
[`model-lint.md`](../harness/references/plan-harden/model-lint.md):

```markdown
Data source: read task-class defaults from `~/.claude/model-routing.yaml`
(`task_classes:` block) when it exists and parses; fall back to
`~/.claude/skills/plan-builder/references/schemas.md` → "Model + reasoning
rubric" only if the SSOT is missing/unparseable.
```

Most findings are advice. Findings on a declared field block the plan, such as a
missing class, an override without a reason, or a risk trigger with no
`adversarial-review` gate.

To use this check with another install, change that path. Do not copy the skill.

## 4. If your consumer is neither shape

A CI lint, a hook or a script needs three things:

1. Read `claude/model-routing.yaml`. Any YAML library works.
2. Use `task_classes:` for tiers and intents. Call the resolver if you need a
   model id, an effort level, escalation or degrade.
3. Add the consumer to the `consumers:` block with a `stamp:` value, such as
   `rendered-block` or `lint-reads`.

Step 3 is documentation only. The drift guard does not check the listed files. It
checks agent frontmatter, provider maps, the resolver and, with `--full`, the
routing block in `AGENTS.md` or `CLAUDE.md`. Add your own check if you want to
catch drift in your consumer.

## Dependencies & companions

### (a) Required for `/routing-update`: a research tool

[`/routing-update`](../claude/skills/routing-update/SKILL.md) stops when it
cannot check current provider docs. Connect one of these:

- **Exa** (`web_search_exa`, `agent_run`)
- **Ref** (`ref_search_documentation`, `ref_read_url`)
- **Perplexity**

The resolver itself needs none of them.

### (b) Optional: a second-model peer

The `codex_peer` block names when to ask a second model:

| Trigger | Action |
|---|---|
| Architecture, irreversible or security-sensitive work | Review by the peer |
| Stuck after the whole escalation ladder | Review by the peer |
| Stuck | Background rescue subagent |

This needs the openai-codex plugin or your own review tool. Without one, nothing
is sent. `data_sensitivity_guard` overrides every trigger: restricted content does
not leave your approved tools without your explicit approval.

### (c) Optional: plan tools that apply the policy

`plan-builder`, `plan-harden` and `plan-execute` are examples of consumers. The
policy and the resolver work without them.

### (d) Not required

Routing does not call coding-style skills, review or design skills, security
skills or domain MCP servers. Install them only if you want them for their own job.

### (e) Optional: a check before you push

A third-party gate such as
[no-mistakes](https://github.com/kunchenguid/no-mistakes) can catch problems
before a push. Gearbox does not depend on it or install it.
