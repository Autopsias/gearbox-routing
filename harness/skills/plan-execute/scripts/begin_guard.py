#!/usr/bin/env python3
"""`begin` guard: refuse to start a session that is finished or waits for the owner.

``refusal(plan_dir, session, status)`` returns a refusal text or None. It refuses on
positive evidence only:

  (a) status DONE, WONTFIX or DEFERRED  -> the legal re-run is `redispatch`;
  (b) AWAITS_REVIEW with a closeout whose result is DONE (a post-session park)
      -> `ack-checkpoint`;
  (c) a session with dispatch.requires_human_checkpoint that is at TODO, or at
      AWAITS_REVIEW whose newest checkpoint_reached event is kind pre_dispatch,
      when findings_digest.live_answer is not ("ok", record). A recorded
      `--no-answer` is an ("ok", record) and passes. ("unreadable", why) refuses.

Everything else is allowed: TODO/PARTIAL/BLOCKED/DOING without the flag; PARTIAL,
BLOCKED or DOING with the flag (its answer came before its first dispatch and may be
retired since); AWAITS_REVIEW with a non-DONE closeout and a newest checkpoint event
with no kind (a session parked mid-flight by its own question, or by the Codex
barred-session park: no command can record an answer for it, and `plan --resume`
starts it today).

Known limit: `plan` surfaces a checkpoint for the head of a batch only
(dispatch._dispatch_or_checkpoint reads batch[0]), so a flagged session that is not
the head of a parallel batch is refused and no command records its answer (0 of 93
flagged sessions in _plans/). A flagged session at DOING that never had
an answer (hand edit, or a run that began before this guard) is allowed.

The refusal writes no run.ndjson row of its own; the `concurrent_begin_*` row comes
from `_begin_preflight`, which runs before this check.

Read-only command line: ``python3 begin_guard.py <plan_dir>`` prints one line per
session: id, status, `allow` or the refusal text. It writes nothing.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import article_block as ab  # noqa: E402
import closeout_pipeline as cp  # noqa: E402
import findings_digest as fd  # noqa: E402
import manifest_io as mio  # noqa: E402

# Deliberate (plan s02, rule a; owner accepted 2026-11-13): BLOCKED is not here. A blocked session is investigated, then
# started again by `begin` or `redispatch`; refusing it would strand a halted plan.
FINISHED = {"DONE", "WONTFIX", "DEFERRED"}


def _closeout_done(plan_dir, sid):
    try:
        co = cp.load_closeout(plan_dir, sid)
    except (OSError, ValueError):
        return False
    return bool(co) and co.get("result") == "DONE"


MIN_FREE_GB = 30   # one session can add 4-7 GB; a full disk stops swap, git and every other session


def disk_refusal(path=None):
    """Refusal text when the disk has less than MIN_FREE_GB free, or None. The variable
    PLAN_EXECUTE_MIN_FREE_GB overrides the limit (0 turns the check off)."""
    st = os.statvfs(path or Path.home())
    free, need = st.f_bavail * st.f_frsize / 1e9, float(os.environ.get("PLAN_EXECUTE_MIN_FREE_GB") or MIN_FREE_GB)
    if free >= need:
        return None
    return (f"refusing to begin: only {free:.0f} GB free on the disk, and a new session needs {need:.0f} GB. Nothing "
            "was changed. Free space first (/mac-disk-audit), then run the same command again. To start "
            "anyway, set PLAN_EXECUTE_MIN_FREE_GB to a lower number.")


def anchor_preflight(by_id, html, sessions):
    """Every batch member's anchors, checked BEFORE any mutation (H7-lite).

    An unknown session or a missing anchor has to stop the batch while the
    dashboard is still untouched. So does a disk that is almost full."""
    if (why := disk_refusal()):
        raise SystemExit(why)
    for sid in sessions:
        if sid not in by_id:
            raise SystemExit(f"unknown session {sid!r}")
        ab.preflight(html, sid)
        for iid in by_id[sid].get("items", []):
            ab.preflight(html, iid)


def refusal(plan_dir, session, status):
    """Refusal text for beginning ``session`` (a manifest dict) at ``status``, or None."""
    sid = session["id"]
    if status in FINISHED:
        return (f"refusing to begin {sid}: it is {status}, a finished session. To re-run it on "
                f"purpose: run.py redispatch {plan_dir} --session {sid} --reason R")
    if status == "AWAITS_REVIEW" and _closeout_done(plan_dir, sid):
        return (f"refusing to begin {sid}: it is AWAITS_REVIEW with a finished (DONE) closeout. "
                f"Approve it with: run.py ack-checkpoint {plan_dir} --session {sid}")
    if not session.get("dispatch", {}).get("requires_human_checkpoint"):
        return None
    if status == "AWAITS_REVIEW":
        cur = fd.current_checkpoint(plan_dir, sid)
        if not cur or cur.get("kind") != "pre_dispatch":
            # Deliberate (plan s02, grill): no kind = parked mid-flight; no command can record an
            # answer for it, and `plan --resume` starts it today. Refusing would deadlock it.
            return None
    elif status != "TODO":
        return None
    live = fd.live_answer(plan_dir, sid)
    if live and live[0] == "ok":
        return None
    if live:
        return (f"refusing to begin {sid}: its recorded checkpoint answer cannot be read "
                f"({live[1]}). Fix that file, then run.py plan {plan_dir} --resume")
    resume = (f"run.py plan {plan_dir} --resume --answer-file <file> "
              f"(or --no-answer when the owner gave none)")
    if status == "TODO":
        return (f"refusing to begin {sid}: it waits for the owner's answer. First run.py checkpoint "
                f"{plan_dir} --session {sid}, then {resume}. If {sid} is not the head of a parallel "
                f"batch, no command can record its answer: report that")
    return f"refusing to begin {sid}: it waits for the owner's answer. Run {resume}"


def check(plan_dir, by_id, statuses, sessions, *, auto_mode=None):
    """First refusal text over ``sessions``, or None."""
    for sid in sessions:
        text = refusal(plan_dir, by_id[sid], statuses.get(sid))
        if text:
            return text
    import auto_dispatch as ad  # noqa: PLC0415
    import run_state_io as rsi  # noqa: PLC0415
    eff_auto = auto_mode
    if eff_auto is None:
        try:
            eff_auto = rsi.get_auto_mode(plan_dir)
        except Exception:  # noqa: BLE001 — fail closed on corrupt run_state
            return f"refusing to begin {', '.join(sessions)}: unreadable run_state.json"
    return ad.begin_auto_guard(plan_dir, by_id, statuses, sessions, auto_mode=bool(eff_auto))


def main(argv):
    plan_dir = argv[1]
    statuses = ab.read_all_statuses((Path(plan_dir) / "PLAN.html").read_text())
    for sid, s in mio.session_by_id(mio.load_manifest(plan_dir)).items():
        print(sid, statuses.get(sid), refusal(plan_dir, s, statuses.get(sid)) or "allow")


if __name__ == "__main__":
    main(sys.argv)
