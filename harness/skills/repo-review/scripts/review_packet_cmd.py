#!/usr/bin/env python3
"""review_packet_cmd.py — strict trusted executable and read-only check command allowlist.

Stdlib-only. Resolves executables strictly outside target_root using a sanitized PATH,
permits only read-only verification tools and explicitly allowlisted flags/values,
rejects shell metacharacters, @arg-files, arbitrary executable paths, spoofed venv
symlinks, non-executing collection flags, mutating flags, and parent traversal.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Sequence

import review_packet_fs as rpf
import review_packet_policy as rpp

_FORBIDDEN_SHELL_TOKENS: tuple[str, ...] = (";", "&&", "||", "|", ">", "<", "`", "$(", "\n", "\r")
_MUTATING_FLAGS: frozenset[str] = frozenset({
    "--fix", "--fix-only", "--unsafe-fixes", "--add-noqa",
    "--write", "-w", "--in-place", "-i", "--update-snapshots",
    "--autofix", "--format-in-place", "--output-file", "-o",
})

_PYTEST_BOOL_FLAGS: frozenset[str] = frozenset({
    "-q", "--quiet", "-v", "--verbose", "-s", "-x", "--exitfirst",
    "--no-header", "--strict-markers", "--strict-config",
    "-ra", "-rs", "-rf", "-rA", "--color=no", "--color=yes", "--color=auto",
    "--tb=short", "--tb=line", "--tb=no", "--tb=auto", "--tb=native",
})
_RUFF_CHECK_BOOL_FLAGS: frozenset[str] = frozenset({"-q", "--quiet", "--statistics", "--no-cache", "--diff"})
_RUFF_OUTPUT_FORMATS: frozenset[str] = frozenset({
    "concise", "full", "grouped", "json", "text", "github", "gitlab", "pylint", "rdjson", "azure",
})
_RUFF_RULE_RE = re.compile(r"^[A-Za-z0-9,_]+$")
_PYTEST_EXPR_RE = re.compile(r"^[A-Za-z0-9_ ()]+$")
_REL_PATH_RE = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_./-]*$")
_NODEID_RE = re.compile(r"^[A-Za-z0-9_.:/\[\]-]+$")

_RUFF_FMT_BOOL_FLAGS: frozenset[str] = frozenset({"-q", "--quiet", "--diff", "--no-cache"})
_TYPECHECK_BOOL_FLAGS: frozenset[str] = frozenset({
    "-q", "--quiet", "--strict", "--no-incremental",
    "--ignore-missing-imports", "--no-error-summary", "--show-error-codes", "--outputjson",
})
_CARGO_GO_BOOL_FLAGS: frozenset[str] = frozenset({
    "-v", "-q", "--quiet", "--lib", "--tests", "--bins", "--no-fail-fast", "-count=1",
})

_TOOL_SPECS: tuple[tuple[tuple[str, ...], str, bool], ...] = (
    (("pytest",), "pytest", True),
    (("python", "-m", "pytest"), "pytest", True),
    (("python3", "-m", "pytest"), "pytest", True),
    (("go", "test"), "cargo_go", True),
    (("cargo", "test"), "cargo_go", True),
    (("npm", "test"), "exact_zero_args", True),
    (("npm", "run", "test"), "exact_zero_args", True),
    (("make", "test"), "exact_zero_args", True),
    (("make", "check"), "exact_zero_args", True),
    (("ruff", "check"), "ruff_check", False),
    (("ruff", "format", "--check"), "ruff_format", False),
    (("mypy",), "typecheck", False),
    (("pyright",), "typecheck", False),
    (("cargo", "check"), "cargo_go", False),
    (("npm", "run", "lint"), "exact_zero_args", False),
    (("npm", "run", "typecheck"), "exact_zero_args", False),
    (("make", "lint"), "exact_zero_args", False),
)


def _is_safe_rel_target(arg: str, *, allow_nodeid: bool = False) -> bool:
    if not arg or not arg[0].isalnum() and arg[0] not in {"_", "."}:
        return False
    if "::" in arg:
        if not allow_nodeid:
            return False
        path_part, node_part = arg.split("::", 1)
        if not node_part or not _NODEID_RE.match(node_part) or ".." in node_part:
            return False
    else:
        path_part = arg
    if not _REL_PATH_RE.match(path_part) or "//" in path_part:
        return False
    parts = [seg for seg in path_part.split("/") if seg]
    return all(seg != ".." for seg in parts)


def _has_path_sep(raw_exe: str) -> bool:
    return os.sep in raw_exe or (os.altsep is not None and os.altsep in raw_exe)


def _match_tool_spec(argv: Sequence[str]) -> tuple[str, int, str, bool] | None:
    """Return (tool_kind, prefix_len, canonical_exe_name, is_behavioral) if argv matches."""
    raw_exe = argv[0]
    if _has_path_sep(raw_exe):
        if os.path.abspath(raw_exe) != os.path.abspath(sys.executable):
            return None
        if os.path.realpath(raw_exe) != os.path.realpath(sys.executable):
            return None
        exe_name = "python3"
    else:
        exe_name = raw_exe.lower()
    head = (exe_name, *(a.lower() for a in argv[1:]))
    for prefix, kind, is_behav in _TOOL_SPECS:
        if head[: len(prefix)] == prefix:
            return kind, len(prefix), exe_name, is_behav
    return None


def _validate_pytest_args(rest: Sequence[str]) -> str | None:
    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        idx += 1
        if arg in _PYTEST_BOOL_FLAGS:
            continue
        if arg in {"-k", "-m"}:
            if idx >= len(rest) or not _PYTEST_EXPR_RE.match(rest[idx]) or not rest[idx].strip():
                return f"option '{arg}' missing or unsafe expression value"
            idx += 1
            continue
        if arg.startswith("--maxfail="):
            val = arg.split("=", 1)[1]
            if val.isdigit() and int(val) >= 1:
                continue
            return f"option '{arg}' requires positive integer"
        if arg.startswith("-"):
            return f"option '{arg}' not in read-only allowlist"
        if not _is_safe_rel_target(arg, allow_nodeid=True):
            return f"target path '{arg}' outside safe relative allowlist"
    return None


def _check_ruff_value(flag: str, val: str) -> str | None:
    if flag == "--output-format":
        return None if val in _RUFF_OUTPUT_FORMATS else f"option '{flag}' value '{val}' not allowed"
    return None if _RUFF_RULE_RE.match(val) else f"option '{flag}' value '{val}' not allowed"


def _validate_ruff_check_args(rest: Sequence[str]) -> str | None:
    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        idx += 1
        if arg in _RUFF_CHECK_BOOL_FLAGS:
            continue
        if arg in {"--select", "--ignore", "--output-format"}:
            if idx >= len(rest):
                return f"option '{arg}' missing value"
            err = _check_ruff_value(arg, rest[idx])
            if err is not None:
                return err
            idx += 1
            continue
        if arg.startswith(("--select=", "--ignore=", "--output-format=")):
            flag, val = arg.split("=", 1)
            err = _check_ruff_value(flag, val)
            if err is not None:
                return err
            continue
        if arg.startswith("-"):
            return f"option '{arg}' not in read-only allowlist"
        if not _is_safe_rel_target(arg):
            return f"target path '{arg}' outside safe relative allowlist"
    return None


def _validate_simple_args(rest: Sequence[str], allowed_flags: frozenset[str]) -> str | None:
    for arg in rest:
        if arg in allowed_flags:
            continue
        if arg.startswith("-"):
            return f"option '{arg}' not in read-only allowlist"
        if not _is_safe_rel_target(arg):
            return f"target path '{arg}' outside safe relative allowlist"
    return None


def _validate_tool_args(kind: str, rest: Sequence[str]) -> str | None:
    for arg in rest:
        flag = arg.split("=", 1)[0].lower()
        if flag in _MUTATING_FLAGS:
            return f"mutating option '{arg}' not permitted"
    if kind == "exact_zero_args":
        return f"extra argument '{rest[0]}' not permitted" if rest else None
    if kind == "pytest":
        return _validate_pytest_args(rest)
    if kind == "ruff_check":
        return _validate_ruff_check_args(rest)
    if kind == "ruff_format":
        return _validate_simple_args(rest, _RUFF_FMT_BOOL_FLAGS)
    if kind == "typecheck":
        return _validate_simple_args(rest, _TYPECHECK_BOOL_FLAGS)
    if kind == "cargo_go":
        return _validate_simple_args(rest, _CARGO_GO_BOOL_FLAGS)
    return f"unsupported tool class '{kind}'"


def _parse_safe_argv(command: str) -> tuple[list[str] | None, str | None]:
    raw = (command or "").strip()
    if not raw:
        return None, "empty command"
    for tok in _FORBIDDEN_SHELL_TOKENS:
        if tok in raw:
            return None, f"forbidden shell token '{tok}'"
    try:
        argv = shlex.split(raw)
    except ValueError as exc:
        return None, f"unparseable command: {exc}"
    return (argv, None) if argv else (None, "empty argv")


_CARGO_PASS_RE = re.compile(r"test result:\s*(?:ok|FAILED)\.\s*(\d+)\s+passed;")
_CARGO_FAIL_RE = re.compile(r"test result:\s*(?:ok|FAILED)\.\s*\d+\s+passed;\s*(\d+)\s+failed;")
_GO_OK_RE = re.compile(r"^ok\s+\S+")
_GO_FAIL_RE = re.compile(r"^FAIL\s+\S+")
_PASSED_RE = re.compile(r"\b(\d+)\s+passed\b")
_FAILED_RE = re.compile(r"\b(\d+)\s+(?:failed|errors?)\b")
_MAX_JUNIT_BYTES = 16 * 1024 * 1024


def inspect_command_spec(command: str) -> tuple[str, int, str, bool] | None:
    """Return (kind, prefix_len, exe_name, is_behavioral_candidate) if command passes allowlist."""
    argv, err = _parse_safe_argv(command)
    if argv is None or err is not None:
        return None
    matched = _match_tool_spec(argv)
    if matched is None:
        return None
    kind, prefix_len, exe_name, is_behav = matched
    if _validate_tool_args(kind, argv[prefix_len:]) is not None:
        return None
    return kind, prefix_len, exe_name, is_behav


def is_behavioral_command(command: str) -> bool:
    """Return True if command is an allowlisted behavioral test-runner candidate.

    Matching a runner name alone never establishes behavioral proof; review_packet_checks
    additionally requires executed_tests > 0 from the actual run outcome.
    """
    spec = inspect_command_spec(command)
    return bool(spec is not None and spec[3])


def prepare_check_argv(
    argv: list[str], kind: str, prefix_len: int, private_tmp: Path, check_idx: int
) -> tuple[list[str], Path | None]:
    """Attach isolated non-mutating options; for pytest neutralize repo addopts and emit JUnit XML."""
    if kind != "pytest":
        return argv, None
    junit_dir = private_tmp / "junit"
    os.makedirs(junit_dir, mode=0o700, exist_ok=True)
    junit_path = junit_dir / f"pytest-{check_idx}.xml"
    injected = [
        "-p", "no:cacheprovider",
        "-o", "addopts=",
        "-o", "junit_family=xunit2",
        "-o", f"cache_dir={private_tmp / f'pytest-cache-{check_idx}'}",
        f"--basetemp={private_tmp / f'pytest-base-{check_idx}'}",
        f"--junitxml={junit_path}",
    ]
    return [*argv[:prefix_len], *injected, *argv[prefix_len:]], junit_path


def _parse_nonneg_int(raw: str | None, *, required: bool = False) -> int | None:
    if raw is None:
        return None if required else 0
    s = raw.strip()
    if not s.isdigit():
        return None
    return int(s)


def parse_junit_execution(junit_path: Path, private_tmp: Path) -> tuple[int | None, int, int, str | None]:
    """Read and validate a pytest JUnit XML report safely; return (executed, failures, errors, err)."""
    real_tmp = Path(os.path.realpath(str(private_tmp)))
    try:
        rel_junit = junit_path.relative_to(private_tmp)
    except ValueError:
        return None, 0, 0, "junit_report_outside_tmp"
    data, err = rpf.read_regular_file_bytes(real_tmp / rel_junit, real_tmp, max_bytes=_MAX_JUNIT_BYTES)
    if data is None:
        return None, 0, 0, f"junit_report_{err or 'missing'}"
    low = data.lower()
    if b"<!doctype" in low or b"<!entity" in low:
        return None, 0, 0, "junit_report_doctype_rejected"
    try:
        root = ET.fromstring(data.decode("utf-8"))
    except (UnicodeDecodeError, ET.ParseError):
        return None, 0, 0, "junit_report_malformed"
    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
    else:
        return None, 0, 0, "junit_report_invalid_root"
    if not suites:
        return None, 0, 0, "junit_report_empty"
    return _sum_junit_suites(suites)


def _sum_junit_suites(suites: Sequence[ET.Element]) -> tuple[int | None, int, int, str | None]:
    total_tests = total_failures = total_errors = total_skipped = 0
    for suite in suites:
        t_val = _parse_nonneg_int(suite.attrib.get("tests"), required=True)
        f_val = _parse_nonneg_int(suite.attrib.get("failures"))
        e_val = _parse_nonneg_int(suite.attrib.get("errors"))
        s_val = _parse_nonneg_int(suite.attrib.get("skipped"))
        if t_val is None or f_val is None or e_val is None or s_val is None:
            return None, 0, 0, "junit_report_invalid_counts"
        total_tests += t_val
        total_failures += f_val
        total_errors += e_val
        total_skipped += s_val
    executed = total_tests - total_skipped
    if executed < 0:
        return None, 0, 0, "junit_report_invalid_counts"
    return executed, total_failures, total_errors, None


def count_non_pytest_executed(kind: str, exe_name: str, stdout: str, stderr: str) -> tuple[int, int]:
    """Return (passed_count, failed_or_error_count) from structured non-pytest runner output."""
    combined = f"{stdout}\n{stderr}"
    if kind == "cargo_go" and exe_name == "cargo":
        return (
            sum(int(m) for m in _CARGO_PASS_RE.findall(combined)),
            sum(int(m) for m in _CARGO_FAIL_RE.findall(combined)),
        )
    if kind == "cargo_go" and exe_name == "go":
        lines = combined.splitlines()
        return (
            sum(1 for ln in lines if _GO_OK_RE.match(ln) and "[no test files]" not in ln),
            sum(1 for ln in lines if _GO_FAIL_RE.match(ln)),
        )
    low = combined.lower()
    return (
        sum(int(m) for m in _PASSED_RE.findall(low)),
        sum(int(m) for m in _FAILED_RE.findall(low)),
    )


def is_permitted_check_command(
    command: str,
    *,
    target_root: Path | None = None,
    safe_path: str | None = None,
) -> tuple[bool, list[str] | None, str | None]:
    """Validate command against strict executable resolution and per-tool read-only allowlist."""
    argv, parse_err = _parse_safe_argv(command)
    if argv is None:
        return False, None, parse_err or "empty command"
    matched = _match_tool_spec(argv)
    if matched is None:
        return False, None, f"command '{argv[0]}' not in trusted read-only allowlist"
    kind, prefix_len, exe_name, _is_behav = matched
    arg_err = _validate_tool_args(kind, argv[prefix_len:])
    if arg_err is not None:
        return False, None, arg_err
    has_sep = _has_path_sep(argv[0])
    if has_sep and target_root is not None:
        real_root = os.path.realpath(str(target_root))
        if rpp.is_inside(os.path.normpath(os.path.abspath(argv[0])), real_root):
            return False, None, f"executable_inside_target_rejected: {argv[0]}"
    if exe_name in {"python", "python3"} and has_sep:
        resolved_exe, exe_err = rpf.resolve_safe_executable(
            sys.executable,
            target_root=target_root,
            safe_path=safe_path,
            allow_explicit_path=True,
            preserve_venv_path=True,
        )
    else:
        resolved_exe, exe_err = rpf.resolve_safe_executable(
            exe_name, target_root=target_root, safe_path=safe_path, allow_explicit_path=False
        )
    if resolved_exe is None:
        return False, None, exe_err or f"trusted executable '{exe_name}' unavailable"
    return True, [resolved_exe, *argv[1:]], None
