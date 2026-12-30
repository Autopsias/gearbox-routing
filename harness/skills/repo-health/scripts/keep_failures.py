"""What failed in one run of a push workflow, and what surely did not: compare() says whose a red main is.

A failure is ours only when it is surely new. A case that is not sure is unknown, never ours and never from outside.
"""
import re
from collections import Counter

import keep_look
import keep_merge as km
import keep_proof as kp
import keep_rules
from keep_look import RED

TEST_WORDS = keep_rules.TEST_WORDS | {"pytest", "unittest"}
STAMP = r"(?m)^(?:\d{4}-\d\d-\d\dT\S+Z )?"
COUNTS = re.compile(STAMP + r"=*[ ]?(\d+ [a-z ]+(?:, \d+ [a-z ]+)*) in \d[\d.]*s\b")
NAMED = re.compile(STAMP + r"(?:FAILED|ERROR) ([^\s:\[]+\.py(?:::[^\s\[]+)?)(.*)$")
SECTION = re.compile(STAMP + r"_{3,} (\S.*?) _{3,}$")
BANNER = re.compile(STAMP + r"={3,} ")
FRAME = re.compile(STAMP + r"(\S+\.py):\d+:(?: .*)?$")
TEST_FILE = re.compile(r"(?:.*/)?(?:test_[^/]*|[^/]*_test)\.py")
CUT = re.compile(STAMP + r"(?:!+ .* !+$|INTERNALERROR>|=*[ ]?no tests ran\b)")      # pytest names a stop between "!"
MEMBER = re.compile(r" \([^()]*\)$")


class Unknown(ValueError):
    pass


# --- the log of one job ---

def _plain(log):
    return re.sub(r"\x1b\[[0-9;]*m", "", log).replace("\r\n", "\n")


def _whole_name(start, rest, log):
    """The name with all its parameters, which can hold spaces and " - ". None when it cannot be told apart from
    the message behind it."""
    if not rest.startswith("["):
        return start if not rest or rest.startswith(" - ") else None
    names = [start + rest[:m.start() + 1] for m in re.finditer(r"\](?= - |$)", rest)]
    if len(names) > 1:                  # the title above its traceback has the name alone
        names = [n for n in names if re.search(
            STAMP + "_+ (?:ERROR at [a-z]+ of )?" + re.escape(start.partition("::")[2].replace("::", ".")
                                                             + n[len(start):]) + " _+$", log)]
    return names[0] if len(names) == 1 else None


def failed_tests(log):
    """The names that pytest gives in this log, [] when it counts no failure, None when names and count differ."""
    log = _plain(log)
    count = sum(int(n) for line in COUNTS.findall(log) for n in re.findall(r"(\d+) (?:failed|errors?)\b", line))
    names = [_whole_name(start, rest, log) for start, rest in NAMED.findall(log)]
    if not names and count:         # pytest -rs names them only above each traceback
        parts = SECTION.split(log)
        for name, text in zip(parts[1::2], parts[2::2]):
            frames = FRAME.findall(BANNER.split(text)[0])       # the first is the test, the last can be a helper
            names.append(f"{frames[0]}::{name}" if frames and TEST_FILE.fullmatch(frames[0]) else None)
    return names if len(names) == count and None not in names else None


def full_sessions(log):
    """How many pytest sessions this log counts; 0 when one of them was stopped."""
    log = _plain(log)
    return 0 if CUT.search(log) else len(COUNTS.findall(log))


def left_out(log):
    """How many tests this log says that its own command did not choose."""
    return sum(int(n) for line in COUNTS.findall(_plain(log)) for n in re.findall(r"(\d+) deselected\b", line))


# --- which job only sums up others? ---

class Needs:
    """The jobs of the workflow file, matched to the names that GitHub shows."""

    def __init__(self, text, jobs):
        self.file = _jobs(text)
        self.ids = {job["name"]: self._id(job["name"]) for job in jobs}
        self.bad = {self.ids[j["name"]] for j in jobs if j["conclusion"] not in ("success", "skipped")}
        self.seen = {self.ids[j["name"]] for j in jobs}

    def _id(self, shown):
        fits = [key for key, job in self.file.items() if not job.get("uses") and str(job.get("name") or key) in (
            (shown, MEMBER.sub("", shown)) if job.get("strategy") else (shown,))]
        return fits[0] if len(fits) == 1 else None

    def group(self, name):
        """One name for all jobs of one matrix; a job that the file does not show as one of a matrix stays alone."""
        return MEMBER.sub("", name) if self.file.get(self.ids.get(name), {}).get("strategy") else name

    def sums_up(self, name):
        """Does this failed job wait for a job that did not end well? None when the file does not say it for sure."""
        todo, above = [self.ids.get(name)], set()
        while todo:
            key = todo.pop()
            if key not in self.file or key not in self.seen:
                return None
            needs = self.file[key].get("needs") or []
            for need in [needs] if isinstance(needs, str) else needs:
                if need not in above:
                    above.add(need)
                    todo.append(need)
        return bool(above & self.bad)


def _jobs(text):
    try:
        import yaml
    except ImportError:
        return {}
    try:
        jobs = yaml.safe_load(text)["jobs"]
        return jobs if all(isinstance(job, dict) for job in jobs.values()) else {}
    except (yaml.YAMLError, RecursionError, *keep_look.BAD):
        return {}


# --- one run ---

class Seen:
    """The failures of one run: (job, step), or in a job with tests (jobs of one matrix, step, name of the test)."""

    def __init__(self, path, run, text):
        jobs = km.api_all(f"{path}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100", "jobs")
        self.path, self.jobs = path, {j["name"]: j for j in jobs}
        if len(self.jobs) != len(jobs):
            raise Unknown("red, and two jobs have the same name")
        self.needs, self.failed, self.of = Needs(text, jobs), Counter(), {}
        self.sessions = 1           # the most in one red job: a red step can stop before its next session
        self.chosen = {}            # {jobs of one matrix: the fewest tests that a red one of them left out}
        self.cut = any(j["conclusion"] in (None, "cancelled") for j in jobs)
        for job in jobs:
            times = Counter(s["name"] for s in job["steps"])
            job["ends"] = {s["name"] if times[s["name"]] == 1 else f"{s['name']} #{s['number']}": s["conclusion"]
                           for s in job["steps"]}
            for failure in self._failures(job) if job["conclusion"] in RED else ():
                self.failed[failure] += 1
                self.of.setdefault(failure, set()).add(job["name"])
        if run["conclusion"] in RED and not self.failed:
            raise Unknown("red, and no failed job is named")

    def log(self, job):
        return kp._run(["gh", "api", "--allow-escape-sequences", f"{self.path}/actions/jobs/{job['id']}/logs"]) \
            .decode("utf-8", "replace")

    def _failures(self, job):
        steps = [name for name, end in job["ends"].items() if end in RED]
        if not steps:
            raise Unknown(f"red, and {job['name']} names no failed step")
        log = self.log(job)
        names = failed_tests(log)
        if not names and names is not None and (self.needs.sums_up(job["name"])
                                                or not keep_rules.words(" ".join([job["name"], *steps])) & TEST_WORDS):
            return [(job["name"], step) for step in steps]
        if not names:
            raise Unknown(f"red, and the names of the failed tests of {job['name']} cannot be read")
        if len(steps) > 1:
            raise Unknown(f"red, and {job['name']} does not say in which of its failed steps each test ran")
        self.sessions = max(self.sessions, len(COUNTS.findall(_plain(log))))
        group = self.needs.group(job["name"])
        self.chosen[group] = min(left_out(log), self.chosen.get(group, left_out(log)))
        return [(group, steps[0], name) for name in names]

    def surely_without(self, failure, other):
        """Did this run surely do the same work as the other one, and without this failure of it?"""
        if len(failure) == 2:
            job = self.jobs.get(failure[0])
            return bool(job) and job["ends"].get(failure[1]) == "success"
        group, step, test = failure
        if any(len(f) == 3 and f[2].partition("::")[2] == test.partition("::")[2] for f in self.failed):
            return False                # in another file, step or number: it can be the same weak test
        members = [job for name, job in self.jobs.items() if self.needs.group(name) == group]
        ran = [job for job in members if job["ends"].get(step) in ("success", *RED)]
        if not ran or not all(self._left_out(job, step) for job in members if job not in ran):
            return False
        logs = [self.log(job) for job in ran]       # one that left out more tests can have left out this one
        return all(full_sessions(log) >= other.sessions and left_out(log) <= other.chosen[group] for log in logs)

    @staticmethod
    def _left_out(job, step):
        """Its own condition skipped this step: every step before it, and the job, went on."""
        names = list(job["ends"])
        before = names[:names.index(step)] if step in names else names
        return job["ends"].get(step, "skipped") == "skipped" and all(
            job["ends"][n] in ("success", "skipped") for n in before) and job["conclusion"] in ("success", *RED)


def compare(mine, base, known):
    """(result, words) for the failures after the merge against those without it. `known`: (job, step) pairs that
    were red on main when the merge was asked for; no names of tests are in it, so it excuses no test."""
    new = [f for f in mine.failed - base.failed if len(f) == 3 or f not in known]
    role = {f: {mine.needs.sums_up(job) for job in mine.of[f]} for f in new}
    causes = [f for f in new if role[f] != {True}]      # a job that sums up others is no cause beside one
    sure = [f for f in causes if base.surely_without(f, mine) and not (mine.cut and None in role[f])]
    if sure and (len(sure) == len(causes) or any(role[f] == {False} for f in sure)):
        return "red_ours", "only since the merge: " + "; ".join(" / ".join(f) for f in sure)[:500]
    if new:
        first = next((f for f in causes if f not in sure), new[0])
        return "unknown", "red, and it is not sure that this is new: " + " / ".join(first)[:300]
    if mine.cut:
        return "unknown", "red as before the merge, but a job was cut off"
    return "red_other", "the same failures without the merge: " + "; ".join(" / ".join(f) for f in mine.failed)[:500]
