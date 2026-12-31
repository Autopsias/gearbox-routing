# Grilling (`/grill-me`, `/grill-with-docs`)

Interviews you about a plan, one question at a time, until each decision is settled.
Each question comes with a recommended answer. When adversarial review is installed,
the last step also sends the plan to OpenAI for a second review.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module grilling
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any |
| **Needs** | [Adversarial review](adversarial-review.md) for the last step. Without it, the skill says so and stops there. |

## Use it

| You say | What happens |
|---|---|
| `/grill-me` and your plan, or "grill me" | It asks about the decisions that change the design most first. It ends with a table of decisions and a prompt that you paste to start the work. |
| `/grill-with-docs` and your plan | The same interview. It also checks your words against the project's glossary and code, and writes down what you agree. |

A question that the code can answer is not put to you. Your agent reads the code instead.
It also looks for decisions that your project recorded before.

After the interview, the plan goes to [adversarial review](adversarial-review.md). That
step edits the plan file with its fixes.

## Cautions

- **The last step sends your plan to OpenAI through Codex.** It does this only when
  [adversarial review](adversarial-review.md) is installed.
- **`/grill-with-docs` creates and edits files in your repo.** It writes `CONTEXT.md`, and
  ADR files when you accept one.
- **A plan with no plan file is saved under `~/.codex/`.** The path is
  `~/.codex/plans/grill-<slug>-<date>.md`, also when you do not use Codex.

## Install

`./install-module grilling` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/grill-me harness/skills/grill-with-docs harness/skills/_shared ~/.claude/skills/
```

</details>

## Check it works

Type `/grill-me` and a one-line plan. Your agent asks one question at a time, each
with a recommended answer.

## Remove

```bash
rm -r ~/.claude/skills/grill-me ~/.claude/skills/grill-with-docs ~/.claude/skills/_shared
```

## Files

- `harness/skills/grill-me/`: the interview. It does not change your repo.
- `harness/skills/grill-with-docs/`: the interview that writes terms into `CONTEXT.md` and offers an ADR (a short decision record in `docs/adr/`) for a decision that is hard to reverse. It includes `CONTEXT-FORMAT.md` and `ADR-FORMAT.md`.
- `harness/skills/_shared/grill-adversarial-review.md`: the opening and closing text that both skills read.
