---
name: spec-builder
description: Guides the owner through writing a project document interactively (brief, PRD, architecture and more), asking focused questions and writing each section as the answers arrive, from Codex. Use for "write a brief", "help me spec this", "turn this idea into a document", "validate this brief".
---

# spec-builder (Codex harness)

Builds one project document interactively with the owner (`freeform` default: 2–3 focused independent questions per turn, switchable to `coaching` or `fast` anytime; `headless` is explicit-only via `--headless` or an explicit `Path: headless` fixture instruction — pasting rich notes never triggers `headless` silently). Nothing goes in as the owner's unless the owner said or accepted it, and every guess is marked.

Every rule lives in the shared files under `~/.claude/skills/spec-builder/`. Reading them from here reads the same text the Claude side reads. This file states only what differs.

- Authority for formats, paths and rules: `~/.claude/skills/spec-builder/references/contract.md`
- How a run goes: `~/.claude/skills/spec-builder/references/engine.md`
- Endeavour phase routing and Close-time next-step advice: `~/.claude/skills/spec-builder/references/endeavour-router.md`
- Prototypes in every stage: `~/.claude/skills/spec-builder/references/engine.md` (Prototypes) and `~/.claude/references/prototyping.md`. When you cannot start a fresh agent for the AI check, write the faults down from the owner's words and the result before you read anything else, and say so in `ai_check`.
- Close-time 4-layer stakeholder views compiler: `~/.claude/skills/spec-builder/references/views-compiler.md`
- Opt-in browser question page (`~/.claude/skills/spec-builder/references/ask-page.md`): not proven under Codex yet; the terminal is the ask surface here (only opt-in on `freeform` on Claude Code).

## Modes

Same modes as the contract table (§1). Read the engine, then the mode file, then the template (or `references/views-compiler.md` for `views`), all under `~/.claude/skills/spec-builder/`. When no mode is named, use `references/endeavour-router.md` to inspect disk and recommend the next phase.

| Mode | File | Template |
|---|---|---|
| vision | `references/mode-vision.md` | `templates/vision.md` |
| brainstorm | `references/mode-brainstorm.md` | `templates/intent-note.md` |
| research | `references/mode-research.md` | `templates/research-report.md` |
| brief | `references/mode-brief.md` | `templates/brief.md` |
| prd | `references/mode-prd.md` | `templates/prd.md` |
| prd-epic | `references/mode-prd-epic.md` | `templates/prd-epic.md` |
| architecture | `references/mode-architecture.md` | `templates/architecture.md` |
| ux | `references/mode-ux.md` | `templates/experience.md`, `templates/design.md` |
| business-case | `references/mode-business-case.md` | `templates/business-case.md` |
| small-docs | `references/mode-small-docs.md` | `templates/prototype-plan.md`, `templates/experiment.md`, `templates/agent-spec.md`, `templates/prfaq.md` |
| views | `references/views-compiler.md` | none (compiler: `scripts/render_tech_blueprint.py`, `scripts/check_view_fidelity.py`) |

At the start of every run, look for the project's vision (`VISION.md`, else the `## Vision` section of `STRATEGY.md`) and read it before the mode file; with none, and a mode other than vision, offer once to write it first; when it is behind (over 30 days, or over 100 merged pull requests since its date), offer once to update it first. At Close, on interactive paths (`freeform`/`coaching`/`fast`) offer the 4-layer Views Compiler (`references/views-compiler.md`, one plain-text numbered selection turn; skip on explicit `headless` — zero questions) and print the 3–5 line endeavour-router next-step block (`references/endeavour-router.md`). The engine says how (`references/engine.md`, Start and read-back). After the read-back show the route and let the owner choose it (`references/engine.md`, The route); open every asking turn with the line of `python3 ~/.claude/skills/spec-builder/scripts/progress.py <endeavour folder>`. When the next step is `/plan-builder`, end with one "go" (`references/endeavour-router.md`, Handoff to the first plan). Without Orca, give the owner the one command for the new session.

## What differs under Codex (contract §5.6)

- There is no question box. Ask in plain text with the same `**Question:**` marker the contract §9 names for the transcript, respecting the active path's ask cap (`freeform` default: 2–3 independent questions per turn, 0 on closing/confirmation; `coaching`: 1 per turn; `fast`: one batch turn of <=7 numbered questions then 0–1 per turn; `headless`: explicit-only, 0 questions). For Close-time `views` selection on interactive paths only (skip on explicit `headless` — zero questions), ask one plain-text numbered multi-choice prompt (`1` FDE Blueprint, `2` Business Explainer, `3` Senior Exec Pack, `4` Narrated Video — off by default, or `skip`).
- A guided run over several turns works: `codex exec resume <session-id> "<owner answer>"` keeps the first turn (measured, contract §5.6). Take the session id from the `thread.started` event of the first `codex exec --json`.
- Do not run `scripts/run_fixture.sh` or `scripts/run_guided.sh`: they start a nested `claude -p`, which the default `workspace-write` sandbox blocks. Run `scripts/check_doc.py <document>` and `scripts/check_view_fidelity.py` on saved outputs, and if a fixture run is owed, close `PARTIAL` and name it for a Claude-run session.
- Write documents only under the endeavour folder the owner named. Never write under `~/.codex/skills/`: it is a deploy target.
