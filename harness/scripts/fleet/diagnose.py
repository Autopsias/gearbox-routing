#!/usr/bin/env python3
"""fleet diagnose — a read-only agent that investigates open act alerts and PROPOSES a fix.

    python3 diagnose.py [--dry-run] [--limit N] [--snapshot PATH]

The pattern is OpenAI's Sevbot: collect context, propose a mitigation, never
execute it. Nothing here can change anything, and that is structural rather than
a promise made in the prompt:

* build_argv() is the ONE place the headless argv is built. It REMOVES tools
  instead of leaving them unlisted, and it refuses a tools value that is not a
  subset of SAFE_TOOLS — so there is no Bash, Edit, Write or NotebookEdit to
  reach for. `--allowedTools` would only pre-approve; the global settings set
  the permission mode to `auto`; the user config loads 9 MCP servers; and
  `git log`/`git diff`/`git show` all accept `--output=<file>`, so no Bash
  prefix rule is read-only. Hence `--tools`, `--setting-sources ""`,
  `--strict-mcp-config` with an empty `--mcp-config`, and the env scrub.
* `--setting-sources ""` is what stops auto-discovery, so the DIAGNOSED
  repository's CLAUDE.md never reaches the model; `--safe-mode` is the cover for
  its skills, hooks, plugins, MCP servers and agents. A hook there is arbitrary
  shell and no `--tools` list can take it away, so that cover defends I1 and I6.
* The two git reads the diagnosis needs have a fixed argv, never go through a
  shell, read ONLY the object database, and disable the repository config keys
  (core.fsmonitor, core.hooksPath) that would otherwise make a read execute that
  repository's own command. `git status` is absent on purpose: a clean filter runs
  on any read that hashes a working-tree file and no flag can stop it — see
  diagnose_git.py, which holds the reproduction for both.
* An alert's own fix_command is NEVER run, not even `run.py status`: run.py's
  dispatcher calls pm.recover(plan_dir) before every command
  (skills/plan-execute/scripts/run.py, _dispatch), which can write to the plan.
  The plan's status is already in the snapshot and is passed as data.

Cost, billing and the working command are measured in
docs/adr/0003-alert-diagnosis-agent.md, which is also where the owner's daily cap
lives. diagnose_lockdown.py holds the argv, the child environment and the headless
call (all of I1); diagnose_ledger.py holds the cap, the kill switch, the lock, the
run ledger and the stored diagnoses; diagnose_prompt.py holds the prompt and the
reply parser; diagnose_git.py holds the two git reads. This file holds the agent
itself: which alert, one diagnosis, and the reservation window's one failsafe.
"""

import argparse
import contextlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from alert_key import alert_key  # noqa: E402
from collect_alerts import REPO_ROOT  # noqa: E402
from diagnose_git import GIT_READS, git_context  # noqa: E402,F401  (s07: re-exported)
from diagnose_lockdown import (CHILD_ENV_KEEP, MAX_BUDGET_USD, MAX_TURNS,  # noqa: E402,F401
                              MODEL, SAFE_TOOL_NAMES, SAFE_TOOLS, build_argv, child_env,
                              proc_group, run_headless)   # (s07: all re-exported)
from diagnose_ledger import (ADR_RELPATH, LOCK_PATH, OWNER_SECTION,  # noqa: E402
                             REDIAGNOSE_AFTER_DAYS, RUN_TIMEOUT_S, SNAPSHOT_PATH, Lock,
                             append_ledger, disabled_reason, in_flight_keys, last_diagnosed,
                             now_utc, parse_ts, read_cap, read_ledger, read_snapshot, stamp,
                             started_today, write_diagnosis)
from diagnose_prompt import (REPLY_SHAPE, build_prompt, envelope,  # noqa: E402,F401
                             parse_diagnosis)                      # (s07: re-exported)

CONFIG_PATH = HERE / "fleet.config.json"

SCHEMA_VERSION = 1          # RUN_TIMEOUT_S comes from diagnose_ledger (it defines abandonment).
# Sorts an alert with no first_seen — or an unparseable one — LAST, so a snapshot
# written before first_seen existed still yields a usable order instead of an
# arbitrary one. An INSTANT, because the order is by instant: sorting the stamps as
# STRINGS mis-ordered two alerts whose offsets differ (a `+02:00` stamp is an hour
# and a half EARLIER than a `+00:00` stamp that sorts before it as text), and
# "oldest first_seen first" is invariant I5's whole content.
NO_FIRST_SEEN = datetime.max.replace(tzinfo=timezone.utc)

# What _reserve() answers: this alert is reserved, this alert is not for this run,
# or the whole run stops here.
TAKEN, SKIP, STOP = "taken", "skip", "stop"


# --- picking the alerts --------------------------------------------------
def too_recent(key, now, diagnoses_dir=None):
    """When `key` was diagnosed under REDIAGNOSE_AFTER_DAYS ago, else None.

    The ONE definition of "not again yet". eligible_alerts() screens with it before
    the loop and _reserve() re-checks with it under the lock, so the two can never
    disagree about what is eligible.
    """
    seen = last_diagnosed(key, diagnoses_dir)
    if seen is not None and now - seen < timedelta(days=REDIAGNOSE_AFTER_DAYS):
        return seen
    return None


def eligible_alerts(snapshot, now=None, diagnoses_dir=None):
    """-> (picked, skipped): act alerts, oldest first_seen first, minus any whose
    last diagnosis is under REDIAGNOSE_AFTER_DAYS old. `skipped` is [(alert, why)]."""
    now = now or now_utc()
    alerts = [a for a in (snapshot.get("alerts") or [])
              if isinstance(a, dict) and a.get("severity") == "act"]
    alerts.sort(key=lambda a: parse_ts(a.get("first_seen")) or NO_FIRST_SEEN)
    picked, skipped = [], []
    for alert in alerts:
        seen = too_recent(alert_key(alert), now, diagnoses_dir)
        if seen is not None:
            skipped.append((alert, "diagnosed %s, under %d days ago"
                            % (seen.date().isoformat(), REDIAGNOSE_AFTER_DAYS)))
            continue
        picked.append(alert)
    return picked, skipped


def plan_row_for(snapshot, alert):
    """The alert's plan row, or None. The ONE place a `plans` entry is read.

    isinstance(row, dict) for the same reason eligible_alerts() screens its alerts: a
    string, a list or a null inside `plans` PARSES — main()'s guard checks only the
    snapshot's own type — and .get() on it raised AttributeError AFTER _reserve() had
    written the `started` row, burning a daily slot and leaving the alert in flight
    with no outcome row. That is the opposite of I4. A malformed row is DATA: skipped,
    never fatal, and a good row further down the list is still found."""
    for row in snapshot.get("plans") or []:
        if not isinstance(row, dict):
            continue
        if row.get("repo") == alert.get("repo") and row.get("plan") == alert.get("plan"):
            return row
    return None


def repo_paths(config, out=None):
    """{name: path}. A repo whose `path` is missing or empty is DROPPED and named:
    Path("") expands to Path("."), an existing directory that would pass main()'s
    is_dir() guard and diagnose whatever directory the command was started in."""
    paths = {}
    for repo in (config.get("repos") or []):
        name = repo.get("name")
        path = str(repo.get("path") or "").strip()
        if name and path:
            paths[name] = Path(path).expanduser()
        elif name and out is not None:
            print("fleet diagnose: repo %r has no path in %s — dropped"
                  % (name, CONFIG_PATH), file=out)
    return paths


def label_of(alert):
    return "%s/%s" % (alert.get("repo") or "?", alert.get("plan") or alert.get("source") or "?")


# --- one diagnosis -------------------------------------------------------
def diagnose_one(alert, repo_path, plan_row, *, runner=proc_group.run, cli="claude",
                 timeout=RUN_TIMEOUT_S, now=None):
    """-> (record, None) on success, or (None, error text). Never raises.

    A run that errors, times out or hits a usage limit returns an error, and an
    error is never written into the diagnoses directory.
    """
    prompt = build_prompt(alert, plan_row, git_context(repo_path))
    try:
        done = run_headless(prompt, repo_path, runner=runner, cli=cli, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "timeout after %ds" % timeout
    except (OSError, ValueError) as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)
    if done.returncode != 0:
        return None, "cli exit %s: %s" % (done.returncode, (done.stderr or "").strip()[:160])
    try:
        result = envelope(done.stdout)
        diagnosis = parse_diagnosis(result.get("result"))
    except ValueError as exc:
        return None, str(exc)
    return {
        "schema_version": SCHEMA_VERSION,
        "alert_key": alert_key(alert),
        "diagnosed_at": stamp(now),
        "alert": alert,
        "repo": alert.get("repo"),
        "plan": alert.get("plan"),
        "model": MODEL,
        "cost_usd": result.get("total_cost_usd"),
        "duration_ms": result.get("duration_ms"),
        "num_turns": result.get("num_turns"),
        "diagnosis": diagnosis,
    }, None


# --- the command ---------------------------------------------------------
def load_config(path=None):
    """The fleet config object, or ValueError naming the file (never a raw decode error or a non-object)."""
    target = Path(path or CONFIG_PATH)
    try:
        config = json.loads(target.read_text(encoding="utf-8"))
        # Refuse what json would not write back: NaN, 1e999, a lone surrogate.
        json.dumps(config, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"fleet config {target}: cannot read ({exc})") from exc
    if not isinstance(config, dict):
        raise ValueError(f"fleet config {target}: not a JSON object")
    if "repos" in config and not isinstance(config["repos"], list):
        raise ValueError(f"fleet config {target}: \"repos\" must be a list")
    return config


def _print_plan(out, cap, used, picked, skipped, limit):
    room = max(0, cap - used)
    allowed = room if limit is None else min(room, limit)
    print("cap: %d per local day (from %s, %s)" % (cap, ADR_RELPATH, OWNER_SECTION), file=out)
    print("used today: %d — room: %d — this run would diagnose: %d"
          % (used, room, min(allowed, len(picked))), file=out)
    print("eligible act alerts, oldest first_seen first:", file=out)
    if not picked:
        print("  (none)", file=out)
    for index, alert in enumerate(picked, start=1):
        print("  %d. %s  first_seen=%s  %s%s"
              % (index, label_of(alert), alert.get("first_seen") or "unknown",
                 (alert.get("text") or "")[:70],
                 "" if index <= allowed else "   [over the cap: not this run]"), file=out)
    print("skipped (diagnosed under %d days ago): %d" % (REDIAGNOSE_AFTER_DAYS, len(skipped)),
          file=out)
    for alert, why in skipped:
        print("  - %s: %s" % (label_of(alert), why), file=out)


def _reserve(alert, key, cap, out, clock):
    """Take a slot for ONE diagnosis, or say why there is none.

    -> TAKEN (the `started` row is written), SKIP (this alert, not this run), or
    STOP (the whole run must end).

    The lock spans every check and the `started` row it writes, so a manual run and
    the daily job cannot both pass the cap or both claim one alert. It is released
    for the headless call itself; the `started` row is what holds the reservation
    across it.

    `clock()` is called HERE, once per reservation, not once per command: each
    diagnosis is stamped and counted at the moment it actually starts, so a run
    that begins before local midnight and continues after it counts its later
    diagnoses against the day they really fall in.

    Everything the pre-loop screen decided is re-checked under the lock, because
    another run may have finished a diagnosis since: the cap, this alert's
    re-diagnosis window, and whether an unfinished `started` row already holds it.
    """
    with Lock() as lock:
        if lock is None:
            print("fleet diagnose: another run holds %s — nothing run" % LOCK_PATH, file=out)
            return STOP
        started = clock()
        rows = read_ledger()
        used = started_today(rows, now=started)
        if used >= cap:
            print("fleet diagnose: daily cap %d reached (%d started today) — stopping"
                  % (cap, used), file=out)
            return STOP
        if key in in_flight_keys(rows, now=started):
            print("skip %s: an unfinished `started` row already holds this alert" % label_of(alert),
                  file=out)
            return SKIP
        seen = too_recent(key, started)
        if seen is not None:
            print("skip %s: diagnosed %s, under %d days ago"
                  % (label_of(alert), seen.date().isoformat(), REDIAGNOSE_AFTER_DAYS), file=out)
            return SKIP
        append_ledger({"ts": stamp(started), "event": "started", "alert_key": key,
                       "repo": alert.get("repo"), "plan": alert.get("plan")})
        return TAKEN


def _record_outcome(alert, key, record, error, out, landed=None):
    """Write the run's outcome row, and the diagnosis itself when there is one.

    `landed` is the failsafe's marker: appended to the moment the row is on disk, so
    _attempt() knows not to write a second one. It has no other purpose.

    There is NO handler around write_diagnosis any more. Round 1 put an `except
    OSError` here; round 2's review then broke the same invariant with a
    UnicodeEncodeError, which is not one. A fifth named handler was the wrong shape
    of answer — _attempt() below catches everything, once.
    """
    row = {"ts": stamp(), "event": "error" if error else "ok", "alert_key": key,
           "repo": alert.get("repo"), "plan": alert.get("plan")}
    path = None if error else write_diagnosis(record)
    if error:
        row["error"] = error
    else:
        row.update(diagnosis=str(path), cost_usd=record["cost_usd"],
                   duration_ms=record["duration_ms"])
    try:
        append_ledger(row)
    except BaseException:
        # The row did not land, so the file must not stay: the page would show a
        # diagnosis the ledger calls `error`, and its date would block the alert for
        # REDIAGNOSE_AFTER_DAYS. This may delete an OLDER diagnosis that
        # write_diagnosis replaced; too_recent() only let this run in because that
        # one was already stale, so the alert is simply eligible again.
        # ponytail: a kill between the two writes still leaves the file (accepted).
        if path is not None:
            with contextlib.suppress(Exception):    # the undo must not hide the cause
                path.unlink(missing_ok=True)
        raise
    if landed is not None:
        landed.append(row)
    if error:
        print("FAILED %s: %s" % (label_of(alert), error), file=out)
        return False
    print("diagnosed %s -> %s" % (label_of(alert), path), file=out)
    return True


def _failsafe_row(alert, key, exc, out):
    """The `error` row the failsafe owes the `started` row. It must not raise: there
    is nothing left to catch it. The text is forced through ASCII because a value
    that will not encode is one of the things that gets us here."""
    try:
        text = ("unhandled %s: %s" % (type(exc).__name__, exc))[:500]
    except Exception:                                   # noqa: BLE001 — a hostile __str__
        text = "unhandled %s" % type(exc).__name__
    text = text.encode("ascii", "replace").decode("ascii")
    try:
        append_ledger({"ts": stamp(), "event": "error", "alert_key": key,
                       "repo": alert.get("repo"), "plan": alert.get("plan"), "error": text})
        print("FAILED %s: %s" % (label_of(alert), text), file=out)
    except Exception as second:                         # noqa: BLE001 — nothing else to try
        print("fleet diagnose: could not record the failure: %r" % (second,), file=out)


def _attempt(alert, key, repo_path, snapshot, out, runner):
    """ONE diagnosis, inside ONE failsafe over the WHOLE reservation window.

    The `started` row is already on disk when this is called, so invariant I4 says an
    outcome row MUST follow it — whatever happens in here, including an exception
    nobody has thought of. Three review rounds each found a new class on this path (an
    AttributeError from a malformed plan row, an OSError from the store, a
    UnicodeEncodeError from the store, a TypeError from the runner) and each was closed
    with its own named handler, which is precisely why the next one was open again.
    This catches EVERYTHING instead, exactly once, and the point handlers it made
    redundant are gone.

    Then it RE-RAISES. An unpredicted exception means the process's own state is not
    understood, so it does not go on to the next alert: the row keeps the invariant,
    the traceback is the bug report, and the day's remaining cap is not spent on an
    error the next alert would hit as well.

    Two handlers deliberately survive, because neither is a failsafe: diagnose_one's
    TimeoutExpired/OSError/ValueError, which are the DEFINED OUTCOMES of a headless
    run (I4 names them and the run must carry on), and plan_row_for's isinstance
    screen, which keeps one malformed `plans` row from hiding a good one. Both are
    inside the window, so the failsafe still stands behind them.
    """
    landed = []
    try:
        record, error = diagnose_one(alert, repo_path, plan_row_for(snapshot, alert),
                                     runner=runner)
        return _record_outcome(alert, key, record, error, out, landed=landed)
    except BaseException as exc:
        if not landed:
            _failsafe_row(alert, key, exc, out)
        raise


def _gates(snapshot_path, now, out):
    """The three reasons a run must do nothing at all: (cap, snapshot), or None.

    Every one of them prints why and writes NO ledger row — a refusal before the
    first reservation is not an attempt, and must not spend a slot or leave a trace
    the dashboard reads as a failure. collect_left_behind.py's silence rows are what
    surface a run that keeps refusing.
    """
    off = disabled_reason()
    if off:
        print("fleet diagnose: %s — nothing run" % off, file=out)
        return None

    cap = read_cap()
    if cap is None:
        print("fleet diagnose: no usable `cap: N` under '%s' in %s — nothing run, "
              "no ledger row. Set it in that file."
              % (OWNER_SECTION, Path(REPO_ROOT) / ADR_RELPATH), file=out)
        return None

    snapshot, unusable = read_snapshot(snapshot_path, now=now)
    if unusable:
        print("fleet diagnose: no usable snapshot at %s (%s) — run: fleet snapshot"
              % (snapshot_path, unusable), file=out)
        return None
    return cap, snapshot


def main(argv=None, out=sys.stdout, runner=proc_group.run, now=None, clock=None):
    """`clock` is read again at EVERY reservation (see _reserve). `now` freezes it,
    which is what the tests want; passing both lets a test advance time per
    reservation while the eligibility screen stays fixed."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="print what it would do; run nothing, write nothing")
    parser.add_argument("--limit", type=int, default=None,
                        help="diagnose at most N alerts this run (the daily cap still applies)")
    parser.add_argument("--snapshot", default=str(SNAPSHOT_PATH), help="snapshot to read")
    args = parser.parse_args(argv)
    clock = clock or (now_utc if now is None else (lambda: now))
    now = now or clock()

    gates = _gates(args.snapshot, now, out)
    if gates is None:
        return 0
    cap, snapshot = gates

    picked, skipped = eligible_alerts(snapshot, now=now)
    if args.dry_run:
        _print_plan(out, cap, started_today(read_ledger(), now=now), picked, skipped, args.limit)
        print("dry run: nothing was run and nothing was written.", file=out)
        return 0

    try:
        paths = repo_paths(load_config(), out=out)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        print("fleet diagnose: no usable fleet config at %s: %s — nothing run, no ledger row."
              % (CONFIG_PATH, exc), file=out)
        return 0
    limit = cap if args.limit is None else max(0, args.limit)
    attempts = ok = failed = 0
    for alert in picked:
        if attempts >= limit:
            break
        # The switch is read again HERE, not only before the loop. A run takes about
        # 47s per diagnosis and up to `cap` of them, so the owner who reaches for the
        # switch mid-run is stopping THIS run — reading it once let the second and
        # third paid call start after they said stop.
        off = disabled_reason()
        if off:
            print("fleet diagnose: %s — stopped after %d of %d"
                  % (off, attempts, len(picked)), file=out)
            break
        key = alert_key(alert)
        repo_path = paths.get(alert.get("repo"))
        if repo_path is None or not repo_path.is_dir():
            print("skip %s: repo %r is not a configured directory"
                  % (label_of(alert), alert.get("repo")), file=out)
            continue
        taken = _reserve(alert, key, cap, out, clock)
        if taken == STOP:
            break
        if taken == SKIP:
            continue
        attempts += 1
        # Everything from here to the outcome row is _attempt's one failsafe. Nothing
        # that can raise may sit between the `started` row and that try — plan_row_for
        # used to, and an AttributeError out of it left a reservation with no outcome.
        if _attempt(alert, key, repo_path, snapshot, out, runner):
            ok += 1
        else:
            failed += 1
    if not picked:
        # A healthy run with nothing to diagnose used to write NOTHING, so the
        # dashboard's silence row said "diagnosis has never run" about a job running
        # perfectly every day — and the command it offered could not clear the row.
        # This costs no cap slot: started_today() counts `started` rows only. The
        # condition is deliberately `not picked` and not `attempts == 0`: a run that
        # dropped every alert over an unconfigured repo, or stopped on the kill switch,
        # is NOT healthy, and must not leave a row that says it is.
        append_ledger({"ts": stamp(now), "event": "checked", "eligible": len(picked),
                       "skipped": len(skipped)})
    print("fleet diagnose: %d attempted, %d diagnosed, %d failed (cap %d)"
          % (attempts, ok, failed, cap), file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
