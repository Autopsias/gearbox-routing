#!/usr/bin/env python3
"""review_packet_scan.py — standalone fail-closed .env*, gitleaks, and denylist scanner.

Stdlib-only with zero hard imports of skills/plan-execute/scripts/*.
Accepts no caller overrides for scanner binary, deny terms, or clock.
Uses pinned root_fd O_NOFOLLOW traversal, streams regular files of any size up to
the fail-closed hard cap (64 MiB) with cross-chunk overlap, fails closed on walk
or read errors and malformed finding reports, and never expands through symlinks.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import review_io as rio
import review_packet_fs as rpf
import review_packet_policy as rpp
import review_packet_tree as rptree

_GITLEAKS_LEAK_EXIT = 7
_DENYLIST_MAX_FILE_BYTES = 64 * 1024 * 1024
_SCAN_SKIP_DIRS: frozenset[str] = frozenset({
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".venv-ci",
    ".plan-worktrees",
})


@dataclass(frozen=True)
class RepoSensitivityVerdict:
    real_root: str
    is_clean: bool
    env_hit: str | None
    denylist_hit: str | None
    gitleaks_hits: tuple[str, ...]
    scanner_error: str | None
    scanner_ran: bool
    checked_date: str = ""
    # EVERY denylist term found; empty when none was found or the full list is not known.
    denylist_terms: tuple[str, ...] = ()

    @property
    def reasons(self) -> tuple[str, ...]:
        out: list[str] = []
        if self.scanner_error:
            out.append(self.scanner_error)
        if self.env_hit:
            out.append(f"env_path:{self.env_hit}")
        if self.denylist_hit:
            out.append(f"confidential_denylist:{self.denylist_hit}")
        for hit in self.gitleaks_hits:
            out.append(f"gitleaks:{hit}")
        return tuple(out)


def _check_symlink_env_target(parent_fd: int, name: str, entry_path: str) -> tuple[str | None, str | None]:
    try:
        raw_target = os.readlink(name, dir_fd=parent_fd)
    except OSError as exc:
        return None, f"scanner_error: readlink_failed ({exc.strerror or type(exc).__name__})"
    if any(rpp.is_env_name(seg) for seg in Path(raw_target).parts):
        return f"{entry_path} -> {raw_target} (.env* symlink target)", None
    resolved = os.path.realpath(os.path.join(os.path.dirname(entry_path), raw_target))
    if any(rpp.is_env_name(seg) for seg in Path(resolved).parts):
        return f"{entry_path} -> {resolved} (.env* symlink target)", None
    return None, None


def _scan_env_dir(
    cur_fd: int, cur_rel: str, root_str: str, seen: set[tuple[int, int]]
) -> tuple[str | None, str | None]:
    cst = os.fstat(cur_fd)
    ident = (cst.st_dev, cst.st_ino)
    if ident in seen:
        return None, None
    seen.add(ident)
    items, err = rpf.scandir_fresh(cur_fd)
    if items is None:
        return None, f"scanner_error: tree_walk_failed ({err})"
    for name, lst in items:
        rel = f"{cur_rel}/{name}" if cur_rel else name
        entry_path = os.path.join(root_str, rel)
        if rpp.is_env_name(name):
            return f"{entry_path} (.env* filename rule)", None
        if stat.S_ISLNK(lst.st_mode):
            hit, l_err = _check_symlink_env_target(cur_fd, name, entry_path)
            if l_err is not None or hit is not None:
                return hit, l_err
            continue
        if stat.S_ISDIR(lst.st_mode) and name != ".git":
            child_fd, c_err = rpf.open_child_dir_fd(cur_fd, name, lst)
            if child_fd < 0:
                return None, f"scanner_error: tree_walk_failed ({c_err})"
            try:
                hit, sub_err = _scan_env_dir(child_fd, rel, root_str, seen)
                if sub_err is not None or hit is not None:
                    return hit, sub_err
            finally:
                os.close(child_fd)
    return None, None


def scan_tree_for_env_and_links(
    real_root: Path,
    *,
    root_fd: int | None = None,
    expected_root_id: tuple[int, int] | None = None,
) -> tuple[str | None, str | None]:
    """Fail-closed pinned dir_fd walk strictly inside real_root; never follows external links."""
    opened = -1
    if root_fd is None:
        opened, _rid, r_err = rpf.open_pinned_root(real_root, expected_id=expected_root_id)
        if opened < 0:
            return None, f"scanner_error: {r_err or 'root_open_failed'}"
        active_fd = opened
    else:
        active_fd = root_fd
    try:
        return _scan_env_dir(active_fd, "", str(real_root), set())
    finally:
        if opened >= 0:
            os.close(opened)


def _resolve_gitleaks(target_root: Path | None, safe_path: str) -> tuple[str | None, str | None]:
    exe, err = rpf.resolve_safe_executable(
        "gitleaks", target_root=target_root, safe_path=safe_path, allow_explicit_path=False
    )
    if exe is None:
        if err and "executable_inside_target_rejected" in err:
            return None, f"scanner_error: {err}"
        return None, "missing_required_scanner: gitleaks not found on PATH"
    return exe, None


def _parse_gitleaks_report(report_path: Path) -> tuple[list[dict[str, Any]], str | None]:
    if not report_path.is_file():
        return [], "scanner_error: gitleaks exited with findings but wrote no report"
    try:
        parsed = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], "scanner_error: unparseable gitleaks JSON report"
    if not isinstance(parsed, list) or not parsed or not all(isinstance(item, dict) for item in parsed):
        return [], "scanner_error: gitleaks findings report empty or malformed"
    return list(parsed), None


def run_gitleaks_dir(
    scan_path: Path,
    *,
    temp_parent: Path | None = None,
    target_root: Path | None = None,
    timeout_s: int = 120,
) -> tuple[list[dict[str, Any]], str | None]:
    """Run host gitleaks dir fail-closed using sanitized PATH; no caller binary override."""
    effective_target = target_root or scan_path
    cwd = rio.safe_discovery_cwd(effective_target)
    if cwd is None:
        return [], "scanner_error: no safe cwd outside target"
    safe_env = rio.safe_child_env(cwd, target_root=effective_target)
    safe_path = rpf.safe_executable_path(effective_target)
    safe_env["PATH"] = safe_path
    exe, exe_err = _resolve_gitleaks(effective_target, safe_path)
    if exe is None:
        return [], exe_err or "missing_required_scanner: gitleaks not found on PATH"

    base_tmp = str(temp_parent) if temp_parent is not None else cwd
    tmp_dir = tempfile.mkdtemp(prefix="rr-gl-", dir=base_tmp)
    try:
        os.chmod(tmp_dir, 0o700)
        safe_env["HOME"] = tmp_dir
        report_path = Path(tmp_dir) / "report.json"
        trusted_cfg = Path(tmp_dir) / "trusted-gitleaks.toml"
        trusted_cfg.write_text("[extend]\nuseDefault = true\n", encoding="utf-8")  # single-writer: private mkdtemp dir
        empty_ignore = Path(tmp_dir) / "empty.gitleaksignore"
        empty_ignore.write_text("", encoding="utf-8")  # single-writer: private mkdtemp dir
        cmd = [
            exe, "dir", "--no-banner", "--redact",
            "--ignore-gitleaks-allow",
            "--config", str(trusted_cfg),
            "--gitleaks-ignore-path", str(empty_ignore),
            "--exit-code", str(_GITLEAKS_LEAK_EXIT),
            "--report-format", "json", "--report-path", str(report_path),
            str(scan_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                env=safe_env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return [], "scanner_error: gitleaks timed out"
        except OSError as exc:
            return [], f"scanner_error: gitleaks failed to launch ({exc.strerror or type(exc).__name__})"
        if proc.returncode == 0:
            return [], None
        if proc.returncode != _GITLEAKS_LEAK_EXIT:
            return [], f"scanner_error: gitleaks exited {proc.returncode}"
        return _parse_gitleaks_report(report_path)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _filter_gitleaks_findings(
    findings: list[dict[str, Any]],
    real_root: Path,
    allowlist: frozenset[str],
) -> tuple[str, ...]:
    """Apply ONLY trusted policy allowlist entries with exact canonical paths (no case folding)."""
    unforgiven: list[str] = []
    for item in findings:
        raw_file = str(item.get("File") or "")
        rule_id = str(item.get("RuleID") or "unknown-rule")
        line_no = item.get("StartLine") or 0
        if raw_file:
            joined = raw_file if os.path.isabs(raw_file) else os.path.join(str(real_root), raw_file)
            resolved = os.path.realpath(joined)
        else:
            resolved = ""
        if resolved and resolved in allowlist:
            continue
        try:
            rel = Path(resolved).relative_to(real_root).as_posix() if resolved else raw_file
        except ValueError:
            rel = raw_file
        unforgiven.append(f"{rel}:{line_no} ({rule_id})")
    return tuple(sorted(unforgiven))


def _scan_denylist_file(
    cur_fd: int,
    name: str,
    lst: os.stat_result,
    rel: str,
    term_pairs: tuple[tuple[str, bytes], ...],
) -> tuple[str | None, str | None]:
    path_hit = rpp.find_deny_term(rel, tuple(raw for raw, _ in term_pairs))
    if path_hit is not None:
        return f"{rel} (path:{path_hit})", None
    hit, read_err = rptree.scan_file_bytes_for_terms_from_fd(
        cur_fd, name, lst, term_pairs, max_bytes=_DENYLIST_MAX_FILE_BYTES
    )
    if read_err is not None:
        return None, f"scanner_error: denylist_read_failed ({rel}: {read_err})"
    return (f"{rel} ({hit})", None) if hit is not None else (None, None)


def _scan_denylist_subdir(
    cur_fd: int,
    name: str,
    lst: os.stat_result,
    rel: str,
    term_pairs: tuple[tuple[str, bytes], ...],
    seen: set[tuple[int, int]],
) -> tuple[str | None, str | None]:
    child_fd, c_err = rpf.open_child_dir_fd(cur_fd, name, lst)
    if child_fd < 0:
        return None, f"scanner_error: denylist_walk_failed ({c_err})"
    try:
        return _scan_denylist_dir(child_fd, rel, term_pairs, seen)
    finally:
        os.close(child_fd)


def _scan_denylist_dir(
    cur_fd: int,
    cur_rel: str,
    term_pairs: tuple[tuple[str, bytes], ...],
    seen: set[tuple[int, int]],
) -> tuple[str | None, str | None]:
    cst = os.fstat(cur_fd)
    ident = (cst.st_dev, cst.st_ino)
    if ident in seen:
        return None, None
    seen.add(ident)
    items, err = rpf.scandir_fresh(cur_fd)
    if items is None:
        return None, f"scanner_error: denylist_walk_failed ({err})"
    for name, lst in items:
        rel = f"{cur_rel}/{name}" if cur_rel else name
        if stat.S_ISDIR(lst.st_mode):
            if name in _SCAN_SKIP_DIRS:
                continue
            hit, sub_err = _scan_denylist_subdir(cur_fd, name, lst, rel, term_pairs, seen)
            if hit is not None or sub_err is not None:
                return hit, sub_err
        elif stat.S_ISREG(lst.st_mode):
            hit, f_err = _scan_denylist_file(cur_fd, name, lst, rel, term_pairs)
            if hit is not None or f_err is not None:
                return hit, f_err
    return None, None


def _scan_reviewed_text_for_denylist(
    real_root: Path,
    *,
    root_fd: int | None = None,
    expected_root_id: tuple[int, int] | None = None,
    terms: tuple[str, ...] = rpp.DEFAULT_CONFIDENTIAL_DENY_TERMS,
) -> tuple[str | None, str | None]:
    """Streaming, pinned dir_fd denylist scan; never silently skips oversized files. Stops at the first hit."""
    term_pairs = tuple(
        (raw, raw.strip().lower().encode("ascii", errors="ignore"))
        for raw in terms
        if raw.strip()
    )
    opened = -1
    if root_fd is None:
        opened, _rid, r_err = rpf.open_pinned_root(real_root, expected_id=expected_root_id)
        if opened < 0:
            return None, f"scanner_error: {r_err or 'root_open_failed'}"
        active_fd = opened
    else:
        active_fd = root_fd
    try:
        return _scan_denylist_dir(active_fd, "", term_pairs, set())
    finally:
        if opened >= 0:
            os.close(opened)


def _all_denylist_terms(real_root: Path, first_hit: str | None, root_fd: int) -> tuple[str, ...]:
    """Every denylist term in the root path or the tree, so the first hit cannot hide a second one.

    Each pass looks for the terms not found yet. Returns () when a pass fails: the list is then unknown."""
    left = rpp.DEFAULT_CONFIDENTIAL_DENY_TERMS
    found = [t for t in left if rpp.find_deny_term(str(real_root), (t,))]
    hit = first_hit
    while hit is not None:
        found.append(hit.rsplit("(", 1)[1].rstrip(")").removeprefix("path:"))
        left = tuple(t for t in left if t not in found)
        hit, err = _scan_reviewed_text_for_denylist(real_root, root_fd=root_fd, terms=left)
        if err is not None:
            return ()
    return tuple(dict.fromkeys(found))


def scan_repo_sensitivity(
    target_root: Path,
    policy: rpp.TrustedPolicy,
    *,
    temp_parent: Path | None = None,
    expected_root_id: tuple[int, int] | None = None,
) -> RepoSensitivityVerdict:
    """Direct fail-closed sensitivity scan: path denylist, .env*, gitleaks, streaming denylist."""
    scan_day = rpp.current_date_iso()
    real_root = Path(os.path.realpath(str(target_root)))
    root_fd, root_id, root_err = rpf.open_pinned_root(real_root, expected_id=expected_root_id)
    if root_fd < 0 or root_id is None:
        return RepoSensitivityVerdict(
            real_root=str(real_root),
            is_clean=False,
            env_hit=None,
            denylist_hit=None,
            gitleaks_hits=(),
            scanner_error=f"scanner_error: {root_err or 'root_open_failed'}",
            scanner_ran=False,
        )
    try:
        path_hit = rpp.find_deny_term(str(real_root))
        env_hit, tree_err = scan_tree_for_env_and_links(real_root, root_fd=root_fd)
        content_hit, deny_err = _scan_reviewed_text_for_denylist(real_root, root_fd=root_fd)
        deny_terms = _all_denylist_terms(real_root, content_hit, root_fd)
        if not rpf.verify_root_path_matches_id(real_root, root_id):
            return RepoSensitivityVerdict(
                str(real_root), False, env_hit, path_hit or content_hit, (),
                "scanner_error: root_identity_changed", False,
            )
        findings, gitleaks_err = run_gitleaks_dir(
            real_root, temp_parent=temp_parent, target_root=real_root
        )
        if not rpf.verify_root_path_matches_id(real_root, root_id):
            return RepoSensitivityVerdict(
                str(real_root), False, env_hit, path_hit or content_hit, (),
                "scanner_error: root_identity_changed", False,
            )
    finally:
        os.close(root_fd)

    prov_ok, _ = rpp.verify_policy_provenance(policy, real_root)
    allowlist = rpp._parse_content_allowlist_on_day(policy.raw_text, scan_day) if prov_ok else frozenset()
    gitleaks_hits = _filter_gitleaks_findings(findings, real_root, allowlist) if gitleaks_err is None else ()
    content_deny = path_hit or content_hit
    date_err = "scanner_error: calendar date changed during scan" if rpp.current_date_iso() != scan_day else None
    scanner_err = tree_err or gitleaks_err or deny_err or date_err
    is_clean = scanner_err is None and env_hit is None and content_deny is None and not gitleaks_hits
    return RepoSensitivityVerdict(
        real_root=str(real_root),
        is_clean=is_clean,
        env_hit=env_hit,
        denylist_hit=content_deny,
        gitleaks_hits=gitleaks_hits,
        scanner_error=scanner_err,
        scanner_ran=gitleaks_err is None and tree_err is None and deny_err is None and date_err is None,
        checked_date=scan_day,
        denylist_terms=deny_terms,
    )


def scan_outbound_bytes(
    payload_bytes: bytes,
    *,
    policy: rpp.TrustedPolicy | None = None,
    destination: str = "",
    target_root: Path | None = None,
    temp_parent: Path | None = None,
) -> tuple[bool, str | None]:
    """Fail-closed scan of the exact serialized outbound bytes before transport.

    Every denylist term stops them, except the names of a client that `policy` approves for `destination`."""
    if not payload_bytes:
        return False, "denied_content: empty outbound payload"
    terms = rpp.DEFAULT_CONFIDENTIAL_DENY_TERMS
    if policy is not None and target_root is not None:
        terms = rpp.blocked_deny_terms(policy, target_root, destination)
    if (byte_hit := rpp.find_deny_term_bytes(payload_bytes, terms)) is not None:
        return False, f"denied_content: confidential denylist term {byte_hit!r}"
    text = payload_bytes.decode("utf-8", errors="replace")
    if (term_hit := rpp.find_deny_term(text, terms)) is not None:
        return False, f"denied_content: confidential denylist term {term_hit!r}"

    cwd = rio.safe_discovery_cwd(target_root)
    if cwd is None:
        return False, "scanner_error: no safe temp directory outside target"
    base_tmp = str(temp_parent) if temp_parent is not None else cwd
    stage_dir = tempfile.mkdtemp(prefix="rr-out-", dir=base_tmp)
    try:
        os.chmod(stage_dir, 0o700)
        payload_file = Path(stage_dir) / "packet.json"
        payload_file.write_bytes(payload_bytes)  # single-writer: private mkdtemp stage dir
        findings, err = run_gitleaks_dir(
            Path(stage_dir),
            temp_parent=Path(base_tmp),
            target_root=target_root,
        )
        if err is not None:
            return False, err
        if findings:
            rules = sorted({str(f.get("RuleID") or "unknown") for f in findings})
            return False, f"denied_content: gitleaks matched {', '.join(rules)}"
        return True, None
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
