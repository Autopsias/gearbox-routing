"""What main says about one merge of the weekly job: judge() gives each push workflow of the merge commit a result.

green: it ended with success. red_ours: a failure that exists only since the merge. red_other: the same failures
exist without it. unknown: every other case, and every doubt. A workflow that no push of these files starts has none.

GitHub is the only memory: a second try is seen in the attempts of the run, so a cut between two calls repeats
nothing.
"""
import re
import tempfile
import time
from collections import Counter
from datetime import datetime
from urllib.parse import quote

import keep_look
import keep_merge as km
import keep_proof as kp
from keep_failures import Seen, Unknown, compare
from keep_look import RED

ANY = "*"                           # stands for every workflow, when nobody could read which ones there are
WEIGHT = ("red_ours", "unknown", "red_other", "green")
NO_RUN, NO_END, POLL = 30 * 60, 90 * 60, 30
FAULTS = 3                          # read errors in a row, until the answer is unknown
# a workflow token that may write only these changes no code, package, page or release
TALK = ("checks", "issues", "pull-requests", "security-events", "statuses")
WALK, OLD = 100, 30 * 86400          # commits to look back; GitHub starts no run again that is older
_now, _sleep = time.time, time.sleep


def seconds(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


# --- which workflows does the merge start? ---

def starts(text, branch, files):
    """May a push of these files to this branch start the workflow? Only a filter that is read in full says no."""
    try:
        if keep_look.no_push_trigger(text):
            return False
        import yaml
        (on,) = [value for key, value in getattr(yaml.compose(text, Loader=yaml.SafeLoader), "value") if key.value == "on"]
        (push,) = [value for key, value in on.value if key.value == "push"]
        filters = [(key.value, [one.value for one in value.value]) for key, value in push.value]
        if len(dict(filters)) != len(filters) or not all(patterns for _, patterns in filters):
            return True
        filters = dict(filters)
        return _passes(filters, "branches", [branch]) and _passes(filters, "paths", files)
    except (keep_look.ReadError, *keep_look.BAD):
        return True


def _passes(filters, kind, names):
    chosen, left_out = filters.get(kind), filters.get(f"{kind}-ignore")
    if chosen and left_out:
        raise ValueError("both filters")
    if left_out:
        return any(not any(_glob(p).fullmatch(name) for p in left_out) for name in names)
    if not chosen:
        return True
    if all(p.startswith("!") for p in chosen):
        raise ValueError("only exclusions")
    rules = [(not p.startswith("!"), _glob(p.removeprefix("!"))) for p in chosen]
    # the last pattern that fits a name decides
    return any(next((yes for yes, form in reversed(rules) if form.fullmatch(name)), False) for name in names)


def _glob(pattern):
    if not re.fullmatch(r"[\w./ @*-]+", pattern):       # ? + [ ] have a meaning of their own there
        raise ValueError(f"pattern {pattern!r} is not read here")
    form = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.compile(form, re.DOTALL)


# --- may the job start it again? ---

def may_publish(text, test_secrets=()):
    """Why this workflow could deploy or publish, "" when nothing in it says so, None when only the token's default
    rights decide. A file that cannot be read is a reason.

    shortcut: a login that lies on a self-hosted runner is not seen; when a repo deploys that way, name the workflow."""
    try:
        keep_look.no_push_trigger(text)     # refuses what is no YAML
        import yaml
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        why = next(_publishes(root, {"GITHUB_TOKEN", *test_secrets}), "")
        return why if why or any(key.value == "permissions" for key, _ in root.value) else None
    except (keep_look.ReadError, RecursionError, *keep_look.BAD) as error:
        return f"it cannot be read: {error}"


def _publishes(node, known):
    if isinstance(node.value, str):
        parts = re.findall(r"\$\{\{(?:'[^']*'|[^'])*?\}\}", node.value)     # a quoted text may hold the end mark
        if len(parts) != node.value.count("${{"):
            yield "an expression in it has no clear end"
        for part in parts:
            for name in re.findall(r"(?<![\w.-])secrets(?![\w-])(?:\s*\.\s*([\w-]+))?", part, re.IGNORECASE):
                if name.upper() not in known:
                    yield f"it reads the secret {name or 'by a computed name'}"
        return
    for child in node.value:
        if not isinstance(child, tuple):
            yield from _publishes(child, known)
            continue
        key, value = child
        if key.value == "environment":
            yield "it names an environment"
        elif key.value == "permissions" and _writes(value):
            yield "its token may write"
        elif key.value == "uses" and ".github/workflows/" in value.value:
            yield "it calls another workflow"
        yield from _publishes(value, known)


def follows(text):
    """Does this workflow start when another one ends? A file that cannot be read may."""
    try:
        keep_look.no_push_trigger(text)
        import yaml
        return any(getattr(event, "value", "") == "workflow_run" for event in yaml.parse(text, Loader=yaml.SafeLoader))
    except keep_look.ReadError:
        return True


def _writes(rights):
    if isinstance(rights.value, str):
        return rights.value != "read-all"
    return any(right.value not in ("read", "none") and scope.value not in TALK for scope, right in rights.value)


class Main:
    """The commits of main up to `tip`, in an own clone."""

    def __init__(self, entry, tip, folder):
        self.path, self.branch = f"repos/{entry['github']}", entry["default_branch"]
        self.repeat, self.test_secrets = entry.get("repeat", ()), entry.get("test_secrets", ())
        self.git = ["git", "-C", str(kp._own_clone(kp._home(entry), folder))]
        self.url = f"https://github.com/{entry['github']}.git"
        self.fetch(tip)

    def fetch(self, what):
        kp._run([*self.git, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", self.url, what])

    def workflows(self, commit):
        names = kp._text([*self.git, "ls-tree", "--name-only", "-z", commit, "--", ".github/workflows/"]).split("\0")
        return [name for name in names if name.endswith((".yml", ".yaml"))]

    def before(self, commit):
        return kp._text([*self.git, "rev-parse", "--verify", f"{commit}^1"]).strip()

    def files(self, commit):
        return list(kp._changed(self.git[2], self.before(commit), commit))

    def text(self, commit, path):
        return kp._run([*self.git, "cat-file", "blob", f"{commit}:{path}"]).decode("utf-8", "replace")

    def runs(self, commit):
        return push_runs(self.path, self.branch, commit)

    def publishes(self, commit, path):
        if path not in self.repeat:         # a person read each file that is named there; the rest finds later changes
            return "keep-repos.json does not name it under repeat"
        self.fetch(self.branch)             # GitHub takes the followers from main as it is now
        for name in self.workflows("FETCH_HEAD"):
            if follows(self.text("FETCH_HEAD", name)):
                return f"{name} may start after it"
        why = may_publish(self.text(commit, path), self.test_secrets)
        if why is None:
            rights = km.api(f"{self.path}/actions/permissions/workflow")["default_workflow_permissions"]
            why = "" if rights == "read" else "its token may write"
        return why

    def newest_run(self, path, commit):
        """(commit, its run) of the workflow at this commit, or at the nearest earlier one when those between surely
        start none and change nothing in .github: then main is, for this workflow, still the same. Or (commit, None)."""
        for _ in range(WALK):
            run = self.runs(commit).get(path)
            if run:
                return commit, run
            files = self.files(commit)
            if any(f.startswith(".github/") for f in files) or starts(self.text(commit, path), self.branch, files):
                break
            commit = self.before(commit)
        return commit, None


class Merge(Main):
    """One merge commit on main: `first` is main without it, `expected` the workflows that its push starts."""

    def __init__(self, entry, commit, merged_at, failed, folder):
        super().__init__(entry, commit, folder)
        self.commit, self.at, self.failed = commit, seconds(merged_at), failed or {}
        self.first, files = self.before(commit), self.files(commit)
        self.expected = [n for n in self.workflows(commit) if starts(self.text(commit, n), self.branch, files)]


def push_runs(path, branch, commit):
    """{workflow: its newest run} for the pushes of this commit to main."""
    rows = [r for r in km.api_all(f"{path}/actions/runs?head_sha={commit}&event=push&per_page=100", "workflow_runs")
            if (r["head_sha"], r["head_branch"], r["event"]) == (commit, branch, "push")]
    return {r["path"]: r for r in sorted(rows, key=km._started)}


# --- one workflow ---

class Flow:
    """step() asks GitHub once: (result, words), or None while the answer is still on its way."""

    def __init__(self, merge, path):
        self.merge, self.path = merge, path
        self.asked = {}             # {run: (the attempt that ended, when its next one was asked for)}
        self.waits = None           # since when another run on main holds up a second try
        self.mine, self.mine_of = None, 0   # what failed after the merge, and in which attempt
        self.base = None            # the commit without the merge whose run is compared

    def step(self, run):
        if run is None:
            if _now() - self.merge.at > NO_RUN:
                raise Unknown("no run 30 minutes after the merge")
            return None
        ended = self._ended(run)
        if ended != "red":
            return ended and ("green", "success")
        if self.mine_of != run["run_attempt"]:
            self.mine, self.mine_of = self._read(run), run["run_attempt"]
        return self._whose()

    def _ended(self, run):
        """"success" or "red" after at most one second try for each kind of bad end; None while it runs."""
        attempt, since = self.asked.get(run["id"], (0, 0))
        if run["status"] != "completed" or run["run_attempt"] <= attempt:
            if _now() - max(seconds(run["run_started_at"]), since) > NO_END:
                raise Unknown("no end after 90 minutes")
            return None
        if run["conclusion"] == "success":
            return "success"
        kind = "red" if run["conclusion"] in RED else run["conclusion"]
        if kind not in ("red", "cancelled"):
            raise Unknown(f"it ended as {kind}")
        before = [a["conclusion"] for a in self._attempts(run)]
        if kind == "red" and any(c in RED for c in before):
            return "red"
        if kind == "cancelled" and "cancelled" in before:
            raise Unknown("cancelled twice")
        return self._again(run, "rerun-failed-jobs" if kind == "red" else "rerun")

    def _attempts(self, run):
        """The earlier tries of this run."""
        return [km.api(f"{self.merge.path}/actions/runs/{run['id']}/attempts/{n}") for n in range(1, run["run_attempt"])]

    def _again(self, run, how):
        """Start it again, but only while no other run works on main: the newest one would be cancelled for ours.
        Never one that could deploy or publish: an old commit would then replace newer work."""
        why = self.merge.publishes(run["head_sha"], self.path)
        if why:
            raise Unknown(f"{run['conclusion']}, and the job does not start it again, because {why}")
        rows = km.api(f"{self.merge.path}/actions/workflows/{run['workflow_id']}/runs?"
                      f"branch={quote(self.merge.branch, safe='')}&per_page=100")["workflow_runs"]
        if any(r["status"] != "completed" and r["id"] != run["id"] for r in rows):
            self.waits = self.waits or _now()
            if _now() - self.waits > NO_END:
                raise Unknown("other runs on main left no room for a second try")
            return
        self.waits = None
        kp._run(["gh", "api", "-X", "POST", f"{self.merge.path}/actions/runs/{run['id']}/{how}"])
        self.asked[run["id"]] = run["run_attempt"], _now()
        print(f"{self.path}: asked for {how} of run {run['id']}", flush=True)

    def _whose(self):
        """Compare with the same workflow on the commit before the merge, run again after it."""
        self.base = self.base or self.merge.first
        self.base, run = self.merge.newest_run(self.path, self.base)
        if run is None:
            raise Unknown(f"red, and there is no run without the merge to compare with, back to {self.base[:8]}")
        attempt, since = self.asked.get(run["id"], (0, 0))
        # its tries since the merge; the first one of a run is never ours
        fresh = [a for a in [*self._attempts(run), run][1:] if seconds(a["run_started_at"]) > self.merge.at]
        if not fresh and run["status"] == "completed" and not attempt:
            if run["conclusion"] in RED:
                found = self._compare(run)
                if found[0] == "red_other":
                    return found
            if _now() - seconds(run["created_at"]) > OLD:
                raise Unknown("red, and the run before the merge is older than 30 days, so GitHub cannot repeat it")
            return self._again(run, "rerun")
        if run["status"] != "completed" or run["run_attempt"] <= attempt:
            if _now() - max(seconds(run["run_started_at"]), since) > NO_END:
                raise Unknown("red, and the run on the commit before the merge has no end after 90 minutes")
            return None
        if run["conclusion"] == "cancelled" and [a["conclusion"] for a in fresh].count("cancelled") == 1:
            return self._again(run, "rerun")
        if run["conclusion"] not in ("success", *RED):
            raise Unknown(f"red, and the run on the commit before the merge ended as {run['conclusion']}")
        return self._compare(run)

    def _compare(self, run):
        known = {(job, step) for job, steps in self.merge.failed.get(self.path, {}).get("jobs", {}).items()
                 for step in steps}
        return compare(self.mine, self._read(run), known)

    def _read(self, run):
        return Seen(self.merge.path, run, self.merge.text(run["head_sha"], self.path))


# --- all of them ---

def judge(merge, end):
    """{workflow: (result, words)}, at the latest at `end`. Empty: no push workflow takes these files."""
    results, flows, faults, runs, tries = {}, {}, Counter(), {}, {}
    known = dict.fromkeys(merge.expected)       # and each workflow that was seen: it stays until it has a result
    while True:
        try:
            runs, faults[""] = merge.runs(merge.commit), 0
            known.update(dict.fromkeys(runs))
        except keep_look.BAD as error:
            runs, faults[""] = None, faults[""] + 1
            words = f"not read: {error}"
        for path, run in (runs or {}).items():      # someone started it again: only its newest try counts
            if results.get(path, ("",))[0] in ("green", "red_other") and tries[path] != (run["id"], run["run_attempt"]):
                del results[path]
        left = [p for p in known if p not in results]
        for path in left if runs is not None else ():
            run = (runs or {}).get(path)
            found = _ask(flows.setdefault(path, Flow(merge, path)), run, faults)
            if found:
                results[path], tries[path] = found, run and (run["id"], run["run_attempt"])
                print(f"{path}: {found[0]}, {found[1]}", flush=True)
        left = [p for p in known if p not in results]
        if runs is not None:
            words = "no answer yet"
            # one that is ours decides at once: main waits for the way back
            if not left or any(r[0] == "red_ours" for r in results.values()):
                return results | {path: ("unknown", words) for path in left}
        if faults[""] >= FAULTS or _now() >= end:
            return results | {path: ("unknown", words) for path in left or ([ANY] if runs is None else [])}
        _sleep(POLL)


def _ask(flow, run, faults):
    try:
        found = flow.step(run)
        faults[flow.path] = 0
        return found
    except Unknown as error:
        return "unknown", str(error)
    except keep_look.BAD as error:
        faults[flow.path] += 1
        return ("unknown", f"not read: {error}") if faults[flow.path] >= FAULTS else None


def one_result(results):
    said = {result for result, _ in results.values()}
    return next((word for word in WEIGHT if word in said), "no_run_expected")


def green_tip(entry, causes):
    """(tip of main, {workflow: the commit of its newest run}) when each of these workflows is green there, or None."""
    path, branch = f"repos/{entry['github']}", entry["default_branch"]

    def tip():
        return km.api(f"{path}/git/ref/heads/{branch}")["object"]["sha"]

    commit = tip()
    if not causes or ANY in causes:
        return None
    runs = push_runs(path, branch, commit)
    found = {c: (commit, runs[c]) for c in causes if c in runs}
    if len(found) < len(causes):
        with tempfile.TemporaryDirectory(prefix="keep-tip-", ignore_cleanup_errors=True) as folder:
            main = Main(entry, commit, folder)
            found |= {c: main.newest_run(c, commit) for c in causes if c not in found}
    good = all(run and (run["status"], run["conclusion"]) == ("completed", "success") for _, run in found.values())
    return (commit, {c: at for c, (at, _) in found.items()}) if good and tip() == commit else None
