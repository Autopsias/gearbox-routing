#!/usr/bin/env python3
"""sec.sast: diff-aware semgrep scan in a clean HEAD worktree, under a post-lock cap.

Runs a full scan only with `--full` (overnight job / seeding). The weekly path
never runs a full scan: when `full_scan_due(repo)` returns a reason, it records
`pending` ('full scan due: <reason>; the overnight job runs it').

State lives under the repo's COMMON git dir (never in the tracked tree):
  * `repo-health-sast-marker`: full sha, semgrep_version, config, last_full_scan.
    Moves after every finished scan (pass, warn, or fail); unchanged on cap,
    crash, or semgrep error. `last_full_scan` updates only on a finished FULL scan.
  * `repo-health-sast-open.json`: open findings (rule_id, path, severity,
    fingerprint of the matched line — never code text). A ranged scan only adds
    findings; an entry leaves only when a later FULL scan no longer reports it.
"""
import hashlib
import json
import os
import shlex
import signal
import subprocess
import time
from datetime import date
from pathlib import Path

from card import load_card
from common import parse_json, run, typed
from external_results import (
    COMMIT_RE, LockBusyError, WorktreeError, _atomic_write_text, _contained,
    clean_head_worktree, common_git_dir, publish, repo_lock,
    resolve_card_commit, resolve_commit, state_lock,
)

CAP_ENV, DEFAULT_CAP_S = "REPO_HEALTH_SAST_CAP_S", 780
RESERVE_S = 60
TERM_GRACE_S = 30
FULL_SCAN_MAX_AGE_DAYS = 28
BIN_ENV = "REPO_HEALTH_SEMGREP"
CONFIG_ENV = "REPO_HEALTH_SAST_CONFIG"
MARKER_FILE = "repo-health-sast-marker"
OPEN_FILE = "repo-health-sast-open.json"
STATE_LOCK_FILE = "repo-health-sast-state.lock"
HIGH_SEVERITIES = frozenset({"ERROR", "HIGH", "CRITICAL"})
INCOMPLETE_ERROR_TYPES = frozenset({
    "timeout", "timeoutduringinterfile", "outofmemory", "outofmemoryduringinterfile",
    "fatalerror", "semgreperror", "toomanymatches",
})


def cap_seconds():
    try:
        cap = int(os.environ.get(CAP_ENV, DEFAULT_CAP_S))
    except ValueError:
        return DEFAULT_CAP_S
    return cap if cap > 0 else DEFAULT_CAP_S


def semgrep_bin():
    parts = shlex.split(os.environ.get(BIN_ENV, "semgrep"))
    return parts or ["semgrep"]


def sast_configs(repo):
    del repo
    override = os.environ.get(CONFIG_ENV, "").strip()
    if override:
        items = [c.strip() for c in override.split(",") if c.strip()]
        if items:
            return items
    return ["p/default"]


def config_string(configs):
    return ",".join(configs)


def _semgrep_env():
    env = dict(os.environ)
    env["SEMGREP_ENABLE_VERSION_CHECK"] = "0"
    env["SEMGREP_SEND_METRICS"] = "off"
    return env


def semgrep_version(repo, *, timeout_s=60):
    """Return (version_str, '') on success, else (None, error_detail)."""
    cmd = semgrep_bin() + ["--version"]
    try:
        p = subprocess.run(
            cmd, cwd=repo, capture_output=True, text=True, errors="replace",
            timeout=max(1, timeout_s), env=_semgrep_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"cannot run {cmd[0]} --version: {e}"
    if p.returncode != 0:
        msg = _first_line(p.stderr or p.stdout) or f"exit {p.returncode}"
        return None, f"semgrep --version failed: {msg}"
    ver = _first_line(p.stdout)
    if not ver:
        return None, "semgrep --version returned empty output"
    return ver, ""


def _first_line(text):
    for ln in (text or "").splitlines():
        s = ln.strip()
        if s:
            return s
    return ""


def _common_file(repo, filename):
    gd = common_git_dir(repo)
    return _contained(gd, filename) if gd is not None else None


def read_marker(repo):
    mp = _common_file(repo, MARKER_FILE)
    if mp is None or not mp.is_file():
        return None
    try:
        data = parse_json(mp.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    if not isinstance(data, dict):
        return None
    sha = typed(data.get("sha"), str, "").strip()
    if not COMMIT_RE.fullmatch(sha):
        return None
    return data


def write_marker(repo, sha, version, cfg_str, last_full_scan):
    mp = _common_file(repo, MARKER_FILE)
    lp = _common_file(repo, STATE_LOCK_FILE)
    if mp is None or lp is None:
        raise ValueError(f"not a git repository: {repo}")
    payload = json.dumps({
        "sha": sha,
        "semgrep_version": version,
        "config": cfg_str,
        "last_full_scan": last_full_scan,
    }, indent=1) + "\n"
    with state_lock(lp, mp):
        _atomic_write_text(mp, payload)


def read_open_findings(repo):
    """Return list of open findings, or None if missing, unreadable, or invalid."""
    op = _common_file(repo, OPEN_FILE)
    if op is None or not op.is_file():
        return None
    try:
        data = parse_json(op.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        return None
    return data["findings"] if all(isinstance(f, dict) for f in data["findings"]) else None


def write_open_findings(repo, findings):
    op = _common_file(repo, OPEN_FILE)
    lp = _common_file(repo, STATE_LOCK_FILE)
    if op is None or lp is None:
        raise ValueError(f"not a git repository: {repo}")
    payload = json.dumps({"findings": findings}, indent=1) + "\n"
    with state_lock(lp, op):
        _atomic_write_text(op, payload)


def full_scan_due(repo, *, head=None, version=None, config=None, today=None):
    """Return the reason a full scan is due, or None when a ranged scan is valid."""
    marker = read_marker(repo)
    if marker is None:
        return "no marker"
    target = head or resolve_commit(repo, "HEAD", allow_head=True)
    if not target:
        return "cannot resolve HEAD"
    rc, _ = run(["git", "merge-base", "--is-ancestor", marker["sha"], target], repo)
    if rc != 0:
        return "marker commit is not an ancestor of HEAD (rewritten history)"
    cur_ver = version
    if cur_ver is None:
        cur_ver, err = semgrep_version(repo)
        if cur_ver is None:
            return err
    if marker.get("semgrep_version") != cur_ver:
        return f"semgrep version changed ({marker.get('semgrep_version')} -> {cur_ver})"
    cur_cfg = config if config is not None else config_string(sast_configs(repo))
    if marker.get("config") != cur_cfg:
        return f"semgrep config changed ({marker.get('config')} -> {cur_cfg})"
    raw_date = typed(marker.get("last_full_scan"), str, "").strip()
    try:
        last_full = date.fromisoformat(raw_date)
    except ValueError:
        return "last_full_scan missing or invalid"
    age_days = ((today or date.today()) - last_full).days
    if age_days > FULL_SCAN_MAX_AGE_DAYS:
        return f"last full scan is {age_days} days old (> {FULL_SCAN_MAX_AGE_DAYS} days)"
    if read_open_findings(repo) is None:
        return "open-findings record missing or corrupt"
    return None


def _usable_semgrep_text(val):
    s = val.strip() if isinstance(val, str) else ""
    return "" if not s or s.lower() == "requires login" else s


def _finding_record(raw):
    rule_id = str(raw.get("check_id") or "")
    path = str(raw.get("path") or "")
    extra = raw.get("extra") if isinstance(raw.get("extra"), dict) else {}
    severity = str(extra.get("severity") or "WARNING").upper()
    start = raw.get("start") if isinstance(raw.get("start"), dict) else {}
    loc = f"{start.get('line', '')}:{start.get('col', '')}"
    token = _usable_semgrep_text(extra.get("lines")) or _usable_semgrep_text(extra.get("fingerprint"))
    seed = f"{rule_id}\0{path}\0{loc}\0{token}" if token else f"{rule_id}\0{path}\0{loc}"
    fp = hashlib.sha256(seed.encode("utf-8", errors="replace")).hexdigest()[:32]
    return {"rule_id": rule_id, "path": path, "severity": severity, "fingerprint": fp}


def _merge_open_findings(existing, found, *, full):
    if full:
        dedup = {}
        for f in found:
            key = (f["rule_id"], f["path"], f["fingerprint"])
            dedup[key] = f
        items = list(dedup.values())
        return items, len(items)
    merged = {(f.get("rule_id", ""), f.get("path", ""), f.get("fingerprint", "")): f for f in existing}
    added = 0
    for f in found:
        key = (f["rule_id"], f["path"], f["fingerprint"])
        if key not in merged:
            merged[key] = f
            added += 1
    return list(merged.values()), added


def _summarize_open(open_findings, *, new_count, full, old_sha, head_sha):
    high = sum(1 for f in open_findings if str(f.get("severity", "")).upper() in HIGH_SEVERITIES)
    total = len(open_findings)
    scope = f"full scan at {head_sha[:8]}" if full else f"scanned {old_sha[:8]}..HEAD"
    if high:
        return "fail", f"{total} open finding(s) ({high} high, {new_count} new this week); {scope}"
    if total:
        return "warn", f"{total} open finding(s) ({new_count} new this week); {scope}"
    return "pass", (f"full scan clean at {head_sha[:8]}" if full else f"scanned {old_sha[:8]}..HEAD")


def _prune_worktrees(repo, timeout_s=30):
    try:
        p = subprocess.run(
            ["git", "worktree", "prune"], cwd=repo, capture_output=True,
            text=True, errors="replace", timeout=max(1, timeout_s),
        )
        return p.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _kill_pg(pid, sig):
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def _pg_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _stop_process_group(proc, cap_deadline, term_grace_s):
    """SIGTERM the process group, wait up to term_grace_s, then SIGKILL survivors."""
    _kill_pg(proc.pid, signal.SIGTERM)
    grace_deadline = time.monotonic() + min(term_grace_s, max(0.05, cap_deadline - time.monotonic()))
    try:
        proc.communicate(timeout=max(0.05, grace_deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        _kill_pg(proc.pid, signal.SIGKILL)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        return
    while _pg_alive(proc.pid) and time.monotonic() < grace_deadline:
        time.sleep(0.05)
    if _pg_alive(proc.pid):
        _kill_pg(proc.pid, signal.SIGKILL)


def _execute_semgrep(cmd, wt, repo, *, stop_deadline, cap_deadline, term_grace_s):
    """Run semgrep in wt; return (rc, stdout, stderr, timed_out, start_err)."""
    scan_budget = stop_deadline - time.monotonic()
    if scan_budget <= 0:
        return None, "", "", True, ""
    try:
        proc = subprocess.Popen(
            cmd, cwd=wt, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, errors="replace", start_new_session=True, env=_semgrep_env(),
        )
    except OSError as e:
        return None, "", "", False, f"cannot start {cmd[0]}: {e.strerror or e}"
    try:
        out, err = proc.communicate(timeout=scan_budget)
        return proc.returncode, out, err, False, ""
    except subprocess.TimeoutExpired:
        _stop_process_group(proc, cap_deadline, term_grace_s)
        _prune_worktrees(repo, timeout_s=min(30, max(1, cap_deadline - time.monotonic())))
        return None, "", "", True, ""


def _check_semgrep_errors(errors):
    """Return an error detail if any entry marks an incomplete/failed scan, else ''."""
    for err in errors:
        text = json.dumps(err) if isinstance(err, dict) else str(err)
        if "git worktree add" in text:
            return "semgrep failed: git worktree add error"
        if not isinstance(err, dict):
            return f"semgrep scan incomplete: {text[:160]}"
        level = str(err.get("level") or "").strip().lower()
        raw_type = err.get("type")
        etype = str(raw_type[0] if isinstance(raw_type, list) and raw_type else (raw_type or level or "error"))
        if level in ("info", "warn") and etype.lower() not in INCOMPLETE_ERROR_TYPES:
            continue
        path = str(err.get("path") or "").strip()
        return f"semgrep scan incomplete ({etype} on {path})" if path else f"semgrep scan incomplete ({etype})"
    return ""


def _parse_semgrep_output(rc, stdout, stderr):
    """Return (findings_list, '') on a finished scan, else (None, error_detail)."""
    if "git worktree add" in (stderr or ""):
        return None, f"semgrep failed: {_first_line(stderr) or 'git worktree add error'}"
    if rc not in (0, 1):
        msg = _first_line(stderr or stdout) or f"exit {rc}"
        return None, f"semgrep exited with code {rc}: {msg}"
    data = parse_json(stdout)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        return None, f"semgrep returned invalid JSON (exit {rc})"
    raw_errors = data.get("errors")
    if raw_errors is not None and not isinstance(raw_errors, list):
        return None, f"semgrep returned malformed errors field (exit {rc})"
    if raw_errors:
        err_msg = _check_semgrep_errors(raw_errors)
        if err_msg:
            return None, err_msg
    if rc == 1 and not data["results"]:
        return None, f"semgrep failed (exit 1): {_first_line(stderr) or 'no results'}"
    return [_finding_record(r) for r in data["results"] if isinstance(r, dict)], ""


def _resolve_target_commit(repo, commit, *, full):
    if commit is not None:
        return resolve_commit(repo, commit, allow_head=True)
    if not full:
        try:
            card = load_card(repo)
            sha = resolve_card_commit(repo, card)
            if sha:
                return sha
        except (OSError, ValueError):
            pass
    return resolve_commit(repo, "HEAD", allow_head=True)


def _emit(repo, commit, status, detail, *, source, seconds, extra=None):
    updated = False
    if commit and COMMIT_RE.fullmatch(commit):
        updated = publish(repo, {
            "check_id": "sec.sast", "status": status, "detail": detail,
            "commit": commit, "source": source, "seconds": round(seconds, 2),
        })
    out = {"status": status, "detail": detail, "card_updated": updated}
    if extra:
        out.update(extra)
    print(json.dumps(out))
    return out


def _run_in_worktree(repo, scan_commit, configs, old_sha, *,
                     full, stop_deadline, cap_deadline, term_grace_s):
    """Reset worktree, prune, run semgrep, prune again. Return (result_tuple, timings, err)."""
    t_wt0 = time.monotonic()
    wt_timeout = max(1.0, stop_deadline - t_wt0)
    try:
        wt_cm = clean_head_worktree(repo, "sast", commit=scan_commit, create=full, timeout_s=wt_timeout)
        with wt_cm as wt:
            wt_reset_s = round(time.monotonic() - t_wt0, 3)
            _prune_worktrees(repo, timeout_s=min(30, max(1, cap_deadline - time.monotonic())))
            cmd = semgrep_bin() + [
                "scan", "--json", "--metrics=off", "--disable-version-check", "--timeout", "30",
            ]
            for c in configs:
                cmd += ["--config", c]
            if not full:
                cmd += ["--baseline-commit", old_sha]
            cmd.append(".")
            t_scan0 = time.monotonic()
            try:
                res = _execute_semgrep(
                    cmd, wt, repo, stop_deadline=stop_deadline,
                    cap_deadline=cap_deadline, term_grace_s=term_grace_s,
                )
            finally:
                scan_s = round(time.monotonic() - t_scan0, 3)
                t_clean0 = time.monotonic()
                _prune_worktrees(repo, timeout_s=min(30, max(1, cap_deadline - time.monotonic())))
                cleanup_s = round(time.monotonic() - t_clean0, 3)
    except WorktreeError as e:
        return None, {"worktree_reset_s": round(time.monotonic() - t_wt0, 3)}, str(e)
    timings = {"worktree_reset_s": wt_reset_s, "scan_s": scan_s, "cleanup_s": cleanup_s}
    return res, timings, ""


def record(repo, set_result=None, *, commit=None, wait_lock=False, full=False,
           cap=None, reserve_s=None, term_grace_s=None, source="sast-scan", today=None):
    """Run scoped or full SAST scan under repo_lock('sast') and publish sec.sast."""
    del set_result  # results always flow through external_results.publish()
    repo = Path(repo).resolve()
    scan_commit = _resolve_target_commit(repo, commit, full=full)
    if not scan_commit:
        msg = f"not scanned: invalid commit {commit!r}" if commit is not None else "not scanned: cannot resolve HEAD"
        print(json.dumps({"status": "pending", "detail": msg}))
        return
    cap_s = float(cap if cap is not None else cap_seconds())
    res_s = float(reserve_s if reserve_s is not None else (RESERVE_S if cap_s > RESERVE_S else cap_s * 0.5))
    grace_s = float(term_grace_s if term_grace_s is not None else (TERM_GRACE_S if res_s > TERM_GRACE_S else res_s * 0.5))
    try:
        with repo_lock(repo, "sast", wait=wait_lock, deadline_s=cap_s, holder="scan-sast"):
            t0 = time.monotonic()
            cap_deadline = t0 + cap_s
            stop_deadline = cap_deadline - res_s
            _record_locked(
                repo, scan_commit, full=full, cap_s=cap_s, stop_deadline=stop_deadline,
                cap_deadline=cap_deadline, term_grace_s=grace_s, source=source, today=today, t0=t0,
            )
    except LockBusyError as e:
        _emit(repo, scan_commit, "pending", str(e), source=source, seconds=0.0)


def _record_locked(repo, scan_commit, *, full, cap_s, stop_deadline,
                   cap_deadline, term_grace_s, source, today, t0):
    ver, ver_err = semgrep_version(repo, timeout_s=min(30.0, max(1.0, stop_deadline - time.monotonic())))
    if ver is None:
        _emit(repo, scan_commit, "pending", ver_err, source=source, seconds=time.monotonic() - t0)
        return
    configs = sast_configs(repo)
    cfg_str = config_string(configs)
    if not full:
        due = full_scan_due(repo, head=scan_commit, version=ver, config=cfg_str, today=today)
        if due is not None:
            detail = f"full scan due: {due}; the overnight job runs it"
            _emit(repo, scan_commit, "pending", detail, source=source, seconds=time.monotonic() - t0)
            return
        old_marker = read_marker(repo)
        old_sha, last_full = old_marker["sha"], old_marker["last_full_scan"]
    else:
        old_sha, last_full = "", (today or date.today()).isoformat()
    res, timings, wt_err = _run_in_worktree(
        repo, scan_commit, configs, old_sha, full=full,
        stop_deadline=stop_deadline, cap_deadline=cap_deadline, term_grace_s=term_grace_s,
    )
    if wt_err:
        _emit(repo, scan_commit, "pending", wt_err, source=source, seconds=time.monotonic() - t0, extra={"timings": timings})
        return
    rc, stdout, stderr, timed_out, start_err = res
    mode = "full" if full else "ranged"
    if timed_out:
        detail = f"timed out: {mode} sast scan passed its {int(cap_s)}s cap"
        _emit(repo, scan_commit, "pending", detail, source=source, seconds=time.monotonic() - t0, extra={"timings": timings})
        return
    if start_err:
        _emit(repo, scan_commit, "pending", start_err, source=source, seconds=time.monotonic() - t0, extra={"timings": timings})
        return
    findings, parse_err = _parse_semgrep_output(rc, stdout, stderr)
    if findings is None:
        _emit(repo, scan_commit, "pending", parse_err, source=source, seconds=time.monotonic() - t0, extra={"timings": timings})
        return
    existing = [] if full else read_open_findings(repo)
    if existing is None:
        detail = "full scan due: open-findings record missing or corrupt; the overnight job runs it"
        _emit(repo, scan_commit, "pending", detail, source=source, seconds=time.monotonic() - t0, extra={"timings": timings})
        return
    open_list, new_count = _merge_open_findings(existing, findings, full=full)
    write_open_findings(repo, open_list)
    write_marker(repo, scan_commit, ver, cfg_str, last_full)
    status, detail = _summarize_open(open_list, new_count=new_count, full=full, old_sha=old_sha, head_sha=scan_commit)
    _emit(repo, scan_commit, status, detail, source=source, seconds=time.monotonic() - t0, extra={
        "mode": mode, "open": len(open_list), "new": new_count, "timings": timings,
    })
