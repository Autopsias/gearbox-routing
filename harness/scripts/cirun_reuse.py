"""One passed AWS run counts once for the same code (contract section 6, step 5b).

A new run is the answer to every doubt. An earlier pass is used only when each attempt of each other run that can be about this code is accounted for:
its record proves that it is about other code, it ended before the pass started, cirun read that it passed too, or it has no verdict.
"""
import hashlib
import json
import subprocess
import sys
from datetime import timedelta

import cirun_lib as L

VERDICTS = (0, 1, 124)
MAX_AGE = timedelta(hours=24)  # from the end of the real run; a reuse is never a source, so it cannot extend this
KEEP = timedelta(days=32)  # GitHub can start a run again up to 30 days after its first start; after that no record can hide a newer verdict
SPEC = "CIRUN_RUNSON_SPEC"
FIELDS = "status,conclusion,headSha,attempt,startedAt,updatedAt"


def _gh(*a):
    """The output of one gh call. An error raises: the caller then starts a new run."""
    return subprocess.run(["gh", *a], env=L.clean_env(), capture_output=True, text=True, timeout=60, check=True).stdout  # timeout-ok: parts() and reuse() catch it


def parts(st, extra):
    """What must be equal. `runson` is "" when the variable is not set and None when GitHub gave no answer.
    The list call is used because it can tell these two apart: the call for one variable answers 404 for both."""
    try:
        runson = _gh("api", "--paginate", f"repos/{st.slug}/actions/variables", "--jq", f'.variables[]|select(.name=="{SPEC}")|.value').strip()
    except (OSError, subprocess.SubprocessError):
        runson = None
    return {"repo": st.slug.lower(), "tree": L.git(st.top, "rev-parse", f"{st.sha}^{{tree}}"), "target": st.cfg, "args": extra,
            "shards": st.cfg["shards"], "runson": runson}


def seal(got):
    """The hash of the parts, stored beside them: damage at any depth shows, so damaged parts never pass for other code."""
    return hashlib.sha256(json.dumps(got, sort_keys=True).encode()).hexdigest()


def _count(v):
    return type(v) is int and v > 0


def _other_code(rec, want):
    """True only when undamaged parts prove it. An unknown `runson` proves nothing."""
    got = rec.get("parts")
    if not isinstance(got, dict) or rec.get("parts_sha256") != seal(got) or got.keys() != want.keys():
        return False
    return (got if got["runson"] is not None else {**got, "runson": want["runson"]}) != want


def _clear(rec):
    """True when exit and status say the same thing."""
    code, status = rec.get("exit"), rec.get("status")
    return (status in L.RANK or status == "swept") if code is None else type(code) is int and L.EXIT_STATUS.get(code) == status


def _no_verdict(rec):
    return _clear(rec) and rec["exit"] not in VERDICTS


def _no_run(rec):
    """True for a reuse and for a stop before cirun knew a run. The check and the sweep both drop these records and no others."""
    return (_clear(rec) and rec["exit"] == 0 and isinstance(rec.get("reused_from"), dict)) or (_no_verdict(rec) and rec["run_id"] is None and not rec.get("dispatch_tried"))


def _is_pass(rec, st, want):
    """Every field must say that this run passed on these parts, at most 24 hours ago."""
    return rec.get("parts") == want and rec.get("parts_sha256") == seal(want) == seal(rec["parts"]) and _clear(rec) and rec["exit"] == 0 and \
        (rec["reason"], rec["failed"], rec["no_report"]) == ("passed", [], []) and not rec.get("reused_from") and \
        _count(rec["run_id"]) and _count(rec["run_attempt"]) and (st.cfg["report"] != "pytest" or _count(rec["passed"])) and \
        timedelta(0) <= L.now() - L.parse_iso(rec["finished"]) <= MAX_AGE


def _records(st, want):
    """{file: record} of every run that can be about this code."""
    recs, repo = {}, st.led.dir.parent  # every key: a gate and a commit hook have different ones
    for p in [*repo.glob("*/*.json"), *repo.glob("*/old/*.json")]:  # in this order, so that a record that retire() moves now is not missed
        if L.now() - L.attempt_time(p.stem) > KEEP:
            continue
        try:
            rec = {**json.loads(p.read_text())}
        except (TypeError, ValueError) as e:
            raise ValueError(f"cannot read {p}: {e}")  # it could be a red run
        if not _no_run(rec) and not _other_code(rec, want):
            recs[p] = rec
    return recs


def _newest(recs, st, want):
    """The newest verdict. In the same second a record that is no pass comes last."""
    return max((r for r in recs if not _no_verdict(r)), key=lambda r: (L.parse_iso(r["finished"]), not _is_pass(r, st, want)), default=None)


def _view(rec, st):
    return json.loads(_gh("run", "view", str(rec["run_id"]), "-R", st.slug, "--json", FIELDS))  # decode-ok: reuse() catches it


def _shown(recs, st):
    """Each record with what GitHub shows of its run. One list call covers 100 runs in 2 s and 1000 in 13 s; 50 calls for one run each took 2 minutes."""
    seen = {}
    for size, few in (("100", 0), ("1000", 10)):
        if sum(r["run_id"] not in seen for r in recs) > few:
            seen.update((r["databaseId"], r) for r in json.loads(_gh("run", "list", "-R", st.slug, "-w", st.workflow, "-L", size, "--json", "databaseId," + FIELDS)))  # decode-ok: as _view
    return [(r, seen.get(r["run_id"]) or _view(r, st)) for r in recs]


def _accounted(rec, now, pass_start):
    """True when no attempt of this run can hide a verdict that is newer than the pass. All else is a doubt.
    Only GitHub's times say which run came first: `finished` is the time at which cirun read the result, and that can be long after the end of the run.
    GitHub shows the latest attempt only. So that one can be judged by its state, and an attempt between it and the one that cirun read is a doubt.
    A red test does not fail the job (contract section 5): a success that cirun did not read is a doubt too."""
    ended = now["status"] == "completed"
    if ended and L.parse_iso(now["updatedAt"]) < pass_start:
        return True  # each attempt before it ended even earlier
    if not _clear(rec) or rec["exit"] in (1, 124):
        return False  # a red run or a timeout that did not end before the pass started
    unread = now["attempt"] - ((rec.get("run_attempt") or 0) if rec["exit"] in VERDICTS else 0)
    no_verdict = now["conclusion"] == "cancelled" if ended else rec["exit"] is None  # None: the record too says that it still works
    return unread == 0 or (unread == 1 and no_verdict)


def _earlier_pass(st, want):
    """The record of the newest run with a verdict on these parts, when that is a pass that still holds; else None.
    The ledger can change while GitHub answers. So the answer comes only from a reading in which every record already had its check."""
    source, done = None, {}
    for _ in range(5 if want["runson"] is not None else 0):  # a ledger that changes in each round is a doubt too
        recs = _records(st, want)
        if done.keys() - recs.keys():
            return None  # a record went away: nobody can say any more how its run ended
        rec = _newest(recs.values(), st, want)
        if not rec or not _is_pass(rec, st, want):
            return None
        if recs == done:
            return rec
        if rec != source:
            source, done = rec, {}  # another pass has another start: check every run against it
        now = _view(rec, st)
        if (now["status"], now["conclusion"], now["headSha"], now["attempt"]) != ("completed", "success", rec["sha"], rec["run_attempt"]):
            return None
        new = [r for p, r in recs.items() if r is not rec and r != done.get(p)]
        if any(r.get("run_id") is None for r in new):
            return None  # a run that GitHub can have, and that nobody can look up
        if not all(_accounted(r, shown, L.parse_iso(now["startedAt"])) for r, shown in _shown(new, st)):
            return None
        done = recs
    return None


def retire(p, rec):
    """The sweep's last step for an ended attempt. The record of a run stays in old/ while GitHub can start that run again; other readers do not look there."""
    old = p.parent / "old"
    for q in p.parent.parent.glob("*/old/*.json"):
        if L.now() - L.attempt_time(q.stem) > KEEP:
            q.unlink(missing_ok=True)
    if _no_run(rec):
        p.unlink()
    else:
        old.mkdir(exist_ok=True)
        p.replace(old / p.name)  # single-writer: nobody writes an ended record whose cleanup is done, and a second sweep finds no file


def reuse(st, extra, fresh):
    """Record the parts of this attempt. True when an earlier pass answers for it; st then holds that run's link and numbers."""
    try:
        want = parts(st, extra)
        st.led.update(st.attempt, parts=want, parts_sha256=seal(want))
        rec = None if fresh else _earlier_pass(st, want)
        if not rec:
            return False
        found = {"run_id": rec["run_id"], "url": rec["url"], "reused_from": {k: rec[k] for k in ("key", "attempt", "sha", "finished")},
                 **{k: rec.get(k) for k in ("failed", "no_report", "duration_s", "passed")}}
    except Exception as e:  # noqa: BLE001 - boundary: any doubt means a new run, never a pass
        print(f"cirun: no earlier pass used, starting a new run: {type(e).__name__}: {e}", file=sys.stderr)
        return False
    st.run_id, st.url, st.extra = found["run_id"], found["url"], found  # finish() writes these into this attempt's own record
    return True
