"""The test runs on this Mac now, for Run Board.

Reads the records of `govrun` (the machine's test queue), `ps`, `lsof` and the output
file of a running test. It starts, stops and locks nothing: govrun's own lock probes
are left alone on purpose, because a probe can win a lock for an instant. It writes one
thing for govrun: `usual.json`, the memory that each queue job really used.
"""
import calendar
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "skills" / "plan-execute" / "scripts"))
import safe_json as sj  # noqa: E402

import queue_line  # noqa: E402
from govrun_queue import ticket_name  # noqa: E402 — queue_line puts scripts/ on the path
from shipping_adapter import redact  # noqa: E402

HOME = Path.home()
STATE = Path(os.environ.get("GOVRUN_STATE_DIR") or HOME / ".machine-governor")
SESSION_GLOBS = ((HOME / "Library/Application Support/orca/claude-profiles", "*/home/sessions/*.json"),
                 (HOME / ".claude/sessions", "*.json"))
RUNNERS = {"pytest": "pytest", "py.test": "pytest", "pytest-m": "pytest", "vitest": "vitest", "vitest.mjs": "vitest",
           "jest": "jest", "jest.js": "jest", "playwright": "playwright"}
VOLATILE = re.compile(r"\S*(?:/private/|/tmp/|/var/folders/|wt-[0-9a-f]{8,})\S*")
PLAN = re.compile(r"run\.py\s+\S+.*?_plans/([\w.-]+)")
PERCENT = re.compile(r"\[\s*(\d{1,3})%\]")
DOTS = re.compile(r"^([.sxXFEp,]+)\s+\[\s*\d{1,3}%\]", re.M)
SUMMARY = re.compile(r"^=*\s*((?:\d+ [a-z]+(?:, )?)+) in [\d.]+s", re.M)
OUTPUT_LIMIT = 4 * 1024 * 1024
YOUNG_S = 5            # a direct run shorter than this never reaches the page
SIZE_LOOKS = 3         # fewer looks at a job than this say too little about its size
KEEP_SIZES = 600


def run(cmd, timeout=10):
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                              env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 or cmd[0] == "lsof" else ""      # lsof exits 1 when one of the processes ended


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# --- processes -------------------------------------------------------------------

def processes(text=None):
    """{pid: (ppid, start text, command, GB, cores)} from one `ps` call."""
    table = {}
    for line in (run(["ps", "-axww", "-o", "pid=,ppid=,rss=,pcpu=,lstart=,command="]) if text is None else text).split("\n"):
        parts = line.split(None, 9)
        if len(parts) < 10 or not (parts[0].isdigit() and parts[1].isdigit()):
            continue
        table[int(parts[0])] = (int(parts[1]), " ".join(parts[4:9]), parts[9], int(parts[2]) / 2**20, float(parts[3]) / 100)
    return table


def sizes(table, roots):
    """{root pid: [GB, cores]} of each root with everything below it. What is under no root is under None."""
    total = {None: [0.0, 0.0], **{root: [0.0, 0.0] for root in roots}}
    for pid, row in table.items():
        root = next((p for p in (pid, *ancestors(table, pid)) if p in roots), None)
        total[root][0] += row[3]
        total[root][1] += row[4]
    return total


def app_of(command):
    """The app a process belongs to, in the owner's words: "Google Chrome", "claude"."""
    app = re.match(r"/.*?/([^/]+)\.app/", command)
    if app:
        return app.group(1)
    return "Virtual machine (Docker)" if "Virtualization.VirtualMachine" in command else os.path.basename(command.split()[0])


def biggest_apps(table, roots, count=3):
    """The apps that use the most memory besides the tests: [{"name", "gb"}]."""
    apps = {}
    for pid, row in table.items():
        if pid not in roots and not any(p in roots for p in ancestors(table, pid)):
            apps[app_of(row[2])] = apps.get(app_of(row[2]), 0.0) + row[3]
    return [{"name": name, "gb": round(gb, 1)} for name, gb in sorted(apps.items(), key=lambda a: -a[1])[:count]]


def remember_size(key, gb):
    """Tell govrun how much memory this job used at most in its last 5 runs."""
    path = STATE / "usual.json"
    known = sj.load_dict(read_text(path)) or {}
    old = sj.as_dict(known.pop(key, None)) or {}
    seen = [*(n for n in sj.get_list(old, "seen", []) if isinstance(n, (int, float))), round(gb, 2)][-5:]
    known[key] = {"gb": max(seen), "seen": seen}
    queue_line.write_json(path, dict(list(known.items())[-KEEP_SIZES:]))  # single-writer: the scan thread of this board


def started(row):
    """The start time of one process row, in seconds since 1970."""
    try:
        return time.mktime(time.strptime(row[1], "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return time.time()


def tool_of(command):
    """The test tool this process IS ("pytest"), or None. A prompt or a wrapper that only
    names a test tool in its arguments is not one."""
    title = re.match(r"node \((vitest|jest)", command)
    if title:
        return title.group(1)
    words = command.split()
    name = os.path.basename(words[0]).lower() if words else ""
    if name in ("cargo", "go") and words[1:2] == ["test"]:
        return name + " test"
    if name == "uv" and words[1:2] == ["run"]:
        name = os.path.basename(next((w for w in words[2:] if not w.startswith("-")), ""))
    if name.startswith("python"):
        rest = words[1:]
        while rest and rest[0].startswith("-") and rest[0] != "-m":
            rest = rest[1:]
        name = rest[1] if rest[:1] == ["-m"] and len(rest) > 1 else os.path.basename(rest[0]) if rest else ""
    elif name == "node" and len(words) > 1:
        name = os.path.basename(words[1])
    tool = RUNNERS.get(name)
    return None if tool == "playwright" and "test" not in words[1:4] else tool


SECRET = re.compile(r"(?i)(--[\w-]*(?:token|secret|passw|pwd|key|auth|cred)[\w-]*[=\s]|\b\w*(?:token|secret|passw|pwd|key|auth|cred)\w*=)\S+")


def safe(command):
    """The command as the page may show it: with no secret from an option, an assignment or a URL."""
    return redact(SECRET.sub(r"\1***", inner(command)), max_len=100_000)[:600]


def inner(command):
    """The command that govrun starts, without govrun and its options."""
    return re.sub(r"^.*?/govrun(?:\.py)? (?:--(?:class|max[-_]wait|cores|max-run) \S+ |--[\w-]\S* )*(?:-- )?", "", command)


def title_of(command):
    """"pytest: 7 test files", or for a job that is no test tool its script: "run.py verify-run"."""
    command = inner(command)
    if tool_of(command):
        return "%s: %s" % (tool_of(command), what_of(command))
    words = [w for w in command.split() if not w.startswith("-")]
    script = words[1:] if len(words) > 1 and re.match(r"(python|bash|sh|zsh|node)[\d.]*$", os.path.basename(words[0])) else words
    return " ".join([os.path.basename(w) for w in script[:1]] + [w for w in script[1:2] if "/" not in w]) or "job"


def what_of(command):
    """What a test command covers, in words: a file, a count of files, a folder or all."""
    paths = [w.split("::")[0] for w in command.split()[1:] if not w.startswith("-") and "=" not in w]
    files = sorted({w for w in paths if re.search(r"(test_[^/]*|_test)\.py$|\.(test|spec)\.[jt]sx?$", w)})
    if len(files) == 1:
        return os.path.basename(files[0])
    if files:
        return "%d test files" % len(files)
    folder = next((w for w in paths if re.fullmatch(r"(?:[\w.-]+/)*tests?(?:/[\w.-]+)*/?|(?:[\w.-]+/)+[\w.-]+/?", w)), None)
    if folder:
        return "all of %s/" % folder.rstrip("/")
    mark = re.search(r" -m[ =]?[\"']?(?!pytest\b)(?!not )(\w+(?: (?:or|and) \w+)*)", command.split("pytest", 1)[-1])
    return "only the tests marked %s" % mark.group(1) if mark else "the whole suite"


def ancestors(table, pid):
    """The pids above `pid`, nearest first."""
    out, seen = [], {pid}
    while pid in table:
        pid = table[pid][0]
        if pid <= 1 or pid in seen:
            break
        seen.add(pid)
        out.append(pid)
    return out


def open_files(pids):
    """{pid: (working folder, output file or None)} from one `lsof` call."""
    found, pid, fd, kind = {}, None, None, None
    if not pids:
        return found
    for line in run(["lsof", "-a", "-p", ",".join(map(str, pids)), "-d", "cwd,1", "-Fpftn"]).split("\n"):
        tag, value = line[:1], line[1:]
        if tag == "p":
            pid = int(value)
            found[pid] = ["", None]
        elif tag == "f":
            fd = value
        elif tag == "t":
            kind = value
        elif tag == "n" and pid in found:
            if fd == "cwd":
                found[pid][0] = value
            elif fd == "1" and kind == "REG":
                found[pid][1] = value
    return {k: tuple(v) for k, v in found.items()}


# --- who and where ----------------------------------------------------------------

def sessions():
    """Two maps to a Claude Code session's name: by its pid and by its session id."""
    by_pid, by_id = {}, {}
    for base, pattern in SESSION_GLOBS:
        for path in base.glob(pattern) if base.is_dir() else ():
            rec = sj.load_dict(read_text(path))
            name = sj.get_str(rec, "name")
            if name:
                by_pid[sj.get_int(rec, "pid")] = name
                by_id[sj.get_str(rec, "sessionId")] = name
    return by_pid, by_id


def space_of(path):
    """The Orca space a folder belongs to, else the plan that made the folder, else None."""
    found = re.search(r"/orca/workspaces/[^/]+/([^/]+)", path) or re.search(r"/\.plan-worktrees/([^/]+)", path)
    return found.group(1) if found else None


def branch_owners():
    """{(repo in lower case, branch): {"space", "session"}} from the git worktrees of every
    repo that has a session. A CI run names only its branch; this says who works on it.
    The session is named only when it is the one session of that Orca space: several share
    the main checkout, and a wrong name is worse than none."""
    owners, folders = {}, {}
    for base, pattern in SESSION_GLOBS:
        for path in base.glob(pattern) if base.is_dir() else ():
            rec = sj.load_dict(read_text(path))
            if sj.get_str(rec, "cwd") and sj.get_str(rec, "name"):
                folders.setdefault(rec["cwd"], set()).add(rec["name"])
    for repo, folder in {repo_of(f): f for f in folders}.items():
        for block in run(["git", "-C", folder, "worktree", "list", "--porcelain"]).split("\n\n"):
            found = re.search(r"^worktree (.+?)\n(?:.*\n)*?branch refs/heads/(\S+)", block, re.M)
            if not found or found.group(2) in ("main", "master"):
                continue
            space = re.match(r".*/orca/workspaces/[^/]+/[^/]+", found.group(1))
            names = {n for cwd, some in folders.items() if space and (cwd + "/").startswith(space.group(0) + "/") for n in some}
            owners[(repo.lower(), found.group(2))] = {
                "space": space_of(found.group(1)), "session": names.pop() if len(names) == 1 else None}
    return owners


def is_evaluation(path):
    return "/.gearbox-state/eval/" in path or "/hist-trial" in path


def repo_of(path, cache={}):  # noqa: B006 — the shared default IS the cache: a folder's remote does not change
    """`owner/name` from the folder's git remote, else the name of the repo's main folder."""
    if path not in cache:
        top = path.split("/.git/")[0]         # a merge gate's copy lives inside the repo's .git folder
        def setting(key):
            return run(["git", "-C", top, "config", "--get", key], 5).strip() if path else ""
        # a repo that merges only on this Mac has no origin: its AWS runs carry the name of its test copy (cirun.remote)
        url = setting("remote.origin.url") or setting(f"remote.{setting('cirun.remote')}.url")
        slug = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", url)
        if not slug and path:                 # a worktree has its own folder name, so ask for the repo it belongs to
            shared = run(["git", "-C", top, "rev-parse", "--path-format=absolute", "--git-common-dir"], 5).strip()
            top = os.path.dirname(shared) if shared.endswith("/.git") else "Scratch folder" if "/scratchpad" in top else top
        cache[path] = slug.group(1) if slug else os.path.basename(top.rstrip("/")) or "unknown"
    return cache[path]


def plan_of(table, pids):
    for pid in pids:
        found = PLAN.search(table[pid][2]) if pid in table else None
        if found:
            return found.group(1)
    return None


# --- output -----------------------------------------------------------------------

def read_output(handle):
    """What a test's output file says so far: percent done, failures seen, final summary."""
    try:
        size = os.fstat(handle.fileno()).st_size
        handle.seek(max(0, size - OUTPUT_LIMIT))
        text = handle.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return {}
    percents, ends = PERCENT.findall(text), SUMMARY.findall(text)
    failed = sum(len(re.findall("[FE]", dots)) for dots in DOTS.findall(text))
    failed += sum(1 for line in text.split("\n") if "%]" in line and re.search(r"\b(FAILED|ERROR)\b", line))
    return {"percent": min(100, int(percents[-1])) if percents else None, "failed": failed,
            "summary": ends[-1] if ends else None}


def outcome(output):
    """"passed", "failed" or "ended" (the run is over and its result is not visible)."""
    summary = output.get("summary")
    if not summary:
        return "ended"
    return "failed" if re.search(r"\d+ (failed|error)", summary) else "passed"


# --- govrun -----------------------------------------------------------------------

def queue_jobs(table):
    """govrun's records whose process is still the recorded one, oldest first."""
    jobs = []
    for path in (STATE / "jobs").glob("*.json"):
        rec = sj.load_dict(read_text(path))
        pid = sj.get_int(rec, "pid")
        if pid in table and table[pid][1] == " ".join(sj.get_str(rec, "pid_start", "").split()):
            jobs.append(rec)
    return sorted(jobs, key=lambda r: sj.get_int(r, "started_ns", 0))


def past_queue_durations():
    """{argv hash: seconds of past runs}. govrun records no end time, but the slot holds one
    job: when the next job had to wait, it started the moment the one before it ended. Only for the
    records of the old queue with one slot: since then this board measures each run itself."""
    rows = []
    for name in ("waits.ndjson.1", "waits.ndjson"):
        for rec in sj.load_rows(read_text(STATE / name))[0]:
            queued = rec.get("queued_seconds")
            if "gb" not in rec and rec.get("slot") == "shared" and rec.get("outcome") == "admitted" and isinstance(queued, (int, float)):
                rows.append((sj.get_int(rec, "started_ns", 0) / 1e9 + queued, queued, sj.get_str(rec, "argv_hash", "")))
    rows.sort()
    past = {}
    for (start, _, key), (following, waited, _) in zip(rows, rows[1:]):
        if waited > 2:
            past.setdefault(key, []).append(round(following - start))
    return {key: seconds[-10:] for key, seconds in past.items()}


def remote_index():
    """{GitHub run id: who sent it} from cirun's ledger: tests a session sent to AWS."""
    found = {}
    for path in (STATE / "cirun").glob("*/*/*.json"):
        rec = sj.load_dict(read_text(path))
        run_id = sj.get_int(rec, "run_id")
        if run_id:
            found[run_id] = {"pid": sj.get_int(rec, "pid"), "session_id": sj.get_str(rec, "session_id"),
                             "branch": sj.get_str(rec, "branch"), "target": sj.get_str(rec, "target"),
                             "folder": sj.get_str(rec, "toplevel", "")}
    return found


def epoch_of(stamp):
    """Seconds since 1970 from GitHub's `2026-12-26T17:00:00Z`, or None."""
    try:
        return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None


# --- the collector ------------------------------------------------------------------

class LocalRuns:
    """Call `scan()` again and again; it returns the current runs and keeps what must
    outlive one scan: the open output files and the runs that ended."""

    def __init__(self, history):
        self.history, self.live, self.names, self.table, self.apps = history, {}, ({}, {}), {}, []
        self.limits = {}
        self.used = {}               # {"queue", "tests", "rest"}: [GB, cores]

    def _direct_roots(self, table, job_pids):
        """Test processes that no test and no queue job started, with their ancestors."""
        roots = {}
        for pid, row in table.items():
            if not tool_of(row[2]):
                continue
            above = ancestors(table, pid)
            if any(p in job_pids or tool_of(table[p][2]) for p in above if p in table):
                continue
            if pid not in job_pids and time.time() - started(row) >= YOUNG_S:
                roots[pid] = above
        return roots

    def _payload(self, table, pid):
        """The test process a queue job started (itself, or the first one below it)."""
        if tool_of(table[pid][2]):
            return pid
        below = [p for p in table if tool_of(table[p][2]) and pid in ancestors(table, p)]
        return min(below, key=lambda p: len(ancestors(table, p)), default=pid)

    def _describe(self, table, pid, payload, job):
        """The facts of a run that never change, read once."""
        above = [pid, *ancestors(table, pid)]
        by_pid, by_id = self.names
        folder, output = open_files([payload]).get(payload, ("", None))
        folder = folder or sj.get_str(job, "repo", "") or ""
        command, born = table[payload][2], started(table[pid])
        ci_runner = next((m.group(1) for p in above if p in table
                          for m in [re.search(r"/actions-runners?[/-]([\w.-]+)/bin/Runner\.Worker", table[p][2])] if m), None)
        repo = "Model evaluations" if is_evaluation(folder) else repo_of(folder)
        clean = " ".join(VOLATILE.sub("", command).split()[1:])
        try:
            handle = open(output, "rb") if output else None   # held open: the result stays readable after a delete
        except OSError:
            handle = None
        return {"id": "mac-%d-%d" % (pid, born), "place": "mac", "kind": "test", "repo": repo,
                "title": title_of(safe(command)), "command": safe(command), "folder": folder, "space": space_of(folder),
                "plan": plan_of(table, above), "ci_runner": ci_runner, "branch": sj.get_str(job, "branch"),
                "session": next((by_pid[p] for p in above if p in by_pid), None)
                or by_id.get(sj.get_str(job, "session_id")),
                "key": sj.get_str(job, "argv_hash") or hashlib.sha256(("%s %s" % (repo, clean)).encode()).hexdigest(),
                "queued_at": born, "_handle": handle, "_payload": payload, "_pid": pid, "_looks": 0, "peak_gb": 0.0}

    def _one(self, table, pid, job, now):
        ident = (pid, table[pid][1])
        payload = self._payload(table, pid) if job else pid
        facts = self.live.get(ident)
        if facts is None or facts["_payload"] != payload:
            if facts and facts["_handle"]:
                facts["_handle"].close()
            facts = self.live[ident] = self._describe(table, pid, payload, job)
        deadline = job.get("deadline") if job else None
        waiting = bool(job) and job.get("state") == "queued"
        begun = facts["queued_at"]
        if isinstance(deadline, (int, float)):
            begun = deadline - sj.get_int(job, "max_run", 0)      # govrun sets the limit when the job gets its slot
        if job:
            facts.update(ticket=ticket_name(sj.get_int(job, "started_ns", 0), pid), why=job.get("waits_for"), slot=job.get("slot") is not False,
                         cores=sj.get_int(job, "cores", 4), gb=job.get("gb") or 0.0, aws=job.get("aws") is True,
                         aws_refused=sj.get_str(job, "aws_refused"), placed=job.get("placed") is True,
                         steerable="gb" in job and not job.get("placed"), _size_key=sj.get_str(job, "size_key"))
        facts.update(state="queued" if waiting else "running", started_at=None if waiting else begun,
                     limit_at=deadline, in_queue=bool(job), output=read_output(facts["_handle"]) if facts["_handle"] else {})
        self.history.estimate(facts, now)
        return ident

    def _finish(self, ident, now):
        facts = self.live.pop(ident)
        output = read_output(facts["_handle"]) if facts["_handle"] else {}
        if facts["_handle"]:
            facts["_handle"].close()
        if facts["state"] != "running":
            return            # it left the queue without a start: nothing ran
        facts.update(state=outcome(output), output=output, finished_at=now)
        if facts.get("_size_key") and facts["state"] != "failed" and facts["_looks"] >= SIZE_LOOKS:      # a failed run can stop before its peak
            remember_size(facts["_size_key"], facts["peak_gb"])
        self.history.add(facts, now - facts["started_at"])

    def scan(self, now=None, table=None):
        now = now or time.time()
        self.table = table = processes() if table is None else table
        if not table:
            raise OSError("ps gave no process list")      # not "everything ended": the page shows this
        self.names = sessions()
        jobs = {j["pid"]: j for j in queue_jobs(table)}
        present = {self._one(table, pid, job, now) for pid, job in jobs.items()}
        present |= {self._one(table, pid, None, now) for pid in self._direct_roots(table, set(jobs))}
        for ident in [i for i in self.live if i not in present]:
            self._finish(ident, now)
        self._measure(table)
        self.limits = queue_line.limits()
        queue_line.arrange([r for r in self.live.values() if r["in_queue"]], now, self.limits, self._usual_seconds)
        return self.runs()

    def _usual_seconds(self, job):
        usual = self.history.usual(job)
        return usual and usual["typical"]

    def _measure(self, table):
        """What each run uses now, its peak, and what the queue, the other tests and all the rest use."""
        roots = {r["_pid"]: r for r in self.live.values()}
        total = sizes(table, roots)
        self.used = {"queue": [0.0, 0.0], "tests": [0.0, 0.0], "rest": total.pop(None)}
        for pid, (gb, cores) in total.items():
            run = roots[pid]
            run.update(used_gb=round(gb, 2), used_cores=round(cores, 1), peak_gb=max(run["peak_gb"], gb), _looks=run["_looks"] + (run["state"] == "running"))
            group = self.used["queue" if run["in_queue"] else "tests"]
            group[0] += gb
            group[1] += cores
        self.apps = biggest_apps(table, roots)

    def runs(self):
        return [{k: v for k, v in r.items() if not k.startswith("_")} for r in self.live.values()]

    def sender(self, info):
        """The session and plan behind one cirun ledger row."""
        by_pid, by_id = self.names
        above = [info["pid"], *ancestors(self.table, info["pid"])] if info["pid"] in self.table else []
        job = next((r for r in list(self.live.values()) if r["_pid"] in above and r.get("why") == "aws"), {})     # the queue job that waits for it
        return {"session": next((by_pid[p] for p in above if p in by_pid), None) or by_id.get(info["session_id"]),
                "plan": plan_of(self.table, above), "space": space_of(info["folder"]),
                "branch": info["branch"], "target": job.get("title") or info["target"], "job": job.get("id")}


if __name__ == "__main__":
    from history import History
    print(json.dumps(LocalRuns(History(None)).scan(), indent=1))
