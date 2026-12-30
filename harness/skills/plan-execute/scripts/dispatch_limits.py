"""Two limits `run.py begin` puts on every dispatch: a session time limit and a machine check.

2026-12-25: one session ran 93 minutes before two reviews sent all of it back, on a Mac at load 37
on 12 cores and swap 11.9 of 13.3 GB that later could not fork.

The time limit is per dispatch. The runner cannot stop an agent, so the worker is told to close
PARTIAL before the deadline and the orchestrator runs `limit_cmd` in the background, then stops the
worker when it exits. `PLAN_EXECUTE_SESSION_LIMIT_MIN` changes the minutes; 0 turns it off.
`limit_cmd` exits early when the worker is silent (agent_silence.py).

CLI usage: `dispatch_limits.py <deadline_epoch> <session_id>` or
`dispatch_limits.py --minutes <minutes> <session_id> [mark_epoch]` (relative countdown from start).

The machine check only warns, so it can never block a plan.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import agent_silence

LIMIT_MIN = 60
CLOSE_MARGIN_MIN = 10       # the worker stops new work this long before the limit
CPU_SAMPLE_S = 2.0          # the busy share of the processor is measured over this long
SWAP_SHARE = 0.80           # used swap divided by total swap
PROC_SHARE = 0.80           # this user's processes divided by kern.maxprocperuid


def limit_min():
    try:
        return max(0, int(os.environ.get("PLAN_EXECUTE_SESSION_LIMIT_MIN", LIMIT_MIN)))
    except ValueError:
        return LIMIT_MIN


def stamp(member, now=None, watched=True, relative=False):
    """Give `member` its deadline as the orchestrator's timer command, and tell a Claude worker.

    A Codex member gets the timer only: its `prompt_text` is a relay wrapper that must not write a
    closeout itself, and under the Codex harness it has no `prompt_text` at all.
    `watched`: name the dispatch in the prompt, so that the timer finds the worker's record.
    `relative`: count `minutes` from when `limit_cmd` starts instead of sharing one fixed epoch
    from `begin` time (for multi-session batches under a machine-overload warning)."""
    minutes = limit_min()
    if not minutes:
        return
    margin = min(CLOSE_MARGIN_MIN, minutes // 4)
    end = int(now if now is not None else time.time()) + minutes * 60
    close = end - margin * 60
    clock = lambda t: time.strftime("%H:%M %Z", time.localtime(t))  # noqa: E731
    cmd_args = f'--minutes {minutes} {member["id"]} {end}' if relative else f'{end} {member["id"]}'
    member.update(time_limit_min=minutes, deadline_epoch=end,
                  limit_cmd=f'python3 "{os.path.abspath(__file__)}" {cmd_args}')
    if member.get("backend") != "claude":
        return
    mark = " " + agent_silence.mark(member["id"], end) if watched else ""
    lead = (f"TIME LIMIT{mark}: you have {minutes} minutes from when you start. With {margin} minutes left, start no "
            if relative else
            f"TIME LIMIT{mark}: you are stopped at {clock(end)} ({minutes} minutes). At {clock(close)} start no ")
    member["prompt_text"] = (
        lead + "new work: save what you have and return your closeout with result PARTIAL, naming what is "
        "done, what is left and where it is on disk. Check the time with `date` before each long step, "
        "and never start a step that cannot end in time.\n\n---\n\n" + member["prompt_text"])


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=5, check=True).stdout


def _swap(text):
    """(used, total) MB from `sysctl -n vm.swapusage`."""
    words = text.replace("=", " ").split()
    values = dict(zip(words, words[1:]))
    return float(values["used"].rstrip("M")), float(values["total"].rstrip("M"))


def _cpu():
    """(busy share of the processor, its limit) by the reader and the limit of the test queue, or None when it cannot
    be read. Not the load average: that also counts what waits for a disk (52 with 42% of the processor free)."""
    sys.path.append(str(Path(__file__).resolve().parents[3] / "scripts"))   # append: never shadow this folder
    try:
        import govrun_room as room
        given = room._given("GOVRUN_CPU_BUSY")      # the tests must not depend on how busy this machine is
        if given is not None:
            return given, room.BUSY
        before = room._ticks()
        if before is None:
            return None
        time.sleep(CPU_SAMPLE_S)
        after = room._ticks()
        return ((after[0] - before[0]) / (after[1] - before[1]), room.BUSY) if after and after[1] > before[1] else None
    except Exception:  # noqa: BLE001 - fail open: this check only warns, so it never stops a plan
        return None


def machine_warning(run=_run, cpu=_cpu):
    """One line saying why this machine is overloaded, or None. A probe that cannot run is skipped,
    except when the machine cannot start a process at all."""
    found = []
    measured = cpu()
    if measured and measured[0] > measured[1]:
        found.append(f"the processor is {measured[0]:.0%} busy (limit {measured[1]:.0%})")
    try:
        used, total = _swap(run(["sysctl", "-n", "vm.swapusage"]))
        if total and used / total >= SWAP_SHARE:
            found.append(f"swap is {used / 1024:.1f} of {total / 1024:.1f} GB (limit {SWAP_SHARE:.0%})")
        most = int(run(["sysctl", "-n", "kern.maxprocperuid"]))
        uid = str(os.getuid())
        count = sum(u.strip() == uid for u in run(["ps", "-A", "-o", "uid="]).splitlines())
        if count >= PROC_SHARE * most:
            found.append(f"{count} of {most} processes are in use (limit {PROC_SHARE:.0%})")
    except BlockingIOError:
        found.append("the machine cannot start a new process")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass    # no macOS sysctl here: the processor check still stands
    return ("MACHINE OVERLOADED: " + "; ".join(found) + ". Sessions will run slowly and hooks may "
            "refuse tool calls. Close other work before long steps.") if found else None


def main(argv):
    if argv and argv[0] == "--minutes":
        minutes, session_id = int(argv[1]), argv[2]
        end = int(time.time()) + minutes * 60
        mark_epoch = int(argv[3]) if len(argv) > 3 else end
    else:
        end, session_id = int(argv[0]), argv[1]
        mark_epoch = end
    watch = agent_silence.Watch(agent_silence.mark(session_id, mark_epoch), os.environ.get("CLAUDE_CODE_SESSION_ID"))
    while time.time() < end:
        try:
            silent = watch.silent()
        except Exception as e:  # noqa: BLE001 -- the time limit must survive a record that cannot be read
            silent = print(f"the silence check failed ({e!r}); the time limit goes on", file=sys.stderr)
        if silent:
            print(f"SILENT {session_id}: its worker took no step for {agent_silence.SILENT_MIN} minutes and none of its "
                  "commands runs. If it did not return, stop it now and dispatch it once more; its work on disk stays.")
            return 0
        time.sleep(min(30, max(1, end - time.time())))
    print(f"SESSION LIMIT reached for {session_id}: if its worker still runs, stop it now.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
