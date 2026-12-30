"""Report GitHub workflow retries without using diagnostics to decide a merge."""
import json
import subprocess
from urllib.parse import quote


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
        if isinstance(job.get("id"), int):
            notes = _api(f"repos/{repo}/check-runs/{job['id']}/annotations")
            if isinstance(notes, list) and any(isinstance(n, dict) and "AWS interrupted the EC2 Spot instance" in str(n.get("message")) for n in notes):
                return "AWS interrupted the EC2 Spot instance"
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
