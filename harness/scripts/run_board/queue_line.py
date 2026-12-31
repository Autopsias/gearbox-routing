"""The line of waiting jobs for Run Board: who is next, when each one starts, and the owner's clicks.

govrun decides alone what runs (scripts/govrun_queue.py, govrun_room.py). This file only reads the
same facts, and a click only writes `order.json`, the owner's order that every waiting job reads.
"""
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

sys.path.append(str(Path(__file__).resolve().parents[1]))       # scripts/: append, never shadow this folder
from govrun_config import load_slots, state_dir  # noqa: E402
from govrun_cores import core_budget  # noqa: E402
from govrun_queue import HOLD_S, order, place  # noqa: E402
from govrun_room import PATIENCE_S, RESERVE_GB, available_gb, cpu_busy  # noqa: E402

ACTIONS = ("first", "hold", "release", "aws")
TICKET = re.compile(r"\d{20}-\d{7}")
_writing = threading.Lock()


def limits():
    """What the queue may hand out, and what this Mac has free now, measured as the queue measures it."""
    free = available_gb()
    return {"places": len(load_slots()), "budget": core_budget(), "reserve": RESERVE_GB, "free_gb": free, "busy": cpu_busy()}


def in_order(jobs, orders):
    """The waiting jobs in the order in which they start: first the ones that have their place, last the ones on hold."""
    return sorted(jobs, key=lambda j: (not j["placed"], j["ticket"] in orders["hold"], place(j["ticket"], orders)))


def arrange(jobs, now, limit, usual):
    """Put on each waiting job its `position`, why it waits and when it starts and ends.
    `jobs`: all queue jobs. `usual(job)`: its usual seconds, or None."""
    orders = order()
    line = in_order([j for j in jobs if j["state"] == "queued"], orders)
    running = [j for j in jobs if j["state"] == "running"]
    for job in running:
        job.update(position=None, waits_for=None, starts_at=None)       # what the line said about it while it waited
    number = 0
    for job in line:
        name = job["ticket"]
        job["first"], job["hold_until"] = name in orders["first"], None if job["placed"] else orders["hold"].get(name)
        job["asked"] = name in orders["aws"] and not job["placed"]
        job["to_aws"] = job["asked"] and not job["aws_refused"]
        moves = job["why"] != "aws" and not job["hold_until"]
        number += moves
        job["position"] = number if moves else None
        job.update(starts_at=None, eta=None, waits_for=reason(job, running, limit))
    forecast(running, [j for j in line if j["position"]], now, limit, usual)


def reason(job, running, limit):
    if job["why"] == "aws":
        return "AWS runs it now. This computer has no work with it."
    if job["placed"]:
        return "It has its place. It starts when %s free." % ("its memory is" if job["why"] == "memory" else "%d processor cores are" % job["cores"])
    if job["hold_until"]:
        return "You hold it until %s. The others go first." % time.strftime("%H:%M", time.localtime(job["hold_until"]))
    if job["aws_refused"] and job["asked"]:
        return "AWS did not take it: %s. It stays in the line." % job["aws_refused"]
    if not job["steerable"]:
        return "It came before the last update of the queue, so its order is fixed."
    if job["to_aws"]:
        return "You sent it to AWS. It goes in a few seconds."
    size = "It needs %.1f GB of memory" % job["gb"] if job["gb"] else "It waits for its turn"
    free = None if limit["free_gb"] is None else max(0.0, limit["free_gb"] - limit["reserve"])
    if job["position"] > 1:
        return size + (". It cannot pass the runs before it any more." if free is not None and free >= job["gb"] else ".")
    if running and free is not None and (job["why"] == "memory" or free < job["gb"]):
        return "%s, and %.1f GB is free for tests." % (size, free)
    if job["why"] == "cpu":
        return "It waits for a calmer processor, but not longer than %d minutes." % (PATIENCE_S // 60)
    if not job["slot"]:
        return "It starts when %d processor cores are free." % job["cores"]
    used = sum(1 for r in running if r["slot"])
    if used >= limit["places"]:
        return "All places are in use." if used > 1 else "The place is in use."
    return "It starts in a few seconds."


def forecast(running, line, now, limit, usual):
    """Replay the queue from now on: a job starts when a place, its cores and its memory are free.
    A running job with no known end keeps its place, so what waits for it gets no start time."""
    on: list[dict[str, Any]] = [{"end": r["eta"] if r["eta"] and r["eta"] > now else None, "slot": r["slot"], "cores": r["cores"],
           "gives": r.get("used_gb") or 0.0} for r in running]
    room = None if limit["free_gb"] is None else limit["free_gb"] - limit["reserve"]
    at = now
    for job in line:
        for at in [at, *sorted(r["end"] for r in on if r["end"] and r["end"] > at)]:
            still = [r for r in on if r["end"] is None or r["end"] > at]
            free = None if room is None else room + sum(r["gives"] for r in on if r not in still)
            if (sum(r["slot"] for r in still) + job["slot"] <= limit["places"] and sum(r["cores"] for r in still) + job["cores"] <= limit["budget"]
                    and (not still or free is not None and free >= job["gb"])):
                break
        else:
            return
        if job["why"] == "cpu" and at == now:
            at = max(now, job["queued_at"] + PATIENCE_S)
        seconds = usual(job)
        job["starts_at"], job["eta"] = at, at + seconds if seconds else None
        if room is not None:
            room -= job["gb"]
        on.append({"end": job["eta"], "slot": job["slot"], "cores": job["cores"], "gives": job["gb"]})


def click(action, ticket, jobs):
    """Do what the owner clicked. Returns None, or why it cannot be done."""
    job = next((j for j in jobs if j.get("ticket") == ticket and j["state"] == "queued"), None)
    if action not in ACTIONS or not isinstance(ticket, str) or not TICKET.fullmatch(ticket):
        return "The page asked for something that the board does not know."
    if job is None:
        return "This run does not wait any more."
    if not job["steerable"]:
        return "This run has its place already." if job["placed"] else "This run started before the queue could change its order."
    if action == "aws" and not job["aws"]:
        return "AWS cannot run this one."
    with _writing:
        orders, waiting = order(), {j["ticket"] for j in jobs if j.get("ticket") and j["state"] == "queued"}
        first = [n for n in orders["first"] if n in waiting and n != ticket]
        aws = [n for n in orders["aws"] if n in waiting and n != ticket]
        hold = {n: t for n, t in orders["hold"].items() if n in waiting and n != ticket}
        if action == "first":
            first.insert(0, ticket)
        elif action == "aws":
            aws.append(ticket)
        elif action == "hold":
            hold[ticket] = time.time() + HOLD_S
        path = state_dir() / "order.json"
        write_json(path, {"first": first, "aws": aws, "hold": hold})  # single-writer: this board, under _writing
    return None


def write_json(path, data):
    """One writer: the one board on this port. The jobs only read, so they need whole files."""
    tmp = path.with_suffix(".%d.tmp" % os.getpid())
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps(data), encoding="utf-8")  # single-writer: this board
    os.replace(tmp, path)                               # single-writer: the same

