#!/usr/bin/env python3
"""cirun - run a repository's tests on a fresh machine (RunsOn on AWS, GitHub's own or your runner) and return the verdict as an exit code.

One command: snapshot the working tree (HEAD, index and files untouched), push it to a throw-away ref, dispatch the
repo's cirun workflow, wait, read the result artifact, delete the ref. Contract: docs/reference_cirun_contract.md
(section numbers below are the contract's). Exit codes: 0 passed, 1 tests failed, 2 usage/setup, 3 superseded,
70 internal, 75 lane unavailable (the only code that may fall back to a local run), 124 timeout, 130 interrupted.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import threading
import traceback
from datetime import timedelta

import cirun_cost as C
import cirun_judge as J
import cirun_lib as L
import cirun_result as R
from cirun_scan import scan
from cirun_lib import QUEUE_S, Fail, clock_verdict, gh_fail, remote_attempts
from cirun_only import limit
from cirun_remote import destination, is_public, push_to, still_leads_to
from cirun_retry import RUN_WAIT_S, fetch_result, patient
from cirun_reuse import retire, reuse

RERUN_WAIT_S = 180  # RunsOn Fleet looks for an interrupted run every 2 min (runs-on.com/configuration/spot-instances/): wait that long, plus one poll
ACTIVE = {"queued", "in_progress", "waiting", "pending", "requested"}


class Terminated(BaseException):
    """SIGTERM or SIGHUP arrived."""


class St:
    """Everything one attempt knows; the ledger file is the durable copy."""
    top = slug = key = attempt = sha = run_id = url = workflow = led = run_attempt = default = None
    push_started = push_ok = dispatch_tried = False
    extra: dict

    def __init__(self):
        self.extra = {}
        self.errors = []  # the text of each GitHub or git error of this attempt, for the record

    @property
    def ref(self):
        return f"cirun/{self.key}/{self.attempt}"


# ---- gh and git edges ----
def gh(*a, cwd=None):
    try:
        return L.run(["gh", *a], cwd=cwd)
    except FileNotFoundError:
        raise Fail(75, "auth", "gh is not installed")


def gh_json(*a, cwd=None):
    cp = gh(*a, cwd=cwd)
    if cp.returncode:
        raise gh_fail(cp)
    try:
        return json.loads(cp.stdout or "null")
    except ValueError:
        raise Fail(75, "network", "gh returned non-JSON")


def lookup_run(slug, ref, sha, workflow=None):
    """Section 6 step 8: the run for this exact branch and sha (headSha must equal ours), else None."""
    cmd = ["run", "list", "-R", slug, *(["-w", workflow] if workflow else []), "-b", ref, "-e", "workflow_dispatch", "-c", sha, "--json", "databaseId,headSha,url,status"]
    return next((r for r in gh_json(*cmd) or [] if r.get("headSha") == sha), None)


def run_active(slug, ref, sha, run_id=None):
    """True while the run is queued or running. A lookup that fails counts as active: never delete a ref on a guess."""
    try:
        if run_id:
            return gh_json("run", "view", str(run_id), "-R", slug, "--json", "status")["status"] != "completed"
        r = lookup_run(slug, ref, sha)
        return bool(r) and r["status"] in ACTIVE
    except Fail:
        return True


def cancel(slug, ref, sha, run_id=None):
    """True when the run is cancelled or there is none to cancel; False when that cannot be told."""
    try:
        run_id = run_id or (lookup_run(slug, ref, sha) or {}).get("databaseId")
        return not run_id or gh("run", "cancel", str(run_id), "-R", slug).returncode == 0
    except Fail:
        return False


def stopped(st):
    """Step 11: cancel our run if it has not ended. True when it is gone or ended; never delete a live run's ref."""
    return cancel(st.slug, st.ref, st.sha, st.run_id) or not run_active(st.slug, st.ref, st.sha, st.run_id)


def delete_ref(top, ref, sha):
    """Step 11: lease delete of OUR ref only (P11). Hooks run on a delete push too; a refusal leaves cleanup pending."""
    if not sha:
        return True
    cp = L.run(["git", "ls-remote", L.remote(top), f"refs/heads/{ref}"], cwd=top)
    if cp.returncode == 0 and not cp.stdout.strip():
        return True
    cp = L.run(["git", "push", f"--force-with-lease=refs/heads/{ref}:{sha}", push_to(top), "--delete", f"refs/heads/{ref}"], cwd=top, merge=True)
    return cp.returncode == 0


def fetch(st):
    cp = L.run(["git", "fetch", L.remote(st.top)], cwd=st.top, merge=True)
    if cp.returncode:
        raise Fail(75, "network", f"git fetch {L.remote(st.top)} failed: " + cp.stdout.strip()[-200:])


def check_judge(st):
    """Step 4, trusted judge (section 4): the workflow blob must equal the default branch's."""
    patient(st, lambda: fetch(st))
    d = L.run(["git", "symbolic-ref", "--short", f"refs/remotes/{L.remote(st.top)}/HEAD"], cwd=st.top).stdout.strip()
    cands = [d] if d else [f"{L.remote(st.top)}/{b}" for b in ("main", "master")]
    path = f".github/workflows/{st.workflow}"
    ref = next((c for c in cands if L.run(["git", "rev-parse", "--verify", "-q", f"{c}:{path}"], cwd=st.top).returncode == 0), None)
    if not ref:
        raise Fail(75, "workflow_missing", f"{path} is not on the default branch")
    st.default = ref
    mine = L.run(["git", "rev-parse", "--verify", "-q", f"{st.sha}:{path}"], cwd=st.top)
    if mine.returncode or mine.stdout.strip() not in J.main_blobs(st.top, ref, path):
        raise Fail(75, "workflow_modified", f"{path} differs from the default branch: test locally")


def check_triggers(st):
    """Step 4, push-trigger check: no workflow in the snapshot may fire on our ref (AF1 item 4: parsed YAML)."""
    pre = ".github/workflows/"
    for f in L.git(st.top, "ls-tree", "-r", "-z", "--name-only", st.sha, "--", pre).split("\0"):  # -z: git quotes a name with an accent
        if "/" in f[len(pre):] or not re.search(r"\.ya?ml$", f):
            continue
        try:
            fires = L.workflow_fires_on_push(L.git(st.top, "show", f"{st.sha}:{f}"), st.ref)
        except Exception as e:  # unparseable or no YAML reader: cannot prove it is safe  # noqa: BLE001 - boundary: any fault maps to a defined exit
            raise Fail(75, "push_triggers_workflow", f"cannot read {f}: {e}")
        if fires:
            raise Fail(75, "push_triggers_workflow", f"{f} would start on a push to {st.ref}")


def supersede(st):
    """Step 6: mark and cancel older live attempts of this key. An attempt never touches a newer one (AF1 item 5)."""
    for a, rec in st.led.supersede_older(st.attempt, st.sha):
        if rec.get("sha"):
            cancel(st.slug, f"cirun/{st.key}/{a}", rec["sha"], rec.get("run_id"))
        L.terminate(rec)


def owned(st):
    rec = st.led.read(st.attempt) or {}
    if rec.get("superseded_by"):
        raise Fail(3, "superseded", f"superseded by {rec['superseded_by']['attempt']}")


def push(st):
    st.push_started = True
    cp = L.run(["git", "push", push_to(st.top), f"{st.sha}:refs/heads/{st.ref}"], cwd=st.top, merge=True)  # hooks on, never --no-verify
    if cp.returncode:
        print(L.no_password("\n".join(cp.stdout.strip().splitlines()[-20:])), file=sys.stderr)
        chk = L.run(["git", "ls-remote", L.remote(st.top), f"refs/heads/{st.ref}"], cwd=st.top)
        if chk.returncode == 0 and not chk.stdout.strip():
            st.push_started = False  # GitHub answered: nothing reached it, cleanup is not needed (unknown = cleanup pending)
        st.errors.append(L.no_password(cp.stdout.strip())[-600:])  # often the repository's own pre-push check, not GitHub
        raise Fail(75, "push_refused", "git push failed")
    st.push_ok = True
    st.led.update(st.attempt, status="pushed")


def _find_dispatched_run(st):
    return R.retry_lookup(lambda: patient(st, lambda: lookup_run(st.slug, st.ref, st.sha, st.workflow)), L.sleep, Fail)


def start_run(st, cmd):
    """One dispatch. After a failed one it first looks for the run: GitHub can start it and lose the answer. The workflow's concurrency group cancels an older twin."""
    if st.dispatch_tried and (r := lookup_run(st.slug, st.ref, st.sha, st.workflow)):
        return r
    st.dispatch_tried = True
    st.led.update(st.attempt, dispatch_tried=True)  # from here a run can exist that has no id yet
    for _ in range(3):
        cp = gh(*cmd, cwd=st.top)
        if cp.returncode == 0 or "No ref found" not in (cp.stderr + cp.stdout):
            break
        L.sleep(5)  # GitHub may not see a fresh ref yet
    if cp.returncode:
        if re.search(r"HTTP (404|422)|could not find any workflow", cp.stderr + cp.stdout):
            raise Fail(75, "workflow_missing", "dispatch refused: " + (cp.stderr + cp.stdout).strip()[-200:])
        raise gh_fail(cp)
    return C.started(st)  # GitHub accepted the run: None


def dispatch(st, cfg, timeout, args_json):
    cmd = ["workflow", "run", st.workflow, "-R", st.slug, "--ref", st.ref, "-f", f"target={st.target}", "-f", f"args_json={args_json}",
           "-f", f"run_key={st.key}", "-f", f"attempt={st.attempt}", "-f", f"shards={cfg['shards']}", "-f", f"timeout={timeout}"]
    r = patient(st, lambda: start_run(st, cmd)) or _find_dispatched_run(st)
    st.run_id, st.url = r["databaseId"], r["url"]
    st.led.update(st.attempt, status="dispatched", run_id=st.run_id, url=st.url)


def red_tests(st, view):
    """True when this attempt's own complete summary (every shard present) has a failing shard: a red test never fails the job, so no rerun is coming."""
    d = tempfile.mkdtemp(prefix="cirun-peek-")
    try:
        if gh("run", "download", str(st.run_id), "-R", st.slug, "-n", "cirun-result", "-D", d).returncode:
            return False
        try:
            return L.check_result(d, st.cfg["shards"], st.cfg["report"], st.sha, st.attempt, view.get("attempt"))[0] == 1
        except Fail:
            return False
    finally:
        shutil.rmtree(d, ignore_errors=True)


def wait(st, timeout):
    poll, running, recover = int(os.environ.get("CIRUN_POLL_S", "15")), False, None
    cmd = ("run", "view", str(st.run_id), "-R", st.slug, "--json", "status,conclusion,jobs,createdAt,startedAt,attempt")
    while True:
        view = patient(st, lambda: owned(st) or gh_json(*cmd), RUN_WAIT_S)  # owned() raises when a newer attempt took over, else it is None
        if not running and any(j.get("status") in ("in_progress", "completed") for j in view.get("jobs") or []):
            running = True
            st.led.update(st.attempt, status="running", deadline=L.iso(L.now() + timedelta(seconds=QUEUE_S + timeout + 300 + 1200)))
        if view.get("status") == "completed":
            if (late := L.late_shard(view, timeout)):  # a shard that overran its deadline never passes, whatever its exit
                raise Fail(124, "timeout", f"run {st.run_id}: shard job {late} finished after its deadline")
            if view.get("conclusion") not in ("success", "cancelled"):  # a failed run is an infrastructure fault: give RunsOn time to rerun it
                recover = recover or L.now() + timedelta(seconds=0 if red_tests(st, view) else RERUN_WAIT_S)
                if L.now() < recover:
                    L.sleep(poll)
                    continue
            st.run_attempt = view.get("attempt")
            st.led.update(st.attempt, run_attempt=st.run_attempt)
            return view
        recover = None
        v = clock_verdict(view, timeout, L.now())
        if v:
            raise Fail(v[0], v[1], f"run {st.run_id}: {v[1]}")
        L.sleep(poll)


def cancelled_exit(st):
    """AF1 item 8: 3 only when a newer attempt marked us or really pushed; otherwise someone else cancelled."""
    rec = st.led.read(st.attempt) or {}
    newer = any(a > st.attempt for _, _, _, a in remote_attempts(st.top, st.key))
    if rec.get("superseded_by") or st.led.newer_pushed(st.attempt) or newer:
        raise Fail(3, "superseded", "cancelled by a newer attempt")
    raise Fail(75, "cancelled_external", "the run was cancelled and no newer attempt exists")


def _download_result(st, dest):
    run = (str(st.run_id), "-R", st.slug)
    fetch_result(st, lambda: R.retry_download(lambda: gh("run", "download", *run, "-n", "cirun-result", "-D", dest), L.sleep, Fail),
                 lambda: gh_json("run", "view", *run, "--json", "status"))


def verdict(st, view, cfg):
    if view.get("conclusion") == "cancelled":
        cancelled_exit(st)
    d = tempfile.mkdtemp(prefix="cirun-result-")
    try:
        _download_result(st, d)
        code, failed, no_report, shards, dur = L.check_result(d, cfg["shards"], cfg["report"], st.sha, st.attempt, st.run_attempt)
        passed = R.junit_passed(d, shards) if cfg["report"] == "pytest" else None
    finally:
        shutil.rmtree(d, ignore_errors=True)
    st.extra = {"failed": failed, "no_report": no_report, "duration_s": dur, "excerpt": L.shard_log(shards)[1], "passed": passed}
    return (code, "passed" if code == 0 else "tests_failed")


def flow(st, a, extra):
    cp = L.run(["git", "rev-parse", "--show-toplevel"], cwd=a.repo) if os.path.isdir(a.repo) else None
    if not cp or cp.returncode:
        raise Fail(2, "bad_input", f"{a.repo} is not in a git working tree")
    st.top, st.target = cp.stdout.strip(), a.target
    st.slug = destination(st.top)
    branch = L.run(["git", "branch", "--show-current"], cwd=st.top).stdout.strip() or "detached"
    st.key = (a.key or hashlib.sha1(f"{st.top}\0{branch}\0{a.target}".encode()).hexdigest()[:12]).lower()
    args_json = json.dumps(extra)
    if len(args_json.encode()) > 4096:
        raise Fail(2, "bad_input", "extra args exceed 4096 bytes")
    st.led = L.Ledger(st.slug, st.key)
    if not os.environ.get("GOVRUN_STATE_DIR"):
        try:
            sweep(st.top, st.slug)
        except Exception as e:  # a sweep fault must not block a test run  # noqa: BLE001 - boundary: any fault maps to a defined exit
            print(f"cirun: sweep skipped: {e}", file=sys.stderr)
    t = L.now()
    st.attempt = st.led.new_attempt({
        "key": st.key, "target": a.target, "repo": st.slug, "remote_name": L.remote(st.top), "toplevel": st.top, "branch": branch,
        "pid": os.getpid(), "pid_start": L.proc_start(os.getpid()), "created": L.iso(t), "session_id": os.environ.get("CLAUDE_SESSION_ID"),
        "deadline": L.iso(t + timedelta(minutes=20)), "sha": None, "run_id": None, "url": None, "superseded_by": None,
        "exit": None, "reason": None, "finished": None, "cleanup": None, "failed": None, "no_report": None, "duration_s": None, "errors": None})
    head = L.run(["git", "rev-parse", "--verify", "HEAD"], cwd=st.top)
    if head.returncode:
        raise Fail(2, "bad_input", "repository has no commits")
    head, hint = head.stdout.strip(), L.run(["git", "show", f"HEAD:{L.TARGET_FILE}"], cwd=st.top).stdout
    try:
        hinted = json.loads(hint).get("public") is True
    except (ValueError, AttributeError):
        hinted = False
    if is_public(st, "public" if hinted else patient(st, lambda: _visibility(st))):
        if L.run(["git", "--no-optional-locks", "status", "--porcelain"], cwd=st.top).stdout.strip():  # section 7: no snapshot of a public repo
            raise Fail(75, "public_dirty", f"public repository {st.slug}: uncommitted changes would reach a public ref; run the tests locally")
        st.sha = head
    else:
        st.sha = L.snapshot(st.top, st.key, st.attempt, a.include_untracked)
    st.led.update(st.attempt, sha=st.sha)
    out = L.run(["git", "show", f"{st.sha}:{L.TARGET_FILE}"], cwd=st.top)
    st.workflow, _, cfg = L.check_targets(out.stdout if out.returncode == 0 else "", a.target)
    st.cfg, timeout = cfg, a.timeout or cfg["timeout"]
    for step in (check_judge, limit, check_triggers, lambda s: scan(s, a.include_untracked)):
        step(st)
    if reuse(st, extra, a.fresh):  # before supersede: a hit must not cancel a run of this key that still works
        return 0, "passed"
    for step in (C.hold_on_aws, supersede, owned, push, owned):  # hold: the cost limit stops before anything is cancelled or pushed
        step(st)
    dispatch(st, cfg, timeout, args_json)
    return verdict(st, wait(st, timeout), cfg)


def _visibility(st):
    cp = gh("api", f"repos/{st.slug}", "--jq", ".visibility", cwd=st.top)
    if cp.returncode:
        raise gh_fail(cp)
    return cp.stdout.strip()


# ---- one attempt, with cleanup on every path ----
def finish(st, code, reason):
    """Cancel, lease delete, terminal ledger: signals are ignored here so a second Ctrl-C or the supersede SIGTERM cannot cut it short."""
    with L.shielded():
        try:
            live = st.push_ok and code not in (0, 1) and not stopped(st)  # 0 and 1 mean the run ended
            cleanup = "not_needed" if not st.push_started else "pending" if live else "done" if delete_ref(st.top, st.ref, st.sha) else "pending"
        except Exception as e:  # noqa: BLE001 - boundary: unknown outcome leaves cleanup pending for the sweep
            print(f"cirun: cleanup fault: {e}", file=sys.stderr)
            cleanup = "pending"
        if cleanup == "pending":
            print(f"cirun: could not finish cleanup of {st.ref}; the sweep will retry", file=sys.stderr)
        if st.attempt:
            C.settle(st)
            st.led.update(st.attempt, status=L.EXIT_STATUS[code], exit=code, reason=reason, finished=L.iso(L.now()), cleanup=cleanup, errors=st.errors or None, **st.extra)
    return cleanup


def run_attempt(a, extra):
    st, t0, old = St(), L.now(), []
    if threading.current_thread() is threading.main_thread():
        def on_signal(sig, _frame):
            L.ignore_signals()  # the first signal is the last one that may interrupt: the except bodies and finish() run unshielded-proof
            raise Terminated(sig)
        old = [(s, signal.signal(s, on_signal)) for s in L.SIGNALS]
    try:
        try:
            try:
                code, reason = flow(st, a, extra)
            finally:
                if old:
                    L.ignore_signals()  # also closes the gap between the flow ending (or failing) and finish() starting
        except Fail as f:
            code, reason = f.code, f.reason
            if f.msg:
                st.errors.append(f.msg)
                print(f"cirun: {f.msg}", file=sys.stderr)
        except (KeyboardInterrupt, Terminated) as e:
            sup = st.attempt and st.led and (st.led.read(st.attempt) or {}).get("superseded_by")
            code, reason = (3, "superseded") if sup and isinstance(e, Terminated) and e.args[0] == signal.SIGTERM else (130, "interrupted")
        except Exception:  # noqa: BLE001 - boundary: any fault maps to a defined exit
            traceback.print_exc()
            code, reason = 70, "internal"
        cleanup = finish(st, code, reason)
        rdur = st.extra.get("duration_s")
        has_dur = isinstance(rdur, (int, float)) and not isinstance(rdur, bool) and rdur >= 0
        return {"exit": code, "reason": reason, "key": st.key, "attempt": st.attempt, "repo": st.slug, "sha": st.sha, "run_id": st.run_id,
                "url": st.url, "failed": st.extra.get("failed"), "no_report": st.extra.get("no_report"), "excerpt": st.extra.get("excerpt"),
                "duration_s": rdur if has_dur else round((L.now() - t0).total_seconds(), 1), "duration_source": "runner" if has_dur else "client",
                "passed": st.extra.get("passed"), "superseded_by": (st.led.read(st.attempt) or {}).get("superseded_by") if st.attempt and st.led else None, "cleanup": cleanup,
                "reused_from": st.extra.get("reused_from")}
    finally:
        for s, h in old:
            signal.signal(s, h)


# ---- sweep (section 9; AF1 items 6 and 7) ----
def retry_cleanup(rec, led):
    ref = f"cirun/{rec['key']}/{rec['attempt']}"
    if run_active(rec["repo"], ref, rec.get("sha"), rec.get("run_id")):
        cancel(rec["repo"], ref, rec.get("sha"), rec.get("run_id"))  # AF1 item 7: a pending cancel is renewed, the ref stays
        return False
    if still_leads_to(rec) and delete_ref(rec["toplevel"], ref, rec.get("sha")):
        led.update(rec["attempt"], cleanup="done")
        return True
    return False


def sweep(top=None, slug=None):
    n = {"local_cleaned": 0, "refs_deleted": 0}
    for p in sorted((L.state_dir() / "cirun").glob("*/*/*.json")):
        try:
            rec = json.loads(p.read_text())
            led, ref = L.Ledger(rec["repo"], rec["key"]), f"cirun/{rec['key']}/{rec['attempt']}"
            if rec["status"] in L.TERMINAL:
                if rec.get("cleanup") == "pending":
                    n["local_cleaned"] += retry_cleanup(rec, led)
                elif rec.get("finished") and L.now() - L.parse_iso(rec["finished"]) > timedelta(hours=24):
                    retire(p, rec)
            elif not L.pid_alive(rec.get("pid"), rec.get("pid_start")) and L.now() > L.parse_iso(rec["deadline"]):
                if rec.get("sha") and run_active(rec["repo"], ref, rec["sha"], rec.get("run_id")):
                    cancel(rec["repo"], ref, rec["sha"], rec.get("run_id"))  # leave the file; the next sweep deletes the ref
                    continue
                ok = not rec.get("sha") or (still_leads_to(rec) and delete_ref(rec["toplevel"], ref, rec["sha"]))
                # AF1 item 6: a failed lease delete still ends the attempt, as swept with cleanup pending (retried above)
                led.update(rec["attempt"], status="swept", exit=None, reason=f"swept:{rec['status']}", finished=L.iso(L.now()),
                           cleanup=("not_needed" if not rec.get("sha") else "done") if ok else "pending")
                n["local_cleaned"] += 1
        except (OSError, KeyError, ValueError) as e:
            print(f"cirun: sweep: skipping {p.name}: {e}", file=sys.stderr)
    for sha, branch, _key, attempt in remote_attempts(top) if top else []:
        if L.now() - L.attempt_time(attempt) > timedelta(hours=24):  # push time from the ref name: ls-remote gives no dates
            try:
                busy = any(r.get("status") in ACTIVE for r in gh_json("run", "list", "-R", slug, "-b", branch, "--json", "status") or [])
            except Fail:
                continue
            n["refs_deleted"] += (not busy) and delete_ref(top, branch, sha)
    return n


class Parser(argparse.ArgumentParser):
    def error(self, message):
        print(f"cirun: 2 usage {message}", file=sys.stderr)
        raise SystemExit(2)


def _name(v):
    if not L.NAME_RE.match(v):
        raise argparse.ArgumentTypeError("must match ^[A-Za-z0-9_-]{1,40}$")
    return v


def _timeout(v):
    if not v.isdigit() or not 60 <= int(v) <= 7200:
        raise argparse.ArgumentTypeError("must be an integer 60-7200")
    return int(v)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in (["init"], ["doctor"], ["status"]):  # status: the AWS cost (cirun_cost.py); init, doctor: the lane of a repository
        import cirun_init
        return C.main(argv[1:]) if argv[0] == "status" else cirun_init.main(argv)
    i = argv.index("--") if "--" in argv else len(argv)
    argv, extra = argv[:i], argv[i + 1:]
    p = Parser(prog="cirun", description=__doc__.split("\n")[0],
               epilog="Set up a repository: cirun init --repo PATH [--runner LABEL] [--target NAME=COMMAND]... [--gate GATE=TARGET]...; check it: cirun doctor --repo PATH; the AWS cost: cirun status [--refresh]")
    p.add_argument("--repo", default=".")
    p.add_argument("--target", default="default", type=_name)
    p.add_argument("--key", type=_name)
    p.add_argument("--timeout", type=_timeout)
    p.add_argument("--include-untracked", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--fresh", action="store_true", help="start a new run even when this code already passed in the last 24 h")
    p.add_argument("--sweep", action="store_true", help="retry pending cleanups and delete cirun/* refs older than 24 h")
    a = p.parse_args(argv)
    if a.sweep:  # an explicit sweep runs even under GOVRUN_STATE_DIR; only the automatic one at start is skipped there
        if not os.path.isdir(a.repo):
            print(f"cirun: 2 bad_input {a.repo} is not a directory", file=sys.stderr)
            return 2
        top = L.run(["git", "rev-parse", "--show-toplevel"], cwd=a.repo).stdout.strip() or None
        try:
            n = sweep(top, destination(top) if top else None)
        except Fail as f:
            n = sweep(None, None)
            print(f"cirun: remote sweep skipped: {f.msg}", file=sys.stderr)
        print(f"cirun: sweep local_cleaned={n['local_cleaned']} refs_deleted={n['refs_deleted']}")
        return 0
    out = run_attempt(a, extra)
    if a.json:
        print(json.dumps(out))
    else:
        passed = f", {out['passed']} tests" if out["exit"] == 0 and out.get("passed") else ""  # "0 passed" read as "no test passed"
        passed += ", reused" if out["reused_from"] else ""
        print("\n".join([*(f"FAILED {f}" for f in out["failed"] or []), *([out["excerpt"]] if out.get("excerpt") else []),
                         f"cirun: exit {out['exit']}, {out['reason']}{passed} {out['url'] or '-'}"]))
    return out["exit"]


if __name__ == "__main__":
    sys.exit(main())
