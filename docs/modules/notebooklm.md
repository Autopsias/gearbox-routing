# NotebookLM (`/nlm-skill`)

Lets your agent work in Google NotebookLM for you: notebooks, sources, audio overviews, reports and quizzes.
What you add to a notebook goes to Google.
Your agent reaches NotebookLM through the `nlm` command line or the NotebookLM MCP server.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module notebooklm
```

| | |
|---|---|
| **Status** | Stable (written for `nlm` 0.3.19) |
| **Platform** | Any, with a browser for the sign-in |
| **Needs** | The `nlm` command line or the `notebooklm-mcp` MCP server, and a Google account with NotebookLM |

## Use it

Only you can start the skill. Type `/nlm-skill` and then your request.

| You say | What happens |
|---|---|
| `/nlm-skill list my notebooks` | Your agent lists your notebooks. |
| `/nlm-skill add this URL to my research notebook` | Your agent adds the page as a source. |
| `/nlm-skill make a podcast from that notebook` | Your agent starts an audio overview and can check its progress. |
| `/nlm-skill delete the old notebook` | Your agent shows what will be deleted and asks you first. |

When both the command line and the MCP server are present, your agent asks which one to use.

## Cautions

- **Your content goes to Google.** Do not add a file that you must not send there.
- **A delete cannot be undone.** The skill tells your agent to ask you before every delete.
- **The sign-in lasts about 20 minutes, the skill says.** Run `nlm login` again when commands start to fail.
- **Commands change between versions.** The skill follows `nlm` 0.3.19. Run `nlm --help` to compare.

## Install

`./install-module notebooklm` does the whole install.

Install the `nlm` tool or the MCP server yourself. This repo does not include them.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/nlm-skill ~/.claude/skills/
```

</details>

## Check it works

1. Run `nlm --version`.
2. Run `nlm login`. It opens a browser for the sign-in.
3. Type `/nlm-skill list my notebooks`.

## Remove

```bash
rm -r ~/.claude/skills/nlm-skill
```

## Files

- `harness/skills/nlm-skill/SKILL.md`: the rules and a quick command reference.
- `harness/skills/nlm-skill/references/`: workflows, CLI and MCP usage, troubleshooting and the full command list.
