---
name: usertestgates
description: Finds and runs the next user test gate for an epic or story. Use for “next test gate” or “run test gates”.
---

# Usertestgates in Codex

Follow `~/.claude/commands/usertestgates.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Use `~/.claude/lib/testgates_discovery.py` from the project root.
The helper belongs to Gearbox. A missing helper gives no evidence that all gates passed.

Use the requested epic and story filters. For an interactive gate, collect the user’s actual
answers before writing a report. Preserve the shared readiness tokens and report path.
