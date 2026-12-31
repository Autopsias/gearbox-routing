# Run one plan from four clients

Use the same plan directory across clients. Keep the task class in the plan.
The runner selects a model and an effort for each session when it starts.
A plan can move between clients at a session boundary.

## Builder

Use the current CLI for the interview. Ask in chat when a question tool is unavailable.
Use schema v8. Leave model, reasoning and agent overrides empty for portable sessions.
Keep peer reviews, locked checks and checkpoints. Use the shared build script under
`~/.claude/skills/plan-builder/scripts/` on every client.

Run `python3 ~/.claude/scripts/resolve_route.py` for current choices and escalation steps.
Read the first model on each line as the default. Use deep reasoning for design decisions.
Use the mechanical class for deterministic edits, standard build for routine changes,
and agentic build for integration. Reserve linchpin for irreversible work.
The interactive model remains under user control.

## Harden

Check every task class against the target provider before review. Resolve with
`resolve_route.resolve(task_class, provider)`. Check override pairs and peer gates.
Flag Claude agent pins, forks and fixed models before moving a plan to Antigravity.
Preserve existing pins until an explicit amendment.

In Antigravity use the inline phases of `~/.claude/skills/plan-harden/codex/SKILL.md`
in place of Claude-specific tools. Use Gemini for the independent native pass and
the isolated Codex command in section 2.1 for the external review. Give each pass
only the source. Keep research, the premortem, lint, synthesis and rebuild checks.
In GLM use the Claude phases with the GLM aliases. For all clients, report a missing
required review and block readiness. Respect repository restrictions for each provider.

## Execute

- Claude uses the default runner and the anthropic profile.
- Codex uses the openai profile. Pass `--harness codex` to plan and begin.
- Claude GLM uses the zai profile. Start with the installed `glm` alias.
  Keep its configuration directory and environment for all runner commands.
  The sonnet alias selects Flash and opus selects GLM. Report the session effort override
  when it supersedes the requested effort.
- In Antigravity set `PLAN_EXECUTE_ROUTING_PROVIDER=google` for each runner command.
  Use the shared Claude runner from `~/.claude`. Replace the Claude agent step with the
  procedure below. Do not select the Codex harness for a Gemini worker.

### Review the session

Use `llm-review-low`, `llm-review-medium` or `llm-review-high` in portable plans.
Codex reviews work from Claude, Gemini and GLM. For OpenAI work, Claude
requires approval. Set `PLAN_EXECUTE_REVIEWER=google` during verification to
select Gemini instead. The override grants no access to restricted content.
See [review routing](../skills/plan-execute/references/verify-gates.md#llm-review-gates--llm-review-lowmediumhigh-bound-2026-08-12)
for the default routes, quota fallback and approval rules.

### Antigravity worker

Prefer the **in-process** path when running inside an Antigravity session. It avoids cold `agy -p` subprocess launches and keeps worker context warm for rework. Keep the headless `agy -p` path below for external runners and CI.

#### In-process path (preferred inside Antigravity)

1. Check repository approval for Google before starting work.
2. Dispatch each ready session in `begin.json` with `invoke_subagent` (single session) or `run_workflow` (parallel batch of independent sessions). Pass the exact `Model` enum from the route, for example:
   - `gemini-4-neon@medium` -> `"Gemini Neon (Medium)"`
   - `gemini-4-neon@high` -> `"Gemini Neon (High)"`
   - `gemini-4-neon@xhigh` -> `"Gemini Neon (XHigh)"`
3. When defining a reusable worker role with `define_subagent`, set `EnableSubagentTools: false` so workers do not nest fan-out.
4. For rework or follow-up questions, resume the existing worker with `send_message` instead of launching a new subprocess. Do not start `/swarm` unprompted; it is opt-in when the user explicitly invokes it.
5. Pass the worker's native transcript to `record-receipt --backend agy --agent-id <conversation_id> --transcript ~/.gemini/antigravity-cli/brain/<conversation_id>/.system_generated/logs/transcript.jsonl`.
6. Pass the worker's closeout text to `apply`, then continue the shared verification, checkpoint and recovery steps.

#### Headless fallback (`agy -p`)

1. Check `agy models` and repository approval for Google before starting work.
2. Save the JSON from begin (`begin.json`). Iterate `batch` with a heredoc (avoid inline `python3 -c` snippets with escaped quotes in f-strings) and run each `agy` member dictionary. Use a separate output directory for each attempt.

```bash
python3 - <<'PY'
import json
import subprocess
from pathlib import Path

for member in json.loads(Path("begin.json").read_text())["batch"]:
    result = subprocess.run(
        [*member["argv"], member["prompt_text"]], cwd=member["worktree"],
        capture_output=True, text=True, check=True,
    )
    reply = json.loads(result.stdout)
    if reply.get("status") != "SUCCESS" or not reply.get("conversation_id") or not reply.get("response"):
        raise RuntimeError("Antigravity returned no complete worker result")
    Path("worker.json").write_text(result.stdout)
    Path("closeout.txt").write_text(reply["response"])
    print(reply["conversation_id"])
PY
```

3. Run record-receipt with `--backend agy --agent-id <conversation_id> --transcript worker.json`.
   Use the requested model label. The JSON gives usage without a served model or price.
   On a time-limit stop or missing result, record a no-result receipt with `--backend agy --agent-id none --route workflow-no-result` before re-dispatching (`--route task` refuses `--agent-id none`).
4. Pass closeout.txt to apply. Continue the shared verification, checkpoint and recovery steps.
   On quota refusal or missing output, report the dispatch failure. Never apply an empty result.
   A Codex exception for restricted content does not authorize dispatch to Google.
