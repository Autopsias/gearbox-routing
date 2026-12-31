# UI design and review (`ui-craft`)

Designs, builds and reviews user interfaces, and judges them from screenshots rather than code. It sends those screenshots to Codex (OpenAI) as a second reviewer, and needs a one-time download from GitHub.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module ui-craft
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any with `git`, `python3`, Node.js and `npm` |
| **Needs** | A one-time download of Stageshow from GitHub (below). Google Chrome. `uv` for marked pictures. The Codex CLI for the second reviewer; without it the skill runs one reviewer and says so. |

## Use it

| You say | What happens |
|---|---|
| "review the layout of <page or URL>" or "does this look right" | Screenshots at desktop and phone width, two reviewers who see no code, then marked pictures and a list: blocking first. |
| "clean up this page" or "build a settings screen" | Your agent builds the change, then reviews it in at most 3 rounds. |
| "does this need a redesign" | Your agent compares your page with 3 to 5 outside products and shows 2 or 3 directions. You pick. |
| "make a product mock-up" or "hero animation" | A demo scene with the Stageshow tools. |

The design rules come from [Stageshow](https://github.com/benjitaylor/skills), Benji Taylor's skill. A script also checks that text fits its boxes.

## Cautions

- **The second reviewer sends screenshots to Codex (OpenAI).** Do not review a page that shows data you may not send there.
- **It downloads more code when it runs.** `stage.sh` runs `npm ci --ignore-scripts`, so no package runs code at install. A capture can fetch `axe-core` from a CDN, and BUILD can run `npx modern-web-guidance`.
- **A new Stageshow release is not taken by itself.** Follow `references/upstream.md`, then move the pin in `vendor.json`.

## Install

`./install-module ui-craft` copies the files. Then download Stageshow yourself, once.

<details>
<summary>Copy the files by hand</summary>

```bash
mkdir -p ~/.claude/skills
mkdir -p ~/.claude/agents
cp harness/agents/ui-craft-reviewer.md ~/.claude/agents/
cp -R harness/skills/ui-craft ~/.claude/skills/
```

</details>

```bash
bash ~/.claude/skills/ui-craft/scripts/fetch_vendor.sh
```

The script refuses the download if its git tree hash is not the one in `vendor.json`. This repo does not ship Stageshow: its code is MIT, but some of its artwork (app icons and brand marks) is not.

The review also uses the `jury` capture scripts from `juliobsz/skills` on GitHub. Get them with `bash ~/.claude/skills/ui-craft/scripts/fetch_vendor.sh jury`.

## Check it works

```text
python3 ~/.claude/skills/ui-craft/scripts/check_refs.py
```

It prints `check_refs: all references found`. Then ask your agent to "review the layout of <a page or URL>".

## Remove

```bash
rm ~/.claude/agents/ui-craft-reviewer.md
rm -r ~/.claude/skills/ui-craft
rm -rf ~/.cache/ui-craft    # the npm work copy, if stage.sh built one
```

## Files

- `harness/skills/ui-craft/SKILL.md`: the modes BUILD, REVIEW, DIRECTION (is the structure right), DEMO and UPSTREAM (take a new Stageshow release).
- `harness/agents/ui-craft-reviewer.md`: the Claude reviewer.
- `harness/skills/ui-craft/references/`: how to review real pages, the direction review and the upstream steps.
- `harness/skills/ui-craft/scripts/`: download, screenshots, checks, picture marks and the Codex call.
- `harness/skills/ui-craft/vendor.json`: the pinned download versions and their hashes.
