# Retro: turn outcomes and overrides into edits of this skill

Run this when the owner types `/worth-adopting retro`, or accepts the offer that step 7 makes.
The retro proposes. The owner approves. Nothing in the skill changes without a yes.

## 1. Read the record

Read the whole ledger, `<target>/docs/worth-adopting/ledger/`: the row files, and the owner
overrides in `ledger/overrides/` (`wa_ledger.py overrides --all`). Work only on rows and overrides dated after the last row whose source is `retro`.
`wa_ledger.py retro-due --list` prints those rows, one short line each.

First run `git -C <folder> status --short docs/worth-adopting` for `~/your-private-harness` and each
`~/your-private-harness/.plan-worktrees/wa-*` folder (2026-12-28: two finished runs sat there uncommitted,
one for 13 days, and no search found them), and work in a worktree on
`origin/main`, never with a pull in the edit clone. The clone can hold another run's lines that
nobody committed: count them as a row, and name them in the reply (2026-11-18: a pull refused
on one such row, and the pushed ledger had one row less than the clone).

## 2. Count four things

Give each as "n of m", with the rows behind it.

- **Acted on:** ADOPT and TRIAL verdicts where the owner's decision is "built" or "planned".
  A low share means the bar passes proposals that the owner does not want.
- **Delivered:** built items whose result shows the gain that the report promised. A low
  share means question 1 of the bar accepts pains that are not real, or gains that nobody
  can measure.
- **Overridden:** verdicts, ranks or reaches that the owner changed. Group them by kind.
- **Came back:** DROP or PARK verdicts that the owner, or a later source, raised again.
  This is the only sign that the bar is too strict.

Do not draw a pattern from one event. Two events of the same kind are a pattern worth a line
in the skill. One event stays in the record.

## 3. Propose at most three edits

Order them by how many events stand behind each. For each edit give: the events (date, source,
the owner's words), the exact text to add, change or delete, and the file (`SKILL.md` bar or
gotchas, `references/getting-the-source.md`, `assets/report-template.md`).

Prefer an edit that deletes or sharpens existing text over an edit that adds a rule. The skill
has a size limit (300 lines), and a rule that no event supports any more is a candidate for
deletion. If the counts show nothing, say "no edit", and stop.

A preference of the owner that applies outside this skill ("never change what I set by hand")
belongs in memory as feedback, not in this skill. Propose that in place of a skill edit.

## 4. Apply what the owner approves

Edit the skill in the Step 1 worktree (`<target>/skills/worth-adopting/`), never in the
edit clone or the deployed copy under `~/.claude`. Walk the skill-quality rubric
(`skills/write-a-skill/references/skill-quality-rubric.md`) over the changed file. Run
`uv run -q --with pytest --with pyyaml python -m pytest scripts/test_skill_frontmatter.py -q`. Do not commit; the owner decides that.

## 5. Close the record

Mark each override that an edit absorbed with `wa_ledger.py absorb '<text of that line>' "<the edit>"`, never by hand. Add one
ledger row with the source `retro`, the four counts, and the edits applied. The next retro
starts after this row.
