# Mode: vision

## Contents
- What it is
- Reads and writes
- Where the vision lives
- How the run goes
- The hypothetical rounds
- Update: a vision that exists
- Headless runs
- Rules for this mode

## What it is

A vision says what a project is for, whom it serves, what it owns, what it holds to, what it refuses, and how to tell a change that fits from one that does not. It belongs to the project, not to one endeavour or one plan: every other mode reads it first (`engine.md`, Start and read-back). Template: `templates/vision.md`. Engine rules: `engine.md`. Formats and paths: `contract.md`.

The owner states the vision. The record of the project proposes candidates and the skill builds hypothetical changes to test them, but a line is the owner's only when the owner said it or accepted it (I1).

## Reads and writes

- Reads: the project's own record (below), the existing vision if there is one, the log, and whatever the owner pastes or names.
- Writes: the vision where `## Where the vision lives` says, and log entries.
- One vision per project. A second request is an update of the first.

## Where the vision lives

- `<E>/VISION.md`, at the root of the endeavour folder. A new vision goes here.
- If `<E>` has no `VISION.md` but `<E>/STRATEGY.md` has a `## Vision` section, that section is the vision. The section runs from its heading to the next `#` or `##` heading, or to the end of the file. Two such headings: ask the owner which one is the vision, and write nothing until answered.
- In `STRATEGY.md` the run replaces the lines of that section and nothing else. Every other byte of the file stays as it was, including the title, the frontmatter and every other section. The section's first line is the approval marker `<!-- vision: author-approved YYYY-MM-DD -->`; refresh its date on each approval.
- The template's four sections map by position there. Purpose is the lines under `## Vision` before the first `###`. Each principle is a `###` heading. `### Scope` holds the scope lines and ends with the two alignment lines.
- `VISION.md` is a document like any other: frontmatter, markers on every statement line, `check_doc.py` passes. The `STRATEGY.md` section is not a spec-builder document: its lines carry no markers and `check_doc.py` does not apply to it. So a line enters that section only once the owner has accepted it; an unaccepted proposal stays in the reply. The log holds the trace either way.

## How the run goes

1. Read back purpose, reader and stakes in one turn, and name the path, as `engine.md` says. Look for an existing vision first; if one exists, follow "Update: a vision that exists" below.
2. **Research before asking.** Read the project's own record: the default branch's `git log`, merged pull requests when the host allows (`gh pr list --state merged`), the README, `docs/`, ADRs, the log, and any notes that hold the owner's past rulings. Take 30 to 100 titles and read 8 to 15 in full, spread across the range. Look for what recurs: what gets built, what gets refused, which kind of fault is fixed at the root, what the owner writes when explaining a choice. Each source read is a row of `## Sources` with its location and the run date; `[S<n>]` marks a line it supports.
3. **No record, no invention.** If nothing readable exists (a new project, no history), say so and ask the owner to say what the project has built and refused so far; those answers are the evidence and are logged. Never write a past change, a ruling or a value that no source or answer holds.
4. **Purpose.** Offer a draft from the evidence for each of the three lines (exists for, serves, owns), marked `[S<n>][ASSUMPTION]`, one line per turn. The owner accepts, changes or rejects each one (closed choice); log an `accept` entry or an `answer` entry, then replace the marker with `[L<n>]`.
5. **Principles.** Offer each candidate principle as a heading only, one per turn, with the evidence that suggests it (a closed choice: take it, reword it, drop it). For each one taken, ask for the owner's own lines: what it commits the project to and what it refuses. Write those lines in the owner's words, each with `[L<n>]`. A candidate the owner did not take is not written. Three to six principles settle; more means consolidate.
6. **The hypothetical rounds** (next section) sharpen the draft.
7. **Scope.** Ask what the project is not. Offer the refusals the rounds already produced as proposals, each taken on its own.
8. **Consolidate.** Merge lines that say the same thing and remove lines that repeat another section. Show each merge and take it on its own: log an `accept` entry, then rewrite. Check the length against the template (I12). One sentence per line, never a wrapped paragraph.
9. **Alignment test.** Write last, from the settled lines: one line for when a change aligns, one for when it should be resisted. Then try both on two real changes from the record, one merged and one refused, and show the owner what the test said. If the test gets either one wrong, say which line to change; the owner decides. The owner accepts each of the two lines on its own.
10. Close as `engine.md` says. The fresh reader gets only the vision and two real changes from the record, and says whether each fits and why. In the `STRATEGY.md` case, also list any other section of the file that repeats a vision line, as numbered proposals: delete it, or replace it with a pointer to the vision. Apply only the ones the owner accepts, one by one, and nothing wider.

On the fast path (`engine.md`), steps 4 and 5 become one draft of every line from the evidence, each `[S<n>][ASSUMPTION]`, with the tag walk taking the lines one at a time. The rounds in step 6 still run after the walk.

## The hypothetical rounds

The rounds are where the draft is tested. Put 8 to 12 hypothetical changes to the owner, one per turn.

- **Aim at fault lines.** A tempting request that is off mission. Two principles in collision (cost against quality, speed against safety, focus against reach). A step that looks fine and makes the next one easier. A new kind of user, content or host. Something the draft leaves open about what the project is.
- **Never a softball.** If you can predict the owner's answer from the lines already settled, replace the hypothetical. A real one has a defensible yes and a defensible no.
- **One turn each.** State the change in two to four sentences. Quote the draft line it tests. Make the best case for each side, as the advocate rule of the architecture mode does. Then ask the closed choice: **in vision**, **off mission** or **conditional**.
- **A conditional takes a second turn:** ask the condition in the owner's words, one question.
- **Log it.** Each answer is an `answer` entry: heading kind `answer`, the section the hypothetical tests (`principles`, `scope` or `alignment-test`), `Q:` the change in one line, `A:` the owner's verdict and condition in their words. The hypothetical itself is never copied into the vision.
- **Trace the edit.** After each answer, say in one line which vision line it changed, added or confirmed. A verdict that changes nothing is said to change nothing. Write a new or changed line only in the owner's words, with `[L<n>]`. Never add a principle the owner did not state.
- **Stop** when the rounds are done, the owner ends them, or three answers in a row changed nothing. Say how many were put and how many changed a line.

## Update: a vision that exists

An existing vision is the baseline and stays as it is. Date it from its approval marker, or from `updated` in its frontmatter, or else from the last commit that touched it. Propose only line-level changes that the record since that date supports, each with its evidence, each taken or dropped on its own; run rounds only on the lines those changes touch. A change that would replace the whole vision: offer create instead. A log entry that corrects an earlier answer is `correct`, naming the one it supersedes.

## Headless runs

A headless run asks nothing and writes no log entry. Treat the input as `S1`, and add a source row for each part of the record you were able to read. Write `VISION.md` from them: a line the input or a source supports carries `[S<n>]`; anything inferred carries `[ASSUMPTION]` and no digit. The rounds cannot run, so add one blocking line `- OQ<n>: hypothetical rounds not run: no owner present — blocking`, set `status: draft`, and end `STATUS: partial`. With no readable record and a thin input, write what the input states and end `STATUS: blocked` naming the missing input. A headless run never writes into an existing vision (a `STRATEGY.md` section included): it lists the candidate changes in the reply and ends `STATUS: partial`.

## Rules for this mode

- The record proposes, the owner decides. A principle with no owner line behind it is not written.
- A generic virtue that no real change could break ("we value quality") is not a principle; ask for the change that would break it.
- Plain hyphens, no marketing voice, present tense, no roadmap and no feature list.
- Never copy the hypotheticals or the log into the vision; the vision holds the lines the answers settled.
- Never state a past change, count or date the record does not hold (I3).
