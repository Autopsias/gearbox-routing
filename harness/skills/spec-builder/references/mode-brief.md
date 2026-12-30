# Mode: brief

## Contents
- What it is
- Reads and writes
- How the run goes
- Rules for this mode

## What it is

The brief is the first and smallest document. It says what the problem is, who has it and what success looks like. Template: `templates/brief.md`. Engine rules: `engine.md`. Formats and paths: `contract.md`.

A brief is optional input to a PRD, never a prerequisite. Offer it (headless: no offer; write the brief asked for) when the owner has an idea but no clear problem yet; do not offer it when a PRD already exists, but when the owner names the brief mode, run it whatever else exists.

## Reads and writes

- Reads: the owner's first message; the intent note and research reports if they exist; the log.
- Writes: `docs/spec/brief.md` and log entries (`engine.md` section Log).
- One brief per endeavour. A second request is an update of the first.

## How the run goes

1. Take the owner's first message whole. Read back purpose, reader and stakes in one turn, and name the path (coaching, fast or headless).
2. Ask for the template's inputs as `engine.md` says.
3. Take the sections in `order`. For each: ask one question at its stance, log the answer, write the line, show the document. Headless: no question, no log entry; write the section from the input with `[S1]`, or `[ASSUMPTION]` for an inference. The optional Risks section keeps its heading; if never offered (always so when headless) it holds `Not offered. [ASSUMPTION]`.
4. Where the owner gives a solution instead of a problem, ask what goes wrong today without it. Headless: write the problem as `[ASSUMPTION]` and add an `OQ<n>` line asking it.
5. Make one example of the end result by hand, with real data (`engine.md`, Prototypes): the message, the page or the answer that the reader would get. Check it with a fresh AI reader, then show it. Write the success lines from what the owner says about it.
6. Close as `engine.md` says.

## Rules for this mode

- Success lines name something observable. A figure comes from the owner, or the line is an open question.
- Length follows the stakes: one page, two at most.
- Out of scope: test each thing offered for it, and each thing left out of it, against the project's vision (`engine.md`, the project's vision). A proposal the vision resists goes to the owner as one question quoting the vision line.
- The brief states no requirement ids and no design. If the owner starts on them, note the point as an open question for the PRD.
