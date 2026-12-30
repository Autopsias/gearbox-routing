# Mode: ux

## Contents
- What it is
- Reads and writes
- How the run goes
- The two documents
- Headless runs
- Validate: five coverage checks
- Mock-ups
- Rules for this mode

## What it is

The ux mode draws out how a product should look and behave for the person who uses it, and writes it as two documents. The first, EXPERIENCE.md, says what the person does and sees. The second, DESIGN.md, says how it looks, as named values. Templates: `templates/experience.md` and `templates/design.md`. Engine rules: `engine.md`. Formats and paths: `contract.md`.

Stance for the whole mode: **draw out the owner's picture and write it down; never replace it with yours.** A screen, a word or a colour the owner never gave is a proposal, marked as one, until the owner accepts it.

Use it for work with screens. For work with none (a service, a script, a report), the PRD and architecture modes are enough.

## Reads and writes

- Reads: the owner's first message; `SPEC.md`, `docs/spec/prd.md` and `docs/spec/brief.md` if they exist; a design system the owner names; pictures or mock-ups the owner points at; the log.
- Writes: `docs/spec/EXPERIENCE.md` and `docs/spec/DESIGN.md` (`contract.md` section 1), and log entries. Both files go in the out-dir the run was given.
- One of each per endeavour. A second request is an update.
- A change to a requirement goes into `SPEC.md` first (`contract.md` section 6.4); the mode names the two documents as stale and does not edit `SPEC.md` itself.

## How the run goes

1. Take the owner's first message whole. Read back purpose, reader and stakes in one turn, and name the path. Ask whether a design system exists; if it does, ask for its name or path.
2. Ask for every input both templates list before anything is defaulted. These are never filled by guess.
3. Create both files at once with every section `[OPEN]`, `status: draft`.
4. Write EXPERIENCE.md first, in the order of its template: needs, surfaces, flows, states, component behaviour, then voice and visual references if offered. Ask one question per turn at the section's stance, log the answer, then write.
5. Write DESIGN.md next, in the order of its template. The components it holds are exactly the ones EXPERIENCE.md names under component behaviour.
6. Make the screen prototypes (section Mock-ups): directions before EXPERIENCE.md closes, a page that works before DESIGN.md closes.
7. Close as `engine.md` says, once per document. Run the five checks below before the close.

## The two documents

**EXPERIENCE.md** holds seven sections: needs, surfaces, flows, states, component behaviour, voice (optional) and visual references (optional). Line forms, one statement per line, each ending with its marker (`engine.md`):

- Need: `- <need-name>: <what the person must be able to do> — who: <named person or role> — shown on: <surface-name>`. Add the requirement id of `SPEC.md` when one exists.
- Surface: `- <surface-name>: <what the person sees and can do here> — reached by: <flow-name>`.
- Flow head: `- <flow-name>: <the goal> — person: <named person and their role>`.
- Flow step: `- <flow-name>, step one: <what the person does, and what they see> — on: <surface-name>`, then `step two`, and so on, in order.
- Flow failure: `- <flow-name>, failure: <what goes wrong, what the person sees, and how they recover> — on: <surface-name>`.
- State: `- <surface-name>, <empty | loading | error | success>: <what shows>`, or `not applicable: <the reason>`.
- Component: `- <component-name>: <how it behaves when touched, when disabled and when wrong>`.

Names are short words with hyphens and no digits, and the steps are written as words (step one, step two). The reason: a line the skill guessed carries `[ASSUMPTION]` and may hold no digit (`contract.md` I3), and a name or an ordinal with a digit would break that rule.

**DESIGN.md** follows the public DESIGN.md format of Google Labs, published at https://github.com/google-labs-code/design.md (Apache License 2.0; this skill summarises it and copies none of its text). In short: the file holds design tokens (named values, in YAML) and short prose on why they are what they are; tokens may sit in the frontmatter or in fenced `yaml` blocks inside the matching section; token groups are colours, typography, spacing, rounded corners, motion and components; a component's properties may refer to another token as `{colors.primary}`; sections come in a fixed order and an unknown section is kept, not an error. The template here keeps that section order and adds the keys this skill needs.

- Put the tokens in a fenced `yaml` block in the section they belong to; a fenced block is not a statement line, so it carries no marker. The prose line before it carries the marker and says where the values came from.
- Every token value comes from the owner or from a source. A value nobody gave is left out of the block and written as an `OQ<n>` line; never pick a colour, a size or a spacing step. The format wants at least a primary colour; if it is missing, say so in a blocking `OQ<n>` line.
- **A project with a design system** records in DESIGN.md only where it differs: the base is named in the Overview, and each token or component here overrides one of the system. It does not copy the system.
- The frontmatter holds the keys of `contract.md` section 2, plus `name` and `version: alpha`, as the public format asks.
- Where the owner has Node installed, the public project's own linter checks the file: `npx @google/design.md lint DESIGN.md` (named in that project's README). Offer it; it needs a network and the skill never depends on it.

**Closure rule.** Each stated need has a surface, and each surface has a flow that reaches it. No surface stands alone, and no need is left without a place on screen.

## Headless runs

A headless run follows `engine.md` (no question, no log, `S1` is the input). It writes both files. A name, a step or a state that the input gave carries `[S1]`; one the skill inferred carries `[ASSUMPTION]` and no digit. Each token value comes from the input or is left out with an `OQ<n>` line. The title lines of the optional sections are kept: an optional section never offered holds `Not offered. [ASSUMPTION]`. The reply ends with one `STATUS:` line for both files together; `blocked` only when no need or no named person was given.

## Validate: five coverage checks

Intent validate changes nothing. Run `check_doc.py` on each of the two files, then report these five checks, each as holds, fails or could-not-judge, with the lines that fail:

1. **Flows.** Each need names a surface; each surface is reached by a flow; each flow has a named person, steps in order, each on a named surface, and one failure path.
2. **Design values.** Each colour, text style or spacing step that EXPERIENCE.md or a component mentions exists as a token in DESIGN.md; each `{reference}` inside DESIGN.md points at a token that exists; each value has its source.
3. **Components.** Each component named under component behaviour has an entry in the `components` tokens of DESIGN.md, and each entry there is named in EXPERIENCE.md.
4. **States.** Each surface has empty, loading, error and success states, or a stated reason one does not apply.
5. **Visual references.** Each reference resolves to a file or link and says what it settles; none contradicts the two documents; one that does is reported, and the documents win.

A check that needs the owner's eye (does it feel right) is reported as could-not-judge, never as holds. Then offer an update.

## Mock-ups

Always make them; they are the prototypes of this mode (kind `screen`, `~/.claude/references/prototyping.md`). Two steps:

1. **Directions.** Call `/ui-craft` DIRECTION for the key screen: 2 or 3 versions that differ in structure, with real content. Run its review on each and remove the known faults. The owner picks one, or parts of two.
2. **A page that works.** Build the chosen direction as a page with real data for the main flow. Run `/ui-craft` REVIEW, then an AI user who does the main tasks in a browser, at most 3 rounds. Then the owner uses it and gives the last word.

The result fills the states, the component behaviour and the tokens: write what the page showed, and ask only what it did not settle. Log what the owner says about it as an answer. **The two documents win over a mock-up on conflict:** a mock-up that differs from them is changed, or the documents are changed first by an owner answer; the mock-up never changes them silently. Record the mock-up's path under visual references.

Not taken by this mode: a wireframe renderer, an HTML validation report, and a hand-off prompt for an outside design tool.

## Rules for this mode

- Never replace the owner's picture with a house style. When the owner has no view, write an `OQ<n>` line or a marked proposal, not a default.
- Every flow has a named person (a role alone, such as "user", is not enough) and a failure path.
- A figure (a size, a colour code, a count) comes from the owner or a source, or the line is an open question.
- The mode does not design the build. A point about how to build a screen becomes an open question for the architecture mode.
