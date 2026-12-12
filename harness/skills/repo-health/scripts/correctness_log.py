#!/usr/bin/env python3
"""correctness_log.py: what each proof run cost and found, and whether the goal stays.

  add <run-dir>                       log the run (model, usd, minutes from run.json; counts from
                                      claims.json and results.json, null when the file is missing);
  accept <run-dir> <defect-id> [--pr URL] [--new-cause]
                                      mark a proven defect of a logged real run as accepted;
  report [--since DATE] [--today DATE]
                                      the totals and keep, remove or not enough runs.

The log is ~/.gearbox-state/repo-health-correctness/runs.ndjson, append only; the latest `add` row of a run
wins, so a run has one charge. The bar: by DEADLINE, a completed run on MIN_REPOS repos, MIN_CAUSES
accepted root causes and at most MAX_COST list price for each. After DEADLINE a bar not met is remove.
The latest `add` row of a run up to DEADLINE alone says its kind, repo, status and price. An
acceptance counts while that row is real; a later result of the same run does not withdraw it.

One repository: runs whose root commits overlap (correctness_areas.repo_ids), so a merge that brings in
a smaller root does not make a second one.

run.json keys read from the agent step: model_served (or model), usd, minutes, agent_status, agent_pending.
Only agent_status "ok" is a success; anything else, or none, is logged as `error`. While agent_pending is set
(a paid call whose cost was never read) the charge is unknown: usd null with usd_reason, which blocks keep
like any row with no price until a person reads the cost, clears the mark and runs `add` again.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import sys
from datetime import date
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).parent))
import correctness_areas as areas  # noqa: E402
import proof_run as pr  # noqa: E402
import proof_sandbox as sb  # noqa: E402
import proof_verdict as pv  # noqa: E402
import runlog  # noqa: E402

DEADLINE = date(2026, 12, 30)
MIN_REPOS, MIN_CAUSES, MAX_COST = 3, 2, 10.00
RAN = ("passed", "assertion")          # outcomes that show a test case really ran


class LogError(ValueError):
    """A named refusal."""


@contextlib.contextmanager
def locked():
    """(rows, append): one lock covers the check of the log and the append to it."""
    areas.root_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = runlog._append_fd(areas.root_dir() / "runs.ndjson")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)          # proof_run takes the same lock for its own lines
        yield areas.read_log(), lambda row: os.write(fd, (json.dumps(row) + "\n").encode())
    finally:
        os.close(fd)


def _number(x):
    return x if areas._count(x) else None


def _text(x):
    return x if isinstance(x, str) else None


# claims.json and results.json come from the agent step. _claims and _results are the only readers: they
# turn every read error into a named problem (a crash of `add` would leave the run and its price out of
# the log) and hand on only the fields the log uses, each of its type, else None or empty.
def _document(name, load):
    """(document with a list of defect objects, problem)."""
    try:
        doc = load()
    except (OSError, ValueError) as e:          # ProofError and SandboxError are ValueErrors
        return None, f"cannot read {name}: {e}"
    d = doc.get("defects")
    if not isinstance(d, list) or not all(isinstance(x, dict) for x in d):
        return None, f"{name} has no list of defects"
    return doc, None


def _claims(run):
    c, bad = _document("claims.json", lambda: pr._load(run, "claims.json", dict))
    if c is None:
        return None, bad
    invs = c.get("invariants")
    defects = []
    for d in c["defects"]:
        controls = d.get("control_cases")
        defects.append({"id": _text(d.get("id")), "at": _text(d.get("at")),
                        "control_cases": [n for n in controls if isinstance(n, str)] if isinstance(controls, list) else []})
    return {"invariants": len(invs) if isinstance(invs, list) else None, "suspects": _number(c.get("suspects")),
            "defects": defects}, None


def _results(run):
    """(defects, problem): only of fresh results of the expected shape."""
    r, bad = _document("results.json", lambda: pr.read_results(run))
    if r is None:
        return None, bad
    if not all(isinstance(d.get("cases"), list) for d in r["defects"]):
        return None, "results.json has a defect with no list of cases"
    return [{**{k: _text(d.get(k)) for k in ("id", "root_cause", "verdict")},
             "cases": [{k: _text(c.get(k)) for k in ("name", "outcome")} for c in d["cases"] if isinstance(c, dict)],
             "attempts": _attempts(d.get("attempts", []))}
            for d in r["defects"]], None


def _attempts(a):
    """The status of each run of the defect's test file; a value of another shape is one attempt that did not end."""
    return [_text(x.get("status")) if isinstance(x, dict) else None for x in a] if isinstance(a, list) else [None]


def _could_not_test(claims, results):
    """Defects that are not_run, or not_proven while a case could not run or a control did not pass."""
    controls = {d["id"]: d["control_cases"] for d in (claims or {}).get("defects", []) if d["id"]}
    n = 0
    for d in results:
        broken = any(c["outcome"] in ("error", "skipped", "missing") for c in d["cases"]) or any(
            c["name"] in controls.get(d["id"], []) and c["outcome"] != "passed" for c in d["cases"])
        n += d["verdict"] == "not_run" or (d["verdict"] == "not_proven" and broken)
    return n


def _status(meta, claims, claims_bad, results, results_bad):
    """('ok' | 'error' | 'not_run', reason). Only 'ok' is a completed run."""
    if meta.get("agent_status") != "ok":
        return "error", f"agent_status is {meta.get('agent_status')!r}"
    if claims is None:
        return "error", claims_bad
    if results is None:
        return "not_run", results_bad
    if any(a != "ended" for d in results for a in d["attempts"]):
        return "not_run", "a test run timed out or wrote no report"
    # e.g. pytest -x stopped early; one broken file alone only makes its defect could-not-test (owner pick J1)
    if not any(d["verdict"] == "proven" for d in results) and any(
            c["outcome"] == "missing" for d in results for c in d["cases"]):
        return "not_run", "no defect proven and a claimed case is missing from a run's report"
    ran = any(c["outcome"] in RAN for d in results for c in d["cases"])
    if (claims["defects"] or results) and not ran:
        return "not_run", "no claimed defect had a test case that ran"
    return "ok", None


def _meta(run):
    meta = pr._load(run, "run.json", dict)
    for k in ("repo", "repo_key", "commit", "area"):
        if not isinstance(meta.get(k), str) or not meta[k]:
            raise LogError(f"run.json has no {k}")
    if meta.get("kind") not in ("real", "eval"):
        raise LogError("run.json: kind must be real or eval")
    meta.setdefault("repo_roots", [])             # a run prepared before this field has its repo_key alone
    for k in ("paths", "repo_roots"):
        if not isinstance(meta.get(k), list) or not all(isinstance(x, str) for x in meta[k]):
            raise LogError(f"run.json has no {k} list")
    return meta


def _results_sha(run):
    try:
        data = sb.read_file(run / "results.json")
    except (OSError, ValueError):
        return None
    return None if data is None else hashlib.sha256(data).hexdigest()


def build_row(run, today):
    meta = _meta(run)
    claims, claims_bad = _claims(run)
    sha = _results_sha(run)
    results, results_bad = _results(run)
    status, reason = _status(meta, claims, claims_bad, results, results_bad)
    pending = meta.get("agent_pending")
    never = "max_usd" not in meta and meta.get("agent_status") is None   # start marks max_usd before a paid call
    counts = {
        "invariants": claims and claims["invariants"],
        "suspects": claims and claims["suspects"],
        "claimed": None if claims is None else len(claims["defects"]),
        "proven": None if results is None else sum(d["verdict"] == "proven" for d in results),
        "could_not_test": None if results is None else _could_not_test(claims, results),
    }
    return {"row": "add", "date": today.isoformat(), "run": str(run), "repo": meta["repo"],
            "repo_key": meta["repo_key"], "repo_roots": meta["repo_roots"], "commit": meta["commit"],
            "area": meta["area"], "paths": meta["paths"],
            "kind": meta["kind"], "model": meta.get("model_served") or meta.get("model"),
            "usd": None if pending else 0 if never else _number(meta.get("usd")),
            "usd_reason": f"unknown: a paid call is pending ({pending}), its cost was never read" if pending else
            "the agent never started: start refused before its mark" if never else None,
            "minutes": _number(meta.get("minutes")),
            "results_sha256": sha, "status": status, "reason": reason, "completed": status == "ok",
            "counts": counts}


def _runs(rows):
    """{run: its latest `add` row}: that row alone says what the run is."""
    return {r["run"]: r for r in rows if r["row"] == "add"}


def _accepts(rows, runs):
    """({repo_key: repository id}, [(repository id, accept row)]) of the real runs in `runs`."""
    real = {run: r for run, r in runs.items() if r["kind"] == "real"}
    ids = areas.repo_ids(real.values())
    return ids, [(ids[real[r["run"]]["repo_key"]], r) for r in rows if r["row"] == "accept" and r["run"] in real]


def add(run, today=None):
    """(row, appended). The same run with nothing new appends nothing."""
    run = Path(run).resolve()
    with locked() as (rows, append):
        row = build_row(run, today or date.today())
        old = _runs(rows).get(str(run))
        if old and {**old, "date": row["date"]} == row:
            return old, False
        append(row)
    return row, True


def _proven_claim(run, defect):
    """(root cause, `at`) of the one proven defect `defect` in the fresh results of `run`."""
    results, bad = _results(run)
    if results is None:
        raise LogError(bad)
    claims, bad = _claims(run)
    if claims is None:
        raise LogError(bad)
    hits = [d for d in results if d["id"] == defect]
    mine = [d for d in claims["defects"] if d["id"] == defect]
    if len(hits) != 1 or len(mine) != 1:
        raise LogError(f"{defect!r} does not name exactly one defect of this run")
    if hits[0]["verdict"] != "proven":
        raise LogError(f"{defect} is {hits[0]['verdict']}, only a proven defect can be accepted")
    cause = hits[0]["root_cause"]
    if not pv.SLUG.fullmatch(cause or ""):          # a row without one would make the whole log unreadable
        raise LogError(f"{defect}: results.json gives no root cause slug for it")
    at = pv.split_at(mine[0]["at"])
    if not at:
        raise LogError(f"{defect}: claims.json gives no `file:line` for it")
    return cause, f"{PurePosixPath(at[0]).as_posix()}:{at[1]}"


def accept(run, defect, pr_url=None, new_cause=False, today=None):
    run = Path(run).resolve()
    with locked() as (rows, append):
        logged = _runs(rows).get(str(run))
        # a run left out of the completed count (one claim's case missing) can still hold a proven defect:
        # _proven_claim checks that defect itself
        if logged is None or logged["status"] == "error":
            raise LogError("this run has no `add` row with a good agent start: run `add` first")
        if logged["kind"] != "real" or _meta(run)["kind"] != "real":
            raise LogError("an eval run cannot have an accepted defect")
        if logged["results_sha256"] != _results_sha(run):
            raise LogError("results.json changed since `add`: run `add` again")
        cause, at = _proven_claim(run, defect)
        ids, accepted = _accepts(rows, _runs(rows))
        mine = [r for repo, r in accepted if repo == ids[logged["repo_key"]]]
        if any(r["root_cause"] == cause for r in mine):
            raise LogError(f"root cause {cause!r} is already accepted for this repo")
        file = at.rpartition(":")[0]
        # any letter case: SRC/a.py is src/a.py on this disk, and on another one --new-cause costs little
        if not new_cause and any(r["at"].rpartition(":")[0].casefold() == file.casefold() for r in mine):
            raise LogError(f"a defect in {file} is already accepted: pass --new-cause if the cause differs")
        row = {"row": "accept", "date": (today or date.today()).isoformat(), "run": str(run),
               "repo_key": logged["repo_key"], "defect": defect, "root_cause": cause, "at": at,
               "pr": pr_url, "new_cause": new_cause}
        append(row)
    return row


def report(since=None, today=None):
    today = today or date.today()
    rows = areas.read_log()
    first = {}
    for r in rows:
        if r["row"] == "add":
            first.setdefault(r["run"], r["date"])
    ever_real = {r["run"] for r in rows if r["row"] == "add" and r["kind"] == "real"}      # for the late list
    rows = [r for r in rows if since is None or first.get(r["run"], "") >= since.isoformat()]
    inside = [r for r in rows if r["date"] <= DEADLINE.isoformat()]
    state = _runs(inside)
    runs = [r for r in state.values() if r["kind"] == "real"]
    ids, rows_accepted = _accepts(inside, state)
    accepted = {(repo, r["root_cause"]) for repo, r in rows_accepted}
    repos = {ids[r["repo_key"]] for r in runs if r["completed"]}
    unpriced = [r["run"] for r in runs if r["usd"] is None]
    total = round(sum(r["usd"] or 0 for r in runs), 6)
    each = total / len(accepted) if accepted else None
    met = (len(repos) >= MIN_REPOS and len(accepted) >= MIN_CAUSES and each is not None
           and each <= MAX_COST + 1e-9 and not unpriced)
    verdict = "keep" if met else "not enough runs" if today <= DEADLINE and len(repos) < MIN_REPOS else "remove"
    return {"verdict": verdict, "today": today.isoformat(), "since": since and since.isoformat(),
            "runs": len(runs), "completed_repos": len(repos), "accepted_root_causes": len(accepted),
            "usd": total, "usd_per_cause": each, "unpriced": unpriced,
            "minutes": round(sum(r["minutes"] or 0 for r in runs), 2),
            "proven": sum(r["counts"]["proven"] or 0 for r in runs),
            "could_not_test": sum(r["counts"]["could_not_test"] or 0 for r in runs),
            "error": sum(r["status"] == "error" for r in runs),
            "not_run": sum(r["status"] == "not_run" for r in runs),
            "after_deadline": [r for r in rows if r["date"] > DEADLINE.isoformat() and r["run"] in ever_real]}


def _run_line(r):
    usd = "no price" if r["usd"] is None else f"${r['usd']:.2f}"
    n = r["counts"]["proven"]
    return (f"{r['date']}  {r['area']}  {r['status']}  {r['minutes']} min  {usd}  "
            f"proven {'null' if n is None else n}  model {r['model']}  {r['run']}")


def format_report(r):
    each = "n/a (nothing accepted)" if r["usd_per_cause"] is None else f"${r['usd_per_cause']:.2f}"
    lines = [f"verdict: {r['verdict']}",
             f"bar: {MIN_REPOS} repos with a completed run, {MIN_CAUSES} accepted root causes, at most "
             f"${MAX_COST:.2f} each, by {DEADLINE}; today {r['today']}"
             + (f"; runs added since {r['since']}" if r["since"] else ""),
             f"real runs: {r['runs']} (error {r['error']}, not_run {r['not_run']}), {r['minutes']} min",
             f"repos with a completed run: {r['completed_repos']}",
             f"accepted root causes: {r['accepted_root_causes']}",
             f"list price: ${r['usd']:.2f}; for each accepted root cause: {each}",
             f"proven defects: {r['proven']}; could not test: {r['could_not_test']}"]
    lines += [f"no price (blocks keep): {u}" for u in r["unpriced"]]
    if r["after_deadline"]:
        lines.append(f"after {DEADLINE}, not counted:")
        lines += ["  " + (_run_line(x) if x["row"] == "add" else f"{x['date']}  accepted {x['root_cause']}  {x['run']}")
                  for x in r["after_deadline"]]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("add").add_argument("run_dir")
    c = sub.add_parser("accept")
    c.add_argument("run_dir")
    c.add_argument("defect")
    c.add_argument("--pr")
    c.add_argument("--new-cause", action="store_true")
    r = sub.add_parser("report")
    r.add_argument("--since", type=date.fromisoformat)
    r.add_argument("--today", type=date.fromisoformat)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "add":
            row, new = add(a.run_dir)
            print(_run_line(row) if new else f"unchanged, nothing appended: {row['run']}")
            for k in ("reason", "usd_reason"):
                if row.get(k):
                    print(f"{k}: {row[k]}")
        elif a.cmd == "accept":
            row = accept(a.run_dir, a.defect, a.pr, a.new_cause)
            print(f"accepted {row['defect']}: {row['root_cause']} at {row['at']}")
        else:
            print(format_report(report(a.since, a.today)))
    except (ValueError, sb.SandboxError) as e:        # every named error here is a ValueError
        print(f"correctness_log: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
