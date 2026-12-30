#!/usr/bin/env python3
"""govrun — machine-wide admission gate for heavy jobs. Python stdlib only.

Heavy jobs (a pytest run with xdist workers, a docker build) are wrapped:
``govrun -- pytest -n auto``. govrun hands out a limited number of SLOTS; a job
with no free slot QUEUES instead of failing, and on acquire it exports the
slot's worker budget as ``PYTEST_XDIST_AUTO_NUM_WORKERS`` so ``-n auto`` sizes
itself to the slot rather than to the machine.

The PreToolUse enforcement hook that refuses an unwrapped heavy command is not
part of this export, so without it ``govrun --status`` reports DISARMED.

Why a lock and not a daemon: the lock lives and dies with the process. A clean
exit, a crash, a ``kill -9`` and a CI timeout all free the slot with no cleanup
path and nothing to reap. There is deliberately no release code here — release
is process death. (Same instinct as the no-``git stash`` rule: never leave
hidden state that outlives its owner.)

WHICH process death, though, is the whole question, and it is why this uses a
POSIX record lock (``fcntl.lockf``) and not ``fcntl.flock``. A flock belongs to
the OPEN FILE DESCRIPTION, so every descendant that inherits the fd holds it
too: a payload that backgrounds anything — ``pytest &``, a test that leaves a
server running, a shell wrapper that spawns a daemon — hands the slot to a
process nobody is waiting on, and the next job queues behind a ghost. Measured
on macOS with the payload ``sh -c 'sleep 8 & exit 0'``: under ``flock`` the
next contender waited the full 8 s, i.e. for the orphan, not the payload; under
``lockf`` it acquired at once. A
record lock is owned by the PROCESS — preserved across ``execvp`` (so the
payload keeps the slot) and NOT inherited across ``fork`` (so no descendant can
keep it). Both halves are measured and both are pinned by tests.

The cost, stated plainly: the slot is bound to the process govrun exec'd into,
so a payload that forks the real work and exits immediately (a daemonising
wrapper) frees the slot while that work runs on. That direction was chosen
deliberately — a slot released early is re-admitted by the next job, while a
slot held by a ghost is lost until a human finds and kills the ghost, and on
the ci class, whose default ``--max-wait`` is 0, that is an unbounded hang.

The trade is also why nothing here forks: bounding the lock to the payload does
NOT require govrun to become a supervisor that holds the fd and waits. The
kernel already offers exactly these semantics, so ``execvp`` stays a bare
``execvp`` and govrun is gone the moment the payload starts.

TWO SLOTS OF 4 WORKERS, shared by both classes. The first is always open; the
second opens only while ``govrun_room`` measures free memory for the job — see
``govrun_config.DEFAULT_SLOTS`` for the measurements. There is no per-class
reservation. ``validate_slots`` refuses an override that raises the total past
the table, and one that STRANDS a class: leaves a class no slot admits, so
nothing at that class could ever run.

The cost, stated plainly: an interactive job that finds no slot and no memory
reaches its 120 s ``--max-wait`` and exits 75 with "queue timeout, not a test
failure". Nothing ran — the caller retries later or passes ``--max-wait 0`` and
launches in the background. A legible refusal beats the OOM kill that two slots
WITHOUT a memory check were measured to produce. The line is arrival order, then
the owner's order from the Run Board, with one overtaking rule: ``govrun_queue``.

Trap, already paid for: Python file descriptors are close-on-exec by default
(PEP 446), so the lock DIES at ``execvp`` unless the fd is made inheritable
first. Measured on macOS: plain
``os.open`` -> the next contender acquired while the payload was still running;
``os.set_inheritable(fd, True)`` -> the lock survived. There is no ``os.open``
flag for this; the only one in that space, ``O_CLOEXEC``, makes it worse. This
is still needed with a record lock — the LOCK survives exec on its own, but only
for as long as the process still has an fd on the file.

FULL ADMISSION is the moment a job holds everything it queued for: a ``--cores``
job or a pytest run of one process all its core tokens, any other job the worker slot AND its core tokens. The
reaper's deadline (``--max-run``, else the class default) counts from that moment,
never from queue entry or from the slot lock alone.

ACQUIRED MARKER (an interface for the gate runner). With ``GOVRUN_ACQUIRED_FILE``
set, govrun writes one JSON object to that path at full admission, just before
exec, through a temporary file and a rename:
``{"acquired_at": <epoch seconds, float>, "queued_seconds": <float>}``. The
variable is then removed, so a nested govrun in the payload writes no second
marker. If the marker cannot be written, the command does not start: exit 73.

WAIT RECORD. One JSON line per job in ``<state dir>/waits.ndjson`` (rotated to
``waits.ndjson.1`` above 5 MB): the job record plus ``slot``, ``queued_seconds``
and ``outcome`` (``admitted`` or ``queue_timeout``). Best effort: a failed write
goes to hook-errors.log and never fails the job. govrun records no exit code or
run time, because it is gone once the payload starts.

Exit codes: 2 = refused (bad override, over-budget payload, usage), 73 = the
acquired marker could not be written, 75 = queue timeout. Anything else is the payload's own exit code, because govrun is gone
by then.
"""
import json
import math
import os
import sys
import time

# govrun.py is split across sibling modules (govrun_config, govrun_locks,
# govrun_pytest_budget, govrun_pytest_ini, govrun_status, govrun_errors) that
# it imports below by bare name. `python3 /abs/path/govrun.py` and the
# `scripts/govrun` shim both get this for free — Python puts a script's own
# directory at sys.path[0] — but a caller that loads this file another way
# (importlib.util.spec_from_file_location from a `python3 -c` snippet, as the
# suite's `_lock_identity` ordering test does) does not: `-c` puts the
# CURRENT WORKING DIRECTORY on sys.path, not this file's directory. Measured:
# without this line that test's child process fails with
# "ModuleNotFoundError: No module named 'govrun_config'" no matter what cwd
# the parent test process itself happens to run from.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from govrun_config import (
    DEFAULT_CLASS,
    DEFAULT_MAX_WAIT,
    DEFAULT_SLOTS,
    EXIT_MARKER_FAILED,
    EXIT_QUEUE_TIMEOUT,
    EXIT_REFUSED,
    NICE_BY_CLASS,
    load_slots,
    validate_slots,
)
from govrun_cores import acquire_cores, core_budget, free_cores
from govrun_errors import Refused
from govrun_locks import _try_lock, acquire, write_holder
from govrun_overflow import _limit as overflow_limit, plan as plan_overflow, why_here
from govrun_reaper import log_error, note_job, reap, record_wait, start_deadline, write_job
from govrun_room import PATIENCE_S, expected_gb, shortage
from govrun_pytest_budget import (
    VALUE_TAKING_SHORT_OPTS,
    check_budget,
    ini_addopts,
    pytest_option_stream,
    requested_workers,
)
from govrun_status import cmd_status

# The names above that govrun.py does not itself call are a RE-EXPORT, not dead
# imports: the suite loads govrun.py as one module (`govrun_module()` in
# conftest.py) and reads `mod.requested_workers`, `mod.pytest_option_stream`,
# `mod.ini_addopts`, `mod.VALUE_TAKING_SHORT_OPTS`, `mod.DEFAULT_SLOTS` and
# `mod.validate_slots` off it, because that is the argv this binary really runs
# with. `__all__` says so to a reader and to ruff, which otherwise reports each
# one as unused and a `--fix` would delete the surface the tests stand on.
__all__ = [
    "DEFAULT_CLASS", "DEFAULT_MAX_WAIT", "DEFAULT_SLOTS", "EXIT_REFUSED",
    "NICE_BY_CLASS", "Refused", "VALUE_TAKING_SHORT_OPTS", "_try_lock",
    "acquire", "check_budget", "cmd_status", "ini_addopts", "load_slots",
    "pytest_option_stream", "requested_workers", "validate_slots",
    "write_holder",
]


USAGE = """usage: govrun [--class ci|interactive] [--max-wait SECONDS] [--] COMMAND...
       govrun --cores N [--class ci|interactive] [--max-wait SECONDS] [--] COMMAND...
       govrun --remote-ok [--] pytest ...   (may run on AWS when the wait is long)
       govrun --status
       govrun --reap [--dry-run]

  --class      which slot class to queue for (default: interactive)
  --max-wait   seconds to wait for a slot; 0 waits forever
               (default: interactive 120, ci 0; with --remote-ok at least the
               overflow limit + 60); --max_wait is accepted too
  --cores N    a non-pytest job (video, a build) that uses N cores: skip the
               worker slot and take N of the machine's core tokens. Without
               it, a job takes the worker slot plus one core per worker; a
               pytest run of one process takes 1 core and no slot.
  --max-run S  seconds the job may run once it holds its slot and cores, before
               the reaper may end it (default: ci 2700, interactive 1200)
  --remote-ok  a pytest job whose wait passes GOVRUN_OVERFLOW_S (300) runs on AWS
               through cirun, when the repository has a pytest target. A run of a
               folder in its "long_runs" goes at once, without this option;
               GOVRUN_LOCAL=1 keeps it here
  --if-long    queue or use AWS only for a run in "long_runs"; run any other command
               now, without a slot (scripts/pytest-m calls govrun this way)
  --status     print slot holders, remote runs, hook wiring and budget agreement
  --reap       end superseded, overdue and orphaned local jobs now;
               with --dry-run, print what it would end and end nothing

GOVRUN_ACQUIRED_FILE=PATH writes the admission time to PATH before the command
starts (exit 73 if it cannot).

features: acquired-file max-run waits"""


# --- entry point ------------------------------------------------------------

def _opt_value(argv, i, name):
    if i + 1 >= len(argv):
        raise Refused(f"{name} needs a value\n\n{USAGE}")
    return argv[i + 1]


def _parse_max_wait(raw):
    try:
        value = float(raw)
    except ValueError:
        raise Refused(f"--max-wait must be a number of seconds, got {raw!r}")
    # `float()` happily accepts 'nan' and 'inf'. Both then defeat the very
    # bound this flag exists to impose: `waited >= nan` is ALWAYS false and
    # `waited >= inf` never becomes true, so the caller gets the unbounded
    # wait the defaults were chosen to prevent. Say so, and name `0`.
    if not math.isfinite(value):
        raise Refused(f"--max-wait must be a finite number of seconds, got "
                      f"{value!r} — it would never time out. Pass "
                      "--max-wait 0 if you really mean wait forever.")
    if value < 0:
        raise Refused("--max-wait must be >= 0 (0 waits forever)")
    return value


# Every govrun option that takes a value, spelled `--opt V` or `--opt=V`.
VALUE_OPTS = {"--class": "class", "--max-wait": "max-wait",
              "--max_wait": "max-wait", "--cores": "cores",
              "--max-run": "max-run"}


def parse_args(argv):
    """Hand-rolled so the PAYLOAD's own flags are never eaten. Stops at the
    first token that is not a govrun option (or at an explicit `--`)."""
    opts, status, i = {}, False, 0
    flags = {"reap": False, "dry_run": False}
    while i < len(argv):
        arg = argv[i]
        if arg == "--status":
            status, i = True, i + 1
            continue
        if arg in ("--reap", "--dry-run", "--remote-ok", "--if-long"):
            flags[arg[2:].replace("-", "_")], i = True, i + 1
            continue
        if arg in ("-h", "--help"):
            print(USAGE)
            sys.exit(0)
        if arg == "--":
            i += 1
            break
        name, eq, value = arg.partition("=")
        if name not in VALUE_OPTS:
            break
        if eq:
            i += 1
        else:
            value, i = _opt_value(argv, i, name), i + 2
        opts[VALUE_OPTS[name]] = value
    max_wait = opts.get("max-wait")
    if max_wait is not None:
        max_wait = _parse_max_wait(max_wait)
    cores = _positive_int(opts.get("cores"), "--cores must be a whole number >= 1")
    max_run = _positive_int(opts.get("max-run"), "--max-run must be a whole number of seconds >= 1")
    if max_run is not None:
        flags["max_run"] = max_run
    return opts.get("class", DEFAULT_CLASS), max_wait, status, cores, argv[i:], flags


def _positive_int(value, message):
    if value is None:
        return None
    if not value.isdigit() or int(value) < 1:
        raise Refused(f"{message}, got {value!r}")
    return int(value)


def _workers(cmd, most):
    """How many processes to expect: 1 for a pytest run without -n, else all that the job may have."""
    if cmd and os.path.basename(cmd[0]) == "pytest-m":  # scripts/pytest-m: python -m pytest under a chosen Python
        cmd = ["pytest", *cmd[1:]]
    opts = pytest_option_stream(cmd)
    if opts is None or any(o.endswith(("auto", "logical")) for o in opts):
        return most
    return requested_workers(opts) or 1


def _admit(job, slots, klass, max_wait, cores, cmd, overflow=None):
    """Queue until full admission. Returns (locked fds, slot name or None,
    queued seconds); records a queue timeout on the way out."""
    start = time.monotonic()
    slot_name = None
    most = max(s["workers"] for s in slots)
    workers = _workers(cmd, cores or most)
    want = cores or min(workers, most)
    no_slot = cores is not None or workers == 1  # one process: a slot is a place for test WORKERS, and this job starts none

    def room(waited, other=None):               # `other`: the record of a job ahead of this one
        if os.environ.get("GOVRUN_CORES"):      # started inside another job, which waits for this one
            return ""
        who = other or job
        return shortage(who.get("cores", want), who.get("gb", 0), core_budget() - free_cores(), waited, who["pid"],
                        placed=not no_slot and slot_name is None)

    def note(why):
        if why == "memory":
            job.setdefault("since", time.time())  # the first time only: govrun_queue.OVERTAKE_S counts from here
        note_job(job, waits_for=why, aws=overflow is not None and not overflow.done and slot_name is None)

    if not no_slot and not getattr(overflow, "allowed", False):
        check_budget(cmd, most)  # no slot can take this job: say so before the wait (AWS can take it)
    note_job(job, cores=want, slot=not no_slot, gb=expected_gb(job["size_key"], workers))
    try:
        if no_slot:
            fds, waited = acquire_cores(want, max_wait, 0.0, job["started_ns"], room, note, overflow=overflow)
            sys.stderr.write(f"govrun: acquired {want} cores after {waited:.0f}s\n")
            if cores is None:
                os.environ["PYTEST_XDIST_AUTO_NUM_WORKERS"] = "1"  # for a pytest that this one starts
        else:
            # Slot first, then its cores: a cores-only job never takes the slot,
            # so this one order can never deadlock against it.
            slot, fd, waited = acquire(slots, klass, max_wait, overflow, job["started_ns"], room, note)
            slot_name, want = slot["name"], min(want, slot["workers"])
            check_budget(cmd, slot["workers"])  # on acquire, BEFORE exec
            note_job(job, placed=True)
            # Memory again, because the wait for cores can be long. Not the CPU: the first check asked it.
            fds, waited = acquire_cores(want, max_wait, waited, job["started_ns"],
                                        lambda _, other=None: room(PATIENCE_S, other), note, placed=True)
            fds.append(fd)
            write_holder(slot, klass, cmd, waited)
            sys.stderr.write(f"govrun: acquired {slot_name} after {waited:.0f}s\n")
            os.environ["PYTEST_XDIST_AUTO_NUM_WORKERS"] = str(want)
        os.environ["GOVRUN_CORES"] = str(want)
    except SystemExit as exc:
        if exc.code == EXIT_QUEUE_TIMEOUT:
            remote = getattr(overflow, "remote_s", 0.0)  # cirun time is not queue wait
            record_wait(job, slot_name, time.monotonic() - start - remote, "queue_timeout")
            if cores is None and not getattr(overflow, "allowed", False) and plan_overflow(cmd, klass, True, job):
                sys.stderr.write("govrun: This run can use AWS: put --remote-ok after govrun.\n")
        raise
    return fds, slot_name, waited


def _aws_plan(cmd, klass, remote_ok, job):
    """The job's Overflow, or None when it must stay. A long run goes to AWS here, before the queue: a free slot must not catch it."""
    overflow = plan_overflow(cmd, klass, remote_ok, job)
    if overflow is None and (reason := why_here(cmd, klass)):
        sys.stderr.write(f"govrun: a long run, but it stays on this Mac: {reason}\n")
    if overflow and overflow.long_run and (code := overflow(0)) is not None:
        sys.exit(code)
    return overflow


def _write_marker(path, acquired_at, queued):
    """Write the acquired marker (format: module docstring). False when it failed."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"acquired_at": acquired_at, "queued_seconds": round(queued, 1)}, f)
        os.replace(tmp, path)
        return True
    except OSError as exc:
        message = f"could not write GOVRUN_ACQUIRED_FILE {path}: {exc}; command not started"
        sys.stderr.write(f"govrun: {message}\n")
        log_error(message)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def main(argv):
    klass, max_wait, status, cores, cmd, flags = parse_args(argv)
    slots = load_slots()
    if status:
        return cmd_status(slots)
    if flags["reap"]:
        reap(dry_run=flags["dry_run"], say=print)
        return 0
    if flags["dry_run"]:
        raise Refused("--dry-run only goes with --reap")
    if not cmd:
        raise Refused(f"nothing to run\n\n{USAGE}")
    chosen = max_wait is not None
    if not chosen:
        max_wait = DEFAULT_MAX_WAIT.get(klass, DEFAULT_MAX_WAIT[DEFAULT_CLASS])

    if flags.get("if_long") and not getattr(plan_overflow(cmd, klass, False, {}), "long_run", False):
        os.environ["GOVRUN_LOCAL"] = "1"  # decided: the program must not ask again
        os.execvp(cmd[0], cmd)
    job = write_job(klass, cmd, flags.get("max_run"))  # before queuing, so a newer run can supersede this one
    overflow = None if cores is not None else _aws_plan(cmd, klass, flags.get("remote_ok", False), job)
    if overflow and overflow.allowed and max_wait and not chosen:  # the default 120 s gave up before the 300 s limit, so AWS never ran
        max_wait = max(max_wait, overflow_limit() + 60)
    fds, slot_name, waited = _admit(job, slots, klass, max_wait, cores, cmd, overflow)
    acquired_at = time.time()  # full admission
    start_deadline(job, acquired_at)
    sys.stderr.write(f"govrun: this job may run {job['max_run']} s; use --max-run S for a longer run\n")
    sys.stderr.flush()

    if klass in NICE_BY_CLASS:
        os.nice(NICE_BY_CLASS[klass])
    # The lock must OUTLIVE this process image. Without this the fd is
    # close-on-exec (PEP 446) and the slot frees itself the instant the payload
    # starts — measured, see the module docstring.
    for held in fds:
        os.set_inheritable(held, True)
    marker = os.environ.pop("GOVRUN_ACQUIRED_FILE", None)  # popped: not for nested runs
    if marker is not None and not _write_marker(marker, acquired_at, waited):
        return EXIT_MARKER_FAILED  # returning ends the process, which frees the locks
    record_wait(job, slot_name, waited, "admitted")
    try:
        os.execvp(cmd[0], cmd)
    except OSError as exc:
        raise Refused(f"cannot exec {cmd[0]!r}: {exc}")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Refused as error:
        sys.stderr.write(f"govrun: {error}\n")
        sys.exit(EXIT_REFUSED)
    except KeyboardInterrupt:
        sys.exit(130)
