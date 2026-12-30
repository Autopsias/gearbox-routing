#!/usr/bin/env python3
"""Where CI time goes in GitHub Actions: who waits, on which job, on which machine, at what cost. Read-only.

    ci_time.py --fleet OWNER          # one line per repository, longest pull request wait first
    ci_time.py OWNER/REPO [...]       # jobs, steps and waste of each repository
    ci_time.py --days 14 OWNER/REPO   # another window (default 30)
    ci_time.py --failures OWNER/REPO [...]      # tests that failed on 2 or more branches: likely by chance
    ci_time.py --wait OWNER/REPO RUN [RUN...]   # wait for runs, 25 minutes at most; exit 1 red, 2 no verdict

Exact: run counts, pull request wait, repeated main runs. Estimated: runner minutes and dollars, scaled from the
newest SAMPLE green runs of each workflow by run count. A repository that could not be read is printed as FAILED, exit 1.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

SAMPLE = 12
WAIT_S = 1500
UNEVEN_MIN = 2.0
# USD per billed minute. RunsOn: fitted 2026-12-25 to the cost table at the end of 322 of our own job logs, a
# random sample over 30 days (spot, eu-west-1); 16 and 32 CPUs are not measured, only scaled from 8. The 8-CPU price moves by a third with the spot
# market. The list price on runs-on.com is for the cheapest US zone and was 2 to 3 times too low for us.
# GitHub: docs.github.com/en/billing/reference/actions-runner-pricing, read.
RUNSON_USD = {2: 0.0019, 4: 0.0024, 8: 0.0043, 16: 0.0086, 32: 0.017}
RUNSON_BOOT_MIN = 0.8  # AWS also bills the start and the shutdown of each machine
GITHUB_USD = {"ubuntu": 0.006, "windows": 0.010, "macos": 0.062}


class Failed(Exception):
    pass


def gh(*args: str) -> str:
    cp = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120)
    if cp.returncode:
        raise Failed(f"gh {' '.join(args)[:90]}: {cp.stderr.strip()[:160]}")
    return cp.stdout


def clean(name: str, width: int) -> str:
    """A workflow, job or step name on one short line: an agent reads this output, and a pull request can choose the name."""
    return "".join(ch if ch.isprintable() else " " for ch in name)[:width]


def ts(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def minutes(start: str, end: str) -> float:
    return max(0.0, (ts(end) - ts(start)).total_seconds() / 60)


def pct(values: list[float], share: float) -> float:
    """The value at `share` of the sorted list (0.5 = median); 0.0 for an empty list."""
    return sorted(values)[min(len(values) - 1, int(share * len(values)))] if values else 0.0


def machine(labels: list[str], runner: str) -> tuple[str, float]:
    """(kind, USD per minute) of the machine that ran one job."""
    text = " ".join(labels)
    if "runs-on=" in text:
        cpu = re.search(r"cpu=(\d+)", text)
        return "runson", RUNSON_USD.get(int(cpu.group(1)) if cpu else 8, RUNSON_USD[8])
    if (runner or "").startswith("GitHub Actions"):
        return "github", next((usd for name, usd in GITHUB_USD.items() if name in text), GITHUB_USD["ubuntu"])
    return "mac", 0.0


def pr_waits(runs: list[dict]) -> list[float]:
    """Minutes from the first start to the last end of all checks, one value per pull request commit."""
    heads: dict[str, list[dict]] = collections.defaultdict(list)
    for r in runs:
        if r["event"] == "pull_request" and r["conclusion"] in ("success", "failure"):
            heads[r["head_sha"]].append(r)
    # A run that somebody re-ran hours later is not a wait of hours: cap one value at 2 hours.
    return [min(120.0, minutes(min(r["run_started_at"] for r in v), max(r["updated_at"] for r in v)))
            for v in heads.values()]


def repeated(runs: list[dict], merged: dict[str, str], before: dict[str, str]) -> list[dict]:
    """Main runs that did the full work again on a tree that a green pull request run had already tested.

    merged: merge commit -> pull request head. before: commit -> date of its first parent ("" when unknown).
    The trees are equal when main had not moved after the pull request run was created. A main run that took
    under half of the workflow's pull request median already skips the work (example-project does), so it is no waste.
    """
    green: dict[tuple[str, str], list[dict]] = collections.defaultdict(list)
    for r in runs:
        if r["event"] == "pull_request" and r["conclusion"] == "success":
            green[(r["name"], r["head_sha"])].append(r)
    usual = {name: pct([minutes(r["run_started_at"], r["updated_at"]) for (n, _), v in green.items()
                        if n == name for r in v], 0.5) for name, _ in green}
    out = []
    for r in runs:
        tested = green.get((r["name"], merged.get(r["head_sha"], "")))
        main_moved = before.get(r["head_sha"], "")
        if r["event"] != "push" or not tested or not main_moved:
            continue
        full = minutes(r["run_started_at"], r["updated_at"]) >= usual[r["name"]] / 2
        if full and max(ts(t["created_at"]) for t in tested) >= ts(main_moved):
            out.append(r)
    return out


def same_repo(run: dict) -> bool:
    return (run.get("head_repository") or {}).get("full_name") == run["repository"]["full_name"]


def list_runs(repo: str, days: int) -> list[dict]:
    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=days)

    def pages(span: str) -> tuple[int, list[dict]]:
        got: list[dict] = []
        for page in range(1, 11):  # GitHub returns at most 1000 runs for one query
            d = json.loads(gh("api", f"repos/{repo}/actions/runs?per_page=100&page={page}&created={span}"))
            got += d["workflow_runs"]
            if len(d["workflow_runs"]) < 100 or (page == 1 and d["total_count"] > 1000 and ".." in span):
                break
        return d["total_count"], got

    total, runs = pages(f"{first}..{today}")
    if total > 1000:
        with ThreadPoolExecutor(6) as pool:
            parts = list(pool.map(pages, [str(first + timedelta(days=i)) for i in range(days + 1)]))
        if any(n > 1000 for n, _ in parts):
            raise Failed(f"{repo}: over 1000 runs in one day, the count would be wrong")
        runs = [r for _, part in parts for r in part]
    # dynamic = Dependabot and Pages, not our workflows. A run from a fork is a stranger's text and not our wait.
    runs = [r for r in runs if r["event"] != "dynamic" and same_repo(r)]
    return sorted(runs, key=lambda r: r["created_at"], reverse=True)


def sample_jobs(repo: str, runs: list[dict]) -> dict[tuple[str, str], list[list[dict]]]:
    pick: dict[tuple[str, str], list[int]] = collections.defaultdict(list)
    for r in runs:
        if r["conclusion"] == "success" and len(pick[(r["name"], r["event"])]) < SAMPLE:
            pick[(r["name"], r["event"])].append(r["id"])
    flat = [(key, rid) for key, ids in pick.items() for rid in ids]
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda x: json.loads(gh("api", f"repos/{repo}/actions/runs/{x[1]}/jobs?per_page=100"))["jobs"], flat))
    out: dict[tuple[str, str], list[list[dict]]] = collections.defaultdict(list)
    for (key, _), jobs in zip(flat, got):
        out[key].append([j for j in jobs if j["started_at"] and j["completed_at"] and j["conclusion"] != "skipped"])
    return out


def runner_minutes(runs: list[dict], jobs: dict[tuple[str, str], list[list[dict]]], public: bool) -> tuple[dict, float]:
    """({kind: minutes}, USD) of all finished runs, as if each had the jobs of the newest green ones.

    So after a change of a workflow this is what it costs from now on, not what the period did cost. A scale by run time
    made the split of verify look 2.5 times too dear: the old long runs got the new number of machines.
    """
    finished = collections.Counter((r["name"], r["event"]) for r in runs if r["conclusion"] in ("success", "failure"))
    mins: dict[str, float] = collections.defaultdict(float)
    usd = 0.0
    for key, per_run in jobs.items():
        scale = finished[key] / (len(per_run) or 1)
        for j in (j for js in per_run for j in js):
            kind, rate = machine(j["labels"], j["runner_name"] or "")
            m = minutes(j["started_at"], j["completed_at"])
            m = (math.ceil(m) if kind == "github" else m) * scale  # GitHub bills each job in full minutes
            mins[kind] += m
            if kind == "runson":
                m += RUNSON_BOOT_MIN * scale
            usd += 0 if public and kind == "github" else m * rate  # GitHub's standard runners are free on public repos
    return mins, usd


def measure(repo: str, days: int) -> dict:
    runs = list_runs(repo, days)
    res: dict = {"repo": repo, "runs": runs, "waits": pr_waits(runs), "jobs": sample_jobs(repo, runs) if runs else {}}
    public = gh("api", f"repos/{repo}", "--jq", ".visibility").strip() == "public"
    mins, usd = runner_minutes(runs, res["jobs"], public)
    res.update(mins=mins, usd=usd, waste=[], public=public)
    if any(r["event"] == "push" for r in runs):
        prs = json.loads(gh("pr", "list", "-R", repo, "--state", "merged", "-L", "1000", "--json", "headRefOid,mergeCommit"))
        merged = {p["mergeCommit"]["oid"]: p["headRefOid"] for p in prs if p["mergeCommit"]}
        since = (datetime.now(timezone.utc) - timedelta(days=days + 3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines = gh("api", "--paginate", f"repos/{repo}/commits?per_page=100&since={since}", "--jq",
                   ".[]|[.sha,(.parents[0].sha // \"\"),.commit.committer.date]|@tsv")
        rows = [line.split("\t") for line in lines.split("\n") if line]
        date = {sha: when for sha, _, when in rows}
        res["waste"] = repeated(runs, merged, {sha: date.get(par, "") for sha, par, _ in rows})
    return res


def uneven(sampled: list[list[dict]]) -> list[str]:
    """One warning for each job in numbered parts whose slowest part is UNEVEN_MIN or more above the average.

    2026-12-29: example-project's slowest of four parts took 11.4 min, the average was 6.8, and this report did not say it.
    """
    gaps: dict[str, list[tuple[float, float]]] = collections.defaultdict(list)
    for jobs in sampled:
        parts: dict[str, list[float]] = collections.defaultdict(list)
        for j in jobs:
            if m := re.fullmatch(r"(.+) \(\d+\)", j["name"]):
                parts[m[1]].append(minutes(j["started_at"], j["completed_at"]))
        for name, took in parts.items():
            if len(took) > 1:
                gaps[name].append((max(took), sum(took) / len(took)))
    out = []
    for name, runs in sorted(gaps.items()):
        gap = pct([top - mean for top, mean in runs], .5)
        if gap >= UNEVEN_MIN:
            out.append(f"UNEQUAL PARTS {clean(name, 60)}: slowest {pct([r[0] for r in runs], .5):.1f} min, average "
                       f"{pct([r[1] for r in runs], .5):.1f} min; equal parts could save up to {gap:.1f} min a run. "
                       "Read what decides the division; the slowest single test file is the lower limit.")
    return out


def timeline(jobs: list[dict]) -> str:
    """One run as `job start-end` in minutes after the first job was created, in order of start."""
    zero = min(j["created_at"] for j in jobs)
    return " | ".join(f"{clean(j['name'], 28)} {minutes(zero, j['started_at']):.1f}-{minutes(zero, j['completed_at']):.1f}"
                      for j in sorted(jobs, key=lambda j: j["started_at"]))


def failed_tests(log: str) -> set[str]:
    """Names of the failed pytest tests in one job log: the summary line, or the header line of `-q -rs` runs."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", log)
    found = re.findall(r"(?:FAILED|ERROR) \S+::([^\s\[]+)|\s_{3,} (?:\w+\.)*(test[^\s\[]+)[^\n]* _{3,}", text)
    return {clean(a.split("::")[-1] or b, 120) for a, b in found}


def failures(repo: str, days: int) -> None:
    """Print each test that failed on 2 or more branches, most branches first."""
    red = [r for r in list_runs(repo, days) if r["conclusion"] == "failure"]  # list_runs drops runs from forks

    def one(run: dict) -> tuple[str, set[str]]:
        names: set[str] = set()
        for j in json.loads(gh("api", f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100"))["jobs"]:
            if j["conclusion"] == "failure":
                try:
                    names |= failed_tests(gh("api", "--allow-escape-sequences", f"repos/{repo}/actions/jobs/{j['id']}/logs"))
                except Failed:  # GitHub deletes old logs, and a job that never started has none
                    unread.append(j["id"])
        return run["head_branch"], names

    unread: list[int] = []
    branches: dict[str, set[str]] = collections.defaultdict(set)
    with ThreadPoolExecutor(8) as pool:
        for branch, names in pool.map(one, red):
            for name in names:
                branches[name].add(branch)
    print(f"\n## {repo} — last {days} days, {len(red)} red runs, {len(unread)} red jobs without a log")
    for name, on in sorted(branches.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(on) > 1:
            print(f"  {len(on):2d} branches{' (main too)' if 'main' in on else ''}  {name}")


def wait(repo: str, runs: list[str], pause: float = 15) -> int:
    """Wait until every run is completed. 0 all green, 1 a red run, 2 no verdict (wrong repository, no network, time)."""
    end, code = time.monotonic() + WAIT_S, 0
    for run in runs:
        silent = 0
        while True:
            try:
                r = json.loads(gh("api", f"repos/{repo}/actions/runs/{run}"))
                silent = 0
            except (Failed, subprocess.TimeoutExpired) as e:
                silent += 1
                if "HTTP 404" in str(e) or silent == 10:
                    print(f"{run}: no answer for this run in {repo}: {e}")
                    return 2
                r = {"status": "unknown"}
            if r["status"] == "completed":
                print(f"{run} attempt {r['run_attempt']}: {r['conclusion']}")
                code = max(code, int(r["conclusion"] != "success"))
                break
            if time.monotonic() > end:
                print(f"{run}: not completed after {WAIT_S // 60} minutes")
                return 2
            time.sleep(pause)
    return code


def print_repo(res: dict, days: int) -> None:
    waits = res["waits"]
    print(f"\n## {res['repo']} — last {days} days, {len(res['runs'])} runs")
    print(f"pull request wait: p50 {pct(waits, .5):.1f} min, p90 {pct(waits, .9):.1f} min, "
          f"{len(waits)} commits, {sum(waits) / 60:.0f} hours in total")
    print("runner minutes (estimate, all finished runs with the jobs of today): " + ", ".join(f"{k} {v:.0f}" for k, v in sorted(res["mins"].items()))
          + f" = about ${res['usd']:.0f}")
    hours = sum(minutes(r["run_started_at"], r["updated_at"]) for r in res["waste"]) / 60
    print(f"main runs that repeated a tested tree: {len(res['waste'])} ({hours:.0f} hours)")
    for (name, event), sampled in sorted(res["jobs"].items()):
        by: dict[str, list[dict]] = collections.defaultdict(list)
        for jobs in sampled:
            for j in jobs:
                by[j["name"]].append(j)
        print(f"\n{clean(name, 60)} / {event}: {sum(1 for r in res['runs'] if (r['name'], r['event']) == (name, event))} runs",
              *uneven(sampled), sep="\n  ")
        if event == "pull_request":
            for jobs in [js for js in sampled if len(js) > 1][:3]:
                print(f"  path: {timeline(jobs)}")
        slowest = sorted(by.items(), key=lambda kv: -pct([minutes(j["started_at"], j["completed_at"]) for j in kv[1]], .5))
        for job, js in slowest[:6]:
            run = pct([minutes(j["started_at"], j["completed_at"]) for j in js], .5)
            queue = pct([minutes(j["created_at"], j["started_at"]) for j in js], .9)
            cpu = re.search(r"cpu=\d+", " ".join(js[0]["labels"]))
            kind = machine(js[0]["labels"], js[0]["runner_name"] or "")[0] + (f" {cpu.group(0)}" if cpu else "")
            print(f"  {run:5.1f} min  {clean(job, 60)}  [{kind}, queue p90 {queue:.1f} min]")
            steps: dict[str, list[float]] = collections.defaultdict(list)
            for j in js:
                for s in j["steps"]:
                    if s["started_at"] and s["completed_at"]:
                        steps[s["name"]].append(minutes(s["started_at"], s["completed_at"]) * 60)
            for sec, step in sorted(((pct(v, .5), n) for n, v in steps.items()), reverse=True)[:3]:
                if sec >= 10:
                    print(f"         {sec:5.0f} s  {clean(step, 80)}")


def print_fleet(done: list[dict], days: int) -> None:
    idle = [r["repo"] for r in done if not r["runs"]]
    print(f"{'wait h':>7} {'p50':>5} {'p90':>5} {'PR commits':>10} {'runner min':>10} {'~USD':>5} {'repeat h':>8}  repository")
    for r in sorted((r for r in done if r["runs"]), key=lambda r: -sum(r["waits"])):
        waste = sum(minutes(x["run_started_at"], x["updated_at"]) for x in r["waste"]) / 60
        print(f"{sum(r['waits']) / 60:7.1f} {pct(r['waits'], .5):5.1f} {pct(r['waits'], .9):5.1f} {len(r['waits']):10d} "
              f"{sum(r['mins'].values()):10.0f} {r['usd']:5.0f} {waste:8.1f}  {r['repo']}")
    print(f"no runs in {days} days: {len(idle)} repositories")
    paid = sorted(((r["mins"].get("github", 0), r["repo"]) for r in done if not r["public"]), reverse=True)
    print("paid GitHub minutes (private repositories): " + (", ".join(f"{repo} {m:.0f}" for m, repo in paid if m) or "none"))


def print_failures(repos: list[str], days: int) -> int:
    code = 0
    for repo in repos:
        try:
            failures(repo, days)
        except (Failed, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            print(f"FAILED {repo}: {e}")
            code = 1
    return code


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repos", nargs="*", metavar="OWNER/REPO")
    ap.add_argument("--fleet", metavar="OWNER", help="every repository of this owner that is not archived")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--failures", action="store_true", help="tests that failed on 2 or more branches")
    ap.add_argument("--wait", action="store_true", help="wait for runs: OWNER/REPO RUN [RUN...]")
    a = ap.parse_args()
    if a.wait:
        if len(a.repos) < 2:
            ap.error("--wait needs OWNER/REPO and at least one run id")
        return wait(a.repos[0], a.repos[1:])
    if bool(a.repos) == bool(a.fleet):
        ap.error("give repositories, or --fleet OWNER")
    repos = a.repos
    try:
        if a.fleet:
            repos = gh("repo", "list", a.fleet, "--no-archived", "-L", "300", "--json", "nameWithOwner", "--jq", ".[].nameWithOwner").split()
    except Failed as e:
        print(f"FAILED {e}")
        return 1
    if a.failures:
        return print_failures(repos, a.days)

    def one(repo: str) -> dict | str:
        try:
            return measure(repo, a.days)
        except (Failed, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            return f"FAILED {repo}: {e}"

    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(one, repos))
    done = [r for r in got if isinstance(r, dict)]
    if a.fleet:
        print_fleet(done, a.days)
    else:
        for r in done:
            print_repo(r, a.days)
    failed = [r for r in got if isinstance(r, str)]
    print("\n".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
