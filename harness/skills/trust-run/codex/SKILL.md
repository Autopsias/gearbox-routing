---
name: trust-run
description: Runs the Office trust review for a board or steering group document. Use for “is this board-ready” or a full trust review.
---

# Trust Run in Codex

Follow `~/.claude/skills/trust-run/SKILL.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Preserve the audience, evidence checks and review gates. Use `$adversarial-review`
for the independent review when available and authorized, or delegate an explicitly
selected or policy-authorized two-stage automatic fallback cross-vendor `/council`
one-shot reviewer through `trust-review` (`skills/trust-review/scripts/council_select.py`
and `skills/trust-review/scripts/council_reviewer.py` with approved evidence only,
per-round final-bundle clearance, and a fresh context per round — `trust-run` never
calls Council directly). Identify the actual verified reviewer and provider. A second
Codex run alone, or a blocked or simulated run, cannot satisfy a cross-vendor check.

If the workflow requires a different provider and none is available, follow the shared
manual review path. State which check remains open. Do not claim a cross-vendor verdict.
