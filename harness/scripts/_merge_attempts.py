"""Report GitHub workflow retries without using diagnostics to decide a merge."""
import json
import subprocess
from urllib.parse import quote

REPEAT_S = 240  # RunsOn starts a stopped run again by itself 9 to 123 s after its end (7 runs, 2026-12-29 and 30)
STOPPED = "AWS interrupted the EC2 Spot instance"
SURE_S = 30  # a red job is read again after this time: the note of AWS can come later than the red mark


def _api(path):
    # A diagnostic must not use the merge gate's multi-minute network retries.
    try:
        proc = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=5, check=True)
        return json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def switch_hint(repo, checkout, branch, default):
    """The step that leaves a merged branch: a fetch moves the ref and no file (249 commits behind)."""
    head = quote(f"{repo.split('/')[0]}:{branch}", safe="")
    pulls = _api(f"repos/{repo}/pulls?state=closed&head={head}&per_page=20")
    if not isinstance(pulls, list) or not any(isinstance(p, dict) and p.get("merged_at") for p in pulls):
        return ""
    return f" && git -C {checkout} switch {default}; the pull request of {branch} is merged, so leave that branch"


def _stopped(repo, job):
    notes = _api(f"repos/{repo}/check-runs/{job['id']}/annotations") if isinstance(job.get("id"), int) else None
    return isinstance(notes, list) and any(isinstance(n, dict) and STOPPED in str(n.get("message")) for n in notes)


def repeat_is_due(repo, runs, held, now):
    """True while a red run can still start again by itself because AWS took its machine back. It only delays a refusal: a red run never merges."""
    newest = {r["path"]: r for r in sorted(runs, key=lambda r: r.get("id") or 0) if r["event"] == "pull_request"}
    due = False
    for run in newest.values():
        if run["status"] != "completed" or run["conclusion"] != "failure":
            continue
        key = (run["id"], run.get("run_attempt") or 1)
        if key not in held:
            data = _api(f"repos/{repo}/actions/runs/{key[0]}/attempts/{key[1]}/jobs?per_page=100")
            jobs = (data.get("jobs") if isinstance(data, dict) else None) or []
            hit = any(isinstance(j, dict) and j.get("conclusion") == "failure" and _stopped(repo, j) for j in jobs)
            held[key] = now + REPEAT_S if hit else now
            if hit:
                print(f"merge-when-green: {STOPPED} of {run['path']}; waiting up to {REPEAT_S} s for its automatic repeat", flush=True)
        due = due or now < held[key]
    return due


def first_red(repo, s, held, now):
    """True when a job of a run that still works has failed and stays failed: no later job can make the run green, so nobody has to wait for the rest.
    A job that AWS stopped, or whose notes cannot be read, is no such job. It only makes a refusal earlier: a red run never merges."""
    if not any(c["outcome"] == "failure" for c in s["checks"]):
        return False                                    # no extra request while all is well
    newest = {r["path"]: r for r in sorted(s["runs"], key=lambda r: r.get("id") or 0) if r["event"] == "pull_request"}
    for run in newest.values():
        if run["status"] == "completed":
            continue
        data = _api(f"repos/{repo}/actions/runs/{run['id']}/attempts/{run.get('run_attempt') or 1}/jobs?per_page=100")
        jobs = [j for j in (data.get("jobs") if isinstance(data, dict) else None) or [] if isinstance(j, dict)]
        red = [j for j in jobs if j.get("conclusion") == "failure"]
        if not red or any(now - held.setdefault(("red", j.get("id")), now) < SURE_S for j in red):
            continue
        notes = [_api(f"repos/{repo}/check-runs/{j.get('id')}/annotations") for j in red]
        if any(not isinstance(n, list) or STOPPED in json.dumps(n) for n in notes):
            continue
        names = [json.dumps(", ".join(str(j.get("name")) for j in some) or "none") for some in (red, [j for j in jobs if j.get("status") != "completed"])]
        print(f"merge-when-green: failed: {names[0]}. Still running: {names[1]}. Repair the failed part now, and read the others before the next push.", flush=True)
        return True
    return False


def previous_reason(repo, run_id, attempt):
    data = _api(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        return "previous result unavailable"
    for job in jobs:
        if not isinstance(job, dict) or job.get("conclusion") in ("success", "skipped", "neutral", None):
            continue
        detail = f"{job.get('name')} ({job.get('conclusion')})"
        steps = job.get("steps") or []
        if isinstance(steps, list):
            for step in steps:
                if isinstance(step, dict) and step.get("conclusion") == "failure":
                    detail += f" at {step.get('name')}"
                    break
        if _stopped(repo, job):
            return STOPPED
        return detail
    return "no failed job reported"


def report_retries(repo, runs, reported):
    if reported is None:  # Final publish checks must not wait on diagnostic requests.
        return
    for run in runs:
        attempt, run_id = run.get("run_attempt"), run.get("id")
        if not isinstance(attempt, int) or attempt < 2 or not isinstance(run_id, int) or (run_id, attempt) in reported:
            continue
        reported.add((run_id, attempt))
        reason = previous_reason(repo, run_id, attempt - 1)
        print(f"merge-when-green: {json.dumps(run['path'])} attempt {attempt}, previous: {json.dumps(reason[:200])}", flush=True)
