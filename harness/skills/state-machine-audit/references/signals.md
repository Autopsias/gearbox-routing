# Sweep signals

What each section of `scripts/sweep.py` shows, why it points at an implicit state machine,
and what to open next. A lead is not a finding: step 3 of the workflow qualifies it.

## 1. Status words

A count of each quoted word that follows a name like `status`, `state`, `phase`, `stage`,
`outcome` or `result`.

- **Lead:** one concept with many words, or one word in many files.
- **Next:** for the top words, list where each is written and where each is read. A word
  that is read and never written (or the reverse) is a hole.

## 2. Words that may mean the same thing

Pairs such as `complete` and `completed`, `timeout` and `timed_out`.

- **Lead:** two stores or two layers that grew apart.
- **Next:** find the store behind each word. Ask who reads both. A reader that already
  accepts both words (`in ("complete", "completed")`) is proof the split costs something.

## 3. Files with the most status-word sites

- **Lead:** state set by hand, line by line. Thirty `x.status = "..."` lines in one module
  is a machine with no transition function.
- **Next:** check that the sites agree on the legal moves. Look for a path that skips one.

## 4. State types that already exist

Classes, enums and types whose name holds State, Status, Phase, Stage, Outcome or Lifecycle.

- **Lead, good:** the repo already knows the pattern. Name two or three on the page as the
  model to copy.
- **Lead, bad:** a type that exists and that the code does not use (raw strings beside
  it), or the same name defined twice.
- **Next:** search for the raw strings of each type's values outside the type.

## 5. Checks that list the bad words

`if status in {"aborted", "failed"}` treats every other word as success.

- **Lead:** a deny-list. Each new word passes as success until someone adds it.
- **Next:** collect the words the producers can return and compare them with the list.
  Then compare with what production returns (see `impact-measures.md`).

## 6. A timestamp or NULL used as the state

`archived_at IS NULL`, `if job.finished_at is None`.

- **Lead:** the state is derived from a field that has another job. It works until two
  such fields disagree.
- **Next:** look for a second field that claims the same fact (`status = 'archived'`
  beside `archived_at`). Count the records where they disagree, if you can read them.

## 7. Shell scripts with four or more exit codes

- **Lead:** the exit code is the state, and a caller or an operator has to know the table.
- **Next:** list each exit path with its code, its log line and its side effect (a lock, a
  pause file, a service manager call). Look for one function that every exit path calls:
  that is the choke point where one line can record the state.

## 8. Comments that record a fault

Words such as stuck, forever, piled up, never retried, masquerade, orphan, stale.

- **Lead:** the evidence trail. A comment that explains a past fault tells you which
  lifecycle hurt, and often shows a fix of the case and not of the class.
- **Next:** read the comment's numbers as history. Check if the fault still occurs before
  you quote it as current.

## What the sweep cannot see

- State held outside the code: a service manager (launchd, systemd), a lock file, a queue,
  a feature flag service. Read the scripts and the runbook.
- A version number used as a flag (`version = 0` meaning "died"). Search for comparisons
  of a version field with a literal.
- An edge or a row whose presence is the state. Read the queries.
- A lifecycle documented in a glossary and drifted in the code. Compare the two lists.
