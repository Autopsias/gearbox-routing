---
name: mac-load-audit
description: Measures what uses CPU and memory on the local Mac, names the cause, and proposes cuts that were tested, each with its size, who acts and how to undo it. Groups processes by owner (browser, editor, agent CLI sessions and their helpers, virtual machine, Microsoft Defender, local CI runners) and separates a cause from its result (kernel_task, fseventsd, Spotlight, Defender). Use when the user says "my Mac is slow", "high CPU", "high memory", "what is using RAM", "memory pressure", "swap is full", "the fans are loud", "kernel_task / fseventsd / Defender is using CPU", "optimise this machine", "free some memory", "mac load audit", or asks why the machine is still loaded after work moved elsewhere. macOS only. Not for the token cost of sessions (cost-audit), the health of the agent janitor (janitor-status), disk space (mac-disk-audit), or a slow CI pipeline (ci-speed).
allowed-tools: [Bash, Read, AskUserQuestion]
effort: medium  # the scripts measure; the judgment is which process is a cause and which is a result
---

# /mac-load-audit — what uses this Mac, and which cut returns the most?

The scripts in `scripts/` beside this file measure. You name the shape, find the cause, and
size each cut before you offer it.

## Hard rules

- The diagnosis is read-only. Use no `sudo`. When a cause needs root to find, say so and hand
  the user the command.
- NEVER stop a process or quit an app without an answer that names it. A general "proceed" is
  not that answer: a session can hold work.
- Security and system settings are the user's commands (scanner exclusions, the Spotlight
  privacy list). Write the exact command; the user runs it.
- NEVER print a command line. An argv can hold a token. The scripts print names only; do not
  paste `ps -axo command` output into the reply.
- Run every measurement at normal priority. Do not put them under `taskpolicy -b`.

## Checklist

```
- [ ] 1. Goal: what must the machine do now?
- [ ] 2. Snapshot: load_snapshot.py --save
- [ ] 3. Name the shape (table below)
- [ ] 4. Drill into each large owner (references/causes.md)
- [ ] 5. Size each cut: what it returns, who acts, how to undo it, which app must close
- [ ] 6. Decision card, at most 3 options
- [ ] 7. Apply the picked cuts; the user's actions go in one numbered list
- [ ] 8. Snapshot again with --save; report the before and after numbers
- [ ] 9. Record a new cause
```

## 1. Goal

Write one line: free memory for a job, stop a freeze, or lower the CPU load. Test each cut
against it. Do not offer a cut the goal does not need: the user needs most of what runs.

## 2. Snapshot

```bash
python3 ~/.claude/skills/mac-load-audit/scripts/load_snapshot.py --save
```

It takes about 6 seconds. It prints the signals with a level (`ok`, `WARN`, `HIGH`), memory
and CPU by owner, the top CPU users, and each agent CLI session with its age, name and state. `--save` stores
the numbers; the next run prints a `change` column per owner.

## 3. Name the shape

| The snapshot shows | Shape | Where the cut is |
|---|---|---|
| Footprint far above RAM, swap `HIGH`, compress rate `HIGH`, `kernel_task` CPU high | Overcommit | Memory. `kernel_task` CPU is the cost of compression and falls when memory fits |
| One process is large and old, and larger than in the last saved snapshot | Growth | Restart that one process; for `fseventsd`, dump clients (`SIGUSR1`) and restart it alone before rebooting the Mac (`references/causes.md`) |
| One owner has many processes (sessions and their helpers, tabs, test workers) | Fan-out | Fewer parents, not fewer children |
| `agent helpers with no parent` is above 0, or a `Codex broker tree` owner | Orphans | Name them, stop them on a clear answer, fix the launcher |
| Defender, Spotlight or `fseventsd` is high on CPU | Storm | These are results. Find the process that writes the files |
| One process near 100% CPU for a long time | Busy loop | That process |

More than one shape can be true. Overcommit goes first: it makes every other number worse.
A high process count is not proof of growth. Compare two saved snapshots.

## 4. Drill down

For each owner above 5% of the footprint or above 50% CPU:

```bash
python3 ~/.claude/skills/mac-load-audit/scripts/load_snapshot.py --owner "<part of the owner name>"
```

Then read that owner's row in [references/causes.md](references/causes.md): the evidence, the
tested cut, who acts and the undo. Three owners have their own measure:

- Microsoft Defender in the top CPU list: `scripts/defender_scan_diff.py` names the processes
  that make it scan. `--probe <folder>` proves that an exclusion works.
- An `Agent CLI sessions` owner with high CPU: `load_snapshot.py --scripts 55` totals the CPU time
  per script. One script in every session is a timer: short runs that the snapshot hides.
- A `GitHub Actions runner` owner: `scripts/runner_job_minutes.py` counts the job-minutes that
  ran on this Mac, per repository and job.

If the project memory holds a load checklist for this machine, compare with its numbers.

## 5 and 6. Size each cut, then the card

Each cut carries four facts before it goes on the card: the GB or CPU it returns (from the
snapshot, not from memory), who acts, how to undo it, and each app that must close or restart
for it. ALWAYS name that app in the option, because a yes covers only the apps it names
(2026-12-25: an approved cut waited 2 hours for a second yes). Offer nothing you did not probe.
Group the cuts into at most 3 options, largest return first. The usual groups are:

1. The user's actions now: restart, close old windows and sessions.
2. Configuration: exclusions, the virtual machine size, fewer helpers per session.
3. The source: code or CI configuration that starts the waste again.

ALWAYS add a group 3 option when the cause will return, because a cleanup-only card hands the
same load back next week. Examples: the janitor reported processes and left them, or the
writer of the files keeps running. 2026-12-08: the first card offered only a cleanup, and a
side agent had to ask for the source fix.

## 7 to 9. Apply, verify, record

Apply only the picked cuts. After each one, run the snapshot again and report the two numbers.
Never report a cut from its exit code. When you find a cause that
[references/causes.md](references/causes.md) does not hold, add a row there with the date and
the measurement. Numbers of one machine go in the project memory, not in this skill.

## Gotchas

- **The pressure level can read normal in deep swap.** The level was 1 while swap
  held 20.9 GB and the compress rate was 2.8 GB/s. `memory_pressure` printed "free percentage:
  37%" in the same minute. Decide from swap used and the compress rate.
- **Resident size hides memory.** One server held 11 GB of footprint and showed
  9 MB resident. The snapshot reads the `MEM` column of `top`, which is the footprint.
- **The background band starves a measurement.** A 5-minute test suite under
  `taskpolicy -b` ran for more than 64 minutes on the loaded Mac.
- **A scanner exclusion covers only its own path.** Exclusions on the user temp
  folder left `/private/tmp` scanned: the probe showed 200 of 200 files.
- **File event volume did not explain `fseventsd`.** It held 8.9 GB at 87% CPU
  with 155 file events per second. The client was not found without root; hand the user the
  `SIGUSR1` client-list command and `SIGTERM` process restart in `references/causes.md` before
  offering a Mac reboot.
- **Virtual machine memory is fixed.** The guest holds its full size. Lower the size in the
  machine's configuration; a cleanup inside the guest returns nothing to the Mac.
