"""Red CI on a fleet repo's default branch .

A pipeline stayed red on main for a week and no fleet page said so. This
collector asks `gh run list` for each configured repo's default branch and raises
ONE act alert per repo whose latest finished run of any workflow failed. An act
alert is a problem card on the fleet pages.

Same COLLECTOR CONTRACT as every module in snapshot.COLLECTORS. It does NOT wait
for --network: the hourly launchd snapshot runs without it, and a check that only
runs by hand is the gap this closes. A repo `gh` cannot read gives an info alert,
never silence, so "unknown" never reads as "green".

The alert text holds only dates that stay fixed while a streak lasts, because
a reader may key an alert on its text.
"""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from collect_alerts import CMD_TIMEOUT_S, _env, alert

RUN_LIMIT = 30
RED = ("failure", "timed_out", "startup_failure")
NOT_FINISHED = ("", None, "cancelled", "skipped", "neutral", "stale", "action_required")


def _run(cmd, cwd):
    try:
        return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                              timeout=CMD_TIMEOUT_S, env=_env())
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(cmd, 1, "", f"{type(e).__name__}: {e}")


def default_branch(path):
    r = _run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], path)
    name = r.stdout.strip().split("/", 1)[-1] if r.returncode == 0 else ""
    return name or "main"


def gh_runs(path, branch):
    """-> (runs newest first, None) or (None, error line)."""
    r = _run(["gh", "run", "list", "--branch", branch, "--limit", str(RUN_LIMIT), "--json",
              "workflowName,conclusion,createdAt,databaseId"], path)
    if r.returncode != 0:
        return None, (r.stderr.strip().splitlines() or ["gh exited %d" % r.returncode])[-1][:200]
    try:
        runs = json.loads(r.stdout or "[]")
    except ValueError:
        return None, "gh printed something that is not JSON"
    return (runs, None) if isinstance(runs, list) else (None, "gh output is not a list")


def red_workflows(runs):
    """-> [(workflow, red_since 'YYYY-MM-DD', last_green date or None, run id)] for every
    workflow whose newest finished run is red. `runs` is newest first, as gh returns them."""
    by_wf = {}
    for run in runs:
        if isinstance(run, dict) and run.get("conclusion") not in NOT_FINISHED:
            by_wf.setdefault(run.get("workflowName") or "?", []).append(run)
    out = []
    for wf, rs in sorted(by_wf.items()):
        if rs[0]["conclusion"] not in RED:
            continue
        streak = []
        for run in rs:
            if run["conclusion"] not in RED:
                break
            streak.append(run)
        green = rs[len(streak)] if len(streak) < len(rs) else None
        out.append((wf, (streak[-1].get("createdAt") or "")[:10],
                    (green.get("createdAt") or "")[:10] if green else None, rs[0].get("databaseId")))
    return out


def repo_alerts(repo):
    name = repo.get("name") or Path(repo.get("path", "")).name
    path = Path(repo.get("path", "")).expanduser()
    if not (path / ".git").exists():
        return []
    branch = default_branch(path)
    runs, error = gh_runs(path, branch)
    if error:
        rec = alert("main-ci", "info", f"{name}: could not read CI on {branch}, so its state is "
                    f"unknown: {error}", f"cd {path} && gh run list --branch {branch}")
        return [{**rec, "repo": name}]
    red = red_workflows(runs)
    if not red:
        return []
    parts = ["%s (red since %s, %s)" % (wf, since, "last green %s" % green if green
                                        else "no green run in the last %d" % RUN_LIMIT)
             for wf, since, green, _ in red]
    fix = "\n".join(f"cd {path} && gh run view {run_id} --log-failed" for _, _, _, run_id in red if run_id)
    rec = alert("main-ci", "act", f"{name}: CI is red on {branch} — " + "; ".join(parts), fix or None)
    return [{**rec, "repo": name}]


def collect(config):
    # One gh call per repo is ~1.5 s of waiting on GitHub; in sequence 7 repos took 10.8 s.
    with ThreadPoolExecutor(max_workers=8) as pool:
        per_repo = list(pool.map(repo_alerts, config.get("repos", [])))
    return {"alerts": [a for rows in per_repo for a in rows]}


if __name__ == "__main__":
    from snapshot import load_config
    print(json.dumps(collect(load_config()), indent=2, ensure_ascii=False))
