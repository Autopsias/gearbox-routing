# Council (`/council`)

Asks Claude, Codex and Gemini the same question, and sends your brief to Anthropic, OpenAI
or Google for each guest you name. You approve the brief first. You see each original reply,
where the replies disagree and a record of what you decided.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module council
```

| | |
|---|---|
| **Status** | Experimental |
| **Platform** | macOS, Linux |
| **Needs** | `gitleaks` (a request without it is refused). At least one guest: the `claude`, `codex` or `agy` (Antigravity) command line, signed in. Each guest call uses that account's limits. |

## Use it

| You say | What happens |
|---|---|
| `/council Should this CLI use SQLite or PostgreSQL?` | It shows the brief and asks no one yet. After your yes, each named guest answers without seeing the others. |
| "compare model replies" | It shows the replies side by side, as each guest wrote them. |
| A follow-up question for one guest | That guest continues its own thread. |
| "council report" | It counts your past consultations and their outcomes. |

A debate between guests and a code build run only when you ask for them. Guests do not
change your project. A build lets one guest write code for the files you list, in a
private folder outside the project. Nothing is applied for you.

Without Codex, name another guest.

## What is sent, and what is checked first

- **Sent:** the brief that you approved. A guest does not read your project. For a build,
  the files that you list are sent too.
- **Secrets:** `gitleaks` scans the brief and the project. A finding, a `.env` file or a
  missing `gitleaks` stops the request.
- **Client names:** a brief or a project path with a listed client name is refused.
- **Gemini:** it also needs your yes for this project.

The checks can fail to find a secret or a name. Read the brief before you say yes.

## Cautions

- **Your brief goes to the vendor of each guest that you name.**
- **Other commands can ask a guest without asking you.** This happens only when you set
  `enabled: true` under `council_auto_policy` in `model-routing.yaml`. It is `false` by
  default. Then `/plan-harden`, `/adversarial-review` and four other workflows can ask one
  Claude or Codex guest.
- **A client approval clears the client's name for a vendor.** It is in
  `client_model_approvals` in the same file. An empty list approves nobody.

## Install

`./install-module council` does the whole install.

Then put the names of your own clients in `~/.claude/client-names.txt`, one name per line. A
question with such a name goes to no guest until you approve it. Use one word in plain
letters: `tyrell` also finds “Tyrell Corp”. An update keeps this file.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills/plan-execute/scripts
cp -R harness/skills/council ~/.claude/skills/
cp harness/skills/plan-execute/scripts/{egress,egress_rules,env_template_exempt,gitleaks_run,safe_json,ssot_policy}.py ~/.claude/skills/plan-execute/scripts/
cp -n harness/model-routing.yaml ~/.claude/model-routing.yaml    # -n: never replace your own
```

</details>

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

## Files

- `harness/skills/council/SKILL.md`: the workflow.
- `harness/skills/council/scripts/council.py`: the runner for questions, follow-ups, debates, builds and reports.
- `harness/skills/plan-execute/scripts/{egress,egress_rules,env_template_exempt,gitleaks_run,safe_json,ssot_policy}.py`: the checks that decide what can leave your machine.
