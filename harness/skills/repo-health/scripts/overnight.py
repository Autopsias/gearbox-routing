#!/usr/bin/env python3
"""Overnight repo-health runner for local suites and due full/seed scans.

Reads ~/.claude/repo-health-overnight.json (creating default when absent), runs
each step via govrun + `taskpolicy -b` (not the sast step) bounded by the 6 h deadline without taking
repo_lock itself, writes ~/.gearbox-state/repo-health-overnight/last-run.json + logs, and books one follow-up per failed step.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import external_results  # noqa: E402
import sast_scan  # noqa: E402
import secrets_scan  # noqa: E402
from common import parse_json, typed  # noqa: E402
from overnight_proc import _default_runner, _terminate_tree  # noqa: E402

JOB_DEADLINE_S, COLLECT_CAP_S, COLLECT_MAX_AGE_DAYS, WORKTREE_CAP_S = 21600, 300, 5, 900
SUITE_CAP_S, SAST_CAP_S, SECRETS_CAP_S = 7200, 10800, 10800
RUNTIME_PASS_LIMIT_S, TERM_GRACE_S, RUNNER_GRACE_S = 300, 30, 60
HEALTH_PY, SELF_PY = SCRIPT_DIR / "health.py", Path(__file__).resolve()
CONFIG_ENV, STATE_DIR_ENV, GOVRUN_ENV = "REPO_HEALTH_OVERNIGHT_CONFIG", "REPO_HEALTH_OVERNIGHT_DIR", "REPO_HEALTH_GOVRUN"
PASSED_RE, SEED_RE = re.compile(r"(\d+)\s+passed"), re.compile(r"--randomly-seed=(\d+)")


def default_config_path() -> Path:
    return Path(env).expanduser() if (env := os.environ.get(CONFIG_ENV)) else (Path.home() / ".claude" / "repo-health-overnight.json")


def default_state_dir() -> Path:
    if env := os.environ.get(STATE_DIR_ENV):
        return Path(env).expanduser()
    return Path(hb).expanduser().parent if (hb := os.environ.get("REPO_HEALTH_OVERNIGHT_HEARTBEAT")) else (Path.home() / ".gearbox-state" / "repo-health-overnight")


def heartbeat_path(state_dir: Path | None = None) -> Path:
    if state_dir is not None:
        return state_dir / "last-run.json"
    return Path(env).expanduser() if (env := os.environ.get("REPO_HEALTH_OVERNIGHT_HEARTBEAT")) else (default_state_dir() / "last-run.json")


def default_govrun() -> str:
    return os.environ.get(GOVRUN_ENV) or str(Path.home() / ".claude" / "scripts" / "govrun")


def default_config() -> dict:
    return {
        "job_deadline_s": JOB_DEADLINE_S, "collect_cap_s": COLLECT_CAP_S, "sast_cap_s": SAST_CAP_S, "secrets_cap_s": SECRETS_CAP_S,
        "repos": [
            {"name": "your-private-harness", "path": "~/your-private-harness"},
            {"name": "example-project", "path": "~/DeveloperFolder/example-project"},
            {"name": "example-project", "path": "~/DeveloperFolder/example-project", "suite": {
                "python": ".venv/bin/python", "pythonpath": "src", "import_check": "brain", "workers": 4, "cap_s": SUITE_CAP_S,
            }},
        ],
    }


def _read_config_file(path: Path) -> dict:
    data = parse_json(path.read_text(encoding="utf-8", errors="replace"), want=dict)
    if data is None:
        raise ValueError(f"invalid JSON in overnight config: {path}")
    return data


def load_or_init_config(path: Path, *, create_if_missing: bool = True) -> dict:
    """Load config from path; write default when absent (never overwrite)."""
    if path.is_file():
        return _read_config_file(path)
    cfg = default_config()
    if create_if_missing:
        with external_results.state_lock(path.with_suffix(".lock"), path):
            if path.is_file():
                return _read_config_file(path)
            external_results._atomic_write_text(path, json.dumps(cfg, indent=2) + "\n")
    return cfg


def _repo_entry(raw: dict) -> dict | None:
    if not isinstance(raw, dict) or not (raw_path := typed(raw.get("path"), str, "").strip()):
        return None
    resolved = Path(raw_path).expanduser().resolve()
    name = typed(raw.get("name"), str, "").strip() or resolved.name
    suite = raw.get("suite") if isinstance(raw.get("suite"), dict) else None
    return {"name": name, "path": resolved, "suite": suite}


def _pos_int(val, fallback: int) -> int:
    return val if isinstance(val, int) and not isinstance(val, bool) and val > 0 else fallback


def _has_remote_suite(repo: Path) -> bool:
    cfg_path = repo / ".claude" / "health" / "config.json"
    if not cfg_path.is_file():
        return False
    try:
        data = parse_json(cfg_path.read_text(encoding="utf-8", errors="replace"), want=dict) or {}
    except OSError:
        return False
    return bool(typed(data.get("suite_cirun_target"), str, "").strip())


def _worktree_ready(repo: Path, route: str) -> bool:
    try:
        return external_results.worktree_path(repo, route).exists()
    except ValueError:
        return False


def build_base_steps(cfg: dict) -> list[dict]:
    """Build ordered step specs from config: collect, suite/suite-wt, sast, secrets."""
    repos = [r for item in cfg.get("repos", []) if (r := _repo_entry(item)) is not None]
    c_cap, sa_cap, se_cap = _pos_int(cfg.get("collect_cap_s"), COLLECT_CAP_S), _pos_int(cfg.get("sast_cap_s"), SAST_CAP_S), _pos_int(cfg.get("secrets_cap_s"), SECRETS_CAP_S)
    steps = [{"repo": str(r["path"]), "name": r["name"], "kind": "collect", "cap_s": c_cap, "cores": 1} for r in repos]
    steps += [
        {"repo": str(r["path"]), "name": r["name"], "kind": "suite", "cap_s": _pos_int(s.get("cap_s"), SUITE_CAP_S), "cores": _pos_int(s.get("workers"), 4), "suite": s}
        for r in repos if (s := r["suite"])
    ]
    steps += [
        {"repo": str(r["path"]), "name": r["name"], "kind": "suite-wt", "cap_s": WORKTREE_CAP_S, "cores": 1}
        for r in repos if not r["suite"] and _has_remote_suite(r["path"])
    ]
    steps += [{"repo": str(r["path"]), "name": r["name"], "kind": "sast", "cap_s": sa_cap, "cores": 2} for r in repos]
    steps += [{"repo": str(r["path"]), "name": r["name"], "kind": "secrets", "cap_s": se_cap, "cores": 1} for r in repos]
    return steps


def prioritize_unfinished(base_steps: list[dict], prior_unfinished: list[dict]) -> list[dict]:
    """Put unfinished (repo, kind) steps from last run first, independent of HEAD."""
    by_key = {(s["repo"], s["kind"]): s for s in base_steps}
    ordered, seen = [], set()
    for item in prior_unfinished:
        if not isinstance(item, dict):
            continue
        raw_repo, kind = typed(item.get("repo"), str, "").strip(), typed(item.get("kind"), str, "").strip()
        key = (str(Path(raw_repo).expanduser().resolve()), kind) if raw_repo and kind else None
        if key and key in by_key and key not in seen:
            ordered.append({**by_key[key], "resumed": True})
            seen.add(key)
    ordered.extend(dict(s) for s in base_steps if (s["repo"], s["kind"]) not in seen)
    return ordered


def _load_heartbeat(hb_path: Path) -> dict:
    try:
        return (parse_json(hb_path.read_text(encoding="utf-8", errors="replace"), want=dict) or {}) if hb_path.is_file() else {}
    except OSError:
        return {}


def _repo_bootstrapped(repo: Path) -> bool:
    try:
        return sast_scan.read_marker(repo) is not None and bool(secrets_scan.last_marker(repo))
    except Exception:  # noqa: BLE001 — isolate corrupt repo marker reads
        return False


def is_bootstrap_complete(repos: list[Path]) -> bool:
    """True only when every configured repo has both a SAST marker and a secrets marker."""
    return bool(repos) and all(_repo_bootstrapped(r) for r in repos)


def step_skip_reason(step: dict) -> str:
    """Return non-empty reason if step is already current and should be skipped, else ''."""
    repo, kind = Path(step["repo"]), step["kind"]
    if not repo.is_dir():
        return f"repo directory missing: {repo}"
    if kind == "collect":
        return f"scorecard is within {COLLECT_MAX_AGE_DAYS} days" if external_results.card_is_recent(repo, COLLECT_MAX_AGE_DAYS) else ""
    if kind == "suite":
        head = external_results.resolve_commit(repo, "HEAD", allow_head=True)
        return f"test.suite already current for {head[:8]}" if head and external_results.read(repo, "test.suite", head)[0] is not None else ""
    if kind == "suite-wt":
        return "suite worktree already ready" if _worktree_ready(repo, "suite") else ""
    if kind == "sast":
        if not _worktree_ready(repo, "sast"):
            return ""
        return "" if sast_scan.full_scan_due(repo) is not None else "full sast scan not due"
    if kind == "secrets":
        return f"secrets marker present ({m[:8]})" if (m := secrets_scan.last_marker(repo)) else ""
    return ""


def _step_budgets(cap_s: int, remaining_s: int) -> tuple[int, int, int]:
    """Return (effective_cap, max_wait, runner_timeout) keeping wait+run <= remaining_s."""
    cap = max(1, min(cap_s, remaining_s))
    max_wait = max(0, min(cap, remaining_s - cap - RUNNER_GRACE_S))
    return cap, max_wait, max_wait + cap + RUNNER_GRACE_S


def build_step_command(step: dict, effective_cap: int, *, govrun: str, max_wait: int | None = None,
                       python_exe: str = sys.executable) -> tuple[list[str], dict[str, str]]:
    """Build govrun + taskpolicy -b argv (no taskpolicy for sast) and extra env vars for one step."""
    cap, kind, repo = max(1, int(effective_cap)), step["kind"], step["repo"]
    wait_s = cap if max_wait is None else max(0, int(max_wait))
    env_extra: dict[str, str] = {}
    if kind == "collect":
        inner = [python_exe, str(HEALTH_PY), "collect", "--repo", repo, "--only-if-older-than-days", str(COLLECT_MAX_AGE_DAYS)]
    elif kind == "suite":
        s = step.get("suite") or {}
        inner = [python_exe, str(SELF_PY), "_run-suite", "--repo", repo, "--cap", str(cap),
                 "--python", str(s.get("python") or ".venv/bin/python"), "--pythonpath", str(s.get("pythonpath") or "src"),
                 "--import-check", str(s.get("import_check") or "brain"), "--workers", str(_pos_int(s.get("workers"), 4))]
    elif kind == "suite-wt":
        inner = [python_exe, str(SELF_PY), "_ensure-worktree", "--repo", repo, "--route", "suite", "--cap", str(cap)]
    elif kind == "sast":
        inner, env_extra[sast_scan.CAP_ENV] = [python_exe, str(HEALTH_PY), "scan-sast", "--full", "--repo", repo], str(cap)
    elif kind == "secrets":
        inner, env_extra[secrets_scan.CAP_ENV] = [python_exe, str(HEALTH_PY), "scan-secrets", "--repo", repo], str(cap)
    else:
        raise ValueError(f"unknown step kind: {kind!r}")
    # semgrep under taskpolicy -b ran 16 times slower (528 s against 33 s) and passed its 3 h cap.
    low_prio = [] if kind == "sast" else ["taskpolicy", "-b"] if sys.platform == "darwin" else ["nice", "-n", "19"]
    return [govrun, "--class", "ci", "--cores", str(step.get("cores", 1)), "--max-wait", str(wait_s), "--max-run", str(cap), "--", *low_prio, *inner], env_extra


def _append_log(log_path: Path, line: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.write(line.rstrip("\n") + "\n")
            fh.flush()
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _utc_iso(now: float | None = None) -> str:
    return datetime.fromtimestamp(now if now is not None else time.time(), tz=timezone.utc).isoformat(timespec="seconds")


def _write_heartbeat(hb_path: Path, payload: dict) -> None:
    hb_path.parent.mkdir(parents=True, exist_ok=True)
    with external_results.state_lock(hb_path.with_suffix(".lock"), hb_path):
        external_results._atomic_write_text(hb_path, json.dumps(payload, indent=2) + "\n")


def _parse_last_json(stdout: str) -> dict | None:
    for ln in reversed((stdout or "").split("\n")):
        if ln.strip().startswith("{") and (data := parse_json(ln.strip(), want=dict)) is not None:
            return data
    return None


def _evaluate_step_result(step: dict, rc: int, stdout: str, stderr: str) -> tuple[str, str]:
    data = _parse_last_json(stdout)
    if rc != 0:
        return "failed", (data.get("detail") if data else "") or (stderr or stdout or f"exit {rc}").strip().splitlines()[-1]
    if step["kind"] in ("suite", "suite-wt", "sast", "secrets") and data is not None:
        return ("failed", str(data.get("detail") or "step recorded pending")) if data.get("status") == "pending" else ("ok", str(data.get("detail") or data.get("status") or "ok"))
    lines = (stdout or "").strip().splitlines()
    return "ok", lines[-1] if lines else "ok"


def _execute_one_step(step: dict, remaining_s: int, *, govrun: str, runner, log_path: Path, clock) -> tuple[str, str, float]:
    cap, max_wait, runner_timeout = _step_budgets(step["cap_s"], remaining_s)
    argv, env_extra = build_step_command(step, cap, govrun=govrun, max_wait=max_wait)
    t0 = clock()
    _append_log(log_path, f"{_utc_iso(t0)} STARTED repo={step['name']} kind={step['kind']} cap={cap}s wait={max_wait}s")
    rc, stdout, stderr = runner(argv, {**os.environ, **env_extra}, runner_timeout)
    elapsed = round(max(0.0, clock() - t0), 2)
    status, detail = _evaluate_step_result(step, rc, stdout, stderr)
    _append_log(log_path, f"{_utc_iso(clock())} FINISHED repo={step['name']} kind={step['kind']} status={status} seconds={elapsed} detail={detail}")
    return status, detail, elapsed


def run_job(cfg: dict, *, state_dir: Path, govrun: str | None = None, runner=None, clock=time.time) -> dict:
    """Execute the overnight plan, persisting durable state before and after each step."""
    govrun_cmd, run_fn, hb_path = govrun or default_govrun(), runner or _default_runner, heartbeat_path(state_dir)
    prior = _load_heartbeat(hb_path)
    steps = prioritize_unfinished(build_base_steps(cfg), prior.get("unfinished") or [])
    repos = [r["path"] for item in cfg.get("repos", []) if (r := _repo_entry(item)) is not None]
    start_ts, results = clock(), []
    job_deadline = start_ts + _pos_int(cfg.get("job_deadline_s"), JOB_DEADLINE_S)
    log_path = state_dir / f"{datetime.fromtimestamp(start_ts, tz=timezone.utc).date().isoformat()}.log"
    unfinished = [{"repo": s["repo"], "kind": s["kind"]} for s in steps]
    hb_payload = {"started_at": _utc_iso(start_ts), "finished_at": prior.get("finished_at"), "deadline_at": _utc_iso(job_deadline),
                  "bootstrap_complete": is_bootstrap_complete(repos), "unfinished": list(unfinished), "steps": results}
    _write_heartbeat(hb_path, hb_payload)

    for idx, step in enumerate(steps):
        key = {"repo": step["repo"], "kind": step["kind"]}
        try:
            if reason := step_skip_reason(step):
                status, detail, elapsed = "skipped", reason, 0.0
            else:
                remaining = int(job_deadline - clock())
                if remaining <= 0:
                    results.extend({"repo": r["repo"], "name": r["name"], "kind": r["kind"], "status": "deferred", "seconds": 0.0, "detail": "job deadline reached"} for r in steps[idx:])
                    _append_log(log_path, f"{_utc_iso(clock())} DEADLINE remaining_steps={len(steps) - idx}")
                    break
                status, detail, elapsed = _execute_one_step(step, remaining, govrun=govrun_cmd, runner=run_fn, log_path=log_path, clock=clock)
        except Exception as exc:  # noqa: BLE001 — isolate per-step failures so remaining repos run
            status, detail, elapsed = "failed", f"{type(exc).__name__}: {exc}", 0.0
            _append_log(log_path, f"{_utc_iso(clock())} FAILED repo={step['name']} kind={step['kind']} detail={detail}")
        results.append({"repo": step["repo"], "name": step["name"], "kind": step["kind"], "status": status, "seconds": elapsed, "detail": detail})
        if status in ("ok", "skipped"):
            unfinished = [u for u in unfinished if u != key]
        hb_payload.update(unfinished=list(unfinished), bootstrap_complete=is_bootstrap_complete(repos))
        _write_heartbeat(hb_path, hb_payload)

    hb_payload.update(finished_at=_utc_iso(clock()), bootstrap_complete=is_bootstrap_complete(repos))
    _write_heartbeat(hb_path, hb_payload)
    return hb_payload


def build_suite_command(py_abs: str, *, workers: int = 4, has_randomly: bool = False, seed: int | None = None) -> list[str]:
    """Build pytest argv for local suite, adding -p randomly only when available."""
    cmd = [py_abs, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", str(workers), "--dist", "loadfile"]
    if not has_randomly:
        return cmd
    return cmd + (["-p", "randomly", f"--randomly-seed={seed}"] if seed is not None else ["-p", "randomly"])


def _check_worktree_import(py_abs: str, import_pkg: str, wt: Path, env: dict[str, str]) -> tuple[bool, str]:
    try:
        p = subprocess.run([py_abs, "-c", f"import {import_pkg}; print({import_pkg}.__file__)"], cwd=wt, env=env, capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"import check failed: {exc}"
    if p.returncode != 0 or not p.stdout.strip():
        return False, "tests would import the checkout, not HEAD"
    mod_path = Path(p.stdout.strip().splitlines()[-1]).resolve()
    return (True, str(mod_path)) if mod_path.is_relative_to(wt.resolve()) else (False, "tests would import the checkout, not HEAD")


def _has_pytest_randomly(py_abs: str, wt: Path, env: dict[str, str]) -> bool:
    try:
        return subprocess.run([py_abs, "-c", "import pytest_randomly"], cwd=wt, env=env, capture_output=True, text=True, errors="replace", timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _run_pytest_to_file(cmd: list[str], wt: Path, env: dict[str, str], cap_s: float) -> tuple[int | None, str, float]:
    fd, tmp_name = tempfile.mkstemp(prefix="overnight-suite-", suffix=".log")
    tmp_path, t0 = Path(tmp_name), time.monotonic()
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            proc = subprocess.Popen(cmd, cwd=wt, env=env, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                rc = proc.wait(timeout=max(1.0, cap_s))
            except subprocess.TimeoutExpired:
                _terminate_tree(proc, grace_s=TERM_GRACE_S)
                rc = None
        return rc, tmp_path.read_text(encoding="utf-8", errors="replace"), round(time.monotonic() - t0, 2)
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink()


def _parse_pytest_outcome(rc: int | None, output: str, elapsed: float, cap_s: int) -> tuple[str, str, str, str, int | None]:
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    summary = lines[-1] if lines else f"exit {rc}"
    seed = int(m.group(1)) if (m := SEED_RE.search(output)) else None
    rt_st = "pass" if elapsed < RUNTIME_PASS_LIMIT_S else "warn"
    if rc is None:
        return "pending", f"timed out: local suite passed its {cap_s}s cap", "pending", "suite timed out", seed
    if rc == 0:
        if (m_pass := PASSED_RE.search(output)) and int(m_pass.group(1)) > 0:
            return "pass", f"overnight pytest: {summary}", rt_st, f"overnight pytest: {elapsed:.1f}s", seed
        return "pending", "no test passed", "pending", "no test passed", seed
    if rc == 1:
        return "fail", f"overnight pytest: {summary}", rt_st, f"overnight pytest: {elapsed:.1f}s", seed
    return "pending", f"overnight pytest exited {rc}: {summary}", "pending", "suite did not finish", seed


def _publish_suite_results(repo: Path, head: str, s_st: str, s_det: str, rt_st: str, rt_det: str,
                           elapsed: float | None, seed: int | None, has_randomly: bool | None) -> dict:
    base = {"commit": head, "source": "overnight"}
    external_results.publish(repo, {**base, "check_id": "test.suite", "status": s_st, "detail": s_det, "seconds": elapsed, "seed": seed, "randomly": has_randomly})
    external_results.publish(repo, {**base, "check_id": "test.runtime", "status": rt_st, "detail": rt_det, "seconds": elapsed})
    ps_st, ps_det = external_results.parallel_safety(repo, head=head)
    external_results.publish(repo, {**base, "check_id": "test.parallel-safety", "status": ps_st, "detail": ps_det, "seconds": None})
    return {"status": s_st, "detail": s_det, "runtime_status": rt_st, "parallel_safety": ps_st, "seconds": elapsed, "randomly": has_randomly, "seed": seed}


def run_suite_step(repo: Path, *, cap_s: int, python_rel: str, pythonpath_rel: str, import_pkg: str, workers: int) -> dict:
    """Run local pytest suite in clean_head_worktree under repo_lock('suite')."""
    repo = repo.resolve()
    head = external_results.resolve_commit(repo, "HEAD", allow_head=True)
    if not head:
        return {"status": "pending", "detail": "cannot resolve HEAD"}
    py_abs = os.path.abspath(str(Path(python_rel).expanduser() if Path(python_rel).is_absolute() else (repo / python_rel)))
    t0 = time.monotonic()
    try:
        with external_results.repo_lock(repo, "suite", wait=False, deadline_s=cap_s, holder="overnight-suite"):
            with external_results.clean_head_worktree(repo, "suite", commit=head, create=True, timeout_s=min(900, cap_s)) as wt:
                env = {**os.environ, "PYTHONPATH": str((wt / pythonpath_rel).resolve()) if pythonpath_rel else str(wt.resolve())}
                ok, info = _check_worktree_import(py_abs, import_pkg, wt, env)
                if not ok:
                    return _publish_suite_results(repo, head, "pending", info, "pending", info, None, None, None)
                has_randomly = _has_pytest_randomly(py_abs, wt, env)
                chosen_seed = secrets.randbelow(2**31 - 1) + 1 if has_randomly else None
                cmd = build_suite_command(py_abs, workers=workers, has_randomly=has_randomly, seed=chosen_seed)
                rc, output, elapsed = _run_pytest_to_file(cmd, wt, env, max(1.0, cap_s - (time.monotonic() - t0)))
    except (external_results.LockBusyError, external_results.WorktreeError) as exc:
        return _publish_suite_results(repo, head, "pending", str(exc), "pending", str(exc), None, None, None)
    s_st, s_det, rt_st, rt_det, seed = _parse_pytest_outcome(rc, output, elapsed, cap_s)
    return _publish_suite_results(repo, head, s_st, s_det, rt_st, rt_det, elapsed, seed if seed is not None else chosen_seed, has_randomly)


def ensure_worktree_step(repo: Path, *, route: str, cap_s: int) -> dict:
    """Create or refresh persistent clean HEAD worktree under repo_lock(route)."""
    repo = repo.resolve()
    try:
        with external_results.repo_lock(repo, route, wait=False, deadline_s=cap_s, holder=f"overnight-{route}-wt"):
            with external_results.clean_head_worktree(repo, route, commit="HEAD", create=True, timeout_s=min(900, cap_s)) as wt:
                return {"status": "ok", "detail": f"prepared {wt}"}
    except (external_results.LockBusyError, external_results.WorktreeError) as exc:
        return {"status": "pending", "detail": str(exc)}


def format_dry_run(cfg: dict, *, config_path: Path, state_dir: Path, govrun: str) -> str:
    """Format the planned steps per repo with caps and commands."""
    steps = prioritize_unfinished(build_base_steps(cfg), _load_heartbeat(heartbeat_path(state_dir)).get("unfinished") or [])
    deadline_s = _pos_int(cfg.get("job_deadline_s"), JOB_DEADLINE_S)
    lines = [f"config: {config_path}", f"state_dir: {state_dir}", f"job_deadline_s: {deadline_s}", f"planned_steps: {len(steps)}", ""]
    for idx, step in enumerate(steps, 1):
        skip, (cap, max_wait, _) = step_skip_reason(step), _step_budgets(step["cap_s"], deadline_s)
        argv, env_extra = build_step_command(step, cap, govrun=govrun, max_wait=max_wait)
        env_prefix = " ".join(f"{k}={v}" for k, v in env_extra.items())
        lines.append(f"{idx}. {step['name']} ({step['repo']}) | kind={step['kind']} | cap={cap}s | {f'SKIP ({skip})' if skip else 'RUN'}{' [resumed]' if step.get('resumed') else ''}")
        lines.append(f"   cmd: {(env_prefix + ' ') if env_prefix else ''}{' '.join(argv)}")
    return "\n".join(lines) + "\n"


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Overnight repo-health runner.")
    ap.add_argument("--config", type=Path, default=None, help="config JSON path")
    ap.add_argument("--state-dir", type=Path, default=None, help="state/log directory")
    ap.add_argument("--dry-run", action="store_true", help="print planned steps and caps without running")
    subs = ap.add_subparsers(dest="subcmd")
    rs = subs.add_parser("_run-suite", help=argparse.SUPPRESS)
    rs.add_argument("--repo", required=True)
    for flag, default in (("--cap", SUITE_CAP_S), ("--workers", 4)):
        rs.add_argument(flag, type=int, default=default)
    for flag, default in (("--python", ".venv/bin/python"), ("--pythonpath", "src"), ("--import-check", "brain")):
        rs.add_argument(flag, default=default)
    ew = subs.add_parser("_ensure-worktree", help=argparse.SUPPRESS)
    ew.add_argument("--repo", required=True)
    ew.add_argument("--route", required=True, choices=external_results.VALID_ROUTES)
    ew.add_argument("--cap", type=int, default=WORKTREE_CAP_S)
    return ap.parse_args(argv)


def book_failed_steps(payload: dict, *, followup: Path | None = None, runner=subprocess.run) -> int:
    """Book one follow-up per failed step: the health page shows such a step only as 'pending' (scan failure hidden 2026-12-14 to 2026-12-21)."""
    fu, booked = followup or (Path.home() / ".claude" / "scripts" / "followup.py"), 0
    for s in (payload.get("steps") or []) if fu.is_file() else []:
        if s.get("status") != "failed":
            continue
        check = (f"The Monday night repo-health job ended its {s['kind']} step for {s['name']} with status=failed: {str(s.get('detail'))[:300]}. "
                 "Read the newest logs in ~/.gearbox-state/repo-health-overnight/ and give each FINISHED line of this repo and kind. Resolved when a later "
                 "run shows status=ok. If the step failed in 2 runs in a row, close with --needs-you and name the cause from the log. Read-only.")
        argv = [sys.executable, str(fu), "add", "--title", f"overnight {s['kind']} step failed: {s['name']}", "--due", datetime.now().date().isoformat(),
                "--repo", s["repo"], "--key", f"overnight-failed-{s['name']}-{s['kind']}", "--check", check]
        with contextlib.suppress(OSError, subprocess.SubprocessError):  # a booking fault must never fail the job
            booked += runner(argv, capture_output=True, text=True, timeout=60, check=False).returncode == 0
    return booked


def main(argv: list[str] | None = None) -> int:
    ns = _parse_args(argv)
    if ns.subcmd == "_run-suite":
        out = run_suite_step(Path(ns.repo), cap_s=ns.cap, python_rel=ns.python, pythonpath_rel=ns.pythonpath, import_pkg=ns.import_check, workers=ns.workers)
        print(json.dumps(out))
        return 0 if out.get("status") != "pending" else 1
    if ns.subcmd == "_ensure-worktree":
        out = ensure_worktree_step(Path(ns.repo), route=ns.route, cap_s=ns.cap)
        print(json.dumps(out))
        return 0 if out.get("status") != "pending" else 1
    cfg_path, st_dir = (ns.config or default_config_path()).expanduser(), (ns.state_dir or default_state_dir()).expanduser()
    cfg = load_or_init_config(cfg_path, create_if_missing=not ns.dry_run)
    if ns.dry_run:
        sys.stdout.write(format_dry_run(cfg, config_path=cfg_path, state_dir=st_dir, govrun=default_govrun()))
    else:
        book_failed_steps(run_job(cfg, state_dir=st_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
