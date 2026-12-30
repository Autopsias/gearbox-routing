# Mode: small-docs

## Contents
- What it is
- Reads and writes
- How the run goes
- The four documents
- Rules for this mode

## What it is

Four short documents for special cases: a prototype plan, an experiment, an agent spec and a press release with hard questions. Templates: `templates/prototype-plan.md`, `experiment.md`, `agent-spec.md`, `prfaq.md`. Engine rules: `engine.md`. Formats and paths: `contract.md`.

A prototype of 30 minutes or less needs no document: its record is enough (`engine.md`, Prototypes; `~/.claude/references/prototyping.md`). Use `prototype-plan` for a larger one, and give its record the document's path in `evidence`.

Each document fixes its success bar before the result is known. When the owner names one, run it. When not, pick one from the table below, say why in one line and name the close alternative.

## Reads and writes

- Reads: whatever the owner names; SPEC.md if present; the log.
- Writes: `docs/spec/<template>-<slug>.md` and log entries. These four can repeat in one endeavour, so each file carries a slug of the question, belief or feature.

## How the run goes

1. Take the owner's first message whole. Read back purpose, reader and stakes in one turn, and name the path (coaching, fast or headless).
2. Ask for the template's inputs as `engine.md` says.
3. Take the sections in `order` at the template's stance: one question, log the answer, write the line, show the document. Headless: write from the input with `[S1]`, or `[ASSUMPTION]` for an inference.
4. Optional sections: offer them with a person present; headless keeps the heading with `Not offered. [ASSUMPTION]`.
5. Close as `engine.md` says.

## The four documents

| Template | Stance | Done when |
|---|---|---|
| `prototype-plan` | A throwaway build answers one question. The yes bar and the no bar are set before anything is built. | A stranger can say which bar a result met. |
| `experiment` | A belief tested with real data. A threshold moved after the data is a new experiment, never an edit. | Both thresholds are fixed before the data is read. |
| `agent-spec` | One feature for a coding agent. Ask only what changes scope, security or what the user experiences. | The agent can build and prove it without asking. |
| `prfaq` | A challenge to an idea: a release plus the questions a sceptic asks. Not a description. | Each hard question is met or open, and the owner has ruled on the idea. |

## Rules for this mode

- A bar or threshold set after the result is a new document: write a new file with a new slug and cite the old one. Never edit the bar in place.
- A figure comes from the owner or a source, or the line is an open question. A bar the owner has not given is an `OQ<n>` line, never a guess.
- Results (experiment, prototype) are written only once real data exists; a headless run never writes them.
- The agent spec asks nothing the code can answer. Read the code rather than ask.
- The press release is a challenge, so play the sceptic: cost, who loses, why not do nothing, what breaks.
- Length: one page each, two for the prfaq.
