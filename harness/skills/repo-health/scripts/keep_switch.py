"""keep.py due and keep.py covered: may the weekly job start, and did it do a part this week? Both only read.

A ValueError is the "no": keep.py prints it as one line and exits 1.
"""
from datetime import date, datetime

import keep_helper
import keep_judge
import keep_log
import keep_look
import keep_record

FIRST = date(2027, 1, 8)            # local date
WEEK = 7 * 86400
NO_MERGE = "This run reports and repairs without a merge"
UNTIL = "until `keep.py settle` or the owner ends this"


def due(_args):
    today = keep_log.now().astimezone().date()
    if today < FIRST:
        raise ValueError(f"not due: today is {today}, the first day is {FIRST}")
    held = keep_log._holder()       # LockError when it cannot be read: another run may be live
    if held and datetime.fromisoformat(held["end"]) > keep_log.now():
        raise keep_log.LockError(f"not due: another run holds the lock until {held['end']}")
    print(" ".join(merging().split()))
    return 0


def merging():
    """What a merge of this run will meet, from the same functions that `keep.py merge` asks."""
    try:
        everywhere = keep_helper.stops((None, None))        # of no repo: only what stops every repo
        rows = keep_log.read()
        blocks = keep_record.blocks(keep_record.latest(rows))
    except keep_look.BAD as error:
        return f"{NO_MERGE}: {type(error).__name__}: {error}"
    if everywhere:
        return f"{NO_MERGE}, {UNTIL}: {'; '.join(everywhere)}"
    if blocks:
        found = "; ".join(f"{repo} {pr}: {block.why}" for (repo, pr), block in blocks.items())
        return f"This run merges nothing in {', '.join(sorted({repo for repo, _ in blocks}))}, {UNTIL}: {found}"
    if not rows:
        return "This run may merge: there is no record yet, so it names no stop."
    return "This run may merge: the record names no stop."


def covered(args):
    now = keep_log.now().timestamp()
    done = [keep_judge.seconds(r["at"]) for r in keep_log.read()
            if r["kind"] == "part_done" and r.get("part") == args.part]
    if not any(0 <= now - at <= WEEK for at in done):
        raise ValueError(f"not covered: the record does not show {args.part} as done in the last 7 days")
    print(f"covered: {args.part} was done in the last 7 days")
    return 0
