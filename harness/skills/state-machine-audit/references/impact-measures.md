# Impact measures

How to fill each row of the impact strip. Count with a command and state the command's
scope. Where you cannot measure, write "not measured" and say why: an empty cell reads
as "no impact".

## Live fault today

The first row, and the one that most often changes the ranking. Use the best source the
repo has, in this order:

1. **Stored run records.** Many systems keep the result of each job or run (a table, a
   node, a JSON column). Count the status words inside the last N records.
2. **Logs.** Count the event that the fault would write, over a stated window.
3. **A count of the data.** Group the records by the fields that hold the state. Look for
   combinations that contradict each other.
4. **The issue tracker or the incident notes.** Dated faults, with their source named.
5. **Nothing.** Say that the fault is read from the code and not seen.

Report the window ("the last 200 runs", "today") beside every number.

## Rules for a production read

- Ask first unless the user already allowed production reads in this session. If a
  permission layer refuses the read, give the user the exact command to run. Do not look
  for another route.
- Read-only commands only, with a server-side time limit where the store has one.
- Prefer a small label or table. Show the query plan first when the store can print one.
- Never read credentials to make a read work. If the read needs a secret you do not
  have, stop and say so.
- Pair a zero with a known positive: a query that returns nothing may be a wrong name.

## Code touched

Count files and sites, and look for a choke point: one function that every path already
calls. A change at a choke point is one line. The same change at each caller is one line
times the number of callers, and the next caller will forget it.

## Tests to re-run

Count the test files that name the words or the module. Then say which tests must pass
unchanged, because they are the proof that behaviour did not move. A plan can lock those
files.

## Readers of the words

The row that code-only audits miss. Search outside the application directory:

- operational scripts that poll a status,
- evaluation harnesses and test helpers,
- client tools, including ones that ship on another schedule,
- dashboards, alert rules and runbooks,
- other repos that call this one.

A reader that the change breaks is part of the change. If a word is on the wire, a
rename is a contract change: prefer to keep the wire words and make only the moves
explicit.

## Production data

State if the change writes or migrates data. A status derived when the code reads it
writes nothing and can be reverted with a commit. A stored status needs a backfill, an
index, and a way back.

## Alerts and spend

Ask two questions. Does the change raise the count of alerts, and by how much, from the
records? Does it touch a guard that protects money or safety? A guard is out of scope
unless the user puts it in.

For a rule that fails on an unknown word, count the words production returns that the
map lacks. Each one is a false alert. Start such a rule in report mode and switch it when
a stated number of runs shows no unknown word.

## Deploy route

Write how each side of the change reaches production and when. If a client and its
server ship on different schedules, a shared word that changes on one side first makes
them disagree until the other side ships. Name that window.

## Undo

A revert of one commit, or data to restore, or a state that cannot be restored. Say which.
