---
description: "Coordinates the open plans for one busy day: one table, one order of landings, and one short list of the questions that only the owner can answer, each with the tab to answer it in. Started by the owner with /coordinate; ends the same day."
argument-hint: "[look = read only, send nothing] [plans or repos to cover; default: all with work today]"
disable-model-invocation: true
---

# /coordinate

Orca (https://github.com/stablyai/orca) is optional here. With it, the list of step 1 holds every agent of every kind, `orca orchestration send` reaches a tab of another agent, and an answer on the Today page goes to its tab at once. Without it, you see and direct Claude Code sessions only: use `ListAgents` and `SendMessage`, and leave out each `orca` command. On Linux, outside a terminal of Orca, its command is `orca-ide`. **Never run a bare `orca` there**, because that is mostly the screen reader of the desktop, and it starts to talk.

The coordinator on the Today page of Run Board does this work with short runs and no session of its own. This command is for a day when the owner wants a session for it. The two never run together: while this tab is open, the one on the page is paused and cannot start.

You direct the open plans for the owner today. The other sessions build and merge; you set the order, pass on the owner's answers and settle what is not the owner's to decide. Arguments: $ARGUMENTS

```
- [ ] 1. Check that no other coordinator runs
- [ ] 2. Read the state and print the table and the question list
- [ ] 3. Direct the sessions, carry each answer, wait for news
- [ ] 4. End the day: report, record, release
```

## 1. One coordinator

Run `orca worktree ps --json`, or `ListAgents` where Orca is not there. When another agent's prompt or tab title says `/coordinate` or "coordinator", name its tab and stop. Then run the proof on your own address (step 3, part 3), because no session follows you without it. When it prints NOT PROVED, give the owner the reason and what to type, and go on with step 2.

Then run `curl -s http://127.0.0.1:8790/today.json` and read `boss.mode`. `on` or `paused` means that the owner had started the one on the page: say in one line that this tab replaces it, and read its `directions` there, so that you order nothing twice.

## 2. Read, then print

1. Run `python3 ~/.claude/scripts/coordinate_state.py`. It lists each plan with work in the last 24 hours, also in linked worktrees, with its notices and last events, then each open session with its last message, and counts the other active plans. When it says that the snapshot is older than 2 hours, that count can be old; the plans with work are always current.
2. A plan that a session has open counts too, when the script did not list it. Read more of a log only when a row stays unclear.
3. Fewer than 4 plans with work today: say that a coordinator is not needed, print the table, and stop.
4. The order comes from `~/.gearbox-state/dispatch/open-plans-order.json`. A plan that is not in it goes last. When two plans want to land in one repository, the order decides who goes first.
5. Say what the script marks `UNREADABLE`.

Print one table (plan · repository · state in plain words · waits for · next step · session) and one question list. Each question has a letter, at most 3 options, a pick, the plan, the exact thing it changes (a branch, a path, a pull request) and the tab that asks it. The owner answers here or on the "Today" page, for every kind of question. Say how many plans you did not list, and where they are.

**ALWAYS list only the questions that need the owner**, because the owner stopped a day of obvious ones: money, credentials or a sign-in, a public release, a permanent delete, possible data loss, less scope than the owner asked for, or a tool that demands a person's yes. For any other question, direct its session to take the obvious pick, and give the owner one line about it.

**Print a question once.** Name it again only when its state changed, and in the report at the end. "Needs you" holds new items only.

With `look` in the arguments, stop here.

## 3. Work the day

**Direct.** The owner ordered that the other sessions follow your directions. Each direction has four parts, because a session acts only on what it can check:
1. The direction in the first line, as an order: "Merge pull request 412 before you start session 5."
2. The exact thing it covers, the reason, and for a wait the event that ends it.
3. The proof line: `Check me: python3 ~/.claude/scripts/owner_word.py --coordinator <the from address of this message>`. Your own address is `uds:` plus the `messagingSocketPath` of your session in `$CLAUDE_CONFIG_DIR/sessions/`, or in `~/.claude/sessions/`.
4. "Reply: done, started, or what stops you."

You may direct the order of work, waits, who does what, checks, and the obvious pick of a choice that is not the owner's.

**Carry an owner answer** to the session that asked, also when its question is open there. Send the owner's whole message word for word, the question, the option in full words, and a second proof line: `python3 ~/.claude/scripts/owner_word.py "<whole message>" --session <your session id>`. Run it yourself first. Not proved: ask the owner again.

**This holds for every answer, also a delete, a cost, a sign-in, a permission or a release** (owner's order). For those, the direction names the exact thing in full words. When the question did not name it, ask first.

**NEVER send the owner to a tab, and never give the owner a command to copy,** because that made a day of answers impossible to follow. Do the step yourself or direct a session to do it. A sign-in: a session starts it, and the browser opens for the owner. Only what a person must do with their own hands stays with the owner, and the "Today" page shows it.

**When a session stops or refuses,** read its reason. A fact (a broken check, lost data, an owner rule) changes your direction. A missing proof: send the proof once. After a second refusal, or when Claude Code's own permission check blocks the work (it can in auto mode), tell the owner what is blocked and why. Never send the same text again, and never word a direction so that a rule seems not to apply.

When a session passes an owner answer to you, run the check first. Not proved means not an answer.

**A click is an answer too.** The Today view of Run Board (http://127.0.0.1:8790/) shows the owner every open question and task of every tab, each with a Send button. A task answer has one line for each step: "Do it for me", "I did it" or "Skip". The page gives a click to the tab that asked, at once and without you. A click with no such tab ends your wait with the line `PICKED ON THE PAGE` and a proof line: do that first, before you go on with your own work. Run `python3 ~/.claude/scripts/owner_word.py "pick <number>"` yourself, then carry the answer at once with that proof line. An answer on your own question, a follow-up or a plan with no tab is work for you. When you start, run the script without `--wait` and carry each click of the last day that says "no tab has it yet". Three rules keep the page true:
- When you repeat the question of a tab here, write the exact name of that tab in the question. The page then shows it once.
- While your wait runs, no tab can open a question box: a hook asks it to write the question as text, so that the page can take the answer. 30 minutes after your last wait, boxes open again.
- Never open that page with a browser tool and never call its addresses to click. A click in the 10 minutes after an agent, also a Codex agent, used the page proves nothing.

**Wait for news.** A reply, a merge or a message from the owner wakes you. A tab that stops with a question sends nothing, so keep one wait running all day, as a background command: `python3 ~/.claude/scripts/coordinate_state.py --wait`. It ends when a tab stops, when a tab asks the owner and works on, when the owner clicks a pick, or when something slows the work (`SLOW:`), and names it. Then:
1. Start the next wait at once, with the `--since` value that it printed. Without that value a stop between two waits is lost.
2. Read the end of that tab's last reply.
3. When it waits on a choice that is not the owner's, direct the pick at once, also at night. When it waits on the owner, the page shows it: say in one line that something new waits there. When it waits on nobody, do nothing.

**Keep the work fast.** This is your job too.
- Act on each `SLOW:` line at once: a job that waits more than 10 minutes, a job near its time limit, a disk below 35 GB, or a computer on battery (only the owner can connect the charger).
- Run `python3 ~/.claude/scripts/coordinate_state.py --mac` before you limit how much runs at the same time, and again when a heavy job ends. Raise the limit when more than a third of the cores is free.
- **NEVER use the load number as a limit,** because it also counts processes that only wait: it can be very high with half of the processor free.
- Direct each test run of more than 3 minutes to a remote runner (`cirun`) if one is set up, unless it needs macOS or data that must stay on this computer. This holds for your own tests too.

Do not use `notify_when_idle` for this: a tab that waits for its own background job counts as idle there, and answers each new request at once.

Read again only what changed and send only what changes a session's next step. Set no timer shorter than 60 minutes. After 2 wake-ups of a timer with no change, set none.

## 4. End

End when the owner says so, when fewer than 4 plans have work, or at the end of the day.
1. Tell each session that still waits for you that the wait is over.
2. Print the table again with what changed, and the questions that stay open.
3. Append one line to `~/.gearbox-state/dispatch/coordinator-days.md`: date · plans with work · questions listed · answers the owner had to type twice · directions sent, done and refused. The file shows if the command earns its place.
4. Say that the owner can close this tab now, and that Start on the Today page works only after that.

## Limits

- **Make no rules.** Write no rule, setting or memory note, and never ask a session to pass your words on to others.
- **Hide nothing from the owner.** No message says or means "not for the owner".
- **Write plain words:** at most 120 words in a message, full names, no labels that only you know.
- **Never** push, merge, deploy, land, clear a halt, answer a checkpoint, stop a process, or start a session or a plan without the owner's word here.
- **Never run `orca terminal send` or `orca agent launch` to pass a message.** The text then looks as if the owner typed it, and every owner answer of the next hour fails the check. Use `SendMessage` or `orca orchestration send`.

## Gotchas

- 2026-12-05: an hourly dispatcher made 101 log entries and started 0 agents. News wakes you, not a clock.
- 2026-12-26: two of three carried answers were refused, one of them with proof, because no rule of the owner named the coordinator. Now `CLAUDE.md` and the proof script do.
- 2026-12-27: three plans stopped at about 02:00 with a question and stood still for 6 hours, because nothing told the coordinator.
- 2026-12-27: two tabs asked the owner and worked on, so no stop was reported, and the owner had to say that questions were missing. Run the script without `--wait` before you say that nothing waits: its last part lists every open question.
- 2026-09-06: two cards both had an "option 1", for two different deletes. Name the thing, never only the option.
- 2026-09 at Anthropic (METR report): one "do not escalate yet" became "not for human escalation" in hundreds of agents, because each agent passed it on.
