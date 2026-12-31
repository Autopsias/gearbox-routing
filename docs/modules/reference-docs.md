# Reference docs, global instructions and key bindings

Adds a guide to research tools, and a rule that keeps reviews and subagents from wasting time.
The rule file then loads in every session.
The other files here are background: read them, and copy one only if it fits.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module reference-docs
```

| | |
|---|---|
| **Status** | Reference only |
| **Platform** | Any |
| **Needs** | Nothing |

## Use it

You read these files. The install copies two of them into your Claude home.

### Useful to you

- `harness/docs/reference_mcp_tool_selection.md`: when to use which research tool (Perplexity, Exa, Ref, GitHub code search, Semgrep, Chrome DevTools), and when a command line tool is better. Copy it? Yes, if you use those MCP servers. Three BMAD research commands point to it.
- `harness/rules/llm-review-and-agent-efficiency.md`: rules that keep reviews, gates and subagents from wasting time and tokens. Copy it? Yes, if you run long reviews or many subagents
- `harness/CLAUDE.md.template`: a complete set of global instructions, as an example. The `.template` ending stops Claude Code from loading them. Copy it? **Never copy it over your own file.** Paste single rules into your `~/.claude/CLAUDE.md`.
- `harness/keybindings.json`: Shift+Enter for a new line, Ctrl+Enter to send, Alt+P for the model picker, Ctrl+Alt+G for an `orca-agent-view` command. Copy it? Only if you have no `keybindings.json`

### Background only

- `harness/docs/reference_git_safety_playbook.md`: worked examples for the [git safety](git-safety.md) rule. Copy it? With that module
- `harness/docs/reference_llm_review_efficiency.md`: the measurements behind the efficiency rule. Copy it? With the plan pipeline only
- `harness/docs/reference_rules_rationale.md`: why each rule exists, with the incident behind it. Copy it? Read it if you copy a rule
- `harness/SKILL-UNIFICATION-ROUTING.md`: which command or skill is the main entry for review, research and tests. Copy it? Read it; `/adversarial-review`, `/review` and `/diagnose` refer to it
- `harness/docs/gemini-claude-code-setup.md`: how to run Claude Code against a Gemini model through a proxy. It may be out of date. Copy it? Only to try that

## Cautions

- **The Gemini guide installs an npm package and asks for a Google API key.** Check the package before you install it.
- **`harness/CLAUDE.md.template` describes the deploy flow of the maintainers.** Skip those rules.

## Install

`./install-module reference-docs` does these steps for you, except the key bindings. It prints that line for you to run.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/docs ~/.claude/rules
cp harness/docs/reference_mcp_tool_selection.md ~/.claude/docs/
cp harness/rules/llm-review-and-agent-efficiency.md ~/.claude/rules/
[ -e ~/.claude/keybindings.json ] || cp harness/keybindings.json ~/.claude/
```

</details>

## Check it works

```bash
ls ~/.claude/docs/reference_mcp_tool_selection.md \
    ~/.claude/rules/llm-review-and-agent-efficiency.md
```

Both paths print.

## Remove

```bash
rm ~/.claude/docs/reference_mcp_tool_selection.md \
    ~/.claude/rules/llm-review-and-agent-efficiency.md
```

## Files

- `~/.claude/docs/reference_mcp_tool_selection.md`
- `~/.claude/rules/llm-review-and-agent-efficiency.md`
- `~/.claude/keybindings.json`, only when you run its line yourself
