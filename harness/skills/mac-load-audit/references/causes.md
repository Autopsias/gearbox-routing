# Causes, evidence and tested cuts

## Contents
- [How to read a row](#how-to-read-a-row)
- [Cut lines of the snapshot](#cut-lines-of-the-snapshot)
- [Causes measured on a real machine](#causes-measured-on-a-real-machine)
- [Checks from outside sources](#checks-from-outside-sources)
- [Commands that need root](#commands-that-need-root)
- [Sources](#sources)

## How to read a row

Each cause gives: the evidence (date and numbers from one 24 GB Mac with 8 performance and
4 efficiency cores), the command that measures it, the tested cut, who acts, and the undo.
A cut marked "User" is for the person who uses the machine. It is never yours to run.

## Cut lines of the snapshot

The `WARN` and `HIGH` lines are in `CUTS` at the top of `scripts/load_snapshot.py`. They are
heuristics from one machine: a 2.6x footprint, 21 GB of swap and a compress rate
of 1.5 to 2.8 GB/s made the Mac slow; none of the outside sources gives a documented line.
Change `CUTS` when a second machine gives different evidence.

Read the load average against the performance cores, not all cores.

## Causes measured on a real machine

### Memory overcommit (the result is `kernel_task` CPU)
- Evidence, 2026-11-14: processes held 61.6 GB on 24 GB. The compressor stored 62.1 GB in
  11.0 GB. Swap was 22.6 of 23.6 GB. `kernel_task` used 75% CPU.
- Measure: the snapshot. For a longer view: `vm_stat 10` (pages compressed and decompressed
  per interval; 98,000 pages/s each way was 1.5 GB/s each way).
- Cut: lower the footprint with the rows below. A restart of the Mac empties swap. User.

### `fseventsd` (the file-event service)
- Evidence, 2026-11-14: 8.9 GB and 87% CPU after 8 days 22 hours of uptime; it grew from 8.2
  to 8.9 GB in 3 hours of heavy work. Only 155 file events per second, so volume was not the
  cause. The Colima `mountInotify` setting was turned off and changed nothing.
- Measure: the `fseventsd` signal line. Compare saved snapshots for growth.
- Cut (User, needs root — offer process restart before a Mac reboot):
  1. Dump the live client list first so you can name the leaking watcher (each client's process,
     path count, events, and bytes held):
     `sudo kill -USR1 "$(pgrep -x fseventsd)" && log show --last 1m --predicate 'process == "fseventsd"' --style compact`
  2. Confirm `fseventsd` is still oversized, then restart `fseventsd` alone (`launchd` starts a
     fresh copy automatically):
     `sudo kill -TERM "$(pgrep -x fseventsd)"`
  - Caveat / undo: file contents are unchanged, and `launchd` respawns `fseventsd` immediately,
    but apps holding file watches (editors, dev servers, agent sessions) may miss events or need
    a reload to reopen watches. Offer a Mac reboot only if restarting `fseventsd` does not clear
    the load or swap stays full.

- Restart proven, 2026-12-23: 4.5 GB and 110% CPU before, 0.01 GB and 1% CPU 3 minutes after. The
  compress rate fell from 2,097 to 210 MB/s and `kernel_task` from 101% to 34% CPU in the same
  period (other jobs changed too, so not all of that is the restart). It had grown 0.6 GB in 13 minutes while agents made worktrees and ran evals.
- Reading the client list: paths print as `<private>`, but each client has its pid, `num_events`,
  `allocated_bytes` and CPU time. Match the pids with `ps` before anything restarts. Finder caused
  9,844 of 14,318 CPU-seconds; Disk Drill's `cfbackd` received 335.8 million events, about the
  service's own total. Neither is proven to cause the growth.

### Browser
- Evidence: Chrome held 7.9 GB in 36 processes.
- Measure: `load_snapshot.py --owner chrome`. One row per process with its type and age.
- Cut: the browser's memory saver setting; close tabs and unused profiles. User. Check for
  browsers that automation started and left: they show as a second owner or an old age.

### Editor
- Evidence: VS Code held 7.1 GB; one extension host held 2.5 GB; three windows were 2 to 8 days old.
- Measure: `load_snapshot.py --owner "visual studio"`. A `utility node.mojom.NodeService` row
  is an extension host.
- Cut: close old windows; restart the extension host with the `Restart Extension Host` command. User.

### Agent CLI sessions and their helpers
- Evidence: 11 sessions held 7.7 GB, about 0.3 GB of MCP servers per session.
- Measure: the session list of the snapshot (pid, GB, process count, age, name, idle time).
- Cut: the user closes sessions that are days old. Fewer MCP servers per session lowers the
  cost of each new one.

### Duplicate MCP servers in the Claude desktop app
- Evidence, 2026-12-25: 5 entries of one server served 2 folders. The app starts each entry twice, so
  10 processes held 853 MB. A setup script looked up only the name it derives and added a second
  entry. Removed entries can come back when you edit the file while the app is open, because the
  app writes the file too.
- Measure: `load_snapshot.py --owner claude`; many rows of equal size and age are the sign. Then
  compare the entries of `claude_desktop_config.json` by the folder or address they serve. Print
  names only: the file can hold tokens. Entries can differ in one setting, so compare all settings before you call them duplicates.
- Cut: close the app, copy the file, remove the entries, open the app. Undo: put the copy back.

### A web page process of a small app (`com.apple.WebKit`)
- Evidence, 2026-12-25: one idle `WebContent` process held 1.5 GB for 2 days. It ended when
  the small menu-bar app that owned it was closed.
- Measure: the snapshot counts each `com.apple.WebKit` process under its app; list one app with
  `load_snapshot.py --owner <app>`. A row that still says `com.apple.WebKit` has no app that macOS names.
- Cut: close that app. User.

### A timer that every session runs (a status band, a status line)
- Evidence, 2026-12-23: the `progress-band` mod ran a script every 30 s in each of 11 sessions, idle
  ones too. Each run opened 680 files and used 1.5 CPU-seconds, about half a core in total. The
  snapshot hides it: each run is short and counts under the agent sessions.
- Measure: `load_snapshot.py --scripts 55`. One script name in every session is the sign.
- Cut: make one run cheap (the repair here: 0.2 CPU-seconds, same output).

### Orphan helpers (their session ended, they did not)
- Evidence: 3 Codex brokers (`app-server-broker.mjs`) held 267 processes and 10.8 GB. Their
  `--cwd` folder no longer existed.
- Measure: the `Codex broker tree` owner and the `agent helpers with no parent` signal. Where
  the gearbox janitor is installed: `python3 ~/.claude/scripts/agent_janitor.py reap --dry-run`.
- Cut: name the trees, stop them on a clear answer. The lasting cut is a janitor rule: a
  broker whose `--cwd` is gone is dead. A broker whose folder exists
  can be in use: leave it.
- Evidence: 2 merged plans held 2.3 GB of brokers. Their plan folders stayed
  because the land step stopped after the merge, so the janitor reported them as
  `broker-cwd-exists` and left them. Lasting cut: the land step stops a merged plan's brokers.

### Dead Lima host agents (`limactl` at 100% CPU)
- Evidence, 2026-12-20: 4 `limactl hostagent` processes used about 95% of a core each, for up to
  5 days. Both of their virtual machines were deleted. `sample` showed them stuck in a fork
  handler (`_pthread_atfork_child_handlers`), so they ignored `SIGTERM` and needed `SIGKILL`.
- Measure: `load_snapshot.py --owner limactl`, then check if the folder of the `--pidfile`
  argument exists. Colima's own host agent looks the same; its folder exists and it uses 0% CPU.
- Cut: name the pids, stop them on a clear answer. The lasting cut is the janitor rule
  `lima-hostagent` (`scripts/janitor_lima.py`): a host agent with no machine folder is dead.

### Microsoft Defender (a result of file churn)
- Evidence: about 105% CPU under a test run. Test temp folders and the Claude desktop app's
  `git-shadow` copies were the largest sources found.
- Measure: `defender_scan_diff.py --seconds 60` during the load.
- Cut: the user runs `mdatp exclusion folder add --path "<folder>"` (wildcards are accepted)
  for folders of generated files. Undo: `mdatp exclusion folder remove --path "<folder>"`.
  Prove it: `defender_scan_diff.py --probe <folder>` printed 0 of 200 for an excluded folder
  and 200 of 200 for the control. Better still, make the writer produce fewer files.
- Growth: the main `wdavdaemon` process held 5.9 GB after 1.6 days of file churn.
  A restart of the Mac releases it; an exclusion does not.
- A database in a Mac folder: the Colima machine caused 5.8 of the 8.7 million files that
  Defender scanned since its counters started. A Postgres container kept its data in a bind mount, and tests created
  databases there. `lsof -p <pid of com.apple.Virtualization.VirtualMachine>` names the folder.
  Create and drop 25 databases, two runs each: 6,811 and 7,137 files in a Mac folder, 11 and 0 in a
  Docker volume (idle: 47 and 35). Cut: exclude that folder, or move the data to a volume.
- Never suggest turning real-time protection off.

### CI runners on the Mac
- Evidence: 2,287 job-minutes in 48 hours after the heavy jobs moved to cloud runners. In one
  repository, 19 of 32 push runs changed only a runtime log file.
- Measure: `runner_job_minutes.py 2`.
- Cut: move a job to the cloud runner where the repository has that switch. Exclude runtime
  output from the push trigger. In GitHub Actions a `!` path excludes only a path that a line
  above it matched, so the `!` line goes last.

### Virtual machine
- Evidence: the Colima machine held a fixed 6.0 GB (`memory: 6`, `cpu: 6`).
- Measure: the `Virtual machine` owner; `colima list`; `~/.colima/default/colima.yaml`.
- Cut: a lower `memory` or `cpu` value, then a restart of the machine. Keep a copy of the
  file first. The user picks the size: containers that need more will fail.
- Restart it completely: `brew services restart colima` ended the service before the
  machine had stopped, so the old size stayed and Docker was down. Run `brew services stop colima`,
  then `colima stop`, check `colima list` for `Stopped`, then `brew services start colima`. Prove
  the size with `colima ssh -- free -m`.
- Ask the sessions that use a container before the restart. One quiet minute on its port is no proof:
  it can be the gap between two tests (2026-12-29: a plan's test run lost its database).

### Video renders outside the core limit
- Evidence, 2026-12-25: one `video-creator` render used up to 5.5 cores (`ffmpeg`) while
  `govrun --status` showed `0 of 10 held`. The skill started its heavy steps directly.
- Measure: `~/.claude/scripts/govrun --status` during the load, beside the top CPU list.
- Cut: `lv.py` now starts its heavy commands under `govrun --cores 4`.

### Parallel heavy jobs from agents
- Evidence, 2026-10-18: ten model-loading search processes at 4 to 7 GB each froze the Mac.
- Measure after a freeze: `/Library/Logs/DiagnosticReports/JetsamEvent-*.ips`. The reports
  hold no command line; sequential pids and the parent pid tie a group to one launcher.
- Cut: a slot limit in the tool that starts the jobs, not a kill after the fact.

## Checks from outside sources

Collected 2026-11-14. "Probed" means the command ran on the test machine without root.

| Check | Command | State |
|---|---|---|
| Memory pressure level | `sysctl -n kern.memorystatus_vm_pressure_level` | Probed. Unreliable in deep swap, see the SKILL.md gotcha |
| Performance and efficiency cores | `sysctl hw.perflevel0.logicalcpu hw.perflevel1.logicalcpu` | Probed |
| Kill history for low memory | `log show --last 3h --predicate 'eventMessage CONTAINS[c] "memorystatus"'` | Probed, 3 s per 10 minutes of log |
| Fork rate (a storm of short processes) | two `ps -Ao pid=` lists 5 s apart; count the new pids | Probed |
| Spotlight is indexing | `mdutil -s /` | Probed |
| Time Machine local snapshots | `tmutil listlocalsnapshots /` | Probed |
| Thermal state | `pmset -g therm` | Probed: it runs, and returned no data on Apple Silicon |
| Booted simulators | `xcrun simctl list devices booted`, cut `xcrun simctl shutdown all` | Not tested: no Xcode on the test machine |
| Keep Spotlight out of build folders | the Search Privacy list; a `.noindex` folder suffix | Not tested. A `.metadata_never_index` file is reported as no longer effective |
| Keep Time Machine out of build folders | `tmutil addexclusion <path>`, undo `tmutil removeexclusion <path>` | Not tested |
| Virtual machine returns idle memory | Docker Desktop and OrbStack are reported to; Colima's default backend is reported not to | Not tested, single-author sources |

Two rules from the outside skills that the method above uses: classify the shape before any
fix, and treat a system service (`WindowServer`, `kernel_task`) as the result of a client.

## Commands that need root

`powermetrics`, `fs_usage`, `spindump`, and signaling `fseventsd` (`kill -USR1` / `kill -TERM`)
need root. The skill does not use them. When only they can find or clear a cause, give the user
the exact command and say what it will show or stop.

## Sources

- https://skillsmp.com/creators/daymade/claude-code-skills/daymade-macos-macos-load-doctor (shapes, fork rate)
- https://github.com/idvorkin/chop-conventions/blob/main/skills/machine-doctor/SKILL.md (footprint over resident size, simulators)
- https://github.com/laurigates/claude-plugins/blob/main/macos-plugin/skills/macos-performance-triage/SKILL.md (results and clients)
- https://github.com/apple-oss-distributions/xnu/blob/main/doc/vm/memorystatus_notify.md (pressure levels)
- https://eclecticlight.co/2022/12/08/spotlight-problems-mds_stores-and-mdworker-in-trouble/ (Spotlight exclusions)
- https://arcbox.dev/blog/macos-vm-memory-ratchet (virtual machine memory)
- https://github.com/infinitary-labs/infinitary-apps/blob/main/docs/fseventsd.md (`fseventsd` `SIGUSR1` client-list dump and `SIGTERM` process restart)
