"""Git plumbing and strict formatter-output parsing for `auto_hygiene.py`."""

from __future__ import annotations

from collections.abc import Generator
import contextlib
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

import plan_ship as pship
import safe_json as sj
import worktree as wt

_CLI_ACTION_TAIL = (
    r":\s*(?:"
    r"(?:reformatted|fixing)\s+\S+"
    r"|fixed\s+\d+\s+files?"
    r"|\d+\s+files?\s+(?:reformatted|fixed)(?:,\s*\d+\s+files?\s+left\s+unchanged)?"
    r")$"
)
_ALLOWLIST_FORMATTERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ruff format",
        re.compile(rf"^ruff[\s-]+format(?:\.{{2,}}\s*Failed$|{_CLI_ACTION_TAIL})", re.IGNORECASE),
    ),
    (
        "ruff check --fix",
        re.compile(rf"^ruff\s+check\s+--fix(?:\.{{2,}}\s*Failed$|{_CLI_ACTION_TAIL})", re.IGNORECASE),
    ),
    (
        "ruff check",
        re.compile(r"^ruff(?:[\s-]+check)?\.{2,}\s*Failed$", re.IGNORECASE),
    ),
    (
        "black",
        re.compile(rf"^black(?:\.{{2,}}\s*Failed$|{_CLI_ACTION_TAIL})", re.IGNORECASE),
    ),
    (
        "prettier",
        re.compile(rf"^prettier(?:\.{{2,}}\s*Failed$|{_CLI_ACTION_TAIL})", re.IGNORECASE),
    ),
    (
        "isort",
        re.compile(rf"^isort(?:\.{{2,}}\s*Failed$|{_CLI_ACTION_TAIL})", re.IGNORECASE),
    ),
    (
        "trailing-whitespace",
        re.compile(
            rf"^(?:trailing-whitespace|trim\s+trailing\s+whitespace)(?:\.{{2,}}\s*Failed$|{_CLI_ACTION_TAIL})",
            re.IGNORECASE,
        ),
    ),
    (
        "end-of-file-fixer",
        re.compile(
            rf"^(?:end-of-file-fixer|fix\s+end\s+of\s+files?)(?:\.{{2,}}\s*Failed$|{_CLI_ACTION_TAIL})",
            re.IGNORECASE,
        ),
    ),
)
_ALLOWLIST_HOOK_IDS = frozenset({
    "ruff", "ruff-format", "ruff-check", "black", "prettier", "isort",
    "trailing-whitespace", "end-of-file-fixer",
})
_DISQUALIFY_RE = re.compile(
    r"\b(?:gitleaks|secret|secrets|verify-routing|egress|bandit|semgrep|trufflehog|"
    r"mypy|pyright|ratchet|detect-private-key|commit-msg|check_\w+|pytest|flake8|"
    r"refused|forbidden|error|errors)\b",
    re.IGNORECASE,
)
_PASSED_OR_SKIPPED_RE = re.compile(r"^[^\n]+\.{2,}(?:Passed|Skipped)$")
_HOOK_ID_RE = re.compile(r"^-\s+hook\s+id:\s*(\S+)\s*$", re.IGNORECASE)
_BENIGN_DETAIL_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"^-\s+exit\s+code:\s*1$", re.IGNORECASE),
    re.compile(r"^-\s+files\s+were\s+modified\s+by\s+this\s+hook$", re.IGNORECASE),
    re.compile(r"^(?:reformatted|fixing)\s+\S+$", re.IGNORECASE),
    re.compile(r"^fixed\s+\d+\s+files?$", re.IGNORECASE),
    re.compile(
        r"^\d+\s+files?\s+(?:reformatted|left\s+unchanged|fixed)"
        r"(?:,\s*\d+\s+files?\s+left\s+unchanged)?\.?$",
        re.IGNORECASE,
    ),
    re.compile(r"^all\s+done!(?:\s*✨\s*🍰\s*✨)?$", re.IGNORECASE),
)


def is_plans_path(path: str) -> bool:
    return Path(path).parts[:1] == (pship.PLANS_DIR,)


def git_run(
    args: list[str], cwd: str | Path, *,
    env: dict[str, str] | None = None, strip: bool = True, check: bool = False,
) -> tuple[int, str, str]:
    """Run git in text mode with optional env override (e.g. `GIT_INDEX_FILE`)."""
    try:
        proc = subprocess.run(
            ["git", *args], cwd=str(cwd), env=env,
            capture_output=True, text=True, timeout=pship.GIT_TIMEOUT, check=False,
        )
    except FileNotFoundError:
        rc, out, err = 127, "", "git: command not found"
    else:
        out = proc.stdout.strip() if strip else proc.stdout
        err = proc.stderr.strip() if strip else proc.stderr
        rc = proc.returncode
    if check and rc != 0:
        raise wt.WorktreeError(f"git {' '.join(args[:3])} failed in {cwd} (rc={rc}): {(err or out).strip()}")
    return rc, out, err


def git_run_bytes(
    args: list[str], cwd: str | Path, *,
    env: dict[str, str] | None = None, check: bool = False,
) -> tuple[int, bytes, bytes]:
    """Run git in raw bytes mode so binary/CRLF/non-UTF-8 diffs never corrupt."""
    try:
        proc = subprocess.run(
            ["git", *args], cwd=str(cwd), env=env,
            capture_output=True, text=False, timeout=pship.GIT_TIMEOUT, check=False,
        )
    except FileNotFoundError:
        rc, out, err = 127, b"", b"git: command not found"
    else:
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
    if check and rc != 0:
        msg = (err or out).decode("utf-8", errors="replace").strip()
        raise wt.WorktreeError(f"git {' '.join(args[:3])} failed in {cwd} (rc={rc}): {msg}")
    return rc, out, err


def staged_paths(tree: str | Path, *, env: dict[str, str] | None = None) -> tuple[bool, list[str], str]:
    """Return all staged paths with `--no-renames` so both sides of a rename are listed."""
    rc, out, err = git_run(["diff", "--cached", "--name-only", "--no-renames", "-z"], tree, env=env, strip=False)
    return (True, [p for p in out.split("\0") if p], "") if rc == 0 else (False, [], (err or out).strip())


def unstaged_modified_paths(tree: str | Path, *, env: dict[str, str] | None = None) -> tuple[bool, set[str], str]:
    """Return paths with unstaged working-tree modifications relative to the index."""
    rc, out, err = git_run(["diff", "--name-only", "--no-renames", "-z"], tree, env=env, strip=False)
    return (True, {p for p in out.split("\0") if p}, "") if rc == 0 else (False, set(), (err or out).strip())


def staged_deleted_paths(tree: str | Path, *, env: dict[str, str] | None = None) -> set[str]:
    rc, out, _ = git_run(
        ["diff", "--cached", "--diff-filter=D", "--name-only", "--no-renames", "-z"],
        tree, env=env, strip=False,
    )
    return {p for p in out.split("\0") if p} if rc == 0 else set()


def unmerged_paths(tree: str | Path) -> list[str]:
    """Return sorted unique paths with unmerged conflict entries in the index."""
    rc, out, err = git_run(["ls-files", "-u", "-z"], tree, strip=False)
    if rc != 0:
        raise wt.WorktreeError(f"git ls-files -u failed in {tree}: {(err or out).strip()}")
    paths = {entry.split("\t", 1)[1] for entry in out.split("\0") if "\t" in entry}
    return sorted(paths)


def is_merge_in_progress(tree: str | Path) -> bool:
    """Return True when git has an active MERGE_HEAD in this worktree."""
    rc, rel, _ = git_run(["rev-parse", "--git-path", "MERGE_HEAD"], tree)
    if rc != 0 or not rel:
        return False
    merge_head = Path(rel) if Path(rel).is_absolute() else (Path(tree) / rel)
    return merge_head.is_file()


def restage_paths(
    tree: str | Path, paths: list[str], *, env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Literal-pathspec re-stage that preserves staged deletions and handles ignored tracked files."""
    if not paths:
        return 0, "", ""
    tree_path = Path(tree)
    already_deleted = staged_deleted_paths(tree_path, env=env)
    to_add = [p for p in paths if p not in already_deleted]
    if not to_add:
        return 0, "", ""
    return git_run(["--literal-pathspecs", "add", "-u", "--", *to_add], tree_path, env=env)


def parse_porcelain_z(tree: str | Path) -> tuple[list[str], list[str], list[str], list[str]]:
    """Return `(tracked_dirty, untracked, all_checked_paths, plans_tracked_dirty)` with `--no-renames`."""
    rc, out, err = git_run(
        ["status", "--porcelain=v1", "--untracked-files=all", "--no-renames", "-z"],
        tree, strip=False,
    )
    if rc != 0:
        raise wt.WorktreeError(f"git status failed in {tree}: {(err or out).strip()}")
    entries = [e for e in out.split("\0") if e]
    tracked: list[str] = []
    untracked: list[str] = []
    all_checked: list[str] = []
    plans_tracked: list[str] = []
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if len(entry) < 4:
            continue
        xy, path = entry[:2], entry[3:]
        src_path = entries[idx] if ("R" in xy or "C" in xy) and idx < len(entries) else None
        idx += 1 if src_path is not None else 0
        for candidate in (path, src_path):
            if not candidate:
                continue
            if is_plans_path(candidate):
                if xy != "??":
                    plans_tracked.append(candidate)
                continue
            all_checked.append(candidate)
            (untracked if xy == "??" else tracked).append(candidate)
    return sorted(set(tracked)), sorted(set(untracked)), sorted(set(all_checked)), sorted(set(plans_tracked))


def restore_tracked_paths(
    tree: Path, tracked: list[str], plans_tracked: list[str], *, preserve_others: bool = False,
) -> None:
    """Restore tracked dirty paths (preserving dirty tracked `_plans/` or other dirty files when requested)."""
    if not tracked:
        return
    if not plans_tracked and not preserve_others:
        git_run(["reset", "--hard", "HEAD"], tree, check=True)
        return
    in_head = [p for p in tracked if git_run(["cat-file", "-e", f"HEAD:{p}"], tree)[0] == 0]
    new_only = [p for p in tracked if p not in in_head]
    git_run(["--literal-pathspecs", "reset", "-q", "HEAD", "--", *tracked], tree, check=True)
    if in_head:
        git_run(["--literal-pathspecs", "checkout", "HEAD", "--", *in_head], tree, check=True)
    for rel in new_only:
        with contextlib.suppress(FileNotFoundError):
            sj.resolve_inside(tree, rel).unlink()


def git_common_dir(tree: str | Path) -> Path:
    """Return the repo's absolute common git dir so quarantine survives linked-worktree removal."""
    rc, out, _ = git_run(["rev-parse", "--path-format=absolute", "--git-common-dir"], tree)
    if rc == 0 and out.strip():
        return Path(out.strip())
    _, out2, _ = git_run(["rev-parse", "--git-common-dir"], tree, check=True)
    p = Path(out2.strip())
    return p if p.is_absolute() else (Path(tree) / p).resolve()


def resolve_common_git_dir(git_dir: str | Path) -> Path:
    """If `git_dir` is a linked worktree's gitdir (has a `commondir` file), resolve to the common git dir."""
    gd = Path(git_dir)
    commondir = gd / "commondir"
    if commondir.is_file():
        rel = commondir.read_text(encoding="utf-8").strip()
        if rel:
            p = Path(rel)
            return p if p.is_absolute() else (gd / p).resolve()
    return gd


def filter_porcelain_paths(
    tracked: list[str], untracked: list[str], all_checked: list[str], only_paths: set[str] | None,
) -> tuple[list[str], list[str], list[str]]:
    if only_paths is None:
        return tracked, untracked, all_checked
    ft = [p for p in tracked if p in only_paths]
    fu = [p for p in untracked if p in only_paths]
    return ft, fu, sorted(set(ft) | set(fu))


def export_quarantine_diffs(tree: Path, tracked: list[str], *, scoped: bool = False) -> tuple[bytes, bytes]:
    """Return `(staged_bytes, unstaged_bytes)` for all non-`_plans/` paths or strictly `tracked` when scoped."""
    if scoped and not tracked:
        return b"", b""
    diff_flags = ["--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", "--binary"]
    prefix = ["--literal-pathspecs"] if scoped else []
    tail = ["--", *tracked] if scoped else ["--", ".", pship.EXCLUDE_PLANS]
    _, staged, _ = git_run_bytes([*prefix, "diff", "--cached", *diff_flags, *tail], tree, check=True)
    _, unstaged, _ = git_run_bytes([*prefix, "diff", *diff_flags, *tail], tree, check=True)
    return staged, unstaged


def snapshot_dirty_hashes(tree: str | Path) -> dict[str, str | None]:
    """Return `{rel_path: sha256_or_None}` for all current non-`_plans/` dirty/untracked paths."""
    tree_path = Path(tree)
    _, _, all_checked, _ = parse_porcelain_z(tree_path)
    out: dict[str, str | None] = {}
    for rel in all_checked:
        target = sj.resolve_inside(tree_path, rel)
        try:
            out[rel] = hashlib.sha256(target.read_bytes()).hexdigest() if (not target.is_symlink() and target.is_file()) else None
        except OSError:
            out[rel] = None
    return out


def pre_triage_end_paths(plan_dir: Path, session_id: str) -> set[str] | None:
    """Return the dirty-path set recorded when `session_id` applied BLOCKED, or None if unavailable."""
    ppath = sj.resolve_inside(plan_dir / "_verify_state", f"{session_id}.pre_triage.json")
    if not ppath.is_file():
        return None
    pdata = sj.load_dict(ppath.read_bytes())
    if not isinstance(pdata, dict) or pdata.get("collection_error") or not isinstance(pdata.get("paths"), list):
        return None
    return {str(p) for p in pdata["paths"] if isinstance(p, str)}


def compute_blocked_delta(
    tree: str | Path, baseline: dict[str, str | None] | None, end_paths: set[str] | None,
) -> tuple[set[str] | None, str | None]:
    """Return `(only_paths, error_reason)` isolating a blocked session's edits from pre-existing/owner files."""
    cur = snapshot_dirty_hashes(tree)
    if not cur:
        return set(), None
    if baseline is None and end_paths is None:
        return None, None
    base = baseline or {}
    modified_preexisting: list[str] = []
    delta: set[str] = set()
    for rel, cur_hash in cur.items():
        if rel in base:
            if cur_hash != base[rel]:
                modified_preexisting.append(rel)
            continue
        if end_paths is not None and rel not in end_paths:
            continue
        delta.add(rel)
    if modified_preexisting:
        return None, f"pre-existing dirty path(s) modified during blocked session: {sorted(modified_preexisting)}"
    return delta, None


def quarantine_scoped_blocked_session(
    pdir: Path, bsid: str, tree: Path, baseline: dict[str, str | None] | None, quarantine_fn: Any,
) -> tuple[bool, str]:
    """Quarantine only `bsid`'s dirty delta relative to `baseline`; preserve pre-existing/owner edits."""
    only_paths, err = compute_blocked_delta(tree, baseline, pre_triage_end_paths(pdir, bsid))
    if err is not None:
        return False, err
    if only_paths is not None and not only_paths:
        return True, ""
    res = quarantine_fn(pdir, bsid, tree, only_paths=only_paths)
    if res.get("status") not in ("clean", "quarantined"):
        return False, str(res.get("reason") or res.get("status") or "unknown")
    tracked, untracked, _, _ = parse_porcelain_z(tree)
    rem_t, rem_u, _ = filter_porcelain_paths(tracked, untracked, [], only_paths)
    if rem_t or rem_u:
        return False, f"working tree not clean after quarantine (tracked={rem_t}, untracked={rem_u})"
    return True, ""


@contextlib.contextmanager
def temp_index_without_excluded(tree: Path, excluded: list[str]) -> Generator[dict[str, str], None, None]:
    """Copy the real git index into a temp file and unstage `excluded` paths from the copy."""
    if excluded and is_merge_in_progress(tree):
        raise wt.WorktreeError(
            "refused: merge in progress with staged _plans/ paths; cannot exclude _plans/ from a merge commit"
        )
    _, rel_idx, _ = git_run(["rev-parse", "--git-path", "index"], tree, check=True)
    real_idx = Path(rel_idx) if Path(rel_idx).is_absolute() else (tree / rel_idx)
    with tempfile.TemporaryDirectory(prefix="auto-hygiene-idx-") as td:
        tmp_idx = Path(td) / "index"
        if real_idx.is_file():
            shutil.copy2(real_idx, tmp_idx)
        env = {**os.environ, "GIT_INDEX_FILE": str(tmp_idx)}
        has_head = git_run(["rev-parse", "--verify", "-q", "HEAD"], tree)[0] == 0
        if excluded:
            if has_head:
                git_run(["--literal-pathspecs", "reset", "-q", "HEAD", "--", *excluded], tree, env=env, check=True)
            else:
                git_run(
                    ["--literal-pathspecs", "rm", "--cached", "-q", "--ignore-unmatch", "--", *excluded],
                    tree, env=env, check=True,
                )
        yield env


def sync_real_index_after_temp_commit(tree: Path, committed_paths: list[str]) -> None:
    """Sync committed paths in the real index to new HEAD while keeping excluded paths staged."""
    if committed_paths:
        git_run(["--literal-pathspecs", "reset", "-q", "HEAD", "--", *committed_paths], tree, check=True)


def verify_quarantine_patches(
    tree: Path, staged_path: Path | None, unstaged_path: Path | None, tracked: list[str],
) -> tuple[bool, str]:
    """Verify non-empty quarantine patches apply cleanly before resetting the tree."""
    if tracked and staged_path is None and unstaged_path is None:
        return False, "tracked changes produced no patch data"
    if staged_path is not None:
        rc, out, err = git_run(["apply", "--check", "--cached", "--reverse", str(staged_path)], tree)
        if rc != 0:
            return False, f"staged.patch failed git apply --check: {(err or out).strip()}"
    if unstaged_path is not None:
        rc, out, err = git_run(["apply", "--check", "--reverse", str(unstaged_path)], tree)
        if rc != 0:
            return False, f"unstaged.patch failed git apply --check: {(err or out).strip()}"
    return True, ""


def _match_formatter_line(line: str) -> str | None:
    for name, pattern in _ALLOWLIST_FORMATTERS:
        if pattern.match(line):
            return name
    return None


def match_autofix_formatter(combined_output: str) -> str | None:
    """Strict allowlist-only parser: retry ONLY if every failing line is an allowlisted formatter."""
    matched: list[str] = []
    for raw_line in combined_output.splitlines():
        line = raw_line.strip()
        if not line or _PASSED_OR_SKIPPED_RE.search(line):
            continue
        hook_m = _HOOK_ID_RE.match(line)
        if hook_m:
            hid = hook_m.group(1).lower()
            if hid not in _ALLOWLIST_HOOK_IDS:
                return None
            matched.append(hid)
            continue
        if _DISQUALIFY_RE.search(line):
            return None
        fmt = _match_formatter_line(line)
        if fmt is not None:
            matched.append(fmt)
            continue
        if any(pat.match(line) for pat in _BENIGN_DETAIL_RES):
            continue
        return None
    return matched[0] if matched else None
