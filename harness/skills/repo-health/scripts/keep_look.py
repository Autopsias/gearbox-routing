"""`keep.py look`: what is off now in each repo of keep-repos.json. Reads only, writes nothing.

Each state is ok, off or not checked. "ok" needs every read behind it to be whole and without
an error. No error and no cut list is ever explained away: a part of a list may only say "off".
"""
import base64
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote

import accepted
import keep_call
import keep_repos
from common import loads

OK, OFF, NOT_CHECKED = "ok", "off", "not checked"
STATES = ("main", "updates", "alerts", "issues", "job")
CALL_TIMEOUT, TOTAL_SECONDS, RETRIES = 30, 170, 3
MAX_PAGES, LIST_LIMIT, ROLLUP_LIMIT = 10, 200, 100
FOLDER_LIMIT = 1000         # GitHub names no more files of one folder, and does not say so
# Events that no push starts. Any other name, known or not, may be push-started.
NOT_PUSH = ("schedule", "workflow_dispatch", "repository_dispatch", "workflow_call",
            "pull_request", "pull_request_target", "release", "issues", "issue_comment")
# GitHub's own jobs that do not test the commit. Its other ones (CodeQL) do.
NOT_CHECKS = ("dynamic/dependabot/", "dynamic/dependency-graph/")
RED = ("failure", "timed_out", "startup_failure")
BOTS = ("app/dependabot", "app/renovate", "dependabot", "renovate")
PR_FIELDS = ("number,title,author,headRefName,createdAt,mergeable,statusCheckRollup,"
             "closingIssuesReferences,isCrossRepository")
# What a read or an answer of the wrong shape can raise.
BAD = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError)


class ReadError(Exception):
    pass


def _run(argv, timeout):
    # timeout-ok: Reader.call() catches it; it calls this as self.run, a name the check cannot follow
    p = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                       timeout=timeout, env=keep_call.env())
    return p.returncode, p.stdout, p.stderr


class Reader:
    """Every outside read goes through here: GitHub GETs and read-only git."""

    def __init__(self, run=_run, seconds=TOTAL_SECONDS, pause=1.0):
        self.run, self.pause = run, pause
        self.deadline = time.monotonic() + seconds

    def call(self, argv):
        """stdout of the command. A network fault is retried RETRIES times."""
        for attempt in range(RETRIES + 1):
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise ReadError("the time for the whole read is used up")
            status = None
            try:
                rc, out, err = self.run(argv, min(CALL_TIMEOUT, left))
            except subprocess.TimeoutExpired:
                cause = "timeout"
            except OSError as error:
                raise ReadError(f"{argv[0]} could not run: {error}") from error
            else:
                # git exits 0 and only warns when it leaves a broken ref out of a list.
                if rc == 0 and not (argv[0] == "git" and err.strip()):
                    return out
                found = re.search(r"HTTP (\d{3})", err)
                status = int(found[1]) if found else None
                said = err.strip().split("\n")
                cause = clean(next((s for s in said if "HTTP" in s), said[-1])) or f"exit {rc}"
                # A 4xx answer, or a limit, stays the same on a second try.
                if (status and status < 500) or "rate limit" in err.lower():
                    break
            if attempt < RETRIES:
                time.sleep(self.pause)
        raise ReadError(cause)

    def page(self, path):
        """(JSON body, next page URL or None)."""
        out = self.call(["gh", "api", "-i", path]).replace("\r\n", "\n")
        head, _, body = out.partition("\n\n")
        if not re.match(r"HTTP/\S+ 200\b", head):
            raise ReadError(f"no HTTP 200: {clean(head)[:40]}")
        more = re.search(r'(?im)^link:.*?<([^>]+)>;\s*rel="next"', head)
        return loads(body), more and more[1]

    def get(self, path):
        return self.page(path)[0]

    def all(self, path, key=None):
        """Every row of a list endpoint. With `key`, the count that GitHub names must match."""
        rows = []
        for _ in range(MAX_PAGES):
            data, path = self.page(path)
            got = data[key] if key else data
            if not isinstance(got, list):
                raise ReadError("the answer is not a list")
            rows += got
            if not path:
                if key and data["total_count"] != len(rows):
                    raise ReadError(f"cut list: {len(rows)} of {data['total_count']} {key}")
                return rows
        raise ReadError(f"cut list: more than {MAX_PAGES} pages")

    def listing(self, kind, repo, fields):
        """`gh pr list` / `gh issue list` of open rows."""
        rows = loads(self.call(["gh", kind, "list", "-R", repo, "--state", "open",
                                "--limit", str(LIST_LIMIT), "--json", fields]))
        if not isinstance(rows, list):
            raise ReadError("the answer is not a list")
        if len(rows) >= LIST_LIMIT:
            raise ReadError(f"cut list: {kind} list filled the limit of {LIST_LIMIT}")
        return rows


def clean(text):
    """Titles and messages come from outside: no control characters on the terminal."""
    return "".join(c for c in str(text) if c.isprintable())[:200]


def result(state, lines=()):
    return {"state": state, "lines": list(lines)}


def age_days(stamp):
    return (datetime.now(timezone.utc) - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).days


# --- may a missing run be excused? Only by a file whose every trigger is read and known. ---

def no_push_trigger(text):
    """True only when no push to a branch starts any trigger of this workflow file.

    The node tree, not the loaded dict: a dict drops a repeated key and turns `on` into True.
    Branch and path filters are not judged.
    """
    try:
        import yaml
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except ImportError as error:
        raise ReadError("workflow file not read: PyYAML is missing") from error
    except (yaml.YAMLError, RecursionError) as error:
        raise ReadError(f"workflow file is not valid YAML: {error}") from error
    if not isinstance(root, yaml.MappingNode):
        return False
    on = [value for key, value in root.value if key.value == "on"]
    if len(on) != 1 or not on[0].value:
        return False
    if isinstance(on[0], yaml.ScalarNode):
        return on[0].value in NOT_PUSH
    if isinstance(on[0], yaml.SequenceNode):
        return all(name.value in NOT_PUSH for name in on[0].value)
    # GitHub runs a `push` that holds tag filters and nothing else for no branch.
    return all(key.value in NOT_PUSH or (
        key.value == "push" and isinstance(value, yaml.MappingNode) and value.value
        and all(k.value in ("tags", "tags-ignore") and isinstance(v, yaml.SequenceNode) and v.value
                for k, v in value.value)) for key, value in on[0].value)


# --- the states ---

def workflow_files(reader, repo, head):
    """Path of every workflow file on this commit."""
    files = [f["path"] for f in reader.all(f"repos/{repo}/contents/.github/workflows?ref={head}")]
    if not 0 < len(files) < FOLDER_LIMIT:           # git keeps no empty folder
        raise ReadError(f"cut list: {len(files)} workflow files")
    return files


def workflow_file(reader, repo, path, head):
    data = reader.get(f"repos/{repo}/contents/{quote(path)}?ref={head}")
    raw = base64.b64decode(data["content"])
    if not raw or len(raw) != data["size"]:
        raise ReadError("workflow file is empty or cut")
    return raw.decode("utf-8")


def may_have_no_run(reader, repo, path, head):
    """Does no push start this workflow? None when the commit does not hold it at all."""
    if path.startswith("dynamic/"):             # GitHub's own jobs have no file to read
        return path.startswith(NOT_CHECKS)
    if path.startswith(".github/workflows/") and path not in workflow_files(reader, repo, head):
        return None
    return no_push_trigger(workflow_file(reader, repo, path, head))


def own(rows):
    """Runs of our branch, newest first. A fork's pull request from its own `main` is not one."""
    return sorted((r for r in rows if not r["event"].startswith("pull_request")),
                  key=lambda r: r["created_at"], reverse=True)


def finished(runs):
    return [r for r in runs if r["status"] == "completed" and r["conclusion"] in ("success", *RED)]


def red_line(name, done, cut):
    """How long the finished runs, newest first, have been red; "" when the newest is not."""
    if not done or done[0]["conclusion"] not in RED:
        return ""
    since = done[0]
    for run in done[1:]:
        if run["conclusion"] not in RED:
            break
        since = run
    at_least = "at least " if cut and since is done[-1] else ""
    return (f"{name}: red since {at_least}{since['created_at'][:10]}, last run "
            f"{done[0]['conclusion']} on {done[0]['head_sha'][:8]}")


def judge_workflow(reader, repo, branch, head, flow):
    """(state, line), or None when this workflow has nothing to say about the branch."""
    name = clean(flow["name"])
    url = (f"repos/{repo}/actions/workflows/{flow['id']}/runs?"
           f"branch={quote(branch, safe='')}&per_page=100&exclude_pull_requests=true")
    page = reader.get(url)
    runs = own(page["workflow_runs"])
    done, cut = finished(runs), page["total_count"] != len(page["workflow_runs"])
    red = red_line(name, done, cut)
    if red and done[0]["head_sha"] == head:
        return OFF, red
    if cut:
        # GitHub never gives a long history whole. Two short lists that are whole replace it:
        # the runs on the head, and the runs since the newest finished one.
        if done:
            since = quote(">=" + done[0]["created_at"])
            both = (reader.all(f"{url}&head_sha={head}", "workflow_runs")
                    + reader.all(f"{url}&created={since}", "workflow_runs"))
            # someone can start a run again between the two reads: its later row counts
            runs = own({run["id"]: run for run in both}.values())
            done = finished(runs)
        if not done:
            return NOT_CHECKED, f"{name}: cut list, no finished run found"
        red = red or red_line(name, done, cut)
    last = done[0] if done else None
    if not last or last["head_sha"] != head:
        why = f"{name}: no finished run for {head[:8]}"
        why += f"; before that, {red}" if red else \
            (f"; last green on {last['head_sha'][:8]}" if last else "")
        # A run on the head shows the commit started it, whatever the file seems to say.
        # When nothing ever finished, any run without a verdict leaves the question open.
        if any(r not in done and r["conclusion"] not in ("skipped", "neutral")
               and (r["head_sha"] == head or not last) for r in runs):
            return NOT_CHECKED, why
        excused = may_have_no_run(reader, repo, flow["path"], head)
        if excused is None:
            return None
        if not excused:
            return NOT_CHECKED, why
        if flow["state"] != "active":
            return NOT_CHECKED, f"{name}: {clean(flow['state'])}"
        if not last:
            return None
    if red:
        return OFF, red
    return OK, f"{name}: green on {last['head_sha'][:8]}"


def look_main(reader, repo, branch):
    head = reader.get(f"repos/{repo}/commits/{quote(branch, safe='')}")["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ReadError("the newest commit has no valid id")
    judged = []
    for flow in reader.all(f"repos/{repo}/actions/workflows?per_page=100", "workflows"):
        try:
            judged.append(judge_workflow(reader, repo, branch, head, flow))
        except (ReadError, *BAD) as error:
            judged.append((NOT_CHECKED, f"{clean(flow.get('name'))}: {clean(error)}"))
    judged = [j for j in judged if j]
    if not judged:
        return result(NOT_CHECKED, ["no workflow with a run to judge"])
    state = next(s for s in (OFF, NOT_CHECKED, OK) if any(j[0] == s for j in judged))
    # Red first, then unread; green workflows need no line unless all are green.
    lines = [line for s in (OFF, NOT_CHECKED) for got, line in judged if got == s]
    return result(state, lines or [line for _, line in judged])


def check_word(rollup):
    if not isinstance(rollup, list) or len(rollup) >= ROLLUP_LIMIT:
        return "checks not checked (no list, or a cut one)"
    words = [c.get("conclusion") or c.get("state") or c.get("status") for c in rollup]
    if any(w in (*(x.upper() for x in RED), "ERROR", "ACTION_REQUIRED") for w in words):
        return "checks fail"
    if not words:
        return "no checks"
    if all(w in ("SUCCESS", "NEUTRAL", "SKIPPED") for w in words):
        return "checks pass" if "SUCCESS" in words else "no checks ran"
    return "checks not finished"


def pulls(reader, repo):
    return reader.listing("pr", repo, PR_FIELDS)


def look_updates(reader, repo):
    lines = []
    for p in pulls(reader, repo):
        if (p["author"]["login"] in BOTS
                or p["headRefName"].startswith(("dependabot/", "renovate/"))):
            conflict = {"MERGEABLE": "no conflict", "CONFLICTING": "conflict"}.get(
                p["mergeable"], "conflict not checked")
            lines.append(f"#{p['number']} {age_days(p['createdAt'])} days, "
                         f"{check_word(p['statusCheckRollup'])}, {conflict}: "
                         f"{clean(p['title'])}")
    return result(OFF if lines else OK, [f"{len(lines)} open", *lines])


def _alert(kind, row):
    """(level, advisory ids, short name) of one alert."""
    if kind == "dependabot":
        advisory = row["security_advisory"]
        ids = [advisory.get("ghsa_id"), advisory.get("cve_id")]
        return advisory["severity"], ids, f"{row['dependency']['package']['name']} {ids[0]}"
    if kind == "code-scanning":
        rule = row["rule"]
        level = rule.get("security_severity_level") or rule.get("severity") or "unknown"
        return level, [rule.get("id")], f"code {rule.get('id')}"
    return "secret", [], f"secret {row['secret_type']}"


def look_alerts(reader, repo, path):
    rows, problems = accepted.load_rows(os.path.expanduser(path))
    levels, counts, lines, unread, taken = {}, [], [], [], 0
    for kind in ("dependabot", "code-scanning", "secret-scanning"):
        try:
            found = [_alert(kind, row) for row in
                     reader.all(f"repos/{repo}/{kind}/alerts?state=open&per_page=100")]
        except (ReadError, *BAD) as error:
            unread.append(f"{kind} not checked: {clean(error)}")
            continue
        counts.append(f"{kind}: {len(found)} open")
        for level, ids, name in found:
            if any(accepted.classify(rows, [("advisory", i)])[0] for i in ids if i):
                taken += 1
                continue
            levels[level] = levels.get(level, 0) + 1
            if level in ("critical", "high", "secret"):
                lines.append(clean(f"{level}: {name}"))
    # An unreadable risk list is a failed read too: never ok, though open alerts stay off.
    state = OFF if levels else NOT_CHECKED if unread or problems else OK
    total = f"{sum(levels.values())} open" + "".join(
        f", {n} {clean(level)}" for level, n in sorted(levels.items()))
    if unread and not levels:
        total = "no count for all sources"
    note = [f"{taken} left out as accepted risks"] if taken else []
    return result(state, [total, *counts, *note, *lines, *unread, *map(clean, problems)])


def look_issues(reader, repo):
    issues = reader.listing("issue", repo, "number,title,createdAt,url")
    if not issues:
        return result(OK, ["0 open without a pull request"])
    # GitHub's own links only: a "#5" in free text may be another project's number.
    named = {ref["url"] for p in pulls(reader, repo) for ref in p["closingIssuesReferences"]}
    lines = [f"#{i['number']} {age_days(i['createdAt'])} days: {clean(i['title'])}"
             for i in issues if i["url"] not in named]
    return result(OFF if lines else OK, [f"{len(lines)} open without a pull request", *lines])


def look_job(reader, repo):
    lines = [f"branch {clean(r['ref'].removeprefix('refs/heads/'))}" for r in
             reader.all(f"repos/{repo}/git/matching-refs/heads/keep/?per_page=100")]
    lines += [f"pull request #{p['number']}: {clean(p['title'])}" for p in pulls(reader, repo)
              if p["headRefName"].startswith("keep/") and not p["isCrossRepository"]]
    return result(OFF if lines else OK, lines or ["none open"])


def look_local_job(reader, path):
    out = reader.call(["git", "-C", os.path.expanduser(path), "for-each-ref",
                       "--format=%(refname)", "refs/heads", "refs/remotes"])
    refs = out.split()
    if not refs:
        return result(NOT_CHECKED, ["git named no branch at all"])
    lines = [f"branch {clean(r)}" for r in refs
             if re.match(r"refs/(heads|remotes/[^/]+)/keep/", r)]
    return result(OFF if lines else OK, lines or ["none open"])


def guarded(read, *args):
    try:
        return read(*args)
    except (ReadError, *BAD) as error:
        why = "" if isinstance(error, ReadError) else f"{type(error).__name__}: "
        return result(NOT_CHECKED, [why + clean(error)])


def look_repo(reader, entry):
    repo, branch = entry["github"], entry["default_branch"]
    local = repo is None
    if local:
        # A repo without a GitHub remote: its public export is read in its place.
        repo, branch = keep_repos.private()["exports"].get(entry["name"], (None, None))
    states = {}
    if repo:
        states["main"] = guarded(look_main, reader, repo, branch)
        states["updates"] = guarded(look_updates, reader, repo)
        states["alerts"] = guarded(look_alerts, reader, repo, entry["path"])
    else:
        for key in ("main", "updates", "alerts"):
            states[key] = result(NOT_CHECKED, ["no GitHub remote and no public export"])
    if local:
        states["issues"] = result(OK, ["none kept there"])
        states["job"] = guarded(look_local_job, reader, entry["path"])
    else:
        states["issues"] = guarded(look_issues, reader, repo)
        states["job"] = guarded(look_job, reader, repo)
    return {"name": entry["name"], "read_from": repo, "states": states}


def look(listing, reader=None):
    reader = reader or Reader()
    with ThreadPoolExecutor(max_workers=6) as pool:
        repos = list(pool.map(lambda e: look_repo(reader, e), listing["repos"]))
    return {"read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "repos": repos}


def render(report):
    out = [f"Read at {report['read_at']}"]
    for repo in report["repos"]:
        source = f" (read from {repo['read_from']})" if repo["read_from"] else ""
        out.append(f"\n{repo['name']}{source}")
        for key in STATES:
            state = repo["states"][key]
            out.append(f"  {key:<8}{state['state']}")
            out += [f"      {line}" for line in state["lines"]]
    return "\n".join(out)
