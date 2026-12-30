"""LND-14 — a land test gate that is red only because the machine is busy costs a
targeted re-run of its failing tests (about 2 minutes), not a whole re-run
(finish-contract.md, "Load-flaky tests").

A gate opts in with ``rerun_tests: {"argv": [...], "timeout": s}`` in its registry
entry. The argv runs the failing pytest ids, appended as arguments, alone and
serially, through govrun with a bounded ``--max-wait``. Declare it only on a gate
where a failure that names test ids means nothing else failed: ``make check`` runs
``test`` LAST for this reason, so a red lint never reaches pytest and names no id.

``retry`` runs right after a failing land-tree run of such a gate (the first run,
never a base run or LND-12's whole-gate re-run), under ``land_flaky``'s fail-closed
rule and never a weaker one. The targeted re-run runs only when every failing name
is a test id (no collection error, no whole gate), none is HELD (in a file the plan
changed, or git cannot read the diff), pytest did not abort (``INTERNALERROR``,
``Interrupted``), and pytest's own summary counts exactly those failures. Then:

* every id passes alone -> the gate is ``pass`` for this candidate, with
  ``load_flaky`` naming each id, and each id goes into the ledger;
* any id fails again alone -> the first run's red, exactly as before;
* govrun's queue timeout (exit 75), a timeout or an exec error -> ``skipped``:
  undecided, never a pass.

The ledger is ``~/.gearbox-state/land/load-flaky.ndjson``: outside both versioned trees, for
the reason ``hooks/dispatch-audit.py`` gives (a runtime log in a deploy target
blocks the next deploy). A ledger that cannot be read or written never changes a
verdict. The land brief names an id the ledger saw before as a fix task.
"""

import json
import os
import re
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

import gate_timing as gt
import land_flaky as lfk
import ship_locks as sl
import lease_guard as lg
import land_state as lst
import queue_clock as qc
import safe_json as sj
import ship_state_io as ssio

GRACE_S = 60                # cleanup after a kill counts against the retry cutoff too
QUEUE_TIMEOUT = 75          # govrun: no slot within --max-wait, nothing ran
_SUMMARY = re.compile(r"(?m)^=*\s*(\d+ \w+(?:, \d+ \w+)*) in [\d.]+s\b")
_ABORT = re.compile(r"(?m)^INTERNALERROR>|^!+ .*(?:Interrupted|KeyboardInterrupt)")
_WAITED = re.compile(r"govrun: acquired \S+(?: cores)? after (\d+)s")


def counts(text):
    """``{word: n}`` from pytest's LAST summary line (``2 failed, 5 passed in 1.2s``)."""
    found = _SUMMARY.findall(text or "")
    return {w: int(n) for n, w in re.findall(r"(\d+) (\w+)", found[-1])} if found else {}


def _failed(c):
    return c.get("failed", 0) + c.get("error", 0) + c.get("errors", 0)


def ledger():
    return Path.home() / ".gearbox-state" / "land" / "load-flaky.ndjson"


def _why_not(st, gid, text, ids):
    """Why the targeted re-run may not run, or None (module docstring)."""
    named = lfk.names(gid, ids, text)
    held = st.get("plan_touched_flakes") or {}
    if not ids or len(named) != len(ids):
        return "the failure names no test id, or names a file that failed to collect"
    if any(lfk.key(gid, n) in held for n, _ in named):
        return "a failing test is in a file this plan changed"
    if _ABORT.search(text):
        return "pytest aborted, so tests after the abort never ran"
    if _failed(counts(text)) != len(ids):
        return "pytest's summary does not count exactly these failures"
    return None


def _log(slug, gid, ids, load):
    """``[{test, seen_before}]``: each id's count in the ledger, then one line each."""
    path, seen = ledger(), {}
    try:
        lines = path.read_text().split("\n")
    except OSError:
        lines = []
    for ln in lines:
        if not ln.strip():
            continue
        t = (sj.load_dict(ln) or {}).get("test")
        seen[t] = seen.get(t, 0) + 1
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.writelines(json.dumps({"at": lst.now(), "plan": slug, "gate": gid, "test": t,
                                     "load1": load}) + "\n" for t in ids)
    except OSError:
        pass
    return [{"test": t, "seen_before": seen.get(t, 0)} for t in ids]


def _lease_left(plan_dir, ctx):
    """Seconds until the land lease expires, from the lock file's `expires_at`; None when unreadable."""
    try:
        end = sj.parse_iso_aware(sl._read_lock(sl._ship_lock_path(plan_dir, ctx["resource"])).get("expires_at"))
    except Exception:  # noqa: BLE001 — no readable lease means no proof the retry fits: park as today
        return None
    return None if end is None else (end - datetime.now(UTC)).total_seconds()


def _attempt(n, rec):
    return {"attempt": n, **{k: rec.get(k) for k in ("outcome", "timed_out", "limit_s", "wall_s", "returncode")}}


def run_with_retry(plan_dir, ctx, st, gid, g, run, cwd, lock=None):
    """A land test gate that hit its OWN limit (`timed_out`, never any other skip) runs once more as
    a fresh attempt with `factor` x its limit, when the gate declares `retry_on_timeout`. Never a
    review gate or an on-box cause. The cutoff is the lease expiry read BEFORE the retry renews it,
    bounded by the phase-2 deadline (an extra bound only: an unreadable lease parks, whatever the
    deadline says); queue wait, run and cleanup all count against it. Known limit: a timed-out
    gate's own child processes (pytest and others) may still run when the retry starts, because
    `run_deploy_argv` kills only the direct child. Killing the process group belongs in
    `run_deploy_argv` / `ship_state_io`, shared by every deploy command, so it is out of scope here. The retry
    keeps the gate's own success criteria, so a pass stays `pass`; the history is `attempts`.
    `run` is `land_gate._run_argv_gate`. Returns the record, or a park (an `action` dict)."""
    guard = lock or nullcontext()
    rec, spec = run(plan_dir, ctx, st, gid, g, cwd), g.get("retry_on_timeout")
    if (not isinstance(spec, dict) or rec.get("outcome") != "skipped" or rec.get("timed_out") is not True
            or rec.get("review") or rec.get("cause")):
        return rec
    raised = round(float(g.get("timeout", 1200)) * float(spec.get("factor", 1.5)))
    lease = _lease_left(plan_dir, ctx)
    left = [] if lease is None else [x for x in (lease, lst.remaining()) if x is not None]
    first = {**rec, "attempts": [_attempt(1, rec)]}
    if len(left) < 1 or min(left) < raised + GRACE_S:
        why = ("the lease expiry could not be read" if not left else
               f"{min(left):.0f} s remain before the lease expiry or phase-2 deadline, and the retry needs "
               f"{raised + GRACE_S} s ({raised} s limit + {GRACE_S} s cleanup)")
        return {**first, "excerpt": f"Timed out; not retried: {why}.\n{rec.get('excerpt') or ''}"}
    with guard:
        lost = lg.renew_or_park(plan_dir, ctx, st, f"before the retry of {gid}")
    if lost is not None:
        return lost
    again = run(plan_dir, ctx, st, gid, g, cwd, ".retry", timeout=raised)
    return {**again, "attempts": [*first["attempts"], _attempt(2, again)]}


def retry(ctx, st, gid, g, rec, lock=None, lease=True):
    """``rec`` (a land-tree gate run) as the targeted re-run decides it, or the
    ``lease-lost-renew`` park (an ``action`` dict) when the lease is no longer ours.
    ``lease=False`` is the PR Lane, which holds no land lease to renew."""
    spec = g.get("rerun_tests")
    if rec.get("outcome") != "fail" or not isinstance(spec, dict) or not spec.get("argv"):
        return rec
    guard = lock or nullcontext()
    text = lfk._text(rec) or ""
    ids = lfk.tests(text)
    with guard:
        why = ("the Mac part is red and the AWS part never ran" if rec.get("lane") == "mac-part"
               else _why_not(st, gid, text, ids))
    if why:
        return {**rec, "excerpt": f"No targeted re-run: {why}.\n{rec.get('excerpt') or ''}"}
    with guard:
        lost = lg.renew_or_park(ctx["plan_dir"], ctx, st, f"before the re-run of {gid}") if lease else None
    if lost is not None:                                      # §17.4 inv. 9: park, run nothing
        return lost
    load = round(os.getloadavg()[0], 1)
    t0 = time.monotonic()
    env_extra = {"PYRES_VENV": os.environ["PYRES_VENV"]} if os.environ.get("PYRES_VENV") else None
    argv, allow = [*spec["argv"], *ids], g.get("env_allowlist", [])
    if spec.get("queue_wait_max"):                              # QUEUE-01: the same two clocks
        res = qc.run_gate({"timeout": 900, **spec}, argv, cwd=rec["cwd"], env_allowlist=allow,
                          env_extra=env_extra, kind="targeted-rerun")
    else:
        res = ssio.run_deploy_argv(argv, cwd=rec["cwd"], timeout=lst.timeout_for(spec.get("timeout", 900)),
                                   env_allowlist=allow, env_extra=env_extra)
    out = (res.get("stderr") or "") + (res.get("stdout") or "")
    rc, waited = res.get("returncode"), _WAITED.search(out)
    alone = {"tests": ids, "returncode": rc, "wall_s": round(time.monotonic() - t0, 1),
             "load1": load, "waited_s": int(waited.group(1)) if waited else None}
    if res.get("attempts"):
        alone.update(queued_seconds=res.get("queued_seconds"), run_seconds=res.get("run_seconds"))
    decided = _decide(ctx, gid, ids, load, rec, alone, res, out)
    if res.get("attempts"):
        with guard:
            gt.log_run(ctx["plan_dir"], "land", None, gid, alone["wall_s"], decided["outcome"], out, res)
    return decided


def _decide(ctx, gid, ids, load, rec, alone, res, out):
    """``rec`` as the targeted re-run's result decides it (module docstring)."""
    rc, tail = res.get("returncode"), out[-1500:]
    if rc is None or rc == QUEUE_TIMEOUT:
        cause = "govrun queue timeout, nothing ran" if rc else res.get("stop") or "a timeout or exec error"
        return {**rec, "outcome": "skipped", "rerun_alone": alone,
                **({"stop": res["stop"]} if res.get("stop") else {}), "excerpt": (
                    f"The full run failed {ids}; re-running them alone could not decide "
                    f"({cause}). Undecided, never a pass.\n{tail}")}
    c = counts(out)
    if rc == 0 and c.get("passed") == len(ids) and not _failed(c):
        return {**rec, "outcome": "pass", "findings_count": 0, "rerun_alone": alone,
                "load_flaky": _log(ctx["slug"], gid, ids, load),
                "excerpt": f"Failed in the full run, passed alone: {ids}\n{tail}"}
    return {**rec, "rerun_alone": alone, "excerpt": (
        f"Re-run alone, still red (rc={rc}): a real failure, not load.\n{tail}\n"
        f"--- the full run ---\n{rec.get('excerpt') or ''}")}


def note(st):
    """The land brief's lines for every load-flaky gate of this candidate."""
    lines = []
    for r in st.get("gates") or []:
        a = r.get("rerun_alone") or {}
        for e in r.get("load_flaky") or []:
            again = (f"; the ledger saw it {e['seen_before']} time(s) before, so make it a "
                     "fix task" if e["seen_before"] else "")
            lines.append(f"  {r['gate_id']}: {e['test']} (load average {a.get('load1')}, "
                         f"waited {a.get('waited_s')} s for the slot{again})")
    return ("Failed in the full gate run, then passed alone (load-flaky; the gate counts "
            f"green for this candidate, ledger {ledger()}):\n" + "\n".join(lines)) if lines else None
