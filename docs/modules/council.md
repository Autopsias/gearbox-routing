# Council (`/council`)

Asks other models the same question at the same time: Claude, Codex and Gemini
guests get one brief that you approved. You see each original reply, the points
where they disagree, and a record of what you decided. The guests only read. A
guest can write code only in an isolated copy, and only when you ask for a build.

| | |
|---|---|
| **Status** | Optional · experimental |
| **Platform** | macOS, Linux |
| **Needs** | `gitleaks` (a request without it is refused). At least one guest: the `claude`, `codex` or `agy` (Antigravity) command line, signed in. Each guest call uses that account's limits. |

## What you get

- `harness/skills/council/SKILL.md` — the workflow: preview the brief, ask, compare, follow up, record the decision.
- `harness/skills/council/scripts/council.py` — the runner. Its options cover a question, a follow-up, a debate, an isolated build and a report.
- `harness/skills/plan-execute/scripts/{egress,egress_rules,env_template_exempt,gitleaks_run,safe_json,ssot_policy}.py` — the checks that decide what may leave your machine.

## Install

```bash
mkdir -p ~/.claude/skills/plan-execute/scripts
cp -R harness/skills/council ~/.claude/skills/
cp harness/skills/plan-execute/scripts/{egress,egress_rules,env_template_exempt,gitleaks_run,safe_json,ssot_policy}.py ~/.claude/skills/plan-execute/scripts/
cp -n harness/model-routing.yaml ~/.claude/model-routing.yaml    # -n: never replace your own
```

Then put the names of your own clients in `DEFAULT_DENY_TERMS`, at the top of
`~/.claude/skills/council/scripts/client_names.py`. The names there are examples.
A brief or a project path with one of these names is refused.

## Check it works

```bash
python3 ~/.claude/skills/council/scripts/council.py --help
```

Then type `/council` with a question. It shows the brief before it asks a guest.

## Remove

```bash
rm -r ~/.claude/skills/council
```

Keep the six files in `plan-execute/scripts`: the plan pipeline uses them too.

## Cautions

- Your brief goes to the vendor of each guest that you name. The runner refuses a
  project with a `.env` file or a secret that `gitleaks` finds.
- `council_auto_policy` in `model-routing.yaml` is `enabled: false`. With `true`,
  `/plan-harden`, `/adversarial-review` and four other workflows may ask one guest
  by themselves.
- `client_model_approvals` in the same file says which vendors may read a client's
  content. An empty list approves nobody.
