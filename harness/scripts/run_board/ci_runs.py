"""The GitHub Actions runs of every repo of the owner, for Run Board.

Every read goes through `gh api` with the last ETag. GitHub answers 304 for an unchanged
page and does not count it against the hourly limit (measured: 189 calls used
before and after three such reads), so the board can ask often.
"""
import json
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median

sys.path.append(str(Path(__file__).resolve().parents[2] / "skills" / "plan-execute" / "scripts"))
import safe_json as sj  # noqa: E402
from history import FINISHED_S, usual_of  # noqa: E402
from local_runs import epoch_of  # noqa: E402

BUSY_S, RECENT_S, QUIET_S = 8, 20, 600        # how often to ask: a repo with a live run, a recent push, neither
RECENT_PUSH_S = 14 * 86400
REPOS_S = 3600
LEARN_S = 6 * 3600                            # how long the usual times of a workflow stay fresh
RUNNERS_S = 60
CALL_S = 12                                   # a good call takes 1 to 3 s; a bad connection would hold its repo for 30 s
ENDED_AT_ONCE = 3                             # ended runs whose jobs one read of a repo asks for
OLD_S = 60                                    # an older answer says nothing about now, so its live runs are not shown
WORKERS = 8


class GitHub:
    """`gh api` with ETags. `get` returns the parsed object; on a failure it returns the last
    good one (or None) and puts the reason in `errors`."""

    def __init__(self):
        self.cache, self.errors, self.left = {}, {}, None

    def get(self, path):
        etag, body = self.cache.get(path, (None, None))
        cmd = ["gh", "api", "-i", *(["-H", "If-None-Match: " + etag] if etag else []), path]
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=CALL_S)
        except (OSError, subprocess.SubprocessError) as problem:
            self.errors[path] = "no answer in %d s" % CALL_S if isinstance(problem, subprocess.TimeoutExpired) else type(problem).__name__
            return body
        head, _, text = done.stdout.replace("\r\n", "\n").partition("\n\n")
        left = re.search(r"^x-ratelimit-remaining: (\d+)", head, re.M | re.I)
        self.left = int(left.group(1)) if left else self.left
        if " 304" in head.split("\n")[0]:
            self.errors.pop(path, None)
            return body
        parsed = sj.load_dict(text) if done.returncode == 0 else None
        if parsed is None:
            self.errors[path] = (done.stderr.strip() or "no answer").split("\n")[-1][:160]
            return body
        self.errors.pop(path, None)
        tag = re.search(r"^etag: (.*)$", head, re.M | re.I)
        self.cache[path] = (tag.group(1) if tag else None, parsed)
        return parsed

    def once(self, path):
        """Read a page that will not be asked for again: keep nothing."""
        body = self.get(path)
        self.cache.pop(path, None)
        return body


def owner_repos():
    """[(owner/name, last push)] of the signed-in owner, archived repos left out; None on a failure."""
    cmd = ["gh", "repo", "list", "--no-archived", "-L", "200", "--json", "nameWithOwner,pushedAt"]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        rows = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or not isinstance(rows, list):
        return None
    return [(sj.get_str(r, "nameWithOwner"), epoch_of(sj.get_str(r, "pushedAt")) or 0) for r in rows if sj.as_dict(r)]


def place_of(job):
    """"aws" (a RunsOn machine), "mac" (a self-hosted runner) or "github" (a hosted one)."""
    labels = [str(x) for x in sj.get_list(job, "labels", [])]
    if any(x.startswith("runs-on") for x in labels) or sj.get_str(job, "runner_name", "").startswith("runs-on--"):
        return "aws"
    return "mac" if "self-hosted" in labels else "github"


RESULTS = {"success": "passed", "failure": "failed", "timed_out": "failed", "startup_failure": "failed",
           "skipped": "skipped", "neutral": "skipped"}


def size_of(job):
    """The cores and the memory of a RunsOn machine, from its label "runs-on=1/cpu=8/ram=32/…"; None when it names none."""
    size = dict(re.findall(r"/(cpu|ram)=(\d+)", " ".join(str(x) for x in sj.get_list(job, "labels", []))))
    return {"cores": int(size["cpu"]), "gb": int(size["ram"])} if len(size) == 2 else None


def state_of(item):
    if item.get("status") == "completed":
        return RESULTS.get(item.get("conclusion"), "cancelled")
    return "running" if item.get("status") == "in_progress" else "queued"


def slim_job(job):
    steps = [{"name": sj.get_str(s, "name", "?"), "state": state_of(s), "started_at": epoch_of(s.get("started_at")),
              "finished_at": epoch_of(s.get("completed_at"))} for s in sj.get_list(job, "steps", []) if sj.as_dict(s)]
    state = state_of(job)
    return {"name": sj.get_str(job, "name", "?"), "state": state, "place": place_of(job), "size": size_of(job),
            "machine": sj.get_str(job, "runner_name") or None, "url": sj.get_str(job, "html_url"),
            "queued_at": epoch_of(job.get("created_at")),
            "started_at": None if state == "queued" else epoch_of(job.get("started_at")),
            "finished_at": epoch_of(job.get("completed_at")), "steps": steps}


def slim_run(repo, run):
    held = run.get("status") if run.get("status") in ("waiting", "pending") else None
    return {"id": "ci-%s" % run["id"], "run_id": run["id"], "kind": "ci", "repo": repo, "state": state_of(run),
            "title": sj.get_str(run, "name", "?"), "about": sj.get_str(run, "display_title"),
            "branch": sj.get_str(run, "head_branch"), "event": sj.get_str(run, "event"), "url": sj.get_str(run, "html_url"),
            "workflow": run.get("workflow_id"), "held": held,
            "queued_at": epoch_of(run.get("run_started_at")) or epoch_of(run.get("created_at")),
            "finished_at": epoch_of(run.get("updated_at")) if run.get("status") == "completed" else None, "jobs": []}


def learn(runs_jobs):
    """The usual shape of a workflow from its last good runs: per job how long it takes, how
    long it waits for a machine and when it starts. GitHub creates a job that waits for another
    job only when it can start, so only the past can say what is still to come."""
    seen = {}
    for start, jobs in runs_jobs:
        for job in jobs:
            if job["state"] == "passed" and job["started_at"] and job["finished_at"] and job["queued_at"]:
                row = seen.setdefault(job["name"], {"take": [], "wait": [], "at": [], "place": job["place"]})
                row["take"].append(job["finished_at"] - job["started_at"])
                row["wait"].append(max(0, job["started_at"] - job["queued_at"]))
                row["at"].append(max(0, job["started_at"] - start))
    return {name: {"take": median(r["take"]), "wait": median(r["wait"]), "at": median(r["at"]),
                   "place": r["place"], "always": len(r["take"]) == len(runs_jobs)} for name, r in seen.items()}


def still_to_come(run, known, now):
    """The jobs every past run had and this one does not have yet."""
    present = {j["name"] for j in run["jobs"]}
    for name, job in sorted(known.items(), key=lambda kv: kv[1]["at"]):
        if name not in present and job["always"]:
            at = max(run["queued_at"] + job["at"], now)
            yield {"name": name, "state": "to come", "place": job["place"], "machine": None, "url": None, "steps": [],
                   "queued_at": None, "started_at": None, "finished_at": None, "starts_at": at, "eta": at + job["take"],
                   "usual": job["take"], "usual_wait": job["wait"]}


def estimate(run, shape, now):
    """Put the end time on a live run and on its jobs, and add the jobs still to come."""
    known = sj.get_dict(shape, "jobs", {})
    for job in run["jobs"]:
        usual = known.get(job["name"], {})
        job.update(usual=usual.get("take"), usual_wait=usual.get("wait"), eta=None)
        if usual and job["state"] == "running" and job["started_at"]:
            job["eta"] = job["started_at"] + usual["take"]
        elif usual and job["state"] == "queued" and job["queued_at"] and job["place"] != "mac":     # a Mac runner can be busy for hours
            job["starts_at"] = max(job["queued_at"] + usual["wait"], now)
            job["eta"] = job["starts_at"] + usual["take"]
    usual = usual_of(sj.get_list(shape, "runs", []))
    begun = [j["started_at"] for j in run["jobs"] if j["started_at"] and j["state"] != "skipped"]
    run.update(usual=usual, started_at=min(begun) if begun else None, eta=None, eta_from=None)
    if begun:                                # GitHub can say "queued" when a job works, and "in progress" when none does
        run["state"] = "running" if any(j["state"] == "running" for j in run["jobs"]) else "queued"
        run["idle_since"] = None if run["state"] == "running" else max(j["finished_at"] or 0 for j in run["jobs"])
    if not usual or any(j["state"] == "queued" and j["place"] == "mac" for j in run["jobs"]):
        return                               # no end time while a job waits for a Mac runner
    ends = [j["eta"] for j in run["jobs"] if j["eta"] and j["eta"] > now]
    run.update(eta=max([(run["queued_at"] if begun else now) + usual["typical"], *ends]), eta_from="usual")
    run["jobs"] += still_to_come(run, known, now)


def why_waiting(job, run, live, runners):
    """Why a queued job does not run yet, in one sentence."""
    if job["place"] != "mac":
        return "%s starts a machine for it." % ("AWS" if job["place"] == "aws" else "GitHub")
    for other in live:
        for j in other["jobs"]:
            if other["repo"] == run["repo"] and j["place"] == "mac" and j["state"] == "running":
                return "The Mac runner %s is busy with %s of %s (branch %s)." % (j["machine"], j["name"], other["title"], other["branch"])
    if runners and not any(runners.values()):
        return "The Mac runner %s is offline, so this job cannot start." % ", ".join(runners)
    return "It waits for a free Mac runner."


class CiRuns:
    def __init__(self, history):
        self.history, self.api, self.lock = history, GitHub(), threading.Lock()
        self.repos, self.repos_at, self.due, self.runs, self.runners = [], 0, {}, {}, {}
        self.asked, self.read_at, self.tried_at, self.repos_error = set(), {}, {}, None
        self.pool = ThreadPoolExecutor(WORKERS)

    def tick(self, now=None):
        """Give the free workers the repos that are due, a repo with a live run first. Call it again and again;
        no repo waits for the answer of another one."""
        now = now or time.time()
        if now - self.repos_at > (REPOS_S if self.repos else 30):
            self.repos_at = now
            self.pool.submit(self._read_repos)
        due = sorted(((self._pause(name, now), -pushed, name) for name, pushed in self.repos
                      if self.due.get(name, 0) <= now and name not in self.asked))
        for _, _, name in due[:WORKERS - len(self.asked)]:
            self.asked.add(name)
            self.pool.submit(self._guarded, name)

    def _pause(self, name, now):
        """How long the last answer of a repo stays good enough."""
        if any(r["state"] in ("running", "queued") for r in self.runs.get(name, [])):
            return BUSY_S
        return RECENT_S if now - dict(self.repos).get(name, 0) < RECENT_PUSH_S else QUIET_S

    def _read_repos(self):
        found = owner_repos()
        self.repos_error = "GitHub did not answer the list of repos" if found is None else None
        self.repos = found or self.repos

    def _guarded(self, repo):
        try:
            self._read_repo(repo)
        except (KeyError, TypeError, ValueError, AttributeError) as problem:     # one odd answer must not stop the others
            self.api.errors["repos/%s/actions/runs?" % repo] = "unreadable answer: %s" % problem
        now = self.tried_at[repo] = time.time()
        failed = any(path.startswith("repos/%s/actions/runs?" % repo) for path in list(self.api.errors))
        self.due[repo] = now + (BUSY_S if failed else self._pause(repo, now))
        self.asked.discard(repo)

    def _jobs(self, repo, run_id, done):
        path = "repos/%s/actions/runs/%s/jobs?per_page=100" % (repo, run_id)
        return [slim_job(j) for j in sj.get_list((self.api.once if done else self.api.get)(path), "jobs", [])]

    def _read_repo(self, repo):
        # shortcut: a run older than the newest 20 of its repo is not seen; add ?status=queued if one is ever missed
        path = "repos/%s/actions/runs?per_page=20" % repo
        data = self.api.get(path)
        since, out, live, ended = time.time() - FINISHED_S, [], [], []
        before = {r["id"]: r for r in self.runs.get(repo, [])}
        for run in (slim_run(repo, raw) for raw in sj.get_list(data, "workflow_runs", [])):
            old = before.get(run["id"])
            if not run["finished_at"]:
                live.append(run)
            elif run["finished_at"] >= since:
                out.append(old) if old and old["finished_at"] == run["finished_at"] else ended.append(run)
        for run in live:
            run["jobs"] = self._jobs(repo, run["run_id"], False)
        self._show(repo, out + live)          # what runs now shows first; the slower facts come after it
        if path not in self.api.errors:
            self.read_at[repo] = time.time()
        for run in live:
            self._learn(repo, run)
            if any(j["state"] == "queued" and j["place"] == "mac" for j in run["jobs"]):
                self._read_runners(repo)
        for run in ended[:ENDED_AT_ONCE]:     # the others come with the next reads
            run["jobs"] = self._jobs(repo, run["run_id"], True)
            out.append(run)
        self._show(repo, out + live)

    def _show(self, repo, runs):
        with self.lock:
            self.runs[repo] = list(runs)

    def _shape_key(self, run):
        return "%s#%s#%s" % (run["repo"], run["workflow"], run["event"])

    def _learn(self, repo, run):
        """Read the last good runs of this workflow once in six hours."""
        key, now = self._shape_key(run), time.time()
        if now - sj.get_dict(self.history.github, key, {}).get("at", 0) < LEARN_S:
            return
        path = "repos/%s/actions/workflows/%s/runs?status=success&event=%s&per_page=10" % (repo, run["workflow"], run["event"])
        good = [slim_run(repo, r) for r in sj.get_list(self.api.once(path), "workflow_runs", [])]
        jobs = [(past["queued_at"], self._jobs(repo, past["run_id"], True)) for past in good[:3]]
        self.history.learned(key, {"at": now, "runs": [r["finished_at"] - r["queued_at"] for r in good], "jobs": learn(jobs)})

    def _read_runners(self, repo):
        """{Mac runner name: online?} of a repo, read at most once a minute."""
        if time.time() - self.runners.get(repo, (0, {}))[0] > RUNNERS_S:
            rows = sj.get_list(self.api.get("repos/%s/actions/runners?per_page=50" % repo), "runners", [])
            self.runners[repo] = (time.time(), {sj.get_str(r, "name", "?"): r.get("status") == "online" for r in rows})

    def snapshot(self, now=None):
        """(live runs, finished runs), each a fresh copy, with estimates and reasons. No network."""
        now = now or time.time()
        with self.lock:
            every = json.loads(json.dumps([r for runs in self.runs.values() for r in runs]))
        live = [r for r in every if r["state"] in ("running", "queued") and now - self.read_at.get(r["repo"], 0) <= OLD_S]
        for run in live:
            estimate(run, self.history.github.get(self._shape_key(run)), now)
        for run in live:
            for job in run["jobs"]:
                if job["state"] == "queued":
                    job["waits_for"] = why_waiting(job, run, live, self.runners.get(run["repo"], (0, {}))[1])
            if run["held"]:
                run["waits_for"] = ("It waits for an approval on GitHub." if run["held"] == "waiting"
                                    else "It waits for an earlier run of the same branch or group.")
        for run in every:
            places = [j["place"] for j in run["jobs"] if j["state"] != "skipped"]
            run["place"] = max(("aws", "mac", "github"), key=places.count) if places else "github"
        return live, [r for r in every if r["finished_at"]]

    def health(self):
        unread = {p.split("/")[2]: e for p, e in list(self.api.errors.items()) if "/actions/runs?" in p}
        now = time.time()
        waits = sum(1 for name, _ in self.repos if now - self.tried_at.get(name, 0) > self._pause(name, now) + OLD_S)
        return {"checked_at": max(list(self.read_at.values()), default=None), "old": bool(waits) or not self.repos, "waits": waits, "repos": len(self.repos), "calls_left": self.api.left, "error": self.repos_error,
                "unread": sorted(unread), "reason": next(iter(unread.values()), None)}
