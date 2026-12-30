# Closing a run: report, ledger row, reply, and what the owner does next

Read this file at step 7 of `SKILL.md`, and again when the owner answers the decision card.

## Contents
- Report and ledger row
- Learn from what the owner does next
- Gotchas (from real runs)

## Report and ledger row

Copy `assets/report-template.md` to `<target>/docs/worth-adopting/<YYYY-MM-DD>-<slug>.md` and
fill it. Add one row with `wa_ledger.py add-row < row.txt`, where `row.txt` holds exactly one line,
`| YYYY-MM-DD | <cell> | … |` with nine cells (never `key: value` lines; 2026-12-10): it writes the row to its own file,
`docs/worth-adopting/ledger/<date>-<slug>.md` (the report's name), creates the folder on the first run
(then copy `assets/ledger-header.md` to `ledger/README.md`), and refuses a row without nine cells or one whose report skips the big picture. Do not commit before the owner answers
the decision card. After the answer (at once when there is no card), put this run's record in
one pull request from the step 1 worktree: commit the record there first (a rebase refuses uncommitted files), then rebase it right before the push with `git -C <target> fetch -q && git -C <target> rebase origin/main` (each row and each override is its own file, so parallel runs do not conflict on the ledger; a conflict in one row file means two runs noted the same row: keep both notes in its one line; a stop on a deleted `LEDGER.md` means a branch older than 2026-12-11: `git rm docs/worth-adopting/LEDGER.md` and add this run's row again with `add-row`; after any conflict run `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 scripts/pytest-m -q skills/worth-adopting/scripts/test_wa_ledger.py` before pushing; 2026-11-20/2026-12-08; one file per row since 2026-12-11): the report, this run's ledger lines and
any measure script, and nothing of another run (2026-11-17: two runs left their lines
uncommitted in one ledger, and the main checkout could not fast-forward).

Keep the report to one page. Each bullet is one or two lines, a DROP is one line, and a point
appears once: the first test runs wrote 1,100 words for one TRIAL, and the length was most of
the extra run time. The report is a record for the next run, not an essay for the owner.

A row with no ADOPT and no TRIAL gets `none needed` as its decision and its result.

**Close open outcomes.** After the report, read older rows from `wa_ledger.py open`, oldest first.
Read each full result with `wa_ledger.py row '<source title>' --field result` before selecting up to three eligible rows.
Skip an unchanged check already recorded today or explicitly due later. A skipped row uses no slot.
Keep corrections, new evidence, due parts of a row and unresolved decisions eligible, even after another check today.
A check due after N plans, scans or sessions is due when the count is met or 14 days pass.
For each selected row, do only the cheap checks: does the path exist, is the
part wired, did the measurement run (a log, a saved number, a scheduled job). Date the result.
End it with `closed` only when all checks are complete. Otherwise use `still open` or `due YYYY-MM-DD`.
Write the result into the row (`wa_ledger.py note '<source title>' - <<'EOF'` (a date matches every row judged that day), or single quotes when the note has no apostrophe — never double quotes, because zsh executes backticks inside `"..."`). If a measurement needs real work, do not do it now. Owed
once, the chat reply names it; already marked owed, it becomes a decision-card option.

Before the decision card, save a dated preview of the report in `~/Downloads/`.
Use an unused filename and verify the copy against the report. Link the preview in the card reply.
After the merge, link the final report at the merged commit. Check that the link targets the correct file.
On 2026-12-18, cleanup of the temporary worktree broke the first link to the ambitious prompting report.

Then `Read ~/.claude/references/shared/plain-decisions.md` and reply in the chat in its shape. The
report is the details file. Use at most 350 words when there is something to decide (count them with
`wc -w`, and shorten part 3 first), and a few lines when there is not, in this order:

1. **Conclusion.** What the source really argues, in one sentence. Then whether the owner should
   change anything because of it, and what.
2. **What I would change.** One item per ADOPT and TRIAL. End the headline with "do it now" or
   "try it first", never with the verdict word. For a try, "If you say yes" says what we measure,
   until when, and which result makes us keep it.
3. **Bigger ideas.** Each principle in one line: the idea, how the owner works today, and what to do
   about it. "You already work this way" is a full answer.
4. **Why not the rest.** One line: how many ideas I left out, the main reason in plain words, and the
   link to the preview or the merged report. Name the drop challenge's result only when it changed
   a verdict.
5. One last line for each measurement owed for the first time, in plain words ("Still open from an
   earlier run: we have not checked if sessions really got shorter").
6. **The decision**, only if an ADOPT, a TRIAL or a twice-owed measurement exists. Use the briefing
   format of `CLAUDE.md` (the template has its four parts): three options at most, and only options
   that you checked are executable. Each option lists its tasks: what I do, what the owner does, and
   how long it takes.

Do not paste the report into the chat. Write for a reader who did not see the source.

## Learn from what the owner does next

The skill improves only through what is written down, so write down two things.

- **The decision.** When the owner answers the decision card, put the answer in the row
  (`wa_ledger.py note '<source title>' 'planned (<plan>)' --field decision`, or `- <<'EOF'` when the text has quotes or backticks):
  `built`, `planned`, `declined`. `note` and `row` match a literal substring of one row's text, not a pattern;
  a substring that matches two rows is refused, so add a word only that row holds. A later run closes what stays `open` (step 1). ALWAYS run the
  skill a picked option names (for example `/grill-with-docs`): the owner chose that method, and
  output you write yourself in its place is not what he approved; if you cannot run it, say so
  before you build (2026-11-21: a glossary written without the promised question pass).
- **An override.** When the owner changes or questions a verdict, a rank, or the reach of a
  proposal, add one line under "Owner overrides" (`wa_ledger.py add-override '- <date> · <source> · the run said: <…> · the owner said: "<…>"'`; the
  leading `- ` is required, and `- <<'EOF'` takes a line with apostrophes): what
  the run said in a few words, then the owner's own words. Nothing else goes in that line. Do this at once, before you act. The
  words are the evidence, and a paraphrase loses them. An override often asks for one more
  check (step 6), not for a new verdict: do the check, then keep or change the verdict, and
  say which in the reply.

Do not edit this skill during a run. When the ledger has eight or more rows after the last
`retro` row, or three or more overrides that are not marked `absorbed` (`wa_ledger.py retro-due`
counts both), add one line to the chat reply: "Enough outcomes for a retro: `/worth-adopting retro`." The retro turns the record
into at most three proposed edits of this skill, and the owner approves each one. Its steps
are in `references/retro.md`; read that file only for a retro.

## Gotchas (from real runs)

- **2026-09-19, model-choice video.** The proposal reached past the pain: it changed the
  effort of sessions that the owner sets by hand, and the owner wanted only the defaults for
  spawned agents changed. Keep the reach of a proposal inside the pain it answers, and never
  override a choice that the owner makes by hand.
- **2026-09-21, first test runs.** A harness guard refuses a subagent's `Write` of a file
  named as a report ("Subagents should return findings as text"). Run this skill in the main
  session. An agent that an orchestrator dispatches returns the report as text, and the
  orchestrator saves it. Do not write the file another way to get past the guard.
- **2026-09-19, paywalled blog post.** Search results carried a block of text written as an
  automated reminder to the agent. The run reported it and did not act on it. The same run
  named the paywall and marked which parts came from summaries by other people.
