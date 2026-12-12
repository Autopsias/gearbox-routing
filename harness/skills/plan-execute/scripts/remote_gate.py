"""WIRE-01 — an argv gate that declares `remote: <target>` runs on AWS through cirun.

One entry point, `execute`, used by the land re-gate (land_gate._run_argv_gate) and the
session verify runner (verify_pass.run_argv). Without `remote` it is exactly
`ship_state_io.run_deploy_argv`, so a gate that does not opt in changes nothing.

It returns the same result dict as `run_deploy_argv` (returncode, stdout, stderr, timed_out
[, error]) so `argv_outcome` and `gate_miss` read it unchanged, plus `lane`, `run_url`,
`duration_s`, `reason` and `cirun_exit`. Exit codes follow docs/reference_cirun_contract.md
section 2; only 75 (lane unavailable) runs the section 10 local fallback.
"""

import functools
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time

import queue_clock as qc
import safe_json as sj
import ship_state_io as ssio
from worktree import git

#: On top of the gate's own allowlist. Only cirun gets the GitHub credentials: govrun hands its env to the gate's code.
_GOVRUN_ENV = ("GOVRUN_STATE_DIR", "CLAUDE_CODE_SESSION_ID")
_CIRUN_ENV = (*_GOVRUN_ENV, "GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "CIRUN_POLL_S")
META = ("lane", "note", "run_url", "duration_s", "reason", "cirun_exit", "remote_exit",
        "queued_seconds", "run_seconds", "stop",              # these three: queue_wait_max gates only
        "failed_tests")                                       # a red AWS run: [[id, repo-relative file or None]]
#: Optional registry fields of a remote gate. They come from the registry, never from the tree under test.
FIELDS = ("remote", "remote_timeout", "remote_pin", "remote_args", "remote_rerun_local")
_CALLS_GOVRUN = re.compile(r"(?<![\w-])govrun(?:\.py)?(?![\w.-])")   # the program, not test_govrun.py


def meta(res):
    return {k: res[k] for k in META if k in res}


def run_key(toplevel, session_id, target):
    """Contract section 9: two plan sessions never supersede each other. 12 hex chars, inside the key grammar."""
    return hashlib.sha1(f"{toplevel}\0{session_id}\0{target}".encode()).hexdigest()[:12]


def _toplevel(cwd):
    rc, out, _ = git(["rev-parse", "--show-toplevel"], cwd)
    return out.strip() if rc == 0 and out.strip() else str(cwd)


def _untracked(top):
    """True when non-ignored untracked files exist ANYWHERE in the repository (session verify runs before any commit)."""
    rc, out, _ = git(["status", "--porcelain", "--untracked-files=all"], top)
    return rc != 0 or any(ln.startswith("??") for ln in out.splitlines())


def _program(name):
    """(path, None) or (None, why). PATH first, then the gearbox deploy folder, which is not on PATH on this Mac."""
    p = shutil.which(name) or shutil.which(name, path=os.path.expanduser("~/.claude/scripts"))
    return (os.path.abspath(p), None) if p else (None, f"{name} not found on PATH or in ~/.claude/scripts: "
                              "run ~/.claude/scripts/gearbox deploy, then re-run the gate")


@functools.lru_cache(maxsize=None)
def _govrun_has_max_run(govrun):
    # A bare `govrun --` gets the interactive class and its 1200 s deadline, so --max-run is passed only when listed.
    try:
        cp = subprocess.run([govrun, "--help"], capture_output=True, text=True, timeout=30,
                            env=ssio.build_allowlisted_env(_GOVRUN_ENV))
    except (OSError, subprocess.SubprocessError):
        return False
    if cp.returncode:  # a failed --help proves nothing: pass no --max-run
        return False
    return "--max-run" in (cp.stdout or "") + (cp.stderr or "")


def _pinned(top, name, pin):
    """True when the tree's target runs exactly what the registry pins: cirun reads the target from the
    snapshot, so without this a branch could change what its own gate runs on AWS."""
    try:
        with open(os.path.join(top, ".claude", "cirun-targets.json")) as f:
            t = sj.load_dict(f.read())["targets"][name]
        return (t["argv"], t.get("cwd", ".")) == (pin["argv"], pin.get("cwd", "."))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _preflight(g, cwd, top, allow, env_extra, untracked_check):
    """(extra cirun args, include untracked, None) or (None, None, (lane, why)) when the lane must not run."""
    if g.get("remote_pin") and not _pinned(top, g["remote"], g["remote_pin"]):
        return None, None, ("local-fallback", "target_modified")
    if not shutil.which("gitleaks"):            # without it cirun pushes an unscanned snapshot: never from a gate
        return None, None, ("local-fallback", "scanner_missing")
    if g.get("remote_args"):                    # the snapshot must show the same change set the local gate reads
        res = ssio.run_deploy_argv(g["remote_args"], cwd=cwd, timeout=300, env_allowlist=allow, env_extra=env_extra)
        lines = (res.get("stdout") or "").strip().split("\n") or [""]
        args = sj.load_dict('{"a": %s}' % (lines[-1] or "null"))
        args = (args or {}).get("a")
        if res.get("returncode") != 0 or not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
            why = lines[-1] if res.get("returncode") == 3 else "preflight_failed"
            return None, None, ("local-fallback", why)
        return ["--", *args], True, None
    if untracked_check and _untracked(top):
        return [], True, None
    return [], False, None


def _tree_reads_target(top, name):
    """True when the tree's OWN cirun_lib accepts its target file. A bad_target_file from the installed cirun is then
    version skew (a branch adds a target field before the deploy that teaches cirun the field), not a bad file."""
    if not os.path.isfile(os.path.join(top, "scripts", "cirun_lib.py")):
        return False
    code = "import sys; sys.path.insert(0, 'scripts'); import cirun_lib as c; c.check_targets(open(c.TARGET_FILE).read(), sys.argv[1])"
    return ssio.run_deploy_argv([sys.executable, "-c", code, name], cwd=top, timeout=60).get("returncode") == 0


def _parse(stdout):
    for blob in (stdout or "", *reversed((stdout or "").strip().split("\n"))):
        j = sj.load_dict(blob)
        if j is not None:
            return j
    return {}


def _quoted(excerpt):
    """The AWS log text for the gate result. EVERY line starts with "| ": land_flaky/land_load/land_repair read lines
    that start with FAILED, and the excerpt holds only some of the failed tests (the `failed` ids are the full list).
    The caller puts it BEFORE the `failed:` ids, because land_repair, land_gate and verify keep only the end."""
    s = excerpt if isinstance(excerpt, str) else ""
    s = re.sub(r"[^\x20-\x7e\n]", "?", s)[:4000].strip("\n")
    if not s.strip():
        return ""
    lines = s.split("\n")
    # The GATE_RESULT= lines hold the cause of a red run with no failed test ids (lint-size), and cirun puts them FIRST;
    # the readers keep the END, so they go last (cirun caps that part at 1000 characters; keep the newest that fit).
    gate, rest, used = [], [ln for ln in lines if "GATE_RESULT=" not in ln], 0
    for ln in reversed([ln for ln in lines if "GATE_RESULT=" in ln]):
        used += len(ln) + 1
        if used > 1000:
            break
        gate.insert(0, ln)
    return "\nlog from the AWS run:\n" + "\n".join("| " + ln for ln in rest + gate)


def _failed_files(top, target, ids):
    """`[[id, file]]` for land_flaky's per-file hold, each file relative to the repository root (None when it
    cannot be found: land_flaky then holds the whole gate). An id is a pytest node id (`a/b.py::t`, `report:
    "none"` targets) or a JUnit classname (`a.b::t`, `a.b.TestC::t`), both relative to the target's cwd."""
    try:
        with open(os.path.join(top, ".claude", "cirun-targets.json")) as f:
            cwd = sj.load_dict(f.read())["targets"][target].get("cwd", ".")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        cwd = "."
    out = []
    for i in ids:
        head = i.split("::")[0]
        if head.endswith(".py") or "/" in head:
            cands = [head]
        else:                                   # longest dotted prefix first: a.b.TestC -> a/b/TestC.py, a/b.py
            parts = head.split(".")
            cands = ["/".join(parts[:k]) + ".py" for k in range(len(parts), 0, -1)]
        rel = next((os.path.normpath(os.path.join(cwd, c)) for c in cands
                    if os.path.isfile(os.path.join(top, cwd, c))), None)
        out.append([i, None if rel is None or rel.startswith("..") else rel])
    return out


def _out(rc, text, lane, j, reason, t0, **extra):
    """A run_deploy_argv-shaped result. `rc=None` is indeterminate (argv_outcome reads `error`)."""
    r = {"returncode": rc, "stdout": text, "stderr": "", "timed_out": False, "lane": lane,
         "run_url": j.get("url"), "duration_s": j.get("duration_s", round(time.monotonic() - t0, 1)),
         "reason": reason, **extra}
    return {**r, "error": reason} if rc is None else r


def locally(local_env, env_extra, run):
    """The ONE wrapper of every LOCAL gate run (the non-remote branch, the fallback, the local re-run): `run(env)`
    inside `local_env()` when the caller gives one (a locked session's preparation and locks, held until the run
    ends), its values winning over `env_extra`. The AWS lane never calls it, so it takes no lock and touches no folder."""
    if local_env is None:
        return run(env_extra)
    with local_env() as env:
        return run({**(env_extra or {}), **env})


def execute(g, cwd, timeout, env_extra, plan_dir, phase, session_id, untracked_check=False, local_env=None):
    """`local_env`: an optional callable returning a context manager that yields extra env for a LOCAL run."""
    allow = g.get("env_allowlist", [])
    queued = bool(g.get("queue_wait_max"))
    if queued:      # its own clocks: the caller's cut `timeout` is replaced by the named deadlines (queue_clock)
        timeout = int(g.get("timeout") or 1200)
    if not g.get("remote"):
        return locally(local_env, env_extra, lambda env: (
            qc.run_gate(g, g["argv"], cwd=cwd, env_allowlist=allow, env_extra=env) if queued else
            ssio.run_deploy_argv(g["argv"], cwd=cwd, timeout=timeout, env_allowlist=allow, env_extra=env)))
    attempts = []
    res = _remote(g, cwd, timeout, allow, env_extra, session_id, untracked_check, attempts, local_env)
    if queued:
        res = {**res, "attempts": attempts}
    try:
        import run_state_io as rsi
        rsi.log_event(plan_dir, "gate_remote", session_ids=[], phase=phase, gate=g.get("name"),
                      key_session=session_id, remote=g["remote"], **meta(res))
    except Exception:  # noqa: BLE001 — fail open: the journal is best effort and never breaks a gate
        pass
    return res


def _cirun(g, argv, cwd, timeout, allow, env_extra):
    """cirun, as (result, JSON, exit); exit 3 (superseded) gets one re-run with the same key. A queue_wait_max
    gate's call is cut by the named deadlines and ended by process group."""
    run = qc.run if g.get("queue_wait_max") else ssio.run_deploy_argv
    for attempt in (1, 2):
        res = run(argv, cwd=cwd, timeout=timeout, env_allowlist=[*allow, *_CIRUN_ENV], env_extra=env_extra)
        j, rc = _parse(res.get("stdout")), res.get("returncode")
        if rc != 3 or attempt == 2:
            return res, j, rc


def _remote_attempt(res, j, rc, reason, secs):
    """The `gate_run` fields of the AWS attempt."""
    outcome = "pass" if rc == 0 else "fail" if rc in (1, 2, 70, 124) else "skipped"
    return qc.attempt({"cause": res.get("cause"), "exit_code": rc, "run_seconds": j.get("duration_s"),
                       "run_limit": secs}, "first", "remote", cirun_exit=rc, reason=reason, outcome=outcome)


def _record(attempts, res, j, rc, reason, secs, head, t0):
    """Log the AWS attempt. A named deadline that cut it is no verdict and gets no fallback: its result, else None."""
    attempts.append(_remote_attempt(res, j, rc, reason, secs))
    if not res.get("stop"):
        return None
    return _out(None, f"{head}\n{res['stdout']}", "remote", j, res["stop"], t0, cirun_exit=rc, stop=res["stop"])


def _rerun_gate(g, j, timeout):
    """Gate and timeout for local-rerun: narrow to AWS's failed test ids when complete, else full local argv."""
    ids, rerun = list(j.get("failed") or []), g.get("rerun_tests")
    if not (ids and rerun and j.get("reason") == "tests_failed" and not (j.get("no_report") or [])):
        return g, timeout
    narrow = {**g, "argv": [*rerun["argv"], *ids],
              "timeout": rerun.get("timeout", timeout),
              "queue_wait_max": rerun.get("queue_wait_max")}
    return narrow, narrow["timeout"]


def _remote(g, cwd, timeout, allow, env_extra, session_id, untracked_check, attempts, local_env=None):
    t0, top, target = time.monotonic(), _toplevel(cwd), g["remote"]
    secs = min(7200, max(60, int(g.get("remote_timeout") or g.get("timeout") or 1200)))
    fail_rc = 3 if g.get("indeterminate_exit") == 1 else 1      # a fail must never read as the gate's "could not decide"
    local = lambda lane, why, code=None: _local(g, cwd, timeout, allow, env_extra, lane, why, t0, code, attempts,  # noqa: E731
                                                local_env)
    extra, include, refused = _preflight(g, cwd, top, allow, env_extra, untracked_check)
    if refused:
        return local(*refused)
    cirun, missing = _program("cirun")
    if missing:                                 # no verdict, never a fallback
        return _out(None, missing, "remote", {}, missing, t0, cirun_exit=None)
    argv = [cirun, "--repo", cwd, "--target", target, "--key", run_key(top, session_id, target),
            "--json", "--timeout", str(secs), *(["--include-untracked"] if include else []), *extra]
    # +3000 s: cirun's own worst case is the test time plus about 40 min of queue and summary clocks
    res, j, rc = _cirun(g, argv, cwd, max(timeout, secs) + 3000, allow, env_extra)
    reason = j.get("reason") or res.get("error") or "unknown"
    head = f"cirun exit {rc} ({reason}) {j.get('url') or ''}".strip()
    if cut := _record(attempts, res, j, rc, reason, secs, head, t0):
        return cut
    if rc == 0 and g.get("expect"):             # cirun returns no test output and no test count to judge EXPECT on
        return _out(None, f"{head}\n{g.get('name')}: no verdict. The gate declares both `remote` and `expect`, and cirun "
                    "returns no test output to match. Drop `expect` or `remote` in the eval-gates registry.",
                    "remote", j, "expect_needs_output", t0, cirun_exit=0)
    if rc == 0:
        return _out(0, head, "remote", j, reason, t0, cirun_exit=0)
    if rc == 75:
        return local("local-fallback", f"cirun exit 75 ({reason})", 75)
    if rc == 1 and g.get("remote_rerun_local"):     # narrow to AWS's failed test ids when complete, else full local argv
        rg_target, rg_timeout = _rerun_gate(g, j, timeout)
        res = _local(rg_target, cwd, rg_timeout, allow, env_extra, "local-rerun", f"{head}: failed on AWS", t0, 1,
                     attempts, local_env)
        return {**res, "remote_exit": 1, "run_url": j.get("url")}
    if rc is None:                              # cirun hung or did not start: no verdict, never a fallback
        return _out(None, f"{head}: {res.get('stderr') or ''}", "remote", j, reason, t0, cirun_exit=None)
    if rc == 2 and reason == "bad_target_file" and _tree_reads_target(top, target):
        return local("local-fallback", f"{head}: the installed cirun is older than this tree's target file", 2)
    if rc in (3, 130):
        return _out(None, head, "remote", j, "superseded" if rc == 3 else "interrupted", t0, cirun_exit=rc)
    if rc in (1, 2, 70, 124):
        failed = [i for i in j.get("failed") or [] if isinstance(i, str)]
        ids = "".join(f"\n  {i}" for i in failed)
        # the readers keep the END of the text: the quoted log goes first, the failed ids last
        return _out(fail_rc, head + _quoted(j.get("excerpt")) + (f"\nfailed:{ids}" if ids else ""), "remote", j,
                    "timeout" if rc == 124 else reason, t0, cirun_exit=rc,
                    **({"failed_tests": _failed_files(top, target, failed)} if failed else {}))
    return _out(None, f"{head}: unexpected exit code", "remote", j, "unexpected_exit", t0, cirun_exit=rc)


def _local(g, cwd, timeout, allow, env_extra, lane, why, t0, cirun_exit, attempts, local_env=None):
    """Contract section 10: the gate's OWN argv and cwd (registry), never the tree's target file. It runs once,
    through govrun's ci class unless the argv calls govrun itself (a second one would wait for the slot forever).
    A govrun exit 75 is the gate's own queue-timeout answer (`indeterminate_exit`), never a second fallback."""
    pre = []
    if not _CALLS_GOVRUN.search("\n".join(g["argv"])):
        govrun, missing = _program("govrun")
        if missing:                             # nothing ran: no verdict
            return _out(None, f"{why}; {missing}", lane, {}, f"{why}; {missing}", t0, cirun_exit=cirun_exit)
        secs = int(g.get("timeout") or 1200)
        pre = [govrun, "--class", "ci", *(["--max-run", str(secs)] if _govrun_has_max_run(govrun) else []), "--"]
    if g.get("queue_wait_max"):                 # its argv calls govrun (registry check), so `pre` is empty
        res = locally(local_env, env_extra, lambda env: qc.run_gate(
            g, g["argv"], cwd=cwd, env_allowlist=[*allow, *_GOVRUN_ENV], env_extra=env, kind="local-fallback", lane=lane))
        attempts.extend(res["attempts"])
    else:
        res = locally(local_env, env_extra, lambda env: ssio.run_deploy_argv(
            [*pre, *g["argv"]], cwd=cwd, timeout=timeout, env_allowlist=[*allow, *_GOVRUN_ENV], env_extra=env))
    # the reason is NOT put in stderr: gate_miss/land_load read stdout+stderr, and the AWS link would satisfy `expect`
    return {**res, "note": f"{why}: ran locally", "lane": lane,
            "reason": why, "run_url": None, "cirun_exit": cirun_exit,
            "duration_s": round(time.monotonic() - t0, 1)}
