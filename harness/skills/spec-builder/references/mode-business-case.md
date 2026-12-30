# Mode: business-case

## Contents
- What it is
- Reads and writes
- How the run goes
- Rules for this mode
- The close

## What it is

The business case is one page that serves one go or no-go funding decision. It is done when a funder can decide from the document alone and each figure names its source. Template: `templates/business-case.md`. Engine rules: `engine.md`. Formats and paths: `contract.md`.

Offer it when the owner is asking someone for money, staff time or a go-ahead. Do not offer it for a document that only describes what to build (the prd template does that), but when the owner names this mode, run it whatever else exists.

## Reads and writes

- Reads: the owner's first message; the brief, the PRD and research reports if they exist; the log.
- Writes: `docs/spec/business-case.md` and log entries (`engine.md` section Log).
- One business case per endeavour. A second request is an update of the first.

## How the run goes

1. Take the owner's first message whole. Read back purpose, funder and stakes in one turn, and name the path (coaching, fast or headless).
2. Ask for the template's inputs as `engine.md` says.
3. Take the sections in `order`. For each: ask one question at its stance, log the answer, write the line, show the document. Headless: no question, no log entry; write the section from the input with `[S1]`, or `[ASSUMPTION]` for an inference. Each optional section keeps its heading; if never offered (always so when headless) it holds `Not offered. [ASSUMPTION]`.
4. In Cost and Return, ask for each figure and where it comes from. Take a figure only from the owner or a cited source. A line with no figure is an `OQ<n>` line naming what is missing and who could supply it, whatever the stakes. Never estimate, round up or borrow a number from a similar case.
5. Close as `engine.md` says.

## Rules for this mode

- Each figure carries its source marker (`[L<n>]` or `[S<n>]`), or the line is an open question.
- The Recommendation names the decision wanted and a date, and says which open questions could change it. A missing figure that decides the case is marked blocking.
- Length follows the stakes: one page, two at most. Say by how much it is over and let the owner decide.
- The document holds no requirement ids and no design. Note any such point as an open question for the PRD.

## The close

After the owner's read, name two next steps and run neither unasked:

1. `/memo-loop` to critique the draft.
2. Your brand document skill, if you have one, to make it a Word document.
