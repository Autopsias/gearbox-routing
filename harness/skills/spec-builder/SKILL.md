---
name: spec-builder
description: Guides the owner through writing a project document interactively (brief, PRD, architecture and more), asking focused questions and writing each section as the answers arrive. Use for "write a brief", "help me spec this", "turn this idea into a document", "validate this brief".
---

# spec-builder

Builds one project document interactively with the owner (`freeform` default: 2–3 focused questions per turn, switchable to `coaching` or `fast` anytime). Nothing goes in as the owner's unless the owner said or accepted it, and every guess is marked. Use it before `/plan-builder` when the endeavour is bigger than one plan.

A project's vision says what it is for and what it refuses. Every mode checks its proposals against it, so a project that has none is offered one first.

Authority for formats, paths and rules: `references/contract.md`. How a run goes: `references/engine.md`.
Endeavour phase routing and Close-time next-step advice: `references/endeavour-router.md`.
Close-time 4-layer stakeholder views compiler: `references/views-compiler.md`.
Opt-in browser question page (only when the owner asks for it on `freeform`): `references/ask-page.md`.
Prototypes, in every stage: `references/engine.md` (section Prototypes) and the shared method `~/.claude/references/prototyping.md`.

## Modes

Name the mode, or let `references/endeavour-router.md` inspect disk and recommend the next phase with 1–2 close alternatives. Each mode has its own file.

| Mode | Pick it when | File | Template |
|---|---|---|---|
| vision | the project has no stated purpose, or a decision keeps coming back to what the project is for | `references/mode-vision.md` | `vision` |
| brainstorm | there is an idea, not yet a problem | `references/mode-brainstorm.md` | `intent-note` |
| research | one decision needs evidence | `references/mode-research.md` | `research-report` |
| brief | the problem, the reader and success need one page | `references/mode-brief.md` | `brief` |
| prd | initiative-level requirements, graded OKRs, invariants, and epic map are needed (v2.0; also writes `SPEC.md`) | `references/mode-prd.md` | `prd` |
| prd-epic | one complex epic needs deep journeys, `E0X-FR-N` requirements, failure tables, seams, or AI evals | `references/mode-prd-epic.md` | `prd-epic` |
| architecture | two plans could clash on a shared decision (with inline Mermaid diagrams) | `references/mode-architecture.md` | `architecture` |
| ux | the experience and the look need fixing | `references/mode-ux.md` | `experience`, `design` |
| business-case | money is asked for | `references/mode-business-case.md` | `business-case` |
| small-docs | a prototype plan, experiment, agent spec or PR/FAQ | `references/mode-small-docs.md` | `prototype-plan`, `experiment`, `agent-spec`, `prfaq` |
| views | settled Layer 1 docs need an FDE HTML blueprint, executive explainer, or decision deck | `references/views-compiler.md` | none (compiler) |

Every mode has a file, a template (or compiler scripts) and a fixture; `scripts/check_doc.py --all` proves it. If a file is ever missing, say so and offer the nearest mode (headless: name it, offer nothing, end with `STATUS: blocked`).

## Run it

1. Pick the mode (or route from disk via `references/endeavour-router.md`) and intent (`create`, `update`, `validate`), then the path (`freeform` default, switchable to `coaching` or `fast` anytime; `headless` is explicit-only via `--headless` or an explicit `Path: headless` fixture instruction — pasting rich notes never triggers `headless` silently).
2. Read `references/engine.md`. Look for the project's vision (`VISION.md`, else the `## Vision` section of `STRATEGY.md`) and read it first. If there is none and the mode is not vision, offer once to write it first. Then read the mode file and template (or `references/views-compiler.md` for `views`).
3. Follow the engine. Read all inputs first, read back purpose/reader/stakes, show the route (the stages, the questions and the time left, counted by `scripts/progress.py`) and let the owner choose it, then open every asking turn with that script's progress line and ask 2–3 focused independent questions per turn on `freeform` (1 per turn on `coaching`, batch of <=7 on `fast`, 0 on explicit `headless`); log each answer before writing each section. Try the doubts of each stage as prototypes before its document closes (`references/engine.md`, Prototypes).
4. Close with a fresh reader, the three least-sure decisions, on interactive paths (`freeform`/`coaching`/`fast`) the Close-time 4-layer Views Compiler offer (`references/views-compiler.md`, single multi-select turn, `--brand auto`; skip on explicit `headless` — zero questions), and the 3–5 line endeavour-router next-step block (`references/endeavour-router.md`). When the next step is `/plan-builder`, end with one "go" that starts the first plan, never with a start prompt or manual steps for the owner.
5. Check the result: `scripts/check_doc.py <document>` (and `scripts/check_view_fidelity.py` for any compiled view).
