# Decision memos (`memo-loop`)

Critiques your decision memo and sends it to a second model, by default OpenAI's Codex.
You get a list of findings, each with its place in the memo. It can also draft a new memo.
It never rewrites a memo that you gave it.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module memo-loop
```

| | |
|---|---|
| **Status** | Experimental |
| **Platform** | Any with `python3` |
| **Needs** | The Codex CLI for the second-model critic. Without Codex, it makes a packet that you paste into another vendor's chat app, and then it reads the reply back (`--ingest`). |

## Use it

| You say | What happens |
|---|---|
| `memo-loop improve memo.md`, or "poke holes in this" | It asks at most 5 questions and builds a rubric for this memo. A critic scores the memo against it. You get `critique-report.md`. |
| `memo-loop create <topic>`, or "write me a decision memo" | It checks the evidence, writes a draft and critiques the draft before you see it. `--no-council` uses one writer. |
| `memo-loop status` | It lists recent runs and their results. It changes nothing. |
| `memo-loop reflect` | It proposes standing rules from repeated lessons. You name the ones to keep. |

It runs a check itself before it reports a finding that can be checked. It drops the
findings that the check does not confirm, and lists them for you.

Each run ends with one of these results:

- `FINDINGS_RAISED`: the normal result.
- `CLEAN`: this rubric and this critic found nothing material. It does not mean the memo is good.
- `CLEAN_UNVERIFIED`: no findings, but a check could not run.
- `ABORTED`: no valid critique came back.

This skill does not check whether a memo is safe to send. Use
[the trust layer](trust-layer.md) for that.

## What is sent

- **To the critic:** the memo, the rubric, a calibration example and the instruction to list
  problems only. Your saved lessons and rules are not sent.
- **For `create`:** 2 or 3 Claude subagents write the drafts. They run through
  [Council](council.md) when it is installed. The critic model, which can be Codex, also
  ranks them.
- **Checked first:** the command does not scan your memo for secrets or client names
  before the critic reads it.

**Without Codex,** the run writes `cross-vendor-review-request.md` and stops. Paste it into
another vendor's app. Save the reply, then run
`memo-loop improve <path> --resume <run_id> --ingest <file>`. With `--cancel-external` in
place of `--ingest`, a Claude subagent is the critic. The report then says that the critic
is from the same model family.

## Cautions

- **Your memo goes to another company.** Check that your data rules allow this.
- **It keeps run history and lessons on your machine.** The default folder is
  `~/.claude/memo-loop/`. It uses `$MEMO_LOOP_HOME` or a connected notes vault instead
  when you have one.
- **The critic uses a fixed Codex model.** When your Codex CLI rejects it, change the model
  name in `references/critique.md`.

## Install

`./install-module memo-loop` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/scripts ~/.claude/skills/adversarial-review/codex/references
cp -R harness/skills/memo-loop ~/.claude/skills/
rm -r ~/.claude/skills/memo-loop/codex
cp harness/scripts/codex_supervised.py ~/.claude/scripts/
cp harness/skills/adversarial-review/codex/references/finding-contract.md \
   ~/.claude/skills/adversarial-review/codex/references/
```

</details>

## Check it works

Type `memo-loop status`. It reads its state, writes nothing, and lists the
critic backends it found.

## Remove

```bash
rm -r ~/.claude/skills/memo-loop ~/.claude/skills/adversarial-review/codex
rm -r ~/.claude/memo-loop      # optional: run history and lessons
```

## Files

- `harness/skills/memo-loop/SKILL.md`: the modes `improve`, `create`, `reflect` and `status`.
- `harness/skills/memo-loop/references/`: one file for each phase.
- `harness/skills/memo-loop/codex/`: the Codex CLI version. Claude Code does not need it.
- `harness/scripts/codex_supervised.py` and one file of the Codex review contract (below).
