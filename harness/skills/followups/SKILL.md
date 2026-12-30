---
name: followups
description: Shows and works the follow-up ledger, the one list of dated checks that outlive their session (a daily runner does each check and the Today page shows the result). Use when the user types /followups, asks "what follow-ups are due", "what is waiting on me", "book a check for <date>", "remind me to check X next week", "answer follow-up <id>", "move or drop a follow-up", or wants the follow-ups page. Not for cloud agents on a timer (schedule) or a repeat inside this session (loop).
---

# Follow-ups

The ledger is `~/.gearbox-state/followups/ledger.json`. Change it only through
`python3 ~/.claude/scripts/followup.py`, which locks the file; `--help` on each
subcommand gives its flags. An item is `open` (booked), `needs-you` (the check ran and
the operator decides), `done` or `dropped`. The Orca automation "Follow-up runner (daily)"
does each open item on its due date at 09:07 local time. You make that automation once: in Orca, a daily automation with the precheck
`python3 ~/.claude/scripts/followup.py due --quiet` and the prompt that `followup.py prompt` prints.
With no automation, nothing runs a check by itself: run `followup.py due` when you want to see what is late.

## Pick the mode from the request

**Show** (a bare `/followups`, "what is waiting on me"):
1. Run `followup.py list --json`.
2. Reply in plain words, in this order:
   - Each `needs-you` item as a decision card: what the check found (its `result`), the
     options from its `needs_you` text, and the runner's pick. Letter the cards (A, B, …)
     so a short answer like "A1, B2" works.
   - The open items due in the next 7 days: a count, then one line each.
   - Open items more than a day past due. These mean the runner did not run: see Gotchas.
3. Offer the page in one line (mode **Page**).

**Book** ("remind me to check X on Friday", "book a check"):
1. Turn the request into `followup.py add --title --due --check --waits-for --repo`.
   - `--due`: `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM`, local time. Resolve "Friday" to a date.
     ALWAYS set it to the first time when the data exists, because an earlier check finds
     nothing. Example: a job writes the report for night D on D+1 at 03:30, so book D+1.
   - `--check`: what to run and what "done" means, so a fresh agent can do it read-only.
   - `--waits-for`: what does not exist yet, and who or what makes it by that date. The
     command refuses a later date without it, because a check that waits for nothing can
     run now. When the operator postponed it himself, write `the operator: <his words>`.
   - `--repo`: the repo the check runs in (default: the current folder).
   - `--owner`: only when the operator must act himself (a login, money, a choice with no
     check to run). The runner then only reminds him.
2. Reply with the id and the date.

**Answer** ("A1 for 3f28ce", "A1, B2" after a Show):
1. Run `followup.py close <id> --result "<the item's result> the operator chose: <option text>"`.
2. If the chosen option is work this session can do now, do it. The answer covers only
   the work that the option text names.

**Move / drop**: `followup.py defer <id> --to <date>`, `followup.py drop <id> --why "<why>"`.

**Correct**: `followup.py edit <id> --replace "<old part>" "<new part>"` (or `--check`, `--title`). The id
stays, so the number in an earlier reply stays true. Never drop an item only to book it again with other text.

**Page** ("open the follow-ups page"): tell the operator to open http://127.0.0.1:8790/followups.
If it does not answer, start `~/.claude/scripts/run-board`. An item that waits for him is
answered on Today or in the chat. Nothing opens from disk.

## Gotchas

- A session timer (CronCreate) due more than 6 hours ahead is refused by the
  followup-guard hook. That is by design: book the check here instead.
- The runner starts Claude with the Orca profile's login, and that login expires. After it expires,
  the runner cannot start, and items go late. Today (http://127.0.0.1:8790/) then shows it:
  "The daily follow-up runner has not finished since …". The fix is `claude auth login` in
  an Orca terminal, then `orca automations run --id <runner-id>`.
- The runner runs with permissions bypassed and keeps to read-only only by its written
  rules. Book checks that only read and measure. A check that must change something
  goes in as `--owner`. One exception: the runner may write a worth-adopting ledger row.
