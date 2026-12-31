#!/usr/bin/env python3
"""merge_when_green.py <pr number or URL> [--repo owner/name] [--expect-head sha] [--expect-base branch] [--expect-base-sha sha] [--dry-run] — merge a pull request only when every check is green.

THE RULE: MERGE only when the PR's exact head commit has >=1 check, every expected workflow has a completed pull_request run on that commit, and every check concluded success (`skipped`/`neutral` count only when >=1 other check succeeded). Everything else is NO MERGE (zero checks, unfinished/red workflow, failure/cancel/timeout/action_required, draft, conflict, CHANGES_REQUESTED, DIRTY/BLOCKED/UNSTABLE/UNKNOWN, head moved, head==default).
--expect-head/--expect-base/--expect-base-sha refuse if head, base, or base tip (read from branch, not baseRefOid) moved, including after a land-hold wait. Without --expect-head, a folder with commits on top of the head refuses, and the first failed job ends the wait (its name and the jobs that still run are printed).
Never uses `gh pr merge --auto` (AST-tested). "Base branch was modified" retries up to 3 rounds (unless --expect-base-sha -> exit 3).
Exit codes: 0 merged (or --dry-run) | 1 NO MERGE | 2 timeout | 3 gh/usage error | 4 merge requested, not MERGED yet (merge queue; exit 1 with --expect-base-sha).
LAND HOLD: waits inside --timeout while a live .reservation.json or land .lock exists in any lock folder listed by ~/.gearbox-state/land-holds/<owner>__<repo>.json (LAND_HOLD_DIR overrides), then re-reads and re-checks. Unreadable hold fails open; --no-land-wait/--dry-run skip wait.
Logs one JSON line per run to ~/.gearbox-state/merge-when-green.jsonl (MERGE_WHEN_GREEN_LOG overrides). Owner decisions: 2026-11-12 always merge when green; 2026-11-22 merged gearbox deploys at once, app deploys/releases stay explicit.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

OK = ("success", "skipped", "neutral")
STATE_OK = ("CLEAN", "HAS_HOOKS", "BEHIND")
METHODS = (("squashMergeAllowed", "--squash"), ("mergeCommitAllowed", "--merge"), ("rebaseMergeAllowed", "--rebase"))
_now, _sleep = time.time, time.sleep


class GhError(Exception):
    pass


class Refused(GhError):  # a precondition read before a gh attempt failed: never retried
    pass


# 6 retries over ~5.5 min for multi-minute TLS handshake blips (2026-11-29: PR #290, #299); no extra wait when green
RETRY_DELAYS = (10, 20, 40, 60, 90, 120)
TRANSIENT = re.compile(r"HTTP (?:5\d\d|499)|timeout|error connecting|connection (reset|refused)|network is unreachable|unexpected EOF", re.I)


def gh(*args, quiet404=False, before=None):
    """`before()` runs ahead of EVERY attempt, retries too; reasons it returns refuse the call (Refused)."""
    for delay in (*RETRY_DELAYS, None):
        if before and (why := before()):
            raise Refused("; ".join(why))
        try:
            r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            if delay is None:
                raise
            _sleep(delay)
            continue
        if r.returncode == 0:
            return r.stdout
        if quiet404 and "404" in r.stderr:
            return ""
        retry_read = r.stderr.startswith('Get "') and "can't assign requested address" in r.stderr
        if delay is None or not (retry_read or TRANSIENT.search(r.stderr)):
            raise GhError(f"gh {' '.join(args[:3])} failed: {r.stderr.strip()[:200]}")
        _sleep(delay)


def lines(text):
    return [json.loads(x) for x in text.split("\n") if x.strip()]


_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
from _merge_attempts import first_red, repeat_is_due, report_retries, switch_hint  # noqa: E402
from _merge_overlap import local_ahead, overlap_refusals  # noqa: E402
from _merge_plan import lock_dirs, plan_refusals  # noqa: E402
from _workflow_yaml import _glob_match, _on_block, _path_filters, _paths_match, _strip_comments, is_expected  # noqa: E402, F401


def expected_workflows(repo, sha, pr=None):
    """Paths of the workflow files at `sha` that can start a pull_request run for this pull request: the
    `on:` block (never a comment or a job step) names pull_request, and any `paths:` filter (including
    ordered `!` negations) matches a changed file.
    shortcut: `paths-ignore` is not read, so the workflow stays expected (fail closed)."""
    listing = gh("api", f"repos/{repo}/contents/.github/workflows?ref={sha}", "--jq",
                 '.[]|select(.name|test("\\\\.ya?ml$"))|.path', quiet404=True)
    changed = gh("api", "--paginate", f"repos/{repo}/pulls/{pr}/files?per_page=100", "--jq", ".[].filename").split() if pr else []
    return [path for path in listing.split()
            if is_expected(gh("api", "-H", "Accept: application/vnd.github.raw", f"repos/{repo}/contents/{path}?ref={sha}"), changed)]


def workflow_runs(repo, sha):
    return lines(gh("api", "--paginate", f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100", "--jq",
                    ".workflow_runs[]|{id,path,event,status,conclusion,run_attempt,created_at}"))


def run_outcome(r):
    return r["conclusion"] or "pending" if r["status"] == "completed" else "pending"


def read_checks(repo, sha):
    runs = lines(gh("api", "--paginate", f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "--jq",
                    ".check_runs[]|{name,status,conclusion}"))
    checks = [{"name": r["name"], "outcome": run_outcome(r)} for r in runs]
    stat = lines(gh("api", "--paginate", f"repos/{repo}/commits/{sha}/status?per_page=100", "--jq",
                    ".statuses[]|{context,state}"))
    smap = {"success": "success", "pending": "pending"}
    return checks + [{"name": s["context"], "outcome": smap.get(s["state"], "failure")} for s in stat]


def blocking_reviewers(repo, pr):
    revs = lines(gh("api", "--paginate", f"repos/{repo}/pulls/{pr}/reviews?per_page=100", "--jq",
                    ".[]|{user:.user.login,state}"))
    decision = {}
    for r in revs:
        if r["state"] in ("APPROVED", "CHANGES_REQUESTED"):
            decision[r["user"]] = r["state"]
        elif r["state"] == "DISMISSED":
            decision.pop(r["user"], None)
    return sorted(u for u, s in decision.items() if s == "CHANGES_REQUESTED")


def snapshot(repo, pr, expected, reported=None):
    p = json.loads(gh("pr", "view", str(pr), "--repo", repo, "--json",
                      "isDraft,mergeStateStatus,mergeable,headRefOid,headRefName,baseRefName,state"))
    checks = read_checks(repo, p["headRefOid"])
    runs = workflow_runs(repo, p["headRefOid"])
    # Only the newest pull request run per workflow decides.
    latest = {r["path"]: r for r in sorted(runs, key=lambda r: r.get("id") or 0) if r["event"] == "pull_request"}
    report_retries(repo, latest.values(), reported)
    done = {w: latest[w] for w in expected if w in latest and latest[w]["status"] == "completed"}
    return {"pr": p, "checks": checks, "blockers": blocking_reviewers(repo, pr), "runs": runs, "overlap": overlap_refusals(gh, repo, pr, p["baseRefName"], runs),
            "plan": plan_refusals(repo, pr, p), "missing": [w for w in expected if w not in done],
            "bad_runs": [f"{w}={r.get('conclusion')}" for w, r in done.items() if r.get("conclusion") not in OK]}


def settled(s):
    return (not s["missing"] and s["pr"]["mergeStateStatus"] != "UNKNOWN"
            and all(c["outcome"] != "pending" for c in s["checks"]))


def required_status_checks(repo, branch):
    """Required check contexts from branch protection and rulesets; [] when none are configured."""
    contexts = set()
    prot = gh("api", f"repos/{repo}/branches/{branch}/protection/required_status_checks", quiet404=True)
    if prot.strip():
        data = json.loads(prot)
        if isinstance(data, dict):
            contexts.update(c for c in (data.get("contexts") or []) if isinstance(c, str) and c)
            contexts.update(c["context"] for c in (data.get("checks") or []) if isinstance(c, dict) and c.get("context"))
    rules = gh("api", f"repos/{repo}/rules/branches/{branch}", quiet404=True)
    if rules.strip():
        for rule in json.loads(rules):
            if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
                for c in ((rule.get("parameters") or {}).get("required_status_checks") or []):
                    if isinstance(c, dict) and c.get("context"):
                        contexts.add(c["context"])
    return sorted(contexts)


def check_refusals(checks, required_contexts=None, strict_required_checks=False):
    if not checks:
        return ["zero checks"]
    bad = [f"{c['name']}={c['outcome']}" for c in checks if c["outcome"] not in OK]
    if required_contexts:
        req = set(required_contexts)
        bad += [f"{c['name']}={c['outcome']} (required)" for c in checks
                if c["name"] in req and c["outcome"] in ("skipped", "neutral")]
        seen = {c["name"] for c in checks}
        bad += [f"{name}=missing (required)" for name in sorted(req - seen)]
    elif strict_required_checks and not any(c["name"].lower() == "verify" and c["outcome"] == "success" for c in checks):
        bad += [f"{c['name']}={c['outcome']} (strict)" for c in checks if c["outcome"] in ("skipped", "neutral")]
    out = ["not green: " + ", ".join(bad)] if bad else []
    if not any(c["outcome"] == "success" for c in checks):
        out.append("no check concluded success")
    return out


def pr_refusals(p, default_branch, blockers):
    out = []
    if p["state"] != "OPEN":
        out.append(f"pull request is {p['state']}")
    if p["isDraft"]:
        out.append("draft")
    if p["mergeable"] == "CONFLICTING":
        out.append("merge conflict")
    if p["mergeStateStatus"] not in STATE_OK:
        out.append(f"mergeStateStatus {p['mergeStateStatus']}")
    if p["headRefName"] == default_branch:
        out.append("head branch is the default branch")
    if blockers:
        out.append("changes requested by " + ", ".join(blockers))
    return out


def refusals(s, default_branch, method, sha, base=None, required_contexts=None, strict_required_checks=False):
    out = [f"missing completed workflow run: {n}" for n in s["missing"]]
    out += [f"workflow run not green (a start-up failure has no checks): {b}" for b in s["bad_runs"]]
    out += check_refusals(s["checks"], required_contexts, strict_required_checks) + pr_refusals(s["pr"], default_branch, s["blockers"]) + s.get("overlap", [])
    out += s.get("plan", [])
    if s["pr"]["headRefOid"] != sha:
        out.append("head commit moved")
    if base and s["pr"].get("baseRefName") != base:
        out.append("base branch moved")
    if not method:
        out.append("no merge method allowed")
    return out


def base_refusals(repo, s, want):
    """['base commit moved'] when the base branch's tip is not `want`; [] when `want` is unset."""
    if not want:
        return []
    tip = gh("api", f"repos/{repo}/git/ref/heads/{s['pr'].get('baseRefName')}", "--jq", ".object.sha").strip()
    return [] if tip == want else ["base commit moved"]


def fingerprint(s):
    return json.dumps([s["pr"], sorted((c["name"], c["outcome"]) for c in s["checks"]), s["blockers"],
                       sorted((r["path"], r["event"], r["status"], str(r.get("conclusion"))) for r in s["runs"])], sort_keys=True)


def terminal_unmergeable(pr, sha):
    return (pr["headRefOid"] != sha or pr.get("state") != "OPEN" or bool(pr.get("isDraft"))
            or pr.get("mergeable") == "CONFLICTING" or pr.get("mergeStateStatus") == "DIRTY")


def wait_for_settled(repo, pr, sha, a):
    """Recheck after the settle pause. Retry changed checks, but never wait on a replacement commit."""
    expected = expected_workflows(repo, sha, pr)
    deadline = min(_now() + a.timeout, a.deadline_epoch) if getattr(a, "deadline_epoch", None) is not None else _now() + a.timeout
    reported, held = set(), {}
    while True:
        s = snapshot(repo, pr, expected, reported)
        if terminal_unmergeable(s["pr"], sha) or not a.expect_head and first_red(repo, s, held, _now()):  # a caller with --expect-head (a plan) repairs from the finished run
            return s, False
        if settled(s) and not repeat_is_due(repo, s["runs"], held, _now()):
            if _now() + a.settle > deadline:  # the settle pause must end inside the bound, else NO MERGE
                return s, True
            _sleep(a.settle)
            again = snapshot(repo, pr, expected, reported)
            if terminal_unmergeable(again["pr"], sha):
                return again, False
            if settled(again) and fingerprint(again) == fingerprint(s):
                return again, False
        if _now() >= deadline:
            return s, True
        _sleep(a.poll)


def _hold_in(locks, now):
    try:
        names = sorted(os.listdir(locks))
    except OSError as e:
        if not isinstance(e, FileNotFoundError):
            setattr(land_hold, "error", e)
        return None
    for fn in names:
        kind = "reservation" if fn.endswith(".reservation.json") else "land lease" if fn.endswith(".lock") else None
        if not kind:
            continue
        try:
            with open(os.path.join(locks, fn)) as fh:
                rec = json.load(fh)
            ends = datetime.fromisoformat(rec["expires_at"])
            if ends.tzinfo is None or ends.timestamp() <= now or (kind == "land lease" and rec.get("holder_kind") != "land"):
                continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        plan = rec.get("plan_slug") or os.path.basename(str(rec.get("plan_dir") or "")) or "another plan"
        return {"plan": plan, "reason": rec.get("reason") or kind, "expires_at": rec["expires_at"]}
    return None


def land_hold(repo):
    """The live land hold on repo as {plan, reason, expires_at}, or None. Fails open: any read error is no hold."""
    try:
        for locks in lock_dirs(repo):
            if hold := _hold_in(locks, _now()):
                setattr(land_hold, "error", None)
                return hold
    except Exception as e:  # noqa: BLE001 — a hold that cannot be read must never block or crash a merge
        setattr(land_hold, "error", e)  # harvest_hold prints it; a missing pointer (FileNotFoundError) is a repo never landed
    return None


def land_gate(repo, pr, sha, method, default, a, deadline):
    """Wait while a land holds the repo. Returns (seconds waited, refusal reasons, timed out)."""
    t0, shown, extended = _now(), None, False
    while hold := land_hold(repo):
        if not extended:
            try:
                ends = datetime.fromisoformat(hold["expires_at"]).timestamp()
            except (ValueError, TypeError, KeyError):
                ends = None
            if ends is not None and ends > deadline and ends - _now() <= 3600:
                deadline = min(ends + 120, a.deadline_epoch) if getattr(a, "deadline_epoch", None) is not None else ends + 120
                extended = True
                print(f"merge-when-green: extending deadline once to {hold['expires_at']} + 120s "
                      f"for {hold['plan']}", flush=True)
        if _now() >= deadline:
            return _now() - t0, ["land hold"], True
        if hold != shown:
            print(f"merge-when-green: waiting for the land hold of {hold['plan']} ({hold['reason']}), ends {hold['expires_at']}", flush=True)
            shown = hold
        _sleep(max(1, min(a.poll, deadline - _now())))
    waited = _now() - t0
    if not waited:
        return 0, [], False
    # re-read and settle after the hold (2026-11-24 PRs 181/223/224); an API error exits 3, never 1 (2026-11-29 PR 289)
    try:
        rest = argparse.Namespace(**{**vars(a), "timeout": max(1, int(deadline - _now()))})
        s, timed_out = wait_for_settled(repo, pr, sha, rest)
    except (GhError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        raise GhError(f"error re-reading after the land hold: {e}") from e
    strict = bool(getattr(a, "strict_required_checks", False))
    req_ctx = required_status_checks(repo, a.expect_base or s["pr"].get("baseRefName") or default) if strict else []
    return waited, refusals(s, default, method, sha, a.expect_base, req_ctx, strict) + base_refusals(repo, s, a.expect_base_sha), timed_out


def log(repo, pr, sha, decision, reason, waited=0, **extra):
    path = os.environ.get("MERGE_WHEN_GREEN_LOG") or os.path.expanduser("~/.gearbox-state/merge-when-green.jsonl")
    row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "repo": repo, "pr": pr, "sha": sha,
           "decision": decision, "reason": reason, **{k: v for k, v in extra.items() if v is not None}}
    if waited:
        row["land_wait_seconds"] = round(waited)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError as e:
        print(f"merge-when-green: could not write the run log: {e}", file=sys.stderr)


def after_merge(repo, default_branch):
    """Print the fast-forward command for the checkout this script was called in (rules/git-safety.md)."""
    def git(*a):
        try:
            # without the flag, a status killed at the limit leaves an empty .git/index.lock (twice)
            r = subprocess.run(["git", "--no-optional-locks", *a], capture_output=True, text=True, timeout=15)
        except subprocess.TimeoutExpired as e:
            print(f"merge-when-green: git {' '.join(a)} timed out after {e.timeout}s (non-fatal)", file=sys.stderr)
            return ""
        return r.stdout.strip() if r.returncode == 0 else ""
    wt = next((x[9:] for x in git("worktree", "list", "--porcelain").splitlines() if x.startswith("worktree ")), "")
    extra = ""
    if repo not in git("config", "--get", "remote.origin.url"):
        print(f"merge-when-green: merged. This directory is not a clone of {repo}; fast-forward {default_branch} there{extra}.")
        return
    local = git("rev-parse", "-q", "--verify", f"refs/heads/{default_branch}")
    try:
        gap = gh("api", f"repos/{repo}/compare/{local}...{default_branch}", "--jq", ".ahead_by").strip() if local else "?"
    except GhError:
        gap = "?"
    cur = git("-C", wt, "branch", "--show-current") if wt else ""
    if wt and cur and cur != default_branch:
        print(f"merge-when-green: local {default_branch} in {wt} is {gap} commits behind origin/{default_branch} "
              f"(checked out on {cur}; run: git -C {wt} fetch -q origin {default_branch}:{default_branch}{switch_hint(repo, wt, cur, default_branch)}{extra})")
        return
    if wt and git("-C", wt, "status", "--porcelain"):
        print(f"merge-when-green: local {default_branch} in {wt} is {gap} commits behind origin/{default_branch} "
              f"(dirty working tree; run: git -C {wt} fetch -q origin && git -C {wt} merge --ff-only origin/{default_branch}; git refuses if an uncommitted file overlaps{extra})")
        return
    print(f"merge-when-green: local {default_branch} in {wt} is {gap} commits behind origin/{default_branch}; "
          f"run: git -C {wt} pull --ff-only origin {default_branch}{extra}")  # the bare form failed here: "Cannot fast-forward to multiple branches"


def decide(repo, a):
    fields = "nameWithOwner,defaultBranchRef,squashMergeAllowed,mergeCommitAllowed,rebaseMergeAllowed"
    info = json.loads(gh("repo", "view", *([repo] if repo else ()), "--json", fields))
    repo = info["nameWithOwner"]
    method = next((flag for key, flag in METHODS if info.get(key)), None)
    head = json.loads(gh("pr", "view", str(a.pr), "--repo", repo, "--json", "headRefOid,state,title"))
    first = head["headRefOid"]
    if a.expect_head and first != a.expect_head:  # refuse before any wait: the caller gated another commit
        return repo, first, {"pr": head, "checks": []}, method, ["head commit moved"], False, info["defaultBranchRef"]["name"]
    title = json.dumps(re.sub(r"[\x00-\x1f\x7f\u2028\u2029]", " ", str(head.get("title", "")))[:120])  # PR text: no forged lines
    print(f"merge-when-green: checking {repo}#{a.pr}: title {title}", flush=True)
    stop = [f"pull request is {head['state']}"] if head["state"] != "OPEN" else [] if a.expect_head else local_ahead(first)
    if stop:  # a merged PR stays mergeStateStatus UNKNOWN: polling it only burns the timeout
        return repo, first, {"pr": head, "checks": []}, method, stop, False, info["defaultBranchRef"]["name"]
    s, timed_out = wait_for_settled(repo, a.pr, first, a)
    default_branch = info["defaultBranchRef"]["name"]
    strict = bool(getattr(a, "strict_required_checks", False))
    req_ctx = required_status_checks(repo, a.expect_base or s["pr"].get("baseRefName") or default_branch) if strict else []
    reasons = refusals(s, default_branch, method, first, a.expect_base, req_ctx, strict)
    reasons += base_refusals(repo, s, a.expect_base_sha)
    for c in s["checks"]:
        print(f"  check {c['name']}: {c['outcome']}")
    return repo, first, s, method, reasons, timed_out, info["defaultBranchRef"]["name"]


def full_sha(text):
    if not re.fullmatch(r"[0-9a-f]{40}", text):
        raise argparse.ArgumentTypeError(f"must be a full 40-character commit sha, got {text!r}")
    return text


def _merge_done(a, repo, url, sha, default, waited, state, merge_sha, already, ex):
    if state != "MERGED" and not already:
        why = f"merge not confirmed, needs a person: GitHub reports {state} after the merge call, and a merge queue picks its own base, not {a.expect_base_sha[:12]}" if a.expect_base_sha else f"state {state} after the merge call"
        print(f"merge-when-green: {'NO MERGE ' + url + ': ' + why if a.expect_base_sha else f'MERGE REQUESTED {url} at {sha}; GitHub reports {state}, not merged yet'}")
        log(repo, a.pr, sha, "NO MERGE" if a.expect_base_sha else "MERGE REQUESTED", why, waited, **ex)
        return 1 if a.expect_base_sha else 4
    log(repo, a.pr, sha, "MERGE", "every check green", waited, **ex)
    print(f"merge-when-green: MERGED {url} as {merge_sha if state == 'MERGED' else 'unknown'} (PR head {sha})")
    return (after_merge(repo, default), 0)[1]
def _merge_stop(a, repo, url, sha, why, code, waited, ex, dec="NO MERGE"):
    print(f"merge-when-green: {dec} {url}: {why}" if dec != "MERGE UNCERTAIN" else f"merge-when-green: MERGE UNCERTAIN {url} at {sha}; {why}")
    return (log(repo, a.pr, sha, dec, why, waited, **ex), code)[1]
def _merge(a, repo, url, sha, s, method, default, waited, extra=None):
    ex = extra or {}
    try:
        why = (["deadline expired"] if getattr(a, "deadline_epoch", None) is not None and _now() >= a.deadline_epoch else []) + base_refusals(repo, s, a.expect_base_sha)
    except (GhError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        return _merge_stop(a, repo, url, sha, f"error: {e}", 3, waited, ex)
    if why:
        return _merge_stop(a, repo, url, sha, "; ".join(why), 1, waited, ex)
    try:
        r = subprocess.run(["gh", "pr", "merge", str(a.pr), "--repo", repo, "--match-head-commit", sha, method], capture_output=True, text=True, timeout=120)
        rc, err = r.returncode, r.stderr or ""
    except subprocess.TimeoutExpired:
        rc, err = 124, "timeout"
    already, accepted = (rc != 0 and "already merged" in err.lower()), (rc == 0 or "already merged" in err.lower())
    if not accepted and not TRANSIENT.search(err):
        if "Base branch was modified" in err and not a.expect_base_sha and a.races < 2:
            return (print(f"merge-when-green: another merge changed {default} first; reading the pull request again", flush=True), main(a.argv, a.races + 1))[1]
        return _merge_stop(a, repo, url, sha, f"merge call refused: gh pr merge {a.pr} failed: {err.strip()[:200]}", 3, waited, ex)
    try:
        v = json.loads(gh("pr", "view", str(a.pr), "--repo", repo, "--json", "state,mergeCommit"))
        state, merge_sha = v["state"], (v.get("mergeCommit") or {}).get("oid") or "unknown"
        if not accepted and state == "OPEN":
            amr = json.loads(gh("pr", "view", str(a.pr), "--repo", repo, "--json", "autoMergeRequest"))
            if not isinstance(amr, dict) or "autoMergeRequest" not in amr or (amr["autoMergeRequest"] is not None and not (isinstance(amr["autoMergeRequest"], dict) and amr["autoMergeRequest"])):
                raise ValueError("autoMergeRequest missing or malformed")
            if amr["autoMergeRequest"] is None:
                return main(a.argv, a.races + 1) if a.races < 2 else _merge_stop(a, repo, url, sha, "merge failed after retries", 3, waited, ex)
    except (GhError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        if not accepted:
            return _merge_stop(a, repo, url, sha, f"state unknown ({e})", 5, waited, ex, "MERGE UNCERTAIN")
        state, merge_sha = ("MERGED", "unknown") if already else (f"unknown ({e})", "unknown")
    if not accepted and state not in ("MERGED", "OPEN"):
        return _merge_stop(a, repo, url, sha, f"pull request is {state}", 1, waited, ex)
    return _merge_done(a, repo, url, sha, default, waited, state, merge_sha, already, ex)


def main(argv=None, races=0):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("pr", help="PR number, or the URL `gh pr create` prints (it carries the repo)")
    ap.add_argument("--repo")
    ap.add_argument("--expect-head", type=full_sha, help="full commit sha the pull request head must be; the merge is bound to it")
    ap.add_argument("--expect-base", help="branch the pull request must still merge into")
    ap.add_argument("--expect-base-sha", type=full_sha, help="full commit sha the base branch's tip must still be")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--settle", type=int, default=30)
    ap.add_argument("--poll", type=int, default=20)
    ap.add_argument("--no-land-wait", action="store_true", help="merge at once, ignoring a land hold")
    ap.add_argument("--strict-required-checks", action="store_true", help="refuse skipped/neutral on any branch-protection/ruleset required status check")
    ap.add_argument("--deadline-epoch", type=float, default=None, help="refuse to merge once epoch time passes this deadline (plan active wall-clock cap)")
    ap.add_argument("--publish-plan", default="manual", help="plan label for the post-CI FIFO publish queue")
    ap.add_argument("--publish-ticket", default=None, help="active head ticket id already held by caller")
    a = ap.parse_args(argv)
    a.argv, a.races = argv, races
    m = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)/?", a.pr)
    if m:  # a bare number resolves against the cwd's repo; a URL cannot (2026-11-19: #145 looked up in the wrong repo)
        if a.repo and a.repo != m[1]:
            ap.error(f"--repo {a.repo} does not match the PR URL's repo {m[1]}")
        a.repo, a.pr = m[1], int(m[2])
    elif a.pr.isdigit():
        a.pr = int(a.pr)
    else:
        ap.error(f"pr must be a number or https://github.com/<owner>/<repo>/pull/<n>, got {a.pr!r}")
    if a.settle < 30 or a.poll < 1 or a.timeout < 1:  # the 30 s settle re-read is part of the rule, not a tuning knob
        ap.error("--settle must be >= 30, --poll and --timeout >= 1")
    deadline = min(_now() + a.timeout, a.deadline_epoch) if getattr(a, "deadline_epoch", None) is not None else _now() + a.timeout
    try:
        repo, sha, s, method, reasons, timed_out, default = decide(a.repo, a)
        waited = 0
        if not (reasons or timed_out or a.dry_run or a.no_land_wait):
            waited, reasons, timed_out = land_gate(repo, a.pr, sha, method, default, a, deadline)
    except (GhError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        print(f"merge-when-green: NO MERGE (error) for PR {a.pr} in {a.repo or f'the repo of {os.getcwd()}'}: {e} (wrong repo? pass the PR URL or --repo)", file=sys.stderr)
        return (log(a.repo or "?", a.pr, "?", "NO MERGE", f"error: {e}"), 3)[1]
    url = f"https://github.com/{repo}/pull/{a.pr}"
    if reasons or timed_out:
        reason = "; ".join(reasons) or "timeout"
        print(f"merge-when-green: NO MERGE {url}: {'timeout: ' if timed_out else ''}{reason}")
        return (log(repo, a.pr, sha, "NO MERGE", reason, waited), 2 if timed_out else 1)[1]
    if a.dry_run:
        print(f"merge-when-green: DRY-RUN would MERGE {url} at {sha} with {method}")
        return (log(repo, a.pr, sha, "DRY-RUN MERGE", "every check green"), 0)[1]
    try:
        import _merge_publish_window as _mpw  # noqa: PLC0415
        pub = _mpw._load_pr()
    except ImportError as exc:
        aid = os.urandom(6).hex()
        log(repo, a.pr, sha, "PUBLISH_ATTEMPT_START", "entering publish queue", event="publish_attempt_start", attempt_id=aid, publish_plan=a.publish_plan)
        ex = {"attempt_id": aid, "publish_plan": a.publish_plan, "publish_wait_seconds": 0, "publish_outcome": "renew_failed" if a.publish_ticket is not None else "unavailable"}
        if a.publish_ticket is not None:
            return _merge_stop(a, repo, url, sha, f"publish ticket unusable: {exc}", 2, waited, ex)
        print(f"merge-when-green: publish queue unavailable: {exc}; merging without it", file=sys.stderr)
        return _merge(a, repo, url, sha, s, method, default, waited, extra=ex)
    return pub(globals(), a, repo, url, sha, s, method, default, waited, deadline)
if __name__ == "__main__":
    sys.exit(main())
