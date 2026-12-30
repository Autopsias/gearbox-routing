---
name: glm-bridge
description: From a GLM (z.ai) session, sends one prompt to a real Anthropic model (Opus, Sonnet, Haiku) and returns its answer. Use when a session started with the `glm` alias needs a Claude opinion — "ask Claude", "ask Opus", "get a real Claude review", "check this with Sonnet". Not for native Claude sessions, which already run on Anthropic.
---

# GLM bridge

**Only in Claude Code on GLM.** In Claude Code, ask the model itself or a subagent. In Codex and Antigravity, use `council` to ask Claude.

A session started with the `glm` alias sends every request to z.ai, and z.ai answers
Claude model names with GLM models. This skill runs a separate native Claude Code
process for one prompt. That process uses the user's own Claude plan login, and its
use counts against the normal plan limits.

## Steps

1. Check that you are in a GLM session: `echo "$ANTHROPIC_BASE_URL"` prints a z.ai URL.
   If it does not, answer with the current model instead; this skill adds nothing.
2. Write the prompt to a file. The child starts with no memory of this conversation,
   so put in everything it needs: the question, file paths to read, and the answer
   format you want back.
3. Run the bridge with `run_in_background: true` (an Opus answer can take minutes):

   ```bash
   ~/.claude/skills/glm-bridge/scripts/ask.sh opus /path/to/prompt.md
   ```

   The model is `opus`, `sonnet`, `haiku` or a full `claude-*` id. The script refuses
   `glm-*` ids.
4. Read the answer from the command output and tell the user which model gave it.

## What the child can do

- It has only Read, Grep and Glob, and only inside the current directory. Run the
  script from the repository root, and paste any outside file into the prompt.
- It loads no settings, hooks, MCP servers or skills, so it knows only the prompt.
  Ask for an answer, not for changes or commands.
- Each call is one question and one answer. A follow-up question needs the full
  context again in a new prompt file.
