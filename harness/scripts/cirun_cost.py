"""The AWS cost of the month and the limit for session test runs (contract section 12).

The saved answer of AWS Cost Explorer is about one day late, so the month so far is that answer plus an estimate: the runs that
this Mac started since then, each at the median price of a run in its repository. `cirun status --refresh` is the only place
that asks AWS ($0.01 a question, at most once in 20 hours). This is a stop for session runs, not a hard limit for the bill:
merge runs and CI go on.
"""
import argparse
import calendar
import fcntl
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import timedelta

import cirun_lib as L

LIMIT = 300.0  # dollars a month. Only the owner raises it: git config --global cirun.costLimit
ASK_EVERY = timedelta(hours=20)
STALE = timedelta(days=3)
RESERVED = timedelta(minutes=30)
# Median dollars of one cirun run by "owner/repo" (lower case), from the "Estimated cost" lines of your RunsOn job logs.
# shortcut: a fixed table; measure it again when the runner size or the shard count of a repository changes.
PRICES: dict[str, float] = {}
PRICE = 0.05  # a repository that is not in the table


def _dir():
    d = L.state_dir() / "cirun_cost"
    d.mkdir(parents=True, exist_ok=True)
    return d


@contextmanager
def file_lock(path):
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


@contextmanager
def best_effort(what):
    """Bookkeeping: a fault is said and never changes a verdict or fails a test run."""
    try:
        yield
    except Exception as e:  # noqa: BLE001 -- any fault, so that none can turn a refusal into a run or a run into a crash
        print(f"cirun: warning: {what}: {type(e).__name__}: {e}", file=sys.stderr)


def _money(v):
    return type(v) in (int, float) and 0 <= v < 1e12  # also refuses NaN and Infinity, which json accepts


def _time(v):
    try:
        return bool(L.parse_iso(v))
    except (ValueError, TypeError):
        return False


def _clean(raw):
    """The one place that reads the saved state: a record that is not what this module writes is dropped."""
    raw = raw if isinstance(raw, dict) else {}
    starts, warned, a = raw.get("starts"), raw.get("warned"), raw.get("answer")
    s = {"starts": {i: r for i, r in (starts if isinstance(starts, dict) else {}).items()
                    if isinstance(r, dict) and isinstance(r.get("repo"), str) and _time(r.get("at"))
                    and type(r.get("started")) is bool},
         "warned": warned if isinstance(warned, dict) else {}}
    if _time(raw.get("tried")):
        s["tried"] = raw["tried"]
    if (isinstance(a, dict) and _time(a.get("asked")) and isinstance(a.get("month"), str) and _money(a.get("total"))
            and isinstance(a.get("causes"), list)
            and all(isinstance(c, list) and len(c) == 2 and isinstance(c[0], str) and _money(c[1]) for c in a["causes"])):
        s["answer"] = a
    return s


@contextmanager
def state_lock():
    """The saved state, read and written under one lock: {tried, answer: {asked, month, total, causes}, starts: {id: {repo, at, started}}}."""
    p = _dir() / "state.json"
    with file_lock(str(p) + ".lock"):
        try:
            s = json.loads(p.read_text())
        except FileNotFoundError:
            s = {}
        except (ValueError, RecursionError) as e:
            print(f"cirun: warning: the cost state is damaged and starts again: {e}", file=sys.stderr)
            s = {}
        s = _clean(s)
        yield s
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(s))
        os.replace(tmp, p)


def limit():
    v = L.run(["git", "config", "--global", "--get", "cirun.costLimit"]).stdout.strip()
    try:
        return float(v) if float(v) > 0 else LIMIT
    except ValueError:
        return LIMIT


def _fresh(answer):
    return bool(answer) and L.now() - L.parse_iso(answer["asked"]) <= STALE


def month_so_far(s, without=None):
    """(saved dollars, estimated dollars of the runs since then) for this month."""
    now = L.now()
    month, answer = f"{now:%Y-%m}", s.get("answer")
    saved = answer["total"] if answer and answer["month"] == month else 0.0
    runs = sum(PRICES.get(r["repo"].lower(), PRICE) for i, r in s["starts"].items()
               if i != without and r["at"][:7] == month and (r["started"] or now - L.parse_iso(r["at"]) <= RESERVED))
    return saved, runs


def month_total(s, without=None):
    """The one number that is compared and printed, free of float noise (299.99999999999994 is $300)."""
    return round(sum(month_so_far(s, without)), 6)


def _warn(kind, text):
    """Print `text` once a day; when that cannot be recorded, print it anyway."""
    day = f"{L.now():%Y-%m-%d}"
    with best_effort("cost warning not recorded"), state_lock() as s:
        if s["warned"].get(kind) == day:
            return
        s["warned"][kind] = day
    print(f"cirun: warning: {text}", file=sys.stderr)


def hold(st):
    """Before a run can cancel an older one or push: reserve its price, then stop it when the month is at the limit.
    The verdict is kept when the write after it fails; with no readable state there is no verdict and the run goes."""
    cap = total = None
    with best_effort("cost limit not checked or not recorded"):
        cap = limit()
        with state_lock() as s:  # the reservation is written before the sum is read, so starts at the same moment see each other
            s["starts"][st.attempt] = {"repo": st.slug, "at": L.iso(L.now()), "started": False}
            total, fresh = month_total(s, without=st.attempt), _fresh(s.get("answer"))
            stop = fresh and total >= cap and os.environ.get("CIRUN_RUN_KIND") != "land"
            if stop:
                del s["starts"][st.attempt]
    if total is None:
        return
    if not fresh:
        _warn("no-data", "no AWS cost answer of the last 3 days, so no cost stop: run `cirun status --refresh`")
    elif total >= round(0.8 * cap, 6):
        _warn("near", f"AWS cost of the month is about ${total:.0f} of the ${cap:.0f} limit")
    if stop:
        raise L.Fail(75, "cost_limit", f"AWS limit reached (about ${total:.0f} of ${cap:.0f}): run the tests on this Mac")


def hold_on_aws(st):
    """hold(), but not for a repository whose jobs run on another machine: that costs nothing on AWS."""
    if L.on_aws(L.run(["git", "show", f"{st.sha}:.github/workflows/{st.workflow}"], cwd=st.top).stdout):
        hold(st)


def started(st):
    """GitHub accepted the run."""
    with best_effort("cost state not updated"), state_lock() as s:
        if st.attempt in s["starts"]:
            s["starts"][st.attempt]["started"] = True


def settle(st):
    """The end of an attempt: a reservation with no run is removed."""
    if st.run_id:
        started(st)
        return
    with best_effort("cost state not updated"), state_lock() as s:
        if not s["starts"].get(st.attempt, {"started": True})["started"]:
            del s["starts"][st.attempt]


def ask(now):
    """Month to date from Cost Explorer: (total, the three largest [repository workflow, dollars]). One question."""
    cmd = ["aws", "ce", "get-cost-and-usage", "--output", "json", "--granularity", "MONTHLY", "--metrics", "UnblendedCost",
           "--time-period", f"Start={now:%Y-%m}-01,End={now + timedelta(days=1):%Y-%m-%d}",
           "--filter", '{"Tags":{"Key":"stack","Values":["runs-on"]}}',
           "--group-by", "Type=TAG,Key=runs-on-repo-full-name", "Type=TAG,Key=runs-on-workflow-name"]
    cp = subprocess.run(cmd, env={**L.clean_env(), "AWS_PAGER": ""}, capture_output=True, text=True, timeout=8, check=True)  # timeout-ok: under the gate's 10 s; refresh() catches it
    rows = {}
    for period in json.loads(cp.stdout)["ResultsByTime"]:
        for g in period["Groups"]:
            name = " ".join(v for k in g["Keys"] if (v := k.split("$", 1)[-1])) or "(no repository tag)"
            rows[name] = rows.get(name, 0.0) + float(g["Metrics"]["UnblendedCost"]["Amount"])
    return sum(rows.values()), sorted(rows.items(), key=lambda r: -r[1])[:3]


def refresh():
    now = L.now()
    with state_lock() as s:  # claim the question under the lock: several plans call this at once
        if s.get("tried") and now - L.parse_iso(s["tried"]) < ASK_EVERY:
            return
        s["tried"] = L.iso(now)
    try:
        total, causes = ask(now)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
        print(f"cirun: AWS cost not read, the old answer stays: {type(e).__name__}", file=sys.stderr)
        return
    if not total > 0 or not _money(total):  # the cost tag can be off
        print("cirun: AWS cost is $0, which counts as no data; the old answer stays", file=sys.stderr)
        return
    with state_lock() as s:
        s["answer"] = {"asked": L.iso(now), "month": f"{now:%Y-%m}", "total": total, "causes": causes}
        # Cost Explorer is about a day late: the answer covers the days before yesterday, so yesterday counts twice at most
        covered = f"{now - timedelta(days=1):%Y-%m-%d}"
        s["starts"] = {i: r for i, r in s["starts"].items() if r["at"][:10] >= covered}


def report():
    with state_lock() as s:
        saved, runs = month_so_far(s)
        answer = s.get("answer")
        total = month_total(s)
    now, cap = L.now(), limit()
    days = calendar.monthrange(now.year, now.month)[1]
    forecast = total / max(1.0, now.day - 1 + now.hour / 24) * days
    lines = [f"AWS cost of {now:%Y-%m}: about ${total:.2f} of the ${cap:.0f} limit"]
    if answer and answer["month"] == f"{now:%Y-%m}":
        lines.append(f"  ${saved:.2f} from AWS (asked {answer['asked']}) + ${runs:.2f} estimated for runs since then")
    else:
        lines.append(f"  no AWS answer for this month; ${runs:.2f} is an estimate for the runs of this Mac")
    lines.append(f"forecast for the month: ${forecast:.0f} (straight line)")
    if answer:
        lines += [f"largest causes in {answer['month']}:", *(f"  ${v:.2f} {n}" for n, v in answer["causes"])]
    if not _fresh(answer):
        lines.append("no AWS answer of the last 3 days: session runs are not stopped")
    elif total >= cap:
        lines.append("limit reached: session runs stay on the Mac, merge runs and CI go on")
    elif total >= round(0.8 * cap, 6):
        lines.append("warning: over 80% of the limit")
    return "\n".join(lines)


def main(argv):
    p = argparse.ArgumentParser(prog="cirun status", description="The AWS cost of the month and the limit for session test runs.")
    p.add_argument("--refresh", action="store_true", help="ask AWS Cost Explorer, at most once in 20 hours")
    a = p.parse_args(argv)
    if a.refresh:
        refresh()
    print(report())
    return 0
