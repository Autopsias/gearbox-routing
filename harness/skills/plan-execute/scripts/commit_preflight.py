"""Pre-truncation commit-hook failure classifier and staged-equivalent preflight runner.

Maps ``githooks/pre-commit`` checks into repairable vs. fail-closed hard stops
over full combined stdout+stderr, and runs staged-equivalent checks in a temp index.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from commit_ratchets import QUALITY_RATCHETS
import gate_expect as gx
import shipping_adapter as adapter

# Precedence & rule inventory (derived from githooks/pre-commit:1-393)
HARD_STOP_PRECEDENCE: tuple[str, ...] = (
    "gitleaks", "no_verify_refused", "restricted_path", "merge_conflict",
    "index_lock", "missing_worktree", "missing_checker_or_tool_crash",
    "pydantic-settings-env-parity", "missing_evidence", "unknown",
)
HARD_STOP_SET: frozenset[str] = frozenset(HARD_STOP_PRECEDENCE)

_HARD_STOP_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("gitleaks", re.compile(
        r"COMMIT BLOCKED:\s*gitleaks|gitleaks found secret-shaped content"
        r"|\bgitleaks\b[^\n]*(?:blocked|failed|found|leak|secret|finding|violation|error|protect)"
        r"|leaks?\s+found:\s*[1-9]|\bdetect-private-key\b|\bsecret_scan\b", re.IGNORECASE)),
    ("no_verify_refused", re.compile(
        r"refused:\s*--no-verify|--no-verify\s+is\s+(?:forbidden|refused|blocked|disallowed)"
        r"|\bno_verify_refused\b", re.IGNORECASE)),
    ("restricted_path", re.compile(
        r"restricted or secret(?:\s+path|=\*\*\*REDACTED\*\*\*)|\brestricted_path\b|path\(s\) under _plans/"
        r"|owner commits these files|tracked edits outside declared_touches"
        r"|unexpected paths appeared in index after hook|§8\.b", re.IGNORECASE)),
    ("merge_conflict", re.compile(
        r"\bmerge_conflict\b|\bunmerged_conflicts\b|unmerged paths|unmerged files"
        r"|merge in progress|CONFLICT \(|fix conflicts and then commit|both modified:", re.IGNORECASE)),
    ("index_lock", re.compile(
        r"\bindex_lock\b|index\.lock|Unable to create '[^']*\.lock'"
        r"|Another git process seems to be running|could not acquire [^\n]*\.routing-session\.lock"
        r"|HEAD moved during routing-guard|partial-stage race", re.IGNORECASE)),
    ("missing_worktree", re.compile(
        r"\bmissing_worktree\b|plan-worktree-missing|not a git repository"
        r"|worktree[^\n]*(?:missing|vanished|does not exist)"
        r"|fatal: cannot change to [^\n]*No such file or directory", re.IGNORECASE)),
    ("missing_checker_or_tool_crash", re.compile(
        r"\bmissing_checker_or_tool_crash\b|is tracked by git but missing from disk"
        r"|has no scripts/check_mods\.py|Traceback \(most recent call last\):"
        r"|\b(?:ModuleNotFoundError|ImportError|SyntaxError|FileNotFoundError|"
        r"PermissionError|OSError|NameError|AttributeError|TypeError|ValueError|"
        r"KeyError|RuntimeError):|command not found|Segmentation fault|Abort trap|Bus error"
        r"|TimeoutExpired|timed out|did NOT run \(pytest exit [2-9]"
        r"|\b(?:exit(?:ed)?(?:\s+with)?(?:\s+code|\s+status)?|returned|status|code)[\s:=]+(?:-\d+|[2-9]|\d{2,})\b"
        r"|\b(?:killed by signal|signal\s+\d+|(?-i:SIG[A-Z]+))\b"
        r"|:\s*not found\b|\b(?:command|executable|checker|script|tool|ruff|ty|pytest|mypy|gitleaks|python3?|bash|sh|git|[A-Za-z0-9_./-]+\.(?:py|sh))\s+not found\b"
        r"|\b(?:can.t open file|No such file or directory|Permission denied)\b", re.IGNORECASE)),
    ("pydantic-settings-env-parity", re.compile(
        r"^app/ os\.getenv \+ BaseSettings ↔ fastapi-startup\.sh env parity\.{2,}\s*Failed$")),
    ("missing_evidence", re.compile(r"\bmissing_evidence\b", re.IGNORECASE)),
)

_EXACT_REPAIRABLE_NAMES: tuple[str, ...] = (
    *QUALITY_RATCHETS, "check_context_size", "check_types", "doc_check",
    "test_safe_json_adoption", "test_untrusted_block", "check_port_coverage", "check_mods",
)
_END_BOUND = r"(?=$|[\s:.,;()—])"


def _anchored_check_re(name: str) -> re.Pattern[str]:
    esc = re.escape(name)
    return re.compile(
        rf"^(?:(?:COMMIT BLOCKED|FATAL|ERROR):\s*|FAILED\s+(?:[^\s:]*/)?){esc}(?:\.py|\.sh)?{_END_BOUND}"
        rf"|^{esc}(?:\.py|\.sh)?(?:\s*[:—]|\s+-\s+|\s+(?:failed|found|blocked|error|violation|exceeds)\b)"
    )


_REPAIRABLE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    *QUALITY_RATCHETS.items(),
    *((name, _anchored_check_re(name)) for name in _EXACT_REPAIRABLE_NAMES),
    ("test_wa_ledger", re.compile(
        r"^(?:(?:COMMIT BLOCKED|FATAL|ERROR):\s*(?:docs/worth-adopting/ledger/\s+failed\s+)?"
        rf"|FAILED\s+(?:[^\s:]*/)?|(?<!\S))test_wa_ledger(?:\.py)?{_END_BOUND}")),
    ("verify-routing", re.compile(
        rf"^(?:(?:COMMIT BLOCKED|FATAL|ERROR):\s*)?verify-routing(?:\.sh)?{_END_BOUND}")),
    ("render-codex-instructions", re.compile(
        rf"^(?:(?:COMMIT BLOCKED|FATAL|ERROR):\s*(?:the\s+)?)?(?:render-codex-instructions|Codex render is stale){_END_BOUND}",
        re.IGNORECASE)),
    ("test_fail_closed_guards", re.compile(
        r"^(?:(?:COMMIT BLOCKED|FATAL|ERROR):\s*|FAILED\s+(?:[^\s:]*/)?)"
        rf"test_fail_closed_guards(?:\.py)?{_END_BOUND}|^fail_closed_guards\.json row{_END_BOUND}")),
    ("trailing-whitespace", re.compile(
        r"^(?:trailing-whitespace|trim trailing whitespace)(?:\.{2,}\s*Failed\b|\s*[:—]|\s+-\s+|\s+failed\b)",
        re.IGNORECASE)),
    ("end-of-file-fixer", re.compile(
        r"^(?:end-of-file-fixer|fix end of files?)(?:\.{2,}\s*Failed\b|\s*[:—]|\s+-\s+|\s+failed\b)",
        re.IGNORECASE)),
    ("ruff", re.compile(
        rf"^(?:(?:COMMIT BLOCKED|FATAL|ERROR):\s*)?ruff{_END_BOUND}[^\n]*(?:found|failed|error|check|format|violation)"
        r"|^ruff\.{2,}\s*Failed\s*$|^[^\s:]+\.pyi?:\d+:\d+:\s+[A-Z]+\d+\b", re.IGNORECASE)),
    ("formatting", re.compile(
        r"^(?:black|isort|prettier)\.{2,}\s*Failed\s*$|^files were modified by this hook\b",
        re.IGNORECASE)),
)

REPAIRABLE_CHECKS = frozenset(name for name, _ in _REPAIRABLE_RULES)
_BLOCKING_LINE_RE = re.compile(
    r"^=== .*\bBLOCKING\b.* ===$|"
    r"^\s*(?:COMMIT BLOCKED:|FATAL:|ERROR:|BLOCKED:|REFUSED:|fatal:|error:|(?:FAILED|ERROR)\s+\S+"
    r"|(?i:FAIL\b|[A-Za-z0-9_./-]+[:\s]+(?:failed|blocked|rejected|error|denied)\b|[A-Za-z0-9_./-]+:\s*(?:fail|block)\b))|\.{2,}\s*Failed\s*$"
)
_KNOWN_WRAPPER_RE = re.compile(
    r"^\s*=*\s*\d+ (?:failed|errors?)\b|^\s*(?:Fix every COMMIT BLOCKED line above|commit failed in\b"
    r"|The index was reset, so nothing is staged"
    r"|COMMIT BLOCKED:\s*a source scan fails\b|WARNING:)", re.IGNORECASE,
)
_GUARD_LOG_PREFIX_RE = re.compile(r"^\[routing-guard [^\]]*\]\s*")
_DOC_CHECK_RE = re.compile(r"\.md$|^(?:scripts|hooks|skills|githooks)/")
_PORT_COVERAGE_RE = re.compile(r"^skills/[^/]+/codex/")
_SOURCE_SCAN_RE = re.compile(r"^(?:settings\.json|scripts/fail_closed_guards\.json|lib/ontology/policy\.py|(?:hooks|scripts)/[^/]+\.(?:py|sh)|skills/[^/]+/scripts/[^/]+\.py)$")
_CODEX_RENDER_RE = re.compile(r"^(?:CLAUDE\.md|rules/[^/]+\.md|codex/global-instructions\.md|scripts/render-codex-instructions\.py)$")
_RATCHET_VIOLATION_RE = re.compile(r"(?m)^\s*BLOCK\s+\S|^=== .*BLOCKING|\b(?:over baseline|exceeds?\s+(?:limit|bound|cap)|violation(?:s)?\s+found)\b", re.IGNORECASE)
_CHECKER_VIOLATION_RES: dict[str, re.Pattern[str]] = {
    **{name: _RATCHET_VIOLATION_RE for name in (*QUALITY_RATCHETS, "check_context_size")},
    "ruff": re.compile(r"(?m)^(?:[^\s:]+:\d+:\d+:\s+)?[A-Z]+\d+\b"),
    "check_types": re.compile(r"(?m)^BLOCK\s+\S|^[^\s:]+\.pyi?:\d+(?::\d+)?:\s+error:|error\[", re.IGNORECASE),
    "doc_check": re.compile(r"(?m)(?:^|\s)doc_check:\s+.*failed=[1-9]|^\s*FAIL\b.*\b(?:path|flag)\b|\b(?:broken|missing)\s+(?:path|flag)\b", re.IGNORECASE),
}
_SECRET_LINE_RE = re.compile(r"\b(?:gitleaks|leaks?\s+found|secret|credential|api[_-]?key|token|private[_-]?key|detect-private-key)\b", re.IGNORECASE)
_KV_TOKEN_RE = re.compile(r"(\b[A-Za-z_][A-Za-z0-9_.-]{1,63}\s*[=:]\s*['\"]?)([A-Za-z0-9_\-+=]{20,})(['\"]?)")
_BARE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_./-])([A-Za-z0-9_\-]{20,})(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])")


def _looks_secret_token(tok: str) -> bool:
    if len(tok) < 20 or "REDACTED" in tok:
        return False
    return sum((any(c.isupper() for c in tok), any(c.islower() for c in tok),
                any(c.isdigit() for c in tok), "_" in tok or "-" in tok)) >= 2


def _redact_full(text: str) -> str:
    """Redact credentials across the full multi-line stream without truncating or shifting lines."""
    if not text:
        return ""
    cleaned = adapter.redact(text, max_len=sys.maxsize)
    cleaned = _KV_TOKEN_RE.sub(lambda m: f"{m.group(1)}***REDACTED***{m.group(3)}" if _looks_secret_token(m.group(2)) else m.group(0), cleaned)
    return "\n".join(
        _BARE_TOKEN_RE.sub(lambda m: "***REDACTED***" if _looks_secret_token(m.group(1)) else m.group(0), ln) if _SECRET_LINE_RE.search(ln) else ln
        for ln in cleaned.splitlines()
    )


def _bounded_excerpt(text: str, *, max_len: int = 240, redact: bool = True) -> str:
    """Collapse to one line (optionally redacting) and bound to ``max_len`` keeping the head."""
    single = " ".join((_redact_full(text) if redact else text).split())
    return single if len(single) <= max_len else single[: max_len - 1].rstrip() + "…"


def _scan_lines(combined: str) -> tuple[dict[str, int], dict[str, int], list[int]]:
    """Scan every raw line of untruncated output for hard stops, repairable checks, and unknown blockers."""
    hard_lines: dict[str, int] = {}
    rep_lines: dict[str, int] = {}
    unknown_blockers: list[int] = []
    for idx, raw in enumerate(combined.splitlines()):
        line = _GUARD_LOG_PREFIX_RE.sub("", raw.strip())
        if not line:
            continue
        matched_any = False
        for cid, pat in _HARD_STOP_RULES:
            if pat.search(line):
                hard_lines.setdefault(cid, idx)
                matched_any = True
        for cid, pat in _REPAIRABLE_RULES:
            if pat.search(line):
                rep_lines.setdefault(cid, idx)
                matched_any = True
        if not matched_any and _BLOCKING_LINE_RE.search(line) and not _KNOWN_WRAPPER_RE.search(line):
            unknown_blockers.append(idx)
    return hard_lines, rep_lines, unknown_blockers


def classify_commit_failure(stdout: str | None, stderr: str | None, *, max_excerpt_len: int = 240) -> dict[str, Any]:
    """Classify complete combined stdout+stderr BEFORE truncation or redaction (hard stops win)."""
    combined = "\n".join(p for p in ("" if stdout is None else str(stdout), "" if stderr is None else str(stderr)) if p)
    if not combined.strip():
        msg = "no failure output captured"
        return {"check_id": "missing_evidence", "repairable": False, "matched_checks": ["missing_evidence"],
                "hard_stops": ["missing_evidence"], "repairable_checks": [], "unrecognized_blocking_lines": [],
                "excerpt": msg, "halt_tag": f"[missing_evidence] {msg}"}

    hard_lines, rep_lines, unknown_blockers = _scan_lines(combined)
    ordered_hard = [cid for cid in HARD_STOP_PRECEDENCE if cid in hard_lines]
    ordered_rep = list(rep_lines.keys())
    redacted_lines = _redact_full(combined).splitlines()

    def _pick(idx: int) -> str:
        raw_ln = redacted_lines[idx] if idx < len(redacted_lines) else "[REDACTED]"
        return _bounded_excerpt(raw_ln or "[REDACTED]", max_len=max_excerpt_len, redact=False)

    if ordered_hard:
        winner, repairable, excerpt = ordered_hard[0], False, _pick(hard_lines[ordered_hard[0]])
    elif unknown_blockers:
        winner, repairable, excerpt = "unknown", False, _pick(unknown_blockers[0])
    elif ordered_rep:
        winner, repairable, excerpt = ordered_rep[0], True, _pick(rep_lines[ordered_rep[0]])
    else:
        winner, repairable = "unknown", False
        non_empty = [ln.strip() for ln in redacted_lines if ln.strip()]
        excerpt = _bounded_excerpt(non_empty[-1] if non_empty else "[REDACTED]", max_len=max_excerpt_len, redact=False)

    return {"check_id": winner, "repairable": repairable,
            "matched_checks": ordered_hard + ordered_rep + (["unknown"] if winner == "unknown" else []),
            "hard_stops": ordered_hard, "repairable_checks": ordered_rep,
            "unrecognized_blocking_lines": [_pick(idx) for idx in unknown_blockers[:5]],
            "excerpt": excerpt, "halt_tag": f"[{winner}] {excerpt}"}


def classify_step_failure(
    step: str, stdout: str = "", stderr: str = "", *,
    expect_miss: str | None = None, returncode: int | None = None, timed_out: bool = False,
) -> dict[str, Any]:
    """Classify a shipping step failure for ``shipping.py`` before truncation."""
    cls = classify_commit_failure(stdout, stderr)
    if timed_out or (returncode is not None and returncode not in (0, 1)):
        reason = f"{step} timed out" if timed_out else f"{step} exited {returncode}"
        detail = f"{reason}: {cls['excerpt']}" if cls["check_id"] != "missing_evidence" else reason
        tag = f"[missing_checker_or_tool_crash] {_bounded_excerpt(detail, redact=False)}"
        return {"check_id": "missing_checker_or_tool_crash", "repairable": False, "stderr_excerpt": tag, "halt_tag": tag}
    real_hard = [h for h in cls["hard_stops"] if h != "missing_evidence"]
    if expect_miss is not None and not real_hard:
        redacted = _redact_full((stderr or "") + "\n" + (stdout or ""))
        if len(redacted) > 800:
            redacted = "…" + redacted[-799:]
        excerpt = gx.expect_excerpt(step, expect_miss, redacted)
        tag = f"[expect_mismatch] {_bounded_excerpt(expect_miss)}"
        return {"check_id": "expect_mismatch", "repairable": False, "stderr_excerpt": excerpt, "halt_tag": tag}
    return {"check_id": cls["check_id"], "repairable": cls["repairable"],
            "stderr_excerpt": cls["halt_tag"], "halt_tag": cls["halt_tag"]}


# Staged-equivalent preflight runner (temp index, zero repo mutation)
def _run_cmd(argv: list[str], cwd: Path, *, env: dict[str, str] | None = None, timeout: int = 120) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True,
                              timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired as exc:
        return 124, "", f"timed out after {timeout}s: {exc}"
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _clean_git_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    src = os.environ if base_env is None else base_env
    return {k: v for k, v in src.items() if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}


def _discover_changed_paths(root: Path) -> tuple[list[str] | None, str]:
    cmd = ["git", "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all", "--no-renames", "-z"]
    rc, out, err = _run_cmd(cmd, root, env=_clean_git_env())
    if rc != 0:
        return None, f"{out}\n{err}".strip() or f"git status exited {rc}"
    return sorted({e[3:] for e in out.split("\0") if len(e) >= 4 and not e[3:].startswith("_plans/")}), ""


def _normalize_paths(raw_paths: list[str] | tuple[str, ...]) -> tuple[list[str] | None, str]:
    out: list[str] = []
    for raw in raw_paths:
        s = str(raw)
        norm = re.sub(r"^(?:\./)+", "", s)
        if not norm or not norm.strip() or norm == ".":
            return None, f"restricted_path: empty path {s!r} rejected"
        if norm.startswith("/") or os.path.isabs(norm):
            return None, f"restricted_path: absolute path {s!r} rejected"
        if ".." in Path(norm).parts:
            return None, f"restricted_path: traversal path {s!r} rejected"
        out.append(norm)
    return out, ""


def _prepare_temp_index(root: Path, paths: list[str], tmp_idx: Path) -> tuple[dict[str, str] | None, str]:
    rc, rel_idx, err = _run_cmd(["git", "--no-optional-locks", "rev-parse", "--git-path", "index"],
                                root, env=_clean_git_env())
    if rc != 0 or not rel_idx.strip():
        return None, err.strip() or "unable to resolve git index"
    real_idx = Path(rel_idx.strip())
    real_idx = real_idx if real_idx.is_absolute() else root / real_idx
    if real_idx.is_file():
        shutil.copy2(real_idx, tmp_idx)
    env = {**_clean_git_env(), "GIT_INDEX_FILE": str(tmp_idx)}
    existing = [p for p in paths if (root / p).exists() or (root / p).is_symlink()]
    deleted = [p for p in paths if p not in existing]
    if existing:   # plain `git add` refuses a tracked file whose folder an ignore rule covers; `-u` takes it
        rc_a, out_a, err_a = _run_cmd(["git", "--literal-pathspecs", "ls-files", "-z", "--", *existing], root, env=env)
        tracked = set(out_a.split("\0")) & set(existing)
        for flags, group in ((["-u"], sorted(tracked)), ([], [p for p in existing if p not in tracked])):
            if rc_a == 0 and group:
                rc_a, out_a, err_a = _run_cmd(["git", "--literal-pathspecs", "add", *flags, "--", *group], root, env=env)
        if rc_a != 0:
            return None, (err_a or out_a).strip()
    if deleted:
        cmd_d = ["git", "--literal-pathspecs", "rm", "--cached", "--ignore-unmatch", "-q", "--", *deleted]
        rc_d, out_d, err_d = _run_cmd(cmd_d, root, env=env)
        if rc_d != 0:
            return None, (err_d or out_d).strip()
    return env, ""


def _resolve_types_python(root: Path) -> str:
    pyres = root / "scripts" / "pyres"
    if pyres.is_file() and os.access(pyres, os.X_OK):
        rc, out, _ = _run_cmd([str(pyres), "pytest", "yaml", "jsonschema"], root, timeout=30)
        if rc == 0 and out.strip():
            return out.strip().splitlines()[-1]
    return sys.executable


def _resolve_ruff(root: Path) -> str | None:
    if (local := root / ".venv" / "bin" / "ruff").is_file() and os.access(local, os.X_OK):
        return str(local)
    rc, out, _ = _run_cmd(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], root, timeout=10)
    if rc == 0 and out.strip():
        if (common := Path(out.strip()).parent / ".venv" / "bin" / "ruff").is_file() and os.access(common, os.X_OK):
            return str(common)
    return shutil.which("ruff")


def _record_check(
    check_id: str, rc: int, out: str, err: str, *, repairable_rc: tuple[int, ...] = (1,),
) -> dict[str, Any] | None:
    if rc == 0:
        return None
    combined, cls = f"{out}\n{err}", classify_commit_failure(out, err)
    other_hard = [h for h in cls["hard_stops"] if h not in ("gitleaks", "missing_evidence")]
    if check_id == "gitleaks" and rc == 1 and not other_hard:
        eff_id, repairable = "gitleaks", False
        excerpt = cls["excerpt"] if combined.strip() else "gitleaks blocked staged content"
    elif cls["hard_stops"]:
        eff_id, repairable, excerpt = cls["hard_stops"][0], False, cls["excerpt"]
    elif rc not in repairable_rc or check_id in HARD_STOP_SET:
        eff_id = check_id if check_id in HARD_STOP_SET else "missing_checker_or_tool_crash"
        repairable, excerpt = False, _bounded_excerpt(combined or f"{check_id} exited {rc}")
    elif cls["unrecognized_blocking_lines"]:
        eff_id, repairable, excerpt = "unknown", False, cls["excerpt"]
    elif (cls["repairable"] and cls["repairable_checks"] == [check_id]) or (
        not cls["repairable_checks"] and (pat := _CHECKER_VIOLATION_RES.get(check_id)) is not None and pat.search(combined)
    ):
        eff_id, repairable, excerpt = check_id, True, _bounded_excerpt(combined)
    else:
        eff_id, repairable, excerpt = "unknown", False, _bounded_excerpt(combined)
    return {"check_id": eff_id, "repairable": repairable, "returncode": rc, "excerpt": excerpt}


def _check_missing_tracked(
    root: Path, name: str, rel: str, env: dict[str, str], checks_run: list[str], failures: list[dict[str, Any]],
) -> None:
    if (_run_cmd(["git", "cat-file", "-e", f"HEAD:{rel}"], root, env=env)[0] == 0
            or _run_cmd(["git", "cat-file", "-e", f":{rel}"], root, env=env)[0] == 0):
        checks_run.append(name)
        msg = f"COMMIT BLOCKED: {rel} is tracked by git but missing from disk."
        if fail := _record_check("missing_checker_or_tool_crash", 2, "", msg, repairable_rc=()):
            failures.append(fail)


def _maybe_spec(root: Path, name: str, rel: str, argv: list[str], env: dict[str, str],
                specs: list[tuple[str, list[str], dict[str, str]]], checks_run: list[str], failures: list[dict[str, Any]]) -> None:
    if (root / rel).is_file():
        specs.append((name, argv, env))
    else:
        _check_missing_tracked(root, name, rel, env, checks_run, failures)


def _run_ratchet_checks(root: Path, staged_env: dict[str, str], checks_run: list[str], failures: list[dict[str, Any]]) -> None:
    for name in QUALITY_RATCHETS:
        rel = f"scripts/quality/{name}.py"
        if not (root / rel).is_file():
            _check_missing_tracked(root, name, rel, staged_env, checks_run, failures)
            continue
        checks_run.append(name)
        rc, out, err = _run_cmd([sys.executable, str(root / rel), "--staged", "--project", str(root)], root, env=staged_env)
        if fail := _record_check(name, rc, out, err):
            failures.append(fail)


def _maybe_pytest_spec(root: Path, name: str, rel: str, target: str, env: dict[str, str],
                       specs: list[tuple[str, list[str], dict[str, str]]], checks_run: list[str], failures: list[dict[str, Any]]) -> None:
    pm = root / "scripts/pytest-m"
    if not (root / rel).is_file():
        _check_missing_tracked(root, name, rel, env, checks_run, failures)
    elif pm.is_file() and os.access(pm, os.X_OK):
        specs.append((name, [str(pm), "-q", "-p", "no:cacheprovider", target], env))
    else:
        _check_missing_tracked(root, name, "scripts/pytest-m", env, checks_run, failures)


def _conditional_specs_a(root: Path, paths: list[str], staged_env: dict[str, str],
                         checks_run: list[str], failures: list[dict[str, Any]]) -> list[tuple[str, list[str], dict[str, str]]]:
    py_paths = [p for p in paths if p.endswith((".py", ".pyi"))]
    specs: list[tuple[str, list[str], dict[str, str]]] = []
    _maybe_spec(root, "check_context_size", "scripts/quality/check_context_size.py", [sys.executable, str(root / "scripts/quality/check_context_size.py"), "--staged", "--project", str(root)], staged_env, specs, checks_run, failures)
    if any(_DOC_CHECK_RE.search(p) for p in paths):
        _maybe_spec(root, "doc_check", "scripts/doc_check.py", [sys.executable, str(root / "scripts/doc_check.py"), "--repo-root", str(root), "--strict"], staged_env, specs, checks_run, failures)
    if py_paths:
        _maybe_pytest_spec(root, "test_safe_json_adoption", "skills/plan-execute/scripts/test_safe_json_adoption.py", "skills/plan-execute/scripts/test_safe_json_adoption.py", staged_env, specs, checks_run, failures)
    if any(_PORT_COVERAGE_RE.search(p) for p in paths):
        _maybe_spec(root, "check_port_coverage", "skills/plan-execute/codex/check_port_coverage.sh", ["bash", "skills/plan-execute/codex/check_port_coverage.sh"], staged_env, specs, checks_run, failures)
    if any(_SOURCE_SCAN_RE.search(p) for p in paths):
        _maybe_pytest_spec(root, "test_fail_closed_guards", "scripts/test_fail_closed_guards.py", "scripts/test_fail_closed_guards.py::test_registry_covers_decision_entry_points", staged_env, specs, checks_run, failures)
        _maybe_pytest_spec(root, "test_untrusted_block", "skills/plan-execute/scripts/test_untrusted_block.py", "skills/plan-execute/scripts/test_untrusted_block.py::test_no_prompt_builder_interpolates_raw_outside_text", staged_env, specs, checks_run, failures)
    return specs


def _conditional_specs_b(root: Path, paths: list[str], staged_env: dict[str, str],
                         checks_run: list[str], failures: list[dict[str, Any]]) -> list[tuple[str, list[str], dict[str, str]]]:
    py_paths = [p for p in paths if p.endswith((".py", ".pyi"))]
    specs: list[tuple[str, list[str], dict[str, str]]] = []
    if py_paths:
        ct_rel = "scripts/quality/check_types.py"
        if (root / ct_rel).is_file():
            specs.append(("check_types", [_resolve_types_python(root), str(root / ct_rel), "--staged", "--project", str(root)], staged_env))
        else:
            _check_missing_tracked(root, "check_types", ct_rel, staged_env, checks_run, failures)
    if any(_CODEX_RENDER_RE.search(p) for p in paths):
        _maybe_spec(root, "render-codex-instructions", "scripts/render-codex-instructions.py", [sys.executable, str(root / "scripts/render-codex-instructions.py"), "--check"], staged_env, specs, checks_run, failures)
    existing_py = [p for p in py_paths if (root / p).is_file()]
    if existing_py and (ruff_exe := _resolve_ruff(root)):
        specs.append(("ruff", [ruff_exe, "check", "--quiet", "--force-exclude", *existing_py], staged_env))
    if any(p.startswith("mods/") or p == "scripts/check_mods.py" for p in paths):
        _maybe_spec(root, "check_mods", "scripts/check_mods.py", [sys.executable, str(root / "scripts/check_mods.py"), "--root", str(root)], staged_env, specs, checks_run, failures)
    _maybe_spec(root, "verify-routing", "scripts/verify-routing.sh", ["bash", str(root / "scripts/verify-routing.sh")], {**staged_env, "CLAUDE_DIR": str(root)}, specs, checks_run, failures)
    if any(p.startswith("docs/worth-adopting/ledger/") for p in paths):
        _maybe_pytest_spec(root, "test_wa_ledger", "skills/worth-adopting/scripts/test_wa_ledger.py", "skills/worth-adopting/scripts/test_wa_ledger.py", {**staged_env, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}, specs, checks_run, failures)
    return specs


def _preflight_result(
    ok: bool, paths: list[str], checks_run: list[str], failures: list[dict[str, Any]],
    *, check_id: str | None = None, repairable: bool = True, excerpt: str = "",
) -> dict[str, Any]:
    return {
        "ok": ok, "checked_paths": paths, "checks_run": checks_run, "failures": failures,
        "check_id": check_id, "repairable": repairable, "excerpt": excerpt,
        "halt_tag": f"[{check_id}] {excerpt}" if check_id else "",
    }


def run_staged_preflight(
    repo_root: str | Path, changed_paths: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Run fast staged-equivalent hook checks in an isolated temp index (no commits, no dirty index)."""
    root = Path(repo_root).resolve()
    if not root.is_dir() or not (root / ".git").exists():
        return _preflight_result(False, [], [], [], check_id="missing_worktree", repairable=False, excerpt=f"missing git worktree at {root}")
    paths, path_err = _discover_changed_paths(root) if changed_paths is None else _normalize_paths(changed_paths)
    if paths is None:
        if changed_paths is None:
            cls = classify_commit_failure("", path_err)
            return _preflight_result(False, [], [], [], check_id=cls["check_id"], repairable=False, excerpt=cls["excerpt"])
        return _preflight_result(False, [], [], [], check_id="restricted_path", repairable=False, excerpt=_bounded_excerpt(path_err))
    if not paths:
        return _preflight_result(True, [], [], [])

    checks_run: list[str] = []
    failures: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="commit-preflight-idx-") as td:
        staged_env, idx_err = _prepare_temp_index(root, paths, Path(td) / "index")
        if staged_env is None:
            cls = classify_commit_failure("", idx_err)
            return _preflight_result(False, paths, [], [], check_id=cls["check_id"], repairable=False, excerpt=cls["excerpt"])
        if shutil.which("gitleaks"):
            checks_run.append("gitleaks")
            rc, out, err = _run_cmd(["gitleaks", "protect", "--staged", "--no-banner", "--redact"], root, env=staged_env)
            if fail := _record_check("gitleaks", rc, out, err, repairable_rc=()):
                failures.append(fail)
        _run_ratchet_checks(root, staged_env, checks_run, failures)
        for cid, argv, env in _conditional_specs_a(root, paths, staged_env, checks_run, failures) + _conditional_specs_b(root, paths, staged_env, checks_run, failures):
            checks_run.append(cid)
            rc, out, err = _run_cmd(argv, root, env=env)
            if fail := _record_check(cid, rc, out, err):
                failures.append(fail)

    if not failures:
        return _preflight_result(True, paths, checks_run, [])
    hard = [f for f in failures if not f["repairable"]]
    rank = {cid: idx for idx, cid in enumerate(HARD_STOP_PRECEDENCE)}
    winner = min(hard, key=lambda f: rank.get(f["check_id"], len(HARD_STOP_PRECEDENCE))) if hard else failures[0]
    return _preflight_result(False, paths, checks_run, failures, check_id=winner["check_id"],
                             repairable=winner["repairable"], excerpt=winner["excerpt"])
