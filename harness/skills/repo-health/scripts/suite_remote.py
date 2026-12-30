#!/usr/bin/env python3
"""Remote test suite runner: test.suite, test.runtime, and test.parallel-safety via cirun.

Runs cirun from the repo's persistent clean HEAD worktree (`route='suite'`) with a fixed
`--key` and a target-derived cap, verifies the snapshot tree matches the target commit,
maps every cirun exit code, publishes results only through external_results.publish(),
and recomputes test.parallel-safety after writing test.suite.
"""
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
from pathlib import Path

from card import health_dir, load_card
from common import parse_json, run, typed, typed_items
from external_results import (
    COMMIT_RE,
    LockBusyError,
    WorktreeError,
    clean_head_worktree,
    common_git_dir,
    parallel_safety,
    publish,
    read,
    repo_lock,
    resolve_card_commit,
    resolve_commit,
)

DEFAULT_TARGET_TIMEOUT_S = 1800
# docs/reference_cirun_contract.md clocks:
# 600s shard start + target timeout + 300s setup + 600s summary queue + 600s summary run + 300s cleanup
CAP_OVERHEAD_S = 600 + 300 + 600 + 600 + 300
RUNTIME_PASS_LIMIT_S = 300
TERM_GRACE_S = 30
MAX_FAILED_IDS = 5
CIRUN_ENV = "REPO_HEALTH_CIRUN"
CAP_ENV = "REPO_HEALTH_SUITE_CAP_S"
NO_TEST_GUARD_RE = re.compile(r"\[1-9\]\[0-9\]\*\s+passed")
SEED_RE = re.compile(r"--randomly-seed=(\d+)")


def _repo_name(repo):
    gd = common_git_dir(repo)
    if gd is not None and gd.name == ".git":
        return gd.parent.name
    return Path(repo).resolve().name


def suite_key(repo, target):
    """Fixed cirun --key for (repo, target), guaranteed to match ^[A-Za-z0-9_-]{1,40}$."""
    raw = f"repo-health-{_repo_name(repo)}-{target}"
    clean = re.sub(r"[^A-Za-z0-9_-]+", "-", raw).strip("-") or "repo-health-suite"
    if len(clean) <= 40:
        return clean
    digest = hashlib.sha1(clean.encode("utf-8")).hexdigest()[:8]
    return f"{clean[:31].rstrip('-')}-{digest}"


def _load_config(repo):
    p = health_dir(Path(repo)) / "config.json"
    if not p.is_file():
        return {}
    try:
        return parse_json(p.read_text(encoding="utf-8", errors="replace")) or {}
    except OSError:
        return {}


def _resolve_target_commit(repo, commit):
    if commit is not None:
        return resolve_commit(repo, commit, allow_head=True)
    try:
        card = load_card(Path(repo))
    except (OSError, ValueError):
        card = None
    if card:
        sha = resolve_card_commit(repo, card)
        if sha:
            return sha
    return resolve_commit(repo, "HEAD", allow_head=True)


def _repeat_reason(repo, target_commit):
    """Why a run without --commit would only repeat a saved pass of an old commit, else ""."""
    head = resolve_commit(repo, "HEAD", allow_head=True)
    if head == target_commit:
        return ""
    rec, _ = read(repo, "test.suite", target_commit)
    if rec is None or rec["status"] != "pass":
        return ""
    return (f"not run: the scorecard is for {target_commit[:8]}, which passed already, and HEAD is "
            f"{head[:8]}. Run `health.py collect` first, then this again (or name a commit with --commit)")


def _read_target_spec(repo, commit, target):
    """Return target dict from .claude/cirun-targets.json at commit (or working tree fallback)."""
    text = ""
    if commit:
        rc, out = run(["git", "show", f"{commit}:.claude/cirun-targets.json"], repo)
        if rc == 0 and out.strip():
            text = out
    if not text:
        p = Path(repo) / ".claude" / "cirun-targets.json"
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
    data = parse_json(text) or {}
    targets = typed(data.get("targets"), dict, {})
    return typed(targets.get(target), dict, {})


def target_cap_seconds(target_spec):
    """Derive suite-remote timeout cap from the cirun target timeout and contract clocks."""
    env_cap = os.environ.get(CAP_ENV)
    if env_cap:
        try:
            v = int(env_cap)
            if v > 0:
                return v
        except ValueError:
            pass
    raw = target_spec.get("timeout", DEFAULT_TARGET_TIMEOUT_S)
    timeout = raw if isinstance(raw, int) and not isinstance(raw, bool) and 60 <= raw <= 7200 else DEFAULT_TARGET_TIMEOUT_S
    return timeout + CAP_OVERHEAD_S


def has_no_test_guard(target_spec):
    """True when the target's argv enforces a non-zero passed count (`[1-9][0-9]* passed`)."""
    argv = typed_items(target_spec.get("argv"), str)
    return any(NO_TEST_GUARD_RE.search(part) for part in argv)


def _cirun_argv(cirun_cmd=None):
    if cirun_cmd is not None:
        return shlex.split(cirun_cmd) if isinstance(cirun_cmd, str) else list(cirun_cmd)
    env_cmd = os.environ.get(CIRUN_ENV)
    if env_cmd:
        return shlex.split(env_cmd)
    local_script = Path(__file__).resolve().parents[3] / "scripts" / "cirun.py"
    if local_script.is_file():
        return [sys.executable, str(local_script)]
    deployed = Path.home() / ".claude" / "scripts" / "cirun.py"
    if deployed.is_file():
        return [sys.executable, str(deployed)]
    return ["cirun"]


def _kill_pg(pid, sig):
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def _stop_process_group(proc, term_grace_s):
    """SIGTERM the process group, wait up to term_grace_s, then SIGKILL."""
    _kill_pg(proc.pid, signal.SIGTERM)
    try:
        proc.communicate(timeout=max(0.05, term_grace_s))
        return
    except subprocess.TimeoutExpired:
        _kill_pg(proc.pid, signal.SIGKILL)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _execute_cirun(cmd, cwd, cap, *, term_grace_s=None):
    """Run cirun under a process-group cap; returns (returncode_or_None, stdout, stderr)."""
    grace = TERM_GRACE_S if term_grace_s is None else term_grace_s
    try:
        p = subprocess.Popen(
            cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, errors="replace", start_new_session=True,
        )
    except OSError as e:
        return -1, "", f"cannot start {cmd[0]}: {e.strerror or e}"
    try:
        out, err = p.communicate(timeout=cap)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        _stop_process_group(p, grace)
        return None, "", f"timed out after {cap}s cap"


def _parse_cirun_json(stdout):
    lines = [ln.strip() for ln in (stdout or "").split("\n") if ln.strip()]
    if not lines:
        return None
    return parse_json(lines[-1], want=dict)


def _snapshot_matches_commit(wt, repo, snap_sha, target_commit):
    if not isinstance(snap_sha, str) or not COMMIT_RE.fullmatch(snap_sha):
        return False
    rc1, snap_tree = run(["git", "rev-parse", f"{snap_sha}^{{tree}}"], wt)
    rc2, head_tree = run(["git", "rev-parse", f"{target_commit}^{{tree}}"], repo)
    st, ht = snap_tree.strip(), head_tree.strip()
    return rc1 == 0 and rc2 == 0 and bool(COMMIT_RE.fullmatch(st)) and st == ht


def _extract_seed(data):
    raw_seed = data.get("seed")
    if isinstance(raw_seed, (int, str)) and not isinstance(raw_seed, bool) and str(raw_seed).strip():
        return str(raw_seed).strip()
    excerpt = typed(data.get("excerpt"), str, "")
    m = SEED_RE.search(excerpt)
    return m.group(1) if m else None


def _map_suite(code, reason, data, *, target, guard, repo_name, report_mode=""):
    if code == 0:
        passed = data.get("passed")
        if isinstance(passed, int) and not isinstance(passed, bool):
            st, det = ("pass", f"cirun {target}: {passed} passed") if passed > 0 else ("pending", "no test passed")
        elif guard:
            st, det = "pass", f"cirun {target}: passed (no-test guard)"
        else:
            st, det = "pending", "no test passed"
    elif code == 1:
        failed = [x for x in typed_items(data.get("failed"), str) if x.strip()]
        no_rep = [str(x) for x in typed(data.get("no_report"), list, []) if x is not None]
        if failed:
            shown = ", ".join(failed[:MAX_FAILED_IDS])
            more = f" (+{len(failed) - MAX_FAILED_IDS} more)" if len(failed) > MAX_FAILED_IDS else ""
            st, det = "fail", f"cirun {target}: {len(failed)} failed: {shown}{more}"
            if no_rep:
                det += f"; no_report shard(s): {', '.join(no_rep)}"
        elif reason == "tests_failed" and report_mode == "none":
            st, det = "fail", f"cirun {target}: tests_failed (report=none; no test ids)"
        else:
            st, det = "pending", f"cirun {target}: {reason} (no failed test ids)"
    else:
        st, det = "pending", f"cirun {target}: exit {code} ({reason})"
    if repo_name == "your-private-harness" and st in ("pass", "fail"):
        det += " (macos_host tests run only locally and are not in this result)"
    return st, det


def _map_runtime(suite_status, data, target):
    rdur = data.get("duration_s")
    if (suite_status in ("pass", "fail") and data.get("duration_source") == "runner"
            and isinstance(rdur, (int, float)) and not isinstance(rdur, bool) and rdur >= 0):
        rt_s = float(rdur)
        rt_st = "pass" if rt_s < RUNTIME_PASS_LIMIT_S else "warn"
        return rt_st, f"cirun {target}: {rt_s:.1f}s (longest shard, no queue)", rt_s
    return "pending", "runtime not reported by the runner", None


def _map_outcome(rc, data, *, target, guard, repo_name, tree_ok, report_mode=""):
    """Map cirun output into (suite_status, suite_detail, rt_status, rt_detail, rt_seconds, seed)."""
    if rc is None:
        return "pending", f"cirun {target}: timed out past cap", "pending", "runtime not reported by the runner", None, None
    if data is None:
        return "pending", f"cirun {target}: malformed JSON (exit {rc})", "pending", "runtime not reported by the runner", None, None
    code = data.get("exit") if isinstance(data.get("exit"), int) and not isinstance(data.get("exit"), bool) else rc
    reason = typed(data.get("reason"), str, "").strip() or f"exit {code}"
    if code in (0, 1) and not tree_ok:
        return "pending", "snapshot is not HEAD", "pending", "snapshot is not HEAD", None, None
    s_st, s_det = _map_suite(code, reason, data, target=target, guard=guard, repo_name=repo_name, report_mode=report_mode)
    rt_st, rt_det, rt_s = _map_runtime(s_st, data, target)
    return s_st, s_det, rt_st, rt_det, rt_s, _extract_seed(data)


def record(repo, set_result, *, commit=None, wait_lock=False, target=None,
           cirun_cmd=None, create_worktree=False, source="cirun"):
    """Run cirun in the clean HEAD suite worktree, publish suite/runtime, recompute parallel-safety."""
    del set_result  # results are written only through external_results.publish()
    repo = Path(repo).resolve()
    cfg = _load_config(repo)
    target_name = (target or typed(cfg.get("suite_cirun_target"), str, "")).strip()
    if not target_name:
        out = {"status": "na", "detail": "no suite_cirun_target configured"}
        print(json.dumps(out))
        return out
    has_randomly = cfg.get("suite_has_randomly") if isinstance(cfg.get("suite_has_randomly"), bool) else None
    target_commit = _resolve_target_commit(repo, commit)
    if not target_commit:
        out = {"status": "pending", "detail": f"invalid or unresolvable commit: {commit!r}"}
        print(json.dumps(out))
        return out
    if commit is None and (why := _repeat_reason(repo, target_commit)):
        out = {"status": "pending", "detail": why}
        print(json.dumps(out))
        return out
    spec = _read_target_spec(repo, target_commit, target_name)
    cap = target_cap_seconds(spec)
    guard = has_no_test_guard(spec)
    report_mode = typed(spec.get("report"), str, "").strip().lower()
    key = suite_key(repo, target_name)
    rname = _repo_name(repo)
    try:
        with repo_lock(repo, "suite", wait=wait_lock, deadline_s=cap, holder="suite-remote"):
            try:
                with clean_head_worktree(repo, "suite", commit=target_commit, create=create_worktree) as wt:
                    # --fresh: this measures run time and test order, so an earlier pass is no answer
                    cmd = [*_cirun_argv(cirun_cmd), "--repo", str(wt), "--target", target_name, "--key", key, "--json", "--fresh"]
                    rc, stdout, _err = _execute_cirun(cmd, wt, cap)
                    data = _parse_cirun_json(stdout) if rc is not None else None
                    tree_ok = _snapshot_matches_commit(wt, repo, data.get("sha"), target_commit) if data else False
            except WorktreeError as e:
                s_st, s_det, rt_st, rt_det, rt_s, seed, data = "pending", str(e), "pending", str(e), None, None, None
            else:
                s_st, s_det, rt_st, rt_det, rt_s, seed = _map_outcome(
                    rc, data, target=target_name, guard=guard, repo_name=rname, tree_ok=tree_ok,
                    report_mode=report_mode,
                )
    except LockBusyError as e:
        out = {"status": "pending", "detail": str(e)}
        print(json.dumps(out))
        return out
    publish(repo, {
        "check_id": "test.suite", "status": s_st, "detail": s_det, "commit": target_commit,
        "source": source, "seconds": rt_s, "seed": seed, "randomly": has_randomly,
    })
    publish(repo, {
        "check_id": "test.runtime", "status": rt_st, "detail": rt_det, "commit": target_commit,
        "source": source, "seconds": rt_s,
    })
    ps_st, ps_det = parallel_safety(repo, head=target_commit)
    publish(repo, {
        "check_id": "test.parallel-safety", "status": ps_st, "detail": ps_det, "commit": target_commit,
        "source": source, "seconds": None,
    })
    out = {
        "commit": target_commit, "target": target_name, "key": key, "cap_s": cap,
        "suite": {"status": s_st, "detail": s_det},
        "runtime": {"status": rt_st, "detail": rt_det, "seconds": rt_s},
        "parallel_safety": {"status": ps_st, "detail": ps_det},
        "cirun": data,
    }
    print(json.dumps(out))
    return out
