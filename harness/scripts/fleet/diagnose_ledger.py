#!/usr/bin/env python3
"""Everything `fleet diagnose` remembers, and everything that decides whether it
may run at all: the owner's cap, the kill switch, the lock, the run ledger, and
the diagnoses it has stored.

Split out of diagnose.py (s07, plan factory-feedback-loops) at the 500-line file
bound. The seam is the one the invariants already draw: diagnose.py is HOW one
diagnosis is asked for and read; this file is WHETHER and HOW OFTEN it happens.
collect_left_behind.py stands on read_ledger()/finished_runs()/abandoned_runs()
from here.

Every path here sits under ~/.gearbox-state/fleet, outside both versioned trees, because
a diagnosis quotes text taken from other repositories.

THE LEDGER IS A BYTE-ORIENTED RECORD FORMAT, and that is the fix for a whole class
of defect rather than for the three encodings that have already bitten. One record,
one `\n`, and the only boundary is that byte:

* every record is written as pure ASCII, so a VALUE can never contain a byte a
  reader might mistake for a boundary (a raw U+2028 did, and str.splitlines()
  broke on it: two reservations on disk, zero counted, the daily cap unenforced);
* a record is DECODED ON ITS OWN, so one damaged record costs one record. Decoding
  the whole file strictly meant a single byte cut mid-character — a write killed
  in the middle of one — raised UnicodeDecodeError and destroyed the readability
  of every intact row before it, for good;
* nothing stored here can raise UnicodeEncodeError, because there is nothing left
  to encode: a lone surrogate in a model reply crashed the STORE, which is not an
  OSError, so the handler that was watching for one missed it.

Text from another repository arrives here as `\\uXXXX` escapes rather than raw
bytes. json.load hands back the same string either way; only somebody reading the
raw file sees the difference, and one unreadable byte costs more than that.
"""

import fcntl
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from alert_key import alert_key_filename
from collect_alerts import REPO_ROOT

FLEET_DIR = Path.home() / ".gearbox-state" / "fleet"
SNAPSHOT_PATH = FLEET_DIR / "snapshot.json"
LEDGER_PATH = FLEET_DIR / "diagnoses.ndjson"
LOCK_PATH = FLEET_DIR / "diagnose.lock"
DISABLED_PATH = FLEET_DIR / "DIAGNOSE_DISABLED"
DIAGNOSES_DIR = FLEET_DIR / "diagnoses"

ADR_RELPATH = Path("docs") / "adr" / "0003-alert-diagnosis-agent.md"
OWNER_SECTION = "## Owner decision"
REDIAGNOSE_AFTER_DAYS = 7
FAIL_STREAK = 3
FINISHED_EVENTS = ("ok", "error")

# How long one headless run may take (ADR 0003: the measured run took 48s wall).
# It lives here, not in diagnose.py, because the ledger is what has to decide when
# an unfinished `started` row stopped being a run in flight and became an abort.
RUN_TIMEOUT_S = 300
# A `started` row with no outcome this far past its own timestamp is an ABANDONED
# run: the process crashed, was killed, or died while writing its outcome row.
# Six times the wall timeout is deliberately generous — a run cannot legitimately
# live past RUN_TIMEOUT_S, so the extra slack costs only lateness in reporting,
# while a tighter cutoff would call a slow-but-live run dead and both alert on it
# and let a second run reserve the same alert.
ABANDON_AFTER_S = RUN_TIMEOUT_S * 6

_CAP_RE = re.compile(r"^cap:[ \t]*(\S+)[ \t]*$", re.M)
_DECODER = json.JSONDecoder()


# --- the owner's cap, read at RUN time ------------------------------------
def read_cap(repo_root=None):
    """The owner's daily cap from the ADR, or None when there is no usable one.

    Read from the ADR in the tree the command RUNS from — under launchd that is
    the deployed ~/.claude. A missing file, a missing `## Owner decision` section
    and a non-integer cap all mean None, and None means: run nothing, print why,
    write no ledger row. To change the cap, edit that file.
    """
    path = Path(repo_root or REPO_ROOT) / ADR_RELPATH
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    start = text.find(OWNER_SECTION)
    if start < 0:
        return None
    section = text[start + len(OWNER_SECTION):]
    end = section.find("\n## ")
    if end >= 0:
        section = section[:end]
    match = _CAP_RE.search(section)
    if match is None:
        return None
    try:
        cap = int(match.group(1))
    except ValueError:
        return None
    return cap if cap >= 0 else None


# How old a snapshot may be before this job refuses to spend on it. The free
# snapshot job runs HOURLY and this paid one runs DAILY, on separate launchd
# schedules, so collection can stop while this job keeps its slot -- and every
# alert it then reads is a picture of a day that has passed, whose problems may
# already be solved. A day plus two hours: past that, collection is dead rather
# than late, and the two hours cover a machine that slept through one slot.
STALE_SNAPSHOT_AFTER_HOURS = 26


def read_snapshot(path, now=None):
    """-> (the snapshot dict, None), or (None, why it is unusable).

    read_cap()'s sibling: a file the command depends on, answered without raising
    and without printing — every message the command prints lives in diagnose.py.
    JSON syntax is not shape, so the TYPE is checked HERE rather than at the one
    call site: a list, a string or a null parses and then crashes every read of it.
    """
    try:
        snapshot = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, type(exc).__name__
    if not isinstance(snapshot, dict):
        return None, "it is a %s, not an object" % type(snapshot).__name__
    for key in ("alerts", "plans"):
        # The COLLECTIONS are shape too. `"plans": 1` parses and passes the check
        # above, then `for row in snapshot.get("plans")` raised TypeError inside
        # plan_row_for() -- after _reserve() wrote the `started` row, which is the
        # I4 failure the row guard there was added for. Checked HERE because this
        # runs BEFORE the reservation and the per-row guard cannot.
        if key in snapshot and not isinstance(snapshot[key], list):
            return None, "its `%s` is a %s, not a list" % (
                key, type(snapshot[key]).__name__)
    # AGE is shape too, for a job that spends money -- see STALE_SNAPSHOT_AFTER_HOURS.
    # The schema requires `generated_at`, so a snapshot without a readable one did not
    # come from snapshot.py and its freshness cannot be judged at all.
    stamp = parse_ts(snapshot.get("generated_at"))
    if stamp is None:
        return None, "it has no readable `generated_at`"
    hours = ((now or now_utc()) - stamp).total_seconds() / 3600
    if hours < -1:
        # A negative age passed the check below, so the job spent on the snapshot. A
        # future stamp means a clock jump or a hand-edited file, not a fresh read. One
        # hour of slack absorbs an ordinary clock skew.
        return None, "it is dated %s, in the future" % stamp.isoformat(timespec="seconds")
    if hours > STALE_SNAPSHOT_AFTER_HOURS:
        return None, "it is %d hours old, over the %d-hour limit" % (
            hours, STALE_SNAPSHOT_AFTER_HOURS)
    return snapshot, None


def disabled_reason():
    """Why this run must do nothing, or None."""
    if DISABLED_PATH.exists():
        return "disabled by %s" % DISABLED_PATH
    if (os.environ.get("FLEET_DIAGNOSE") or "").strip().lower() == "off":
        return "disabled by FLEET_DIAGNOSE=off"
    return None


# --- the ledger ----------------------------------------------------------
def now_utc():
    return datetime.now(timezone.utc)


def stamp(when=None):
    return (when or now_utc()).isoformat(timespec="seconds")


def parse_ts(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def append_ledger(row, path=None):
    """One row, one O_APPEND write — atomic for a line this short, so an outcome
    row lands even when another run holds the lock.

    It never CONTINUES an unterminated line. A crashed or killed write can leave a
    partial row with no newline behind it; appending straight onto that damaged the
    next row too, and two lost `started` rows let the daily cap over-spend. The last
    byte is checked first and the repair rides along in the SAME write, so the row
    itself is still one append.
    """
    target = Path(path or LEDGER_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    # ensure_ascii (the default, and stated here because it was removed once): the
    # record cannot contain a byte a reader might read as a boundary, and it cannot
    # hold anything that fails to encode. See the module docstring.
    line = json.dumps(row, ensure_ascii=True) + "\n"
    with target.open("ab+") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell():
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                line = "\n" + line
        handle.write(line.encode("utf-8"))


def rows_in_line(raw):
    """Every COMPLETE JSON object on one physical line, in order.

    Normally exactly one. A crashed write leaves a partial row with no newline, so
    the next row is appended onto it and the line holds `{"event":"error"{"event":
    "started", ...}`. Parsing the line as a single object fails, and dropping it
    lost the INTACT row as well — a `started` row nobody counted, so the daily cap
    over-spends. Scanning from each `{` recovers whichever object survived.

    raw_decode, not a hand-rolled brace count: a brace inside a string value (an
    error message quoting JSON does exactly that) breaks counting, and the decoder
    is the same parser that has to accept the result anyway.
    """
    found = []
    index = raw.find("{")
    while index >= 0:
        try:
            parsed, end = _DECODER.raw_decode(raw, index)
        except ValueError:
            index = raw.find("{", index + 1)
            continue
        if isinstance(parsed, dict):
            found.append(parsed)
        index = raw.find("{", max(end, index + 1))
    return found


def read_ledger(path=None):
    """Every well-formed row, in file order. A junk record is skipped, never fatal,
    and a record damaged by a crashed write yields the rows that survived it.

    READ AS BYTES, SPLIT ON b"\\n" ONLY, DECODED PER RECORD. str.splitlines() also
    breaks on U+2028, U+2029 and U+0085, which erased whole rows — and a strict
    decode of the whole file lost every intact row to one cut byte. Both are the
    same mistake: treating a record format as text. errors="replace" keeps a damaged
    record readable enough to parse, and costs at most that one record.

    ONLY A MISSING LEDGER IS AN EMPTY LEDGER. Every other OSError is raised, because
    this file is what the daily money cap is counted from: swallowing a read error
    made "I cannot tell what was spent" indistinguishable from "nothing was spent".
    Reproduced with a full quota of 3 and an injected OSError(EIO): _reserve() went
    from `stop — daily cap 3 reached` to `taken`, and wrote a seventh row. A caller
    that cannot answer this question must stop, never spend.
    """
    try:
        blob = Path(path or LEDGER_PATH).read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return []      # no ledger yet, or no directory holding one: nothing spent
    rows = []
    for record in blob.split(b"\n"):
        if record.strip():
            rows.extend(rows_in_line(record.decode("utf-8", "replace")))
    return rows


def started_today(rows, now=None):
    """How many runs today's LOCAL calendar day has already reserved.

    `started` rows only: every run writes exactly one, before its headless call,
    so a run that then FAILS still uses its slot and a failing loop cannot burn
    the quota twice over. Each stored UTC timestamp is converted with
    astimezone() before its date is taken.
    """
    today = (now or now_utc()).astimezone().date()
    count = 0
    for row in rows:
        if row.get("event") != "started":
            continue
        when = parse_ts(row.get("ts"))
        if when is not None and when.astimezone().date() == today:
            count += 1
    return count


def finished_runs(rows):
    """The FINISHED runs, in order. `started` rows are not outcomes: every run
    writes one before its result, so the raw last three rows of a healthy ledger
    are never all `error`."""
    return [row for row in rows if row.get("event") in FINISHED_EVENTS]


def _closing_index(queued, outcome_ts):
    """Which pending `started` row an outcome at `outcome_ts` answers: the NEWEST
    one at or before it, never simply the oldest.

    Only one run per alert_key can be in flight at a time — _reserve() refuses a key
    that in_flight_keys() reports — so an OLDER pending start for the same key is an
    abandoned run, not this outcome's. Popping that one instead would clear the
    abandoned row and leave the retry's own start pending forever. When no row can
    be dated at or before the outcome, the newest is still the best answer: an
    outcome always answers some start.
    """
    for index in range(len(queued) - 1, -1, -1):
        when = parse_ts(queued[index].get("ts"))
        if when is not None and (outcome_ts is None or when <= outcome_ts):
            return index
    return len(queued) - 1


def unfinished_started(rows):
    """Every `started` row that no later outcome row for the same alert_key answers.

    Paired per alert_key rather than by adjacency in the file: a manual run beside
    the scheduled job interleaves its rows, so "the next row" is not this run's
    outcome. Which of a key's pending starts an outcome closes is _closing_index().
    """
    pending = {}
    for row in rows:
        key = row.get("alert_key")
        event = row.get("event")
        if event == "started":
            pending.setdefault(key, []).append(row)
        elif event in FINISHED_EVENTS and pending.get(key):
            queued = pending[key]
            queued.pop(_closing_index(queued, parse_ts(row.get("ts"))))
    return [row for queued in pending.values() for row in queued]


def abandoned_runs(rows, now=None, after_s=None):
    """The unfinished `started` rows too old to still be running — see
    ABANDON_AFTER_S. A row whose `ts` will not parse counts as abandoned: it can
    never be shown to be young, and a run nobody can date is not one in flight."""
    cutoff = (now or now_utc()) - timedelta(seconds=after_s or ABANDON_AFTER_S)
    return [row for row in unfinished_started(rows)
            if (parse_ts(row.get("ts")) or cutoff - timedelta(seconds=1)) < cutoff]


def in_flight_keys(rows, now=None, after_s=None):
    """alert_keys a run may still legitimately be working on: an unfinished
    `started` row young enough not to be abandoned. A second run must not reserve
    one of these; an ABANDONED key is fair game again (abandoned_runs reports it)."""
    cutoff = (now or now_utc()) - timedelta(seconds=after_s or ABANDON_AFTER_S)
    return {row.get("alert_key") for row in unfinished_started(rows)
            if (parse_ts(row.get("ts")) or cutoff - timedelta(seconds=1)) >= cutoff}


class Lock:
    """Non-blocking exclusive lock, the pattern of scripts/agent_janitor.py's Lock.

    A second instance does not queue: `with Lock() as lock:` hands back None and
    the caller must exit.
    """

    def __init__(self, path=None):
        self.path = Path(path or LOCK_PATH)
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+")
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            self.handle = None
            return None
        return self

    def __exit__(self, *exc):
        if self.handle is not None:
            fcntl.flock(self.handle, fcntl.LOCK_UN)
            self.handle.close()
            self.handle = None


# --- the stored diagnoses ------------------------------------------------
def last_diagnosed(key, diagnoses_dir=None):
    """When `key` was last diagnosed, or None. Read from the stored record, not
    from its mtime: a copy or a restore moves the mtime, not the fact."""
    path = Path(diagnoses_dir or DIAGNOSES_DIR) / alert_key_filename(key)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parse_ts(record.get("diagnosed_at")) if isinstance(record, dict) else None


def write_diagnosis(record, diagnoses_dir=None):
    """Store one diagnosis, named by its key's hash, with the full key inside it.

    ensure_ascii for the same reason as append_ledger, and here it is load-bearing:
    the record holds a MODEL REPLY, and a reply carrying a lone surrogate passed
    every type guard and then raised UnicodeEncodeError out of this write. Escaped,
    there is nothing left that can fail to encode.
    """
    target_dir = Path(diagnoses_dir or DIAGNOSES_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / alert_key_filename(record["alert_key"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=1, ensure_ascii=True), encoding="utf-8")
    os.replace(tmp, path)
    return path
