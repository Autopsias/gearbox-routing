# Prototypes: try it before you build it

The one method for prototypes in `/spec-builder`, `/plan-builder`, `/plan-harden` and `/plan-execute`. Each skill says when; this file says how. Owner decision: use prototypes everywhere first, then drop the kinds that change nothing (`prototypes.py report`, check due 2027-01-30).

## Contents
- The rule
- Six kinds
- When, stage by stage
- How to run one
- The AI check
- The owner's look
- The record
- Work that already started
- Safety

## The rule

**A doubt gets a prototype before the build that depends on it.** The default is to make one. Leaving one out needs a recorded reason, and only these reasons count:

- the change keeps the behaviour (a refactor, a repair with a failing test);
- somebody already measured it (name the source);
- only a person can answer it (money, policy, a fact about people): name who, the owner or a client;
- the real build, or the first test of the session, is as small as the prototype, and it runs before the work that depends on it.

"We are sure" is not a reason. Why: a plan passed 472 tests, and the next day the owner called its messages "completely useless". Samples with made-up data had been approved before that; the faults came with real mail.

## Six kinds

| Kind | The doubt | Smallest build | Checked by |
|---|---|---|---|
| `screen` | Is this the right page? | 2 or 3 different directions with real content (`/ui-craft` DIRECTION), then the chosen one as a page that works | `/ui-craft` REVIEW, then an AI user, then the owner |
| `output` | Is this message, report or AI answer useful? | 1 to 3 real outputs, made by hand or by a short script from stored real data | a fresh AI reader, then the owner |
| `flow` | Can a person get from start to end? | one thin path that works on real data | an AI user; the owner when a person will use it |
| `process` | Does this workflow, rule, hand-off or skill work? | 3 to 5 real past cases, run by hand or replayed; a fresh agent gets the written steps and nothing else | compare with what really happened |
| `technical` | Does the tool do it, fast enough, inside its limits? Do the two parts fit? | the smallest script that can fail | the bar, measured (speed: 3 runs) |
| `data` | Is the data or the model good enough? | 20 to 50 real cases with known answers; with fewer, all of them | the bar, measured |

One doubt, one prototype. Two doubts in one build give an answer to neither.

## When, stage by stage

At each stage, list the doubts first ("What could be wrong here that we would see only after the build?"), then make the prototypes of that stage before its document closes.

| Stage | Prototype |
|---|---|
| `brainstorm` | 2 or 3 sketches that differ in kind, one page each, so the owner reacts to things and not to words |
| `research` | `technical` or `data`: try the tool on this machine; do not decide from its web page |
| `brief` | `output` or `screen`: one example of the end result, made by hand with real data |
| `prd` | one for each journey and each requirement whose "shown by" check nobody can picture yet; `process` for each workflow |
| `prd-epic` | `flow` for the main journey; `output` for each AI answer, with the failure cases |
| `architecture` | `technical` for each shared decision that nobody tested here, and for each seam between two parts |
| `ux` | `screen`: directions first, then the chosen one as a page that works, before the two documents are final |
| plan draft | the doubts that are left; show the example inside the draft |
| `/plan-harden` | each doubt that the plan still builds on |
| build | a record with status `planned` runs first in the session it names |
| closing review | an AI user on the finished result, then the owner on each screen |

Several rounds are normal. A later prototype starts from the earlier one.

## How to run one

1. **Write the record first** (below): the question, the yes bar and the no bar. Take the bar from the owner's words or the requirement. When neither gives one, set it yourself and start it with `proposed:`. A bar set after the result is a new record.
2. **Build the smallest thing that can fail.** Real data, never invented data. When real data does not exist, say so in `data`; the result is then `unclear` at best for `output` and `data`. One exception: an attack or a failure that did not happen yet may be invented, placed between real cases. Never use the cases of a test set that will score the build later.
3. **Limit:** 30 minutes of agent time each. When it needs more, make it an early session of the plan (a session with `kind: spike`), or a `prototype-plan` document (`/spec-builder` small-docs).
4. **Check it** as the next section says.
5. **Write the result down and change the documents.** `changed` names the line, the requirement, the decision or the session that changed, or says `nothing`. When you may not edit the document, write `proposed: <the change>`; the count leaves it out until somebody applies it.
6. **Keep the example, throw the code away.** The approved example goes with the plan, because the build must match it. Prototype code is never merged.

Run prototypes that do not depend on each other at the same time.

## The AI check

An AI finds faults. **It never approves:** in our test of 2026-12-30, fresh readers found the main fault in 6 of 6 runs, and also said "not useful" about the version that the owner had accepted.

Start a fresh agent for each check. Give it the owner's own words and the result (a file, a command, an address). When the owner said nothing about this part, give it the requirement line and say so in `ai_check`. Never give it the code, the plan or your opinion. Use this prompt:

```
You are <the person who will use this>. In the owner's words, you want:
<owner's words, verbatim>
Here is the result: <file, command or address>.
Do these tasks with it: <2 to 4 real tasks>.
You do not have the code or the plan. Do not look for them.
List at most 5 faults, the worst first. For each: what you did, what you expected,
what you got, and the exact words or the picture that show it.
Do not say if the result is good. Do not propose a design.
```

- **Screens:** run `/ui-craft` REVIEW first (frames, box fit, two blind reviewers), then the AI user in a real browser.
- **Check each fault yourself** before you fix it; some are wrong.
- **Fix the worst fault, then check again,** at most 3 rounds. After a fix, two fresh agents compare the old and the new version, one agent for each order, and say which one serves the owner's words better. Keep the new one only when both choose it. When the main fault still stands after the last round, the status is `no`.
- **`technical` and `data`** need no reader and no `ai_check`. The bar decides. When a case needs judgement, two fresh agents judge it apart, and you look at each case where they differ. A result within one case of the bar is `unclear`.

## The owner's look

The AI rounds come first, so the owner sees only a version with no known main fault.

- **`screen`: always, twice.** The owner picks the direction, and gives the last word on the finished screen before the merge.
- **`output`:** one look when the owner or a customer will read it. When only an AI reads it, write `not needed: only an AI reads it`.
- **`flow` and `process`:** only when it changes what the owner must do.
- **`technical` and `data`: never.** Report the result in one line.

Show the thing itself, not a description. Put all looks of one stage into one message with one question for each, 5 minutes at most. Write the owner's words into `owner_look`. When you made a change that the owner asked for, write `waiting: ` before these words: the Projects page then shows them and asks for a new look.

When nobody is there (`--auto`), take the version that won, write `waiting` in `owner_look`, and go on. A screen that still says `waiting` is a `GAP` in the closing review, so the plan does not merge before the owner looked.

## The record

A plan keeps its records in `spec.json`, in the top-level list `prototypes`. An endeavour keeps them in `docs/spec/prototypes.json`, as `{"prototypes": [...]}`. A new plan copies the endeavour's records that touch it.

```json
{"id": "PT1", "kind": "output", "question": "Is the morning message useful on a normal day?",
 "runs_in": "prd", "binds": ["R3"],
 "yes_bar": "it names the 2 decisions of that day", "no_bar": "it lists the inbox",
 "data": "real: the mail of 3 stored days", "status": "yes", "evidence": "docs/spec/prototypes/PT1/",
 "ai_check": "2 rounds; main fault 'lists the inbox' fixed", "owner_look": "\"yes, this one\"",
 "changed": "R3: at most 3 lines", "minutes": 25}
```

- `status`: `planned`, `yes`, `no`, `unclear` or `skipped`. A `skipped` record needs only `id`, `kind`, `question` and `why_skipped`.
- `runs_in`: the stage, the later plan (`P5`), or the session id that runs it. In a plan's `spec.json` it is always a session id. A `planned` record always has one.
- On `no`: change the document, or make the next version as a new record. Never build on a `no`.
- Check: `python3 ~/.claude/skills/plan-builder/scripts/prototypes.py check <plan folder | endeavour folder>`. The first build of a new plan is refused without records.

## Work that already started

A complete review does not replace this: a plan with 25 review changes and no open blocker missed the bar in 2 of its first 3 prototypes, and the third was unclear. They took 5 minutes. First look who runs it. **When another session runs the plan, send it the finding and do not edit its files.** When a specification and one of its plans are both open, do the plan that builds next first.

- **A specification that is half done:** at the next start, `/spec-builder` finds no `docs/spec/prototypes.json`. List the doubts of every document on disk, final ones too, and show the list in one message with your pick for each: run now, run in a later plan, or skip. Run the ones that later plans build on first. A result that contradicts a final document opens an `update` of it.
- **A plan that is built but not finished:** run `/plan-harden --prototypes --plan-file <plan folder>/PLAN.html`. It looks only at the sessions that did not start, runs the prototypes, and changes those sessions. It does not repeat the full review.
- **A session that is running or done:** never change it. A doubt about its result goes to the closing review, as a task for the AI user.

## Safety

- **The rules of the project win over this file:** where its data may be, who may receive it (a Codex reviewer is another company), and which copies are allowed. Read them before the first prototype.
- A prototype reads a copy, or the original read-only when the project allows no copy. It never writes to a system in use, never sends a message to another person, and never spends money without the owner's yes.
- Private content (mail, health, client data) stays out of git: keep that example in the project's own private folder, or in `~/.gearbox-state/prototypes/<slug>/` when it has none, and put the path in `evidence`.
