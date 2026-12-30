"""Link displayed questions, answers and resumptions. Journal entries never authorize work."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

import auto_policy_state as aps
import run_state_io as rsi
import safe_json as sj

KINDS = ("scope", "permission", "safety", "checkpoint", "plan_ceiling", "other")
PICKS = ("1", "2", "3")
STOPS = ("halt_set", "auto_halt", "checkpoint_reached", "plan_land_awaits_review", "plan_finish_parked")
ACTIONS = ("dispatch_started", "checkpoint_approved", "verify_started", "plan_landed", "plan_finish")


def _read(plan):
    rows, skipped = sj.load_rows((Path(plan) / "run.ndjson").read_bytes())
    if skipped:
        raise ValueError(f"{skipped} unreadable journal rows")
    return rows


def _matches(row, sessions):
    ids = sj.get_list(row, "session_ids", [])
    return bool(set(sessions).intersection(ids)) if sessions else not ids


def _latest(rows, sid):
    for i in reversed(range(len(rows))):
        row = rows[i]
        if not _matches(row, [sid] if sid else []):
            continue
        if row.get("event") in ACTIONS:
            break
        if row.get("event") in STOPS:
            return {"index": i, "event": row["event"], "ts": row["ts"]}
    raise ValueError("No current stop for this session or plan")


def request(plan, sessions, kind, recommended):
    """One displayed card can cover several sessions. Retrying the write is idempotent."""
    if kind not in KINDS or recommended not in (*PICKS, "none"):
        raise ValueError("Unknown decision kind or recommendation")
    ids = sorted(set(sessions))
    (Path(plan) / "run.ndjson").stat()
    with aps.state_lock(plan, ".owner_wait"):
        rows = _read(plan)
        stops = [_latest(rows, sid) for sid in ids or [None]]
        key = json.dumps([str(Path(plan).resolve()), ids, stops]).encode()
        ref = hashlib.sha256(key).hexdigest()[:24]
        prior = next((r for r in reversed(rows) if r.get("request_id") == ref), None)
        if prior is None:
            rsi.log_event(plan, "owner_request", session_ids=ids, request_id=ref, stops=stops,
                          kind=kind, recommended=recommended)
        elif prior.get("event") == "owner_reply":
            raise ValueError("This question was already answered")
        elif (kind, recommended) != (prior.get("kind"), prior.get("recommended")):
            raise ValueError("A different recommendation is already on record")
        return ref


def reply(plan, ref, choice):
    """Do not infer answers from elapsed time, automatic decisions or cleared halts."""
    (Path(plan) / "run.ndjson").stat()
    with aps.state_lock(plan, ".owner_wait"):
        rows = _read(plan)
        matches = [r for r in rows if r.get("request_id") == ref]
        if len(matches) != 1 or matches[0].get("event") != "owner_request" or choice not in (*PICKS, "other"):
            raise ValueError("Unknown request, duplicate reply or invalid choice")
        ids = matches[0]["session_ids"]
        if matches[0]["stops"] != [_latest(rows, sid) for sid in ids or [None]]:
            raise ValueError("The request no longer matches the current stop")
        rsi.log_event(plan, "owner_reply", session_ids=ids, request_id=ref, choice=choice)


def _answers(rows):
    requests, replies, resumed, waiting = {}, {}, [], {}
    for row in rows:
        event, ref = row.get("event"), row.get("request_id")
        if event == "owner_request":
            requests[ref] = row
        elif event == "owner_reply" and ref in requests:
            replies[ref] = row
            waiting[ref] = requests[ref]["session_ids"]
        elif event in ACTIONS or event in STOPS:
            for key, ids in list(waiting.items()):
                if _matches(row, ids):
                    if event in ACTIONS:
                        resumed.append({"request_id": key, "action": event, "sessions": row["session_ids"]})
                    del waiting[key]
    comparable = [k for k in replies if requests[k]["recommended"] in PICKS]
    waits = [(sj.parse_iso_aware(r["ts"]) - sj.parse_iso_aware(requests[k]["ts"])).total_seconds()
             for k, r in replies.items()]
    return dict(requests=len(requests), replies=len(replies), pending=len(requests) - len(replies),
                comparable=len(comparable), agreed=sum(requests[k]["recommended"] == replies[k]["choice"] for k in comparable),
                wait_minutes=round(sum(waits) / 60, 2) if waits else None, resumed=resumed)


def _outcomes(rows):
    done = set()
    reopened = 0
    complete = False
    for row in rows:
        event = row.get("event")
        ids = sj.get_list(row, "session_ids", [])
        if event == "verify_passed" and row.get("then") == "DONE":
            done.update(ids)
        elif event == "dispatch_started":
            reopened += len(done.intersection(ids))
            done.difference_update(ids)
            complete = False
        elif event == "plan_finish" and row.get("mode") == "apply":
            complete = row.get("action") in ("finished", "finish-superseded")
    gates = [r for r in rows if r.get("event") == "gate_run"]
    costs = [v for r in rows if r.get("event") == "gate_completed" for v in sj.get_list(r, "attempt_usd", [])]
    known = [v for v in costs if type(v) in (float, int)]
    return dict(complete=complete, reopened=reopened,
                gate_seconds=round(sum(g["seconds"] for g in gates), 2) if gates else None,
                failed_checks=sum(g.get("outcome") in ("fail", "failed") for g in gates) if gates else None,
                indeterminate_checks=sum(g.get("outcome") == "indeterminate" for g in gates) if gates else None,
                recorded_usd=round(sum(known), 4) if known else None, unknown_costs=len(costs) - len(known),
                accepted_findings=sum(len(sj.get_list(r, "findings", [])) for r in rows if r.get("event") == "auto_accept_open"),
                accept_undos=sum(r.get("event") == "auto_accept_open_undone" for r in rows))


def _workspace():
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    from plan_board.discover import discover_workspace  # noqa: PLC0415

    _, groups, diagnostics = discover_workspace()
    return groups, diagnostics


def _journals(errors):
    """Copies can lag. Never combine two different histories or count both."""
    groups, diagnostics = _workspace()
    errors.extend({"error": d} for d in diagnostics)
    for group in groups:
        copies = {}
        for copy in group.copies:
            path = Path(copy.plan_dir) / "run.ndjson"
            try:
                copies[path.parent] = path.read_bytes()
            except FileNotFoundError:
                continue
            except OSError as err:
                errors.append({"plan": str(path.parent), "error": type(err).__name__})
        if not copies:
            continue
        latest = max(copies, key=lambda p: len(copies[p]))
        if all(copies[latest].startswith(data) for data in copies.values()):
            yield latest
        else:
            errors.append({"plan": str(latest), "error": "divergent journals"})


def report(plans):
    """First 20 plan journals from the first instrumented auto dispatch or question."""
    runs, errors = [], []
    untracked = 0
    for plan in dict.fromkeys(Path(p).resolve() for p in (plans if plans is not None else _journals(errors))):
        try:
            rows = _read(plan)
            start = next((i for i, r in enumerate(rows) if r.get("auto_mode") and
                          (r.get("owner_tracking") == 1 or r.get("event") == "owner_request")), None)
            if start is None:
                untracked += 1
                continue
            cohort = rows[start:]
            if not sj.parse_iso_aware(cohort[0]["ts"]):
                raise ValueError("Invalid start time")
            runs.append({"plan": str(plan), "started": cohort[0]["ts"], **_answers(cohort), **_outcomes(cohort)})
        except (OSError, KeyError, TypeError, ValueError) as err:
            errors.append({"plan": str(plan), "error": type(err).__name__})
    runs.sort(key=lambda r: sj.parse_iso_aware(r["started"]))
    return {"runs": runs[:20], "incomplete": sum(not r["complete"] for r in runs[:20]),
            "errors": errors, "untracked": untracked, "at_cap": max(0, len(runs) - 20)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    ask = subs.add_parser("request")
    ask.add_argument("plan", type=Path)
    ask.add_argument("--sessions", nargs="+", default=[], help="Sessions covered by one question. Omit for a plan-wide stop.")
    ask.add_argument("--kind", choices=KINDS, required=True, help="Reason the next step requires an owner decision.")
    ask.add_argument("--recommended", choices=(*PICKS, "none"), required=True,
                     help="Option shown as recommended. Use none when no option was recommended.")
    answer = subs.add_parser("reply")
    answer.add_argument("plan", type=Path)
    answer.add_argument("request_id")
    answer.add_argument("choice", choices=(*PICKS, "other"))
    subs.add_parser("report").add_argument("plans", type=Path, nargs="*")
    args = parser.parse_args(argv)
    try:
        if args.action == "request":
            print(request(args.plan, args.sessions, args.kind, args.recommended))
        elif args.action == "reply":
            reply(args.plan, args.request_id, args.choice)
        else:
            print(json.dumps(report(args.plans or None), indent=2))
    except (OSError, ValueError) as err:
        parser.error(str(err))


if __name__ == "__main__":
    main()
