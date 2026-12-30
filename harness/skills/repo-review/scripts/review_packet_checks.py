#!/usr/bin/env python3
"""review_packet_checks.py — host check execution, user cases, and seven-dimension coverage.

Stdlib-only. Delegates command validation to review_packet_cmd.py, executes permitted
read-only checks once in a regular-files-only isolated copy (zero symlinks, zero .env*)
for trusted repos, keeps untrusted repos strictly static (E0), and grades all seven
review dimensions fail-closed without letting failed or incomplete checks pass as verified.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Sequence

import review_io as rio
import review_packet_cmd as rpcmd
import review_packet_coverage as rpcov
import review_packet_fs as rpf
import review_packet_tree as rptree

SEVEN_DIMENSIONS = rpcov.SEVEN_DIMENSIONS
CheckResult = rpcov.CheckResult
UserCaseRecord = rpcov.UserCaseRecord
DimensionCoverage = rpcov.DimensionCoverage
build_user_cases = rpcov.build_user_cases
build_dimension_coverage = rpcov.build_dimension_coverage
_INCOMPLETE_STATUSES = rpcov.INCOMPLETE_CHECK_STATUSES

_COUNT_TOKEN_RE = re.compile(r"\b(\d+)\s+(passed|failed|skipped|errors?|xfailed|xpassed)\b")
_COPY_IGNORE_DIRS: frozenset[str] = frozenset({
    ".git", ".venv", ".venv-ci", "node_modules", ".plan-worktrees",
})

is_permitted_check_command = rpcmd.is_permitted_check_command
_is_behavioral_command = rpcmd.is_behavioral_command


def _structured_check_summary(
    status: str,
    exit_code: int,
    stdout: str,
    stderr: str,
    *,
    executed_tests: int | None = None,
    detail: str | None = None,
) -> str:
    """Build a structured summary from approved fields only; never emit raw log lines."""
    out_lines = sum(1 for ln in stdout.splitlines() if ln.strip())
    err_lines = sum(1 for ln in stderr.splitlines() if ln.strip())
    counts: list[str] = []
    seen_labels: set[str] = set()
    for num, label in _COUNT_TOKEN_RE.findall(f"{stdout}\n{stderr}".lower()):
        if label not in seen_labels:
            seen_labels.add(label)
            counts.append(f"{num} {label}")
    parts = [f"status={status}", f"exit_code={exit_code}"]
    if executed_tests is not None:
        parts.append(f"executed_tests={executed_tests}")
    if detail:
        parts.append(f"reason={detail}")
    if counts:
        parts.append(f"counts={', '.join(counts)}")
    parts.append(f"stdout_lines={out_lines}")
    parts.append(f"stderr_lines={err_lines}")
    return "; ".join(parts) + " (raw output withheld)"


def _create_isolated_check_copy(
    target_root: Path,
    private_tmp: Path,
    *,
    root_fd: int | None = None,
    expected_root_id: tuple[int, int] | None = None,
) -> tuple[Path | None, dict[str, str] | None, str | None]:
    """Copy only regular non-symlink files via pinned dir_fd; zero symlinks or .env* files."""
    work_copy = private_tmp / "check-worktree"
    opened = -1
    if root_fd is None:
        opened, _rid, r_err = rpf.open_pinned_root(target_root, expected_id=expected_root_id)
        if opened < 0:
            return None, None, f"Failed to isolate check workspace: {r_err or 'root_open_failed'}"
        active_fd = opened
    else:
        active_fd = root_fd
    try:
        _copied, skipped_links, skipped_special, copy_err = rptree.copy_regular_tree_from_fd(
            active_fd, work_copy, ignore_dirs=_COPY_IGNORE_DIRS, skip_env=True
        )
    finally:
        if opened >= 0:
            os.close(opened)
    if copy_err is not None:
        return None, None, f"Failed to isolate check workspace: {copy_err}"
    note: dict[str, str] | None = None
    if skipped_links > 0 or skipped_special > 0:
        note = {
            "item": "isolated_check_copy_exclusions",
            "reason": (
                f"omitted {skipped_links} symlink(s) and {skipped_special} non-regular file(s) "
                "from isolated check copy"
            ),
        }
    return work_copy, note, None


def _classify_check_outcome(
    proc: subprocess.CompletedProcess[str],
    *,
    kind: str,
    exe_name: str,
    is_behav: bool,
    junit_path: Path | None,
    private_tmp: Path,
) -> tuple[str, int | None, str | None]:
    """Return (status, executed_tests, detail) enforcing executed-test proof for behavioral checks."""
    if not is_behav:
        return ("passed" if proc.returncode == 0 else "failed"), None, None
    if kind == "pytest":
        executed, failures, errors, j_err = (
            rpcmd.parse_junit_execution(junit_path, private_tmp)
            if junit_path is not None else (None, 0, 0, "junit_report_missing")
        )
        if proc.returncode != 0:
            return "failed", (executed if executed is not None else 0), j_err
        if j_err is not None or executed is None:
            return "no_tests_executed", 0, j_err or "junit_report_missing"
        if failures > 0 or errors > 0:
            return "failed", executed, "junit_failures_with_zero_exit"
        if executed <= 0:
            return "no_tests_executed", 0, "no_executed_tests_recorded"
        return "passed", executed, None
    passed_n, failed_n = rpcmd.count_non_pytest_executed(kind, exe_name, proc.stdout, proc.stderr)
    if proc.returncode != 0:
        return "failed", passed_n + failed_n, None
    if failed_n > 0:
        return "failed", passed_n + failed_n, "failures_reported_with_zero_exit"
    if passed_n <= 0:
        return "no_tests_executed", 0, "no_executed_tests_recorded"
    return "passed", passed_n, None


def _execute_single_check(
    cmd: str,
    src: str,
    run_argv: list[str],
    work_copy: Path,
    safe_env: dict[str, str],
    timeout_s: int,
    *,
    kind: str,
    exe_name: str,
    is_behav: bool,
    junit_path: Path | None,
    private_tmp: Path,
) -> tuple[CheckResult, dict[str, str] | None]:
    try:
        proc = subprocess.run(
            run_argv,
            cwd=str(work_copy),
            env=safe_env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return (
            CheckResult(cmd, src, "timeout", None, f"Timed out after {timeout_s}s"),
            {"item": f"check:{cmd}", "reason": f"timeout ({timeout_s}s)"},
        )
    except OSError as exc:
        msg = f"Failed to execute: {exc.strerror or type(exc).__name__}"
        return CheckResult(cmd, src, "error", None, msg), {"item": f"check:{cmd}", "reason": msg}
    status, executed_tests, detail = _classify_check_outcome(
        proc, kind=kind, exe_name=exe_name, is_behav=is_behav,
        junit_path=junit_path, private_tmp=private_tmp,
    )
    unavail = {"item": f"check:{cmd}", "reason": f"{status}: {detail or 'no_executed_tests_recorded'}"} if status == "no_tests_executed" else None
    return (
        CheckResult(
            cmd, src, status, proc.returncode,
            _structured_check_summary(
                status, proc.returncode, proc.stdout, proc.stderr,
                executed_tests=executed_tests, detail=detail,
            ),
            executed_tests=executed_tests,
        ),
        unavail,
    )


def _trusted_check_env(target_root: Path, private_tmp: Path) -> tuple[dict[str, str], str]:
    safe_env = rio.safe_child_env(str(private_tmp), target_root=target_root)
    safe_path = rpf.safe_executable_path(target_root)
    priv_home = private_tmp / "home"
    os.makedirs(priv_home, mode=0o700, exist_ok=True)
    safe_env["PATH"] = safe_path
    safe_env["HOME"] = str(priv_home)
    safe_env["XDG_CACHE_HOME"] = str(private_tmp / "xdg-cache")
    safe_env["PYTHONDONTWRITEBYTECODE"] = "1"
    safe_env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    safe_env["TMPDIR"] = str(private_tmp)
    safe_env["PYTHONPYCACHEPREFIX"] = str(private_tmp / "pycache")
    safe_env["RUFF_CACHE_DIR"] = str(private_tmp / "ruff-cache")
    safe_env["MYPY_CACHE_DIR"] = str(private_tmp / "mypy-cache")
    return safe_env, safe_path


def run_permitted_checks_once(
    target_root: Path,
    candidates: Sequence[dict[str, str]],
    *,
    trust_mode: str,
    private_tmp: Path,
    timeout_s: int = 60,
    max_checks: int = 8,
    root_fd: int | None = None,
    expected_root_id: tuple[int, int] | None = None,
) -> tuple[tuple[CheckResult, ...], list[dict[str, str]]]:
    """Run permitted checks once in an isolated copy (trusted) or stay static (untrusted)."""
    unavailable: list[dict[str, str]] = []
    if len(candidates) > max_checks:
        omitted_n = len(candidates) - max_checks
        unavailable.append({
            "item": "check_candidate_limit",
            "reason": f"{omitted_n} verification candidate(s) omitted by max_checks={max_checks}",
        })
    if trust_mode != "trusted":
        unavailable.append({
            "item": "host_verification_checks",
            "reason": "untrusted_project_static_only (E0): target commands were not executed",
        })
        skipped = tuple(
            CheckResult(
                command=c.get("command", ""),
                source=c.get("source", "unknown"),
                status="skipped_untrusted",
                exit_code=None,
                summary="Skipped: untrusted repository stays static (E0).",
            )
            for c in candidates[:max_checks]
        )
        return skipped, unavailable

    results: list[CheckResult] = []
    safe_env, safe_path = _trusted_check_env(target_root, private_tmp)
    work_copy: Path | None = None
    for check_idx, cand in enumerate(candidates[:max_checks]):
        cmd = str(cand.get("command") or "").strip()
        src = str(cand.get("source") or "inventory")
        ok, argv, err = is_permitted_check_command(cmd, target_root=target_root, safe_path=safe_path)
        spec = rpcmd.inspect_command_spec(cmd) if ok else None
        if not ok or argv is None or spec is None:
            results.append(CheckResult(cmd, src, "blocked_unsafe", None, f"Blocked: {err}"))
            unavailable.append({"item": f"check:{cmd}", "reason": f"blocked_unsafe: {err}"})
            continue
        if work_copy is None:
            work_copy, copy_note, copy_err = _create_isolated_check_copy(
                target_root, private_tmp, root_fd=root_fd, expected_root_id=expected_root_id
            )
            if copy_note is not None:
                unavailable.append(copy_note)
            if work_copy is None:
                msg = copy_err or "Failed to isolate check workspace"
                results.append(CheckResult(cmd, src, "error", None, msg))
                unavailable.append({"item": f"check:{cmd}", "reason": msg})
                continue
        kind, prefix_len, exe_name, is_behav = spec
        run_argv, junit_path = rpcmd.prepare_check_argv(argv, kind, prefix_len, private_tmp, check_idx)
        res, fail_unavail = _execute_single_check(
            cmd, src, run_argv, work_copy, safe_env, timeout_s,
            kind=kind, exe_name=exe_name, is_behav=is_behav,
            junit_path=junit_path, private_tmp=private_tmp,
        )
        results.append(res)
        if fail_unavail is not None:
            unavailable.append(fail_unavail)
    if not results:
        unavailable.append({
            "item": "host_verification_checks",
            "reason": "no permitted verification commands discovered or supplied",
        })
    return tuple(results), unavailable
