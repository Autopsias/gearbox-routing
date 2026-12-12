---
description: "Creates a self-contained prompt to continue work in a new session. Use only on explicit requests such as 'save session', 'next session prompt', 'continuation prompt' or 'handoff prompt'."
argument-hint: "[optional: focus_area]"
---

# Generate Session Continuation Prompt

Name the destination client the user requested. Default to the current client.
Use instructions and tools that the destination supports. Include file paths and
commands for any work the next session must recover.

## Context Capture Instructions

Use this checklist before returning the prompt.

- [ ] Summarize the goal, completed work and current state.
- [ ] Order the remaining tasks by priority and identify any blockers.
- [ ] List changed files, dependencies and important discoveries.
- [ ] Include the test and quality checks that verify the current state.

## Format the Output as a Ready-to-Use Prompt

Generate the continuation prompt in this format:

````
## Continuing Work on: [Project/Task Name]
Destination: [Codex, Claude Code or another requested client]

### Previous Session Summary
[Brief overview of what was being worked on and why]

### Progress Achieved
- ✅ [Completed item 1]
- ✅ [Completed item 2]
- 🔄 [In-progress item]
- ⏳ [Pending item]

### Current State
[Description of where things stand, any important context]

### Next Steps (Priority Order)
1. [Most important next task with specific details]
2. [Second priority with context]
3. [Additional tasks as needed]

### Important Files/Areas
- `path/to/important/file.py` - [Why it's important]
- `another/critical/file.md` - [What needs attention]

### Commands to Run
```bash
# Verify current state
[specific command]

# Continue work
[specific command]
```

### Notes/Warnings
- ⚠️ [Any critical warnings or gotchas]
- 💡 [Helpful tips or discoveries]

### Request
Please continue working on [specific task/goal]. Next Steps (Priority Order) above lists what to tackle first.
````

## Process the Arguments

If "$ARGUMENTS" is provided (e.g., "testing", "epic-4", "coverage"), tailor the continuation prompt to focus on that specific area.

## Make it Actionable

The generated prompt should be:
- **Self-contained**: the prompt MUST let someone understand the full context without access to this conversation
- **Specific**: Include exact file paths, command names, and clear objectives
- **Actionable**: Clear next steps that can be immediately executed
- **Focused**: Prioritize what's most important for the next session

Generate this continuation prompt now based on the current session's context and work.

## Troubleshooting

| Problem | Cause | Fix |
|---------|-------|-----|
| Empty continuation prompt | No recent git activity or task context | Provide a focus area: `/nextsession "working on story 16-1"` |
| Missing file references | Files changed but not staged | Include the paths from `git status --short`. Leave staging unchanged. |
| Context too long | Many files changed in session | The prompt auto-summarizes; trust the output |

## Examples

### Basic usage
```
/nextsession
```
Generates a continuation prompt from recent git history and task context.

### With focus area
```
/nextsession "implementing entity resolution scoring"
```
Focuses the prompt on entity resolution work specifically.
