# Mode: brainstorm

## Contents
- What it is
- Reads and writes
- How the run goes
- The three stances
- Techniques
- Converging
- Headless
- Rules for this mode

## What it is

The brainstorm turns a raw idea into a short intent note that the brief or the PRD reads next. It opens with a pressure test, then explores. Template: `templates/intent-note.md`. Engine rules: `engine.md`. Formats and paths: `contract.md`.

Offer it when the owner has an idea but not yet a problem, a reader or a reason. When the owner names the mode, run it whatever else exists. The push step for one thin section is in `push.md`.

## Reads and writes

- Reads: the owner's first message; a transcript of a voice note if given; the log.
- Writes: `docs/spec/intent-note.md`, and log entries of kind `idea` (`contract.md` section 4.2). Each idea, from the owner or from you, gets its own entry with `By: owner` or `By: skill`.
- One intent note per endeavour. A second run updates the first.

## How the run goes

1. Take the owner's first message whole. Read back the idea, who it seems to be for and the stakes in one turn, and name the path.
2. Ask the owner to pick a stance (below). Ask it as a closed choice; it is the only question of that turn.
3. Run the pressure test. Ask one hard question per turn, at the template's stance for the section: why this, why now, what if it is wrong, what is the cheapest way to find out. Log each answer, then write the line. Stop when the owner has no new answer.
4. Name the result. Offer three, in plain words, and let the owner pick: **Hardened** (it survived and is firmer), **Killed** (it should not go on), **Clearer** (it changed shape). Never pick for the owner. Write the result on one line, and the reason on the next.
5. Keep a short record of the rejected options, each with the reason it lost. Write it into `## Rejected options` as the options come up, not at the end.
6. If the result is Killed, say so, write the note as it stands, and stop. Offer nothing further unless the owner asks for another idea.
7. Otherwise explore with the stance and the techniques below. Every idea goes in the log the moment it appears.
8. Before converging, make 2 or 3 sketches that differ in kind, one page each, from the ideas in the log (`engine.md`, Prototypes). The owner says what fits and what does not; log it. A sketch adds no idea in the facilitator stance.
9. Converge only when the owner asks (see Converging). Then close as `engine.md` says.

## The three stances

The owner picks one. The owner may change it at any turn; log the change as an answer.

- **Facilitator.** You supply no idea. You ask, reflect the owner's words back and use the techniques as questions. Every idea in the note is the owner's.
- **Partner.** You add ideas with the owner. Each idea is marked as the owner's or yours, in the log (`By:`) and in the note. An idea of yours is a proposal: it carries `[ASSUMPTION]` until the owner accepts it, then an `accept` entry replaces the marker. A yes to a group of ideas accepts none of them.
- **Ideas for me.** You produce ideas on request, a few at a time, each marked as yours. The owner reacts; the owner's reaction is the answer you log. You still propose nothing as the owner's.

## Techniques

About ten, used inline as questions, one per turn. Use the one that fits the stuck point; never run them as a list.

- Why: ask why the idea matters, then why again, until the owner reaches a cost or a person.
- Inversion: ask what would make the idea fail on purpose, then flip each cause.
- Opposite: ask what the reverse of the idea would look like, and who would want that.
- Remove: ask what is left if one assumed part is taken away.
- Combine: ask what happens when two separate parts of the idea are joined.
- Smaller: ask what the idea is if it must fit in one day, or one user.
- Bigger: ask what a 10x-100x version on the same axis (faster, half the size, or covering the whole class, never extra scope) would look like; if pursued, ask on the next turn what must never break, and on a third turn what evidence would prove a real wall.
- Other reader: ask how a person who dislikes the idea would describe it.
- Borrow: ask where else someone solved a similar problem, and what they did.
- Next step: ask what the cheapest test would be, and what would count as a pass.

## Converging

Converging is a separate step that the owner starts. Do not start it, hint at it or rank ideas to prepare it.

1. Show the ideas in the order they were raised, with who raised each, and no ranking.
2. Offer up to three methods and let the owner pick one: pick by a rule the owner names (for example, the cheapest test first); group by theme, then pick a theme; or put each idea against the owner's own question and keep those that survive.
3. Apply the one method the owner picked. Write the outcome in `## Direction`, with the method named. The owner decides every line; you do not rank.

## Headless

No person is present: ask nothing, write no log entry. Follow the headless rule in `engine.md`. In this mode:

- The input is source `S1`. The idea, and what the owner already said about it, carries `[S1]`.
- The stance cannot be picked. Write one `[ASSUMPTION]` line under the title that says you ran as facilitator-like: the note holds only ideas the input states, plus clearly marked skill ideas.
- Each pressure-test question you would have asked becomes an `OQ<n>` line. A question needs no figure.
- The result cannot be chosen by the owner, so write the result you think the input supports as one `[ASSUMPTION]` line, and add an `OQ<n>` line asking the owner to confirm. It carries no digit.
- Ideas of yours are `[ASSUMPTION]` lines marked "skill". Ideas from the input carry `[S1]` and "owner".
- `## Direction` stays `Not offered. [ASSUMPTION]`: converging is the owner's step.

## Rules for this mode

- Every idea is logged when it appears, with who raised it.
- The skill never ranks ideas for the owner.
- No catalogue of techniques lives outside this file.
- Length: one page by default; two when many ideas were explored.
