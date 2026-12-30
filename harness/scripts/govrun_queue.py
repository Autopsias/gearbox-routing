"""govrun's queue: one ticket per waiting job, first come first served, except where the owner says otherwise.

WHY. `acquire` used to admit whichever waiter polled first after the slot
freed. With six CI runners plus local suites all wrapped, a job could lose that
race for ever: an example_app test job queued 45 min (2703 s logged)
while later arrivals took the slot one after another, and its job timeout
cancelled it before it ever ran. A ticket queue admits only the oldest live
waiter, so a job waits for the jobs ahead of it and no longer.

HOW. A waiter creates `<state dir>/queue-<name>/<time_ns>-<pid>.ticket` and
holds a lockf lock on it while it waits — the same per-process record lock the
slot uses, so a waiter that dies (kill -9, CI timeout) drops its lock with no
cleanup path. Only the waiter with no LIVE older ticket may try the resource. A
ticket whose lock is free belongs to a dead process: the next prober deletes it.

The file is created under a `.tmp-` name, locked, then renamed into place, so no
prober can ever see a ticket that exists but is not yet locked (it would read
as dead and be deleted under its owner).

THE OWNER'S ORDER. `<state dir>/order.json` (written by Run Board when the owner clicks) names
tickets: `first` start before all others, `hold` wait until a time and block nobody, `aws` go to
AWS when they can. Every waiter reads it at each poll, so a click works on a job that already
waits. It only changes WHO is next: the locks still decide what runs, so a damaged or old file
can never start two jobs in one slot. A ticket is named after its job record (start time and
pid), so an entry for a job that is gone matches nothing.

OVERTAKING. A big job that waits for memory must not stop a small one that fits. So a job may start
before the ones ahead of it while each of them waits for memory only, and began to do so less than
OVERTAKE_S ago: after that nobody passes, the running jobs end and the big one gets its room. Nobody
passes a job that the owner put first.

ponytail: one queue per resource ("slot", "cores"), not per class or per slot.
A slot job leaves the slot queue once it holds the slot and then queues for its
cores; a cores-only job (video) never waits behind a pytest job that is still
waiting for the slot. Ordering is by wall-clock time_ns, then pid — a clock step
back can reorder two arrivals in the same instant; fine for jobs minutes long.
"""
import errno
import fcntl
import os
import time
from typing import Any

from govrun_config import _read_json, state_dir

HOLD_S = 2 * 3600      # a forgotten hold ends by itself
OVERTAKE_S = 600


def _queue_dir(queue):
    d = state_dir() / f"queue-{queue}"
    d.mkdir(exist_ok=True)
    return d


def ticket_name(started_ns, pid):
    """The name of a job in every queue and in order.json. Run Board builds it from the job record."""
    return f"{started_ns:020d}-{pid:07d}"


def order() -> dict[str, Any]:
    """The owner's order: {"first": [names], "aws": [names], "hold": {name: until}}. A damaged file is no order."""
    data = _read_json(state_dir() / "order.json")
    data = data if isinstance(data, dict) else {}
    first, aws, hold = data.get("first"), data.get("aws"), data.get("hold")
    now = time.time()
    return {"first": [n for n in first if isinstance(n, str)] if isinstance(first, list) else [],
            "aws": [n for n in aws if isinstance(n, str)] if isinstance(aws, list) else [],
            "hold": {n: t for n, t in hold.items() if isinstance(t, (int, float)) and now < t <= now + HOLD_S}
            if isinstance(hold, dict) else {}}


def place(name, orders):
    """Sort key of a ticket: the owner's first ones in their order, then by arrival."""
    first = orders["first"]
    return (0, first.index(name), name) if name in first else (1, 0, name)


def take_ticket(queue, started_ns=None):
    """Join the queue. Returns (fd, path); the lock lives as long as the fd."""
    d = _queue_dir(queue)
    name = ticket_name(started_ns or time.time_ns(), os.getpid())
    tmp = d / f".tmp-{name}"
    fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o644)
    fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a fresh file: never busy
    path = d / f"{name}.ticket"
    os.rename(tmp, path)  # same inode, so the lock comes along
    return fd, path


def step_aside(path):
    """Hide a held ticket from ahead() (rename keeps the lock); returns the new path.
    The name keeps its time_ns, so stepping back restores the original position.
    shortcut: a kill -9 while aside leaves a stale `.away` file, harmless, never counted."""
    away = path.with_suffix(".away")
    os.rename(path, away)
    return away


def step_back(away, path):
    os.rename(away, path)


def drop_ticket(fd, path):
    """Leave the queue: the next waiter becomes the head at its next poll."""
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    os.close(fd)


def _alive(path):
    """True while the ticket's owner holds its lock, False when it exists unlocked (a dead owner), None when it is
    missing: stepped aside (overflow) and maybe back by now, or already gone. Probes with lockf."""
    try:
        fd = os.open(path, os.O_RDWR)
    except FileNotFoundError:
        return None
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EACCES):
            return True
        raise
    finally:
        os.close(fd)  # drops the probe's own lock if it got one
    return False


def ahead(path, orders=None):
    """How many live waiters go before this ticket."""
    return len(before(path, orders or order()))


def may_overtake(names, orders, room=None):
    """True when each of these jobs waits for memory only, not for long yet, and not by the owner's wish.
    `room(0, job)` asks again if the job still lacks memory: its record can be one poll old, and in
    that moment a later job could take the memory that just became free for it."""
    for name in names:
        job = _read_json(state_dir() / "jobs" / f"{int(name.rpartition('-')[2])}.json")
        if name in orders["first"] or not isinstance(job, dict) or job.get("waits_for") != "memory":
            return False
        if not all(isinstance(job.get(k), (int, float)) for k in ("since", "gb", "cores", "pid")) or time.time() - job["since"] >= OVERTAKE_S:
            return False
        if room and room(0, job) != "memory":
            return False
    return True


def wait_reason(first, orders, room, waited):
    """Why a job must wait behind the `first` ones: "turn", what `room` says, or "" when it may start.
    It asks about the first ones again after it found room: what became free in between is theirs."""
    if first and not may_overtake(first, orders, room):
        return "turn"
    why = room(waited) if room else ""
    if first and (why or not may_overtake(first, orders, room)):
        return "turn"
    return why


def before(path, orders):
    """The live tickets that go before this one. Deletes dead ones. A held one stands aside."""
    if os.environ.get("GOVRUN_CORES"):  # started inside another job: one ahead may wait for that job to end, so nobody goes before this one
        return []
    names, mine = [], place(path.stem, orders)
    for other in path.parent.glob("*.ticket"):
        if other.stem in orders["hold"] or place(other.stem, orders) >= mine:
            continue
        live = _alive(other)
        if live:
            names.append(other.stem)
        elif live is False:  # only an unlocked ticket is dead: a missing one may be restored before this unlink
            try:
                other.unlink()
            except FileNotFoundError:
                pass
    return names


def waiting(queue):
    """Live tickets in a queue, for --status. Read-only: deletes nothing."""
    d = state_dir() / f"queue-{queue}"
    return sum(1 for p in d.glob("*.ticket") if _alive(p)) if d.is_dir() else 0
