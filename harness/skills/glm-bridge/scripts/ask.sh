#!/bin/bash
# Run one prompt on a real Anthropic model from inside a GLM (z.ai) session.
# Usage: ask.sh <anthropic-model> [prompt-file]   (prompt on stdin when no file)
# The GLM session exports ANTHROPIC_BASE_URL, the z.ai token, CLAUDE_CONFIG_DIR and
# glm-* model ids into every child; env -i drops all of them so the child is a
# plain native Claude Code on the user's own plan login.
set -euo pipefail
model="${1:?usage: ask.sh <anthropic-model> [prompt-file]}"
case "$model" in
  glm*|*/*) echo "ask.sh: '$model' is not an Anthropic model; use opus, sonnet, haiku or a claude-* id" >&2; exit 2 ;;
esac
src="${2:-/dev/stdin}"
[ -r "$src" ] || { echo "ask.sh: cannot read prompt file '$src'" >&2; exit 2; }
# Read-only consult, closed tool set. The native settings carry wider allow rules
# than the GLM ones, so the child must not load them: --restricted ignores user
# settings and confines file tools to the working directory, --strict-mcp-config
# loads no MCP servers, --tools names the only tools that exist.
exec env -i HOME="$HOME" USER="$USER" PATH="$PATH" TERM=dumb LANG="${LANG:-en_US.UTF-8}" \
  claude -p --model "$model" --restricted --strict-mcp-config --tools "Read,Grep,Glob" < "$src"
