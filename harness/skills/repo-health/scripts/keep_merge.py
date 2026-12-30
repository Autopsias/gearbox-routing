"""keep.py merge: the only way the weekly job merges. A fixed list of conditions decides, never the agent.

Each condition answers (True, words) or (False, words). Any other answer and any fault is "unknown", and unknown
refuses. Everything is judged for one head commit onto one tip of the default branch; merge_when_green.py gets
both, so a merge of anything else is refused there.

Rows that this file writes (session s05 writes main_result, stop and stop_end for the same repo and pr):
  merge_intent  repo, pr, head, base, failed: {push workflow: {conclusion, jobs: {failed job: [failed steps]}}}
  merge_result  repo, pr, head, result: merged | not merged | open, merge: commit or null
  opened        when it brought a branch of the job up to date
  update_asked  repo, pr, head, comment: when it asked Dependabot to do that
"""
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import keep_call
import keep_log
import keep_proof as kp
import keep_repos
import keep_rules
from common import loads
from keep_helper import call_helper, result_on_github, stops
from keep_look import RED
from keep_proof import Refused

LIST_PATH = "skills/repo-health/keep-repos.json"
PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)/?")
RESERVE = timedelta(minutes=60)     # of the run, to watch main and take a bad merge back
REPO_MERGES, RUN_MERGES, RUN_CI = 3, 12, 40
WAIT_CHECKS, WAIT_FIRST, POLL = 90 * 60, 5 * 60, 30
HELPER_SECONDS = 5 * 60
GATE_SECONDS = 50 * 60
COMMITS_LIMIT = 250                 # GitHub names no more commits of one pull request
_sleep = time.sleep


def api(path, *more):
    return loads(kp._text(["gh", "api", path, *more]))


def api_all(path, key=None):
    """Every row of a list. With `key`, the count that GitHub names must match."""
    pages = api(path, "--paginate", "--slurp")
    rows = [row for page in pages for row in (page[key] if key else page)]
    if key and pages[0]["total_count"] != len(rows):
        raise Refused(f"cut list: {len(rows)} of {pages[0]['total_count']} {key}")
    return rows


def main_list():
    """keep-repos.json at the tip of main on GitHub, never a local copy."""
    repo = keep_repos.private()["list_repo"]
    tip = api(f"repos/{repo}/git/ref/heads/main")["object"]["sha"]
    return keep_repos.check(loads(kp._text(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                                            f"repos/{repo}/contents/{LIST_PATH}?ref={tip}"])))


class Case:
    """One pull request at one head, and what the conditions read about it."""

    def __init__(self, url, token, test, revert_of, folder):
        found = PR_URL.fullmatch(url)
        if not found:
            raise Refused("name the pull request by its full address: https://github.com/<owner>/<repo>/pull/<number>")
        self.github, self.number = found[1], int(found[2])
        self.token, self.test, self.revert_of, self.folder = token, test, revert_of, folder
        self.read_list()
        # without a listed entry condition 1 refuses; the local one only lets the other conditions be judged
        self.entry = self.listed or self._entry(keep_repos.load()["repos"])
        if not self.entry:
            raise Refused(f"{self.github} is not a repo of keep-repos.json, or it is excluded")
        self.path = f"repos/{self.entry['github']}"
        self.url = f"https://github.com/{self.entry['github']}/pull/{self.number}"
        self.key = (self.entry["name"], self.number)
        self.pr = self.read_pr()
        self.head, self.tip = self.pr["head"]["sha"], self.read_tip()
        self.dependabot = (self.pr["user"]["login"], self.pr["user"]["type"]) == ("dependabot[bot]", "Bot")
        self.foreign, self._change = False, None

    def read_list(self):
        self.repos, self.list_error = [], ""
        try:
            self.repos = main_list()["repos"]
        except (Refused, ValueError, KeyError, TypeError) as error:
            self.list_error = str(error)
        self.listed = self._entry(self.repos)

    def still_listed(self):
        """The owner can take the permission back while the helper works."""
        self.read_list()
        return self.listed == self.entry

    def _entry(self, repos):
        return next((e for e in repos if e["github"] and e["github"].lower() == self.github.lower()), None)

    def read_pr(self):
        return api(f"{self.path}/pulls/{self.number}")

    def read_tip(self):
        return api(f"{self.path}/git/ref/heads/{self.entry['default_branch']}")["object"]["sha"]

    def change(self):
        """(own clone, base, merge base, changed files), for this head only."""
        if not self._change:
            folder = Path(self.folder) / "change"
            folder.mkdir(exist_ok=True)
            work, base, start, head = kp.fetch(self.entry, self.number, tempfile.mkdtemp(dir=folder))
            if head != self.head:
                raise Refused("the head moved")
            changed = kp._changed(work, start, head)
            unseen = sorted(path for path, count in changed.items() if count is None)
            if unseen:
                raise Refused(f"the diff does not show the content of {unseen[0]}")
            files = {path: (_blob(work, start, path), _blob(work, head, path)) for path in changed}
            self._change = work, base, changed, files
        return self._change

    def commits(self):
        rows = api_all(f"{self.path}/pulls/{self.number}/commits?per_page=100")
        if not 0 < len(rows) < COMMITS_LIMIT or len(rows) != self.pr["commits"] or rows[-1]["sha"] != self.head:
            raise Refused("GitHub did not name every commit of this head")
        return rows

    def first_named(self, name, version):
        """Date of the first Dependabot commit that names this version, also one that a rebase replaced."""
        owner, repo = self.entry["github"].split("/")
        asked = ("query($owner:String!,$repo:String!,$number:Int!){repository(owner:$owner,name:$repo){"
                 "pullRequest(number:$number){timelineItems(itemTypes:[HEAD_REF_FORCE_PUSHED_EVENT],first:100){"
                 "nodes{... on HeadRefForcePushedEvent{beforeCommit{oid}}}}}}}")
        events = api("graphql", "-f", f"query={asked}", "-f", f"owner={owner}", "-f", f"repo={repo}",
                     "-F", f"number={self.number}")["data"]["repository"]["pullRequest"]["timelineItems"]["nodes"]
        ids = [c["sha"] for c in self.commits()] + [e["beforeCommit"]["oid"] for e in events if e.get("beforeCommit")]
        dates = []
        for sha in ids:
            commit = api(f"{self.path}/commits/{sha}")
            if by_dependabot(commit) and any(keep_rules.adds_pin(f["filename"], f.get("patch", ""), name, version)
                                             for f in commit["files"]):
                dates.append(datetime.fromisoformat(commit["commit"]["committer"]["date"].replace("Z", "+00:00")))
        if not dates:
            raise Refused(f"no Dependabot commit names {name} {version}")
        return min(dates)


def _blob(work, commit, path):
    if not kp._run(["git", "-C", str(work), "ls-tree", "--full-tree", commit, "--", path]):
        return None
    return kp._run(["git", "-C", str(work), "cat-file", "blob", f"{commit}:{path}"]).decode("utf-8")


def by_dependabot(commit):
    """A person can write any author into a commit; GitHub signs only what Dependabot itself made through it."""
    return ((commit.get("author") or {}).get("login") == "dependabot[bot]"
            and (commit.get("committer") or {}).get("login") == "web-flow"
            and commit["commit"]["verification"]["verified"] is True)


# --- the ten conditions ---

def mode(case):
    case.read_list()                # the owner can take the permission back while this runs
    if not case.listed:
        return False, f"the list on main does not allow it: {case.list_error or 'the repo is not there'}"
    if case.listed != case.entry:
        raise Refused("the entry of the repo in the list changed while this ran; start again")
    now, branch = case.read_pr(), case.listed["default_branch"]
    if case.listed["mode"] != "merge":
        return False, f"the repo has mode {case.listed['mode']}"
    if now["state"] != "open" or now["draft"] is not False:
        return False, "the pull request is not open, or it is a draft"
    if not now["base"]["ref"] == branch == now["base"]["repo"]["default_branch"]:
        return False, f"it goes to {now['base']['ref']}, not to the default branch"
    if now["title"] != case.pr["title"]:
        raise Refused("the title, which is the task of the review, changed while this ran")
    return True, f"mode merge, into {branch}"


def origin(case):
    if case.dependabot:
        others = [c["sha"][:8] for c in case.commits() if not by_dependabot(c)]
        case.foreign = bool(others)
        return not others, f"commits that are not of Dependabot: {', '.join(others)}" if others else "Dependabot"
    found = any((r["repo"], r["pr"], r["head"]) == (*case.key, case.head)
                for r in keep_log.read() if r["kind"] == "opened")
    return found, "opened by the job" if found else "the record has no opened row for this head"


def tests_and_rules(case):
    why = keep_rules.file_problems(case.change()[3], case.entry, case.dependabot)
    return not why, "; ".join(why) or "no guarded file, only new tests"


def versions(case):
    files = case.change()[3]
    why = keep_rules.version_problems(files, case.first_named)
    return not why, "; ".join(why) or f"{len(keep_rules.new_versions(files))} new versions, all old enough"


def proof(case):
    _, _, changed, files = case.change()
    if case.dependabot and keep_rules.only_versions(files):
        if keep_rules.is_small_update(files):
            return True, "a minor or patch update by Dependabot needs none"
        kind = "update"
    else:
        kind = kp.kind_of(changed)
    if kind == "code":
        if not case.test:
            return False, "a repair in code needs --test"
        found = kp.prove(case.entry, case.number, case.test)
        if found["holds"] is not True or not _same(case, found):
            return False, f"prove: {found['reason']}"
    # the title is the task: the reviewer sees no other words of the author
    found = kp.review(case.entry, case.number, case.pr["title"])
    return found["approved"] is True and _same(case, found), f"{kind}, review: {found['reason']}"


def _same(case, found):
    if (found["head"], found["base"]) != (case.head, case.tip):
        raise Refused("the head or main moved during the proof")
    return True


def tests_ran(case):
    wanted = case.entry["checks_proof"]
    if not wanted:
        return False, "the repo has no checks_proof"
    branch = case.pr["head"]["ref"]
    why = _tested_for_another(case, branch)
    if why:
        return False, why
    runs = [r for r in api_all(f"{case.path}/actions/runs?head_sha={case.head}&event=pull_request&per_page=100",
                               "workflow_runs")
            if (r["path"], r["head_sha"], r["head_branch"]) == (wanted["workflow"], case.head, branch)
            and r["head_repository"]["full_name"].lower() == case.github.lower()
            and r["created_at"] >= case.pr["created_at"]]       # an older run tested an older pull request
    if not runs:
        return False, f"no run of {wanted['workflow']}"
    ends = [j["conclusion"] or j["status"] for j in
            api_all(f"{case.path}/actions/runs/{max(runs, key=_started)['id']}/jobs?filter=latest&per_page=100", "jobs")
            if j["name"] == wanted["job"]]
    return bool(ends) and set(ends) == {"success"}, f"{wanted['job']}: {', '.join(ends) or 'absent'}"


def _tested_for_another(case, branch):
    """A run names its commit and branch, not for sure its pull request. So since this one was made, no other of the
    branch may have been open, and this one must always have gone to the same base."""
    owner = case.entry["github"].split("/")[0]
    rows = api_all(f"{case.path}/pulls?state=all&head={quote(f'{owner}:{branch}', safe='')}&per_page=100")
    numbers = sorted(r["number"] for r in rows if not r["closed_at"] or r["closed_at"] >= case.pr["created_at"])
    if numbers != [case.number]:
        return f"the pull requests of this branch since then are {numbers}"
    moved = [e["event"] for e in api_all(f"{case.path}/issues/{case.number}/events?per_page=100")
             if e["event"] in ("base_ref_changed", "automatic_base_change_succeeded")]
    return "the base branch of the pull request was changed" if moved else ""


def _started(run):
    """A second try of an old run keeps its id, but not its start."""
    return datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00")), run["id"]


def up_to_date(case):
    if case.read_pr()["head"]["sha"] != case.head:
        raise Refused("the head moved")
    tip = case.read_tip()
    if tip != case.tip:
        raise Refused("main moved while this ran; start again")
    behind = api(f"{case.path}/compare/{tip}...{case.head}")["behind_by"]
    if not isinstance(behind, int):
        raise Refused("GitHub did not compare the two commits")
    return behind == 0, f"{behind} commits behind main"


def own_gate(case):
    gate = case.entry["repo_gate"]
    if not gate:
        return True, "the repo has none"
    work = kp._own_clone(kp._home(case.entry), tempfile.mkdtemp(dir=case.folder))
    address, git = f"https://github.com/{case.entry['github']}.git", ["git", "-C", str(work)]
    kp._run([*git, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", address, case.tip])
    kp._run([*git, "remote", "set-url", "origin", address])
    kp._run([*git, "checkout", "--quiet", "--no-recurse-submodules", "--detach", case.tip])
    env = {k: v for k, v in keep_call.env().items() if not k.startswith("MERGE_PR_")}
    done = subprocess.run([str(work / gate), str(case.number), "--dry-run"], cwd=work, env=env, text=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          errors="replace", timeout=GATE_SECONDS)     # timeout-ok: judge() reads any fault as unknown
    last = " ".join(done.stdout.split())[-200:]
    # the gate reads the head itself, so its answer must name the one that is judged here
    named = re.search(rf"\b{case.head}\b", done.stdout) is not None
    return done.returncode == 0 and named, f"exit {done.returncode}: {last}"


def limits(case):
    if not case.token:
        return False, "no run token"
    lock = keep_log.check(case.token)
    left = datetime.fromisoformat(lock["end"]) - datetime.now(timezone.utc)
    rows, run = keep_log.read(), case.token[:8]
    start = max(n for n, r in enumerate(rows) if r["kind"] == "run_start" and r["run"] == run)
    rows = rows[start:]
    merges = [r["repo"] for n, r in enumerate(rows) if r["kind"] == "merge_intent" and not any(
        later["kind"] == "merge_result" and later["result"] == "not merged"
        and (later["repo"], later["pr"], later["head"]) == (r["repo"], r["pr"], r["head"]) for later in rows[n:])]
    here, runs = merges.count(case.entry["name"]), _ci_runs(case, rows)
    ok = here < REPO_MERGES and len(merges) < RUN_MERGES and runs < RUN_CI and left >= RESERVE
    return ok, f"{here} merges here, {len(merges)} in all, {runs} CI runs, {int(left.total_seconds() // 60)} minutes left"


def _ci_runs(case, rows):
    """CI runs on each commit that the job brought to GitHub in this run, and on each branch of Dependabot since the
    job first asked for an update there: Dependabot can replace a head before anyone reads it."""
    names = {e["name"]: e["github"] for e in (case.repos or keep_repos.load()["repos"])}
    commits, asked = set(), {}
    for r in rows:
        if r["kind"] == "opened" and r["pr"]:
            commits.add((names[r["repo"]], r["head"]))
        elif r["kind"] == "merge_intent":       # the record may still call an accepted merge open
            now = api(f"repos/{names[r['repo']]}/pulls/{r['pr']}")
            if now["merged"]:
                commits.add((names[r["repo"]], now["merge_commit_sha"]))
        elif r["kind"] == "update_asked":
            asked.setdefault((names[r["repo"]], r["pr"]), r["at"])
    wanted = [(repo, f"head_sha={sha}") for repo, sha in commits]
    for (repo, number), since in asked.items():
        branch = api(f"repos/{repo}/pulls/{number}")["head"]["ref"]
        wanted.append((repo, f"branch={quote(branch, safe='')}&created={quote('>=' + since, safe='')}"))
    return sum(api(f"repos/{repo}/actions/runs?{which}&per_page=1")["total_count"] for repo, which in wanted)


def no_stop(case):
    why = stops(case.key, case.revert_of)
    return not why, "; ".join(why) or "no stop, no open merge"


CONDITIONS = {1: mode, 2: origin, 3: tests_and_rules, 4: versions, 5: proof, 6: tests_ran, 7: up_to_date,
              8: own_gate, 9: limits, 10: no_stop}
COSTLY = (5, 8)                     # up to 45 minutes; every other condition is judged again after them
REVERT = (1, 2, 6, 7, 8, 10)        # the least that any merge needs; a revert may leave out the others


def judge(case, numbers):
    """{number: (True | False | None, words)}. None is unknown."""
    results = {}
    for number in sorted(numbers, key=lambda n: (n in COSTLY, n)):
        try:
            ok, why = CONDITIONS[number](case)
            results[number] = (ok if ok is True or ok is False else None, str(why))
        except Exception as error:  # noqa: BLE001 - any fault is unknown, and unknown refuses
            results[number] = (None, f"{type(error).__name__}: {error}")
        ok, why = results[number]
        word = {True: "yes", False: "NO", None: "UNKNOWN"}[ok]
        print(f"{number:>2} {CONDITIONS[number].__name__:<16}{word:<8}{''.join(c if c.isprintable() else ' ' for c in why)[:600]}",
              flush=True)
    return results


def failing(results):
    return {number for number, (ok, _) in results.items() if ok is not True}


# --- the merge ---

def merge(token, url, test=None, dry_run=False, conditions=tuple(CONDITIONS), revert_of=None, head=None):
    """"merged", "not merged", "open", "refused", "wait", or in a dry run "would merge" or "refused".

    `revert_of` is the (repo, pr) of a recorded merge. Its caller must have proved that this pull request is the
    exact revert of it at `head`; only then may conditions of REVERT be the whole list.
    """
    conditions = tuple(conditions)      # it is read more than once
    if not set(REVERT if revert_of else CONDITIONS) <= set(conditions) <= set(CONDITIONS):
        raise ValueError("the list of conditions is not complete")
    with tempfile.TemporaryDirectory(prefix="keep-merge-", ignore_cleanup_errors=True) as folder:
        if dry_run:
            case = Case(url, token, test, revert_of, folder)
            wait_for_checks(case, time.time() + WAIT_CHECKS)
            return "refused" if failing(judge(case, conditions)) else "would merge"
        with keep_log.running(token) as lock, keep_log.one_merge():
            case = Case(url, token, test, revert_of, folder)
            if head and case.head != head:
                raise Refused("the head moved after its proof")
            # a revert has no reserve to keep: it is what the reserve is for
            end = datetime.fromisoformat(lock["end"]).timestamp() - (RESERVE.total_seconds() if 9 in conditions else 0)
            wait_for_checks(case, min(time.time() + WAIT_CHECKS, end))
            results = judge(case, conditions)
            bad, update = failing(results), update_needed(case, results)
            if bad and not update:
                return "refused"
            failed = None if bad else failed_on_main(case)
            print("again, directly before the first write:")
            results = judge(case, [n for n in conditions if n not in COSTLY])
            if failing(results) != bad or update_needed(case, results) != update:
                return "refused"
            if update:
                return merge_main_into_branch(case) if update == "merge" else ask_dependabot(case, update)
            deadline = min(time.time() + HELPER_SECONDS, end)
            keep_log.append("merge_intent", run=token[:8], repo=case.key[0], pr=case.number, head=case.head,
                            base=case.tip, failed=failed)
            call_helper(case, deadline)
            result, commit = result_on_github(case)
            keep_log.append("merge_result", run=token[:8], repo=case.key[0], pr=case.number, head=case.head,
                            result=result, merge=commit)
            return result


def wait_for_checks(case, deadline):
    """Return when every run and check of this head ended, or at the deadline: condition 6 then refuses."""
    first, wanted = time.time() + WAIT_FIRST, (case.entry["checks_proof"] or {}).get("job")
    while True:
        now = case.read_pr()
        if now["state"] != "open" or now["head"]["sha"] != case.head:
            raise Refused("the pull request is not open, or its head moved")
        runs = api_all(f"{case.path}/actions/runs?head_sha={case.head}&per_page=100", "workflow_runs")
        checks = api_all(f"{case.path}/commits/{case.head}/check-runs?per_page=100", "check_runs")
        ended = all(r["status"] == "completed" for r in [*runs, *checks])
        # a new head has no checks yet, and a workflow can show its jobs late
        if ended and (wanted in [c["name"] for c in checks] or time.time() >= first) or time.time() >= deadline:
            return
        _sleep(POLL)


def failed_on_main(case):
    """The newest run of each push workflow on the tip of main, with its failed jobs and steps."""
    runs = [r for r in api_all(f"{case.path}/actions/runs?head_sha={case.tip}&event=push&per_page=100",
                               "workflow_runs") if r["head_branch"] == case.entry["default_branch"]]
    newest = {run["path"]: run for run in sorted(runs, key=_started)}
    found = {}
    for path, run in newest.items():
        jobs = api_all(f"{case.path}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100", "jobs") \
            if run["conclusion"] in RED else []
        found[path] = {"conclusion": run["conclusion"], "jobs": {
            j["name"]: [s["name"] for s in j["steps"] if s["conclusion"] in RED]
            for j in jobs if j["conclusion"] in RED}}
    return found


# --- a head that is behind main ---

def update_needed(case, results):
    """The only write to GitHub after a refusal: "merge" of main into the job's own branch, or one comment. Or ""."""
    bad = failing(results)
    if any(results[n][0] is not False for n in bad):
        return ""
    if bad == {7}:
        return "@dependabot rebase" if case.dependabot else "merge"
    return "@dependabot recreate" if case.dependabot and case.foreign and bad in ({2}, {2, 7}) else ""


def ask_dependabot(case, comment):
    row = {"run": case.token[:8], "repo": case.key[0], "pr": case.number, "head": case.head, "comment": comment}
    if not any(all(r.get(k) == v for k, v in row.items()) for r in keep_log.read() if r["kind"] == "update_asked"):
        keep_log.append("update_asked", **row)
        kp._run(["gh", "api", f"{case.path}/issues/{case.number}/comments", "-f", f"body={comment}"])
    print(f"asked: {comment}")
    return "wait"


def merge_main_into_branch(case):
    branch = case.pr["head"]["ref"]
    if not (kp.BRANCH.fullmatch(branch) or kp.HEALTH_BRANCH.fullmatch(branch)):
        raise Refused(f"{branch} is not a branch of the job")
    work, base, changed, _ = case.change()
    if base != case.tip:
        raise Refused("main moved while this ran; start again")
    git = ["git", "-C", str(work)]
    who = kp._text([*git, "show", "-s", "--no-show-signature", "--format=%an%n%ae", case.head]).split("\n")
    tree = kp._text([*git, "merge-tree", "--write-tree", case.head, base]).strip()   # fails on a conflict
    head = kp._text([*git, "-c", f"user.name={who[0]}", "-c", f"user.email={who[1]}", "commit-tree", tree,
                     "-p", case.head, "-p", base, "-m", f"Merge {case.entry['default_branch']} into {branch}"]).strip()
    # the row comes first: a commit of the job on GitHub without it would look like the work of another person
    keep_log.append("opened", run=case.token[:8], repo=case.key[0], branch=branch, pr=case.number, head=head,
                    repair=kp.kind_of(changed))
    address = kp.check_push_address(case.entry, kp._home(case.entry))
    # not forced: when the branch moved, git refuses
    kp._run([*git, "push", "--no-follow-tags", "--recurse-submodules=no", address, f"{head}:refs/heads/{branch}"])
    print(f"brought {branch} up to date: {head[:8]}")
    return "wait"
