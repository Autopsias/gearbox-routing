#!/usr/bin/env python3
"""review_io.py — fail-closed file I/O and discovery-cwd safety helpers.

Stdlib-only. Enforces exact filename allowlists, forbidden-directory checks,
pre-open regular-file verification, O_NOFOLLOW | O_NONBLOCK, fstat dev/ino
matching, bounded reads, and discovery execution strictly outside target
checkouts and git worktrees.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Mapping

ROUTING_ALLOWED_NAMES: frozenset[str] = frozenset({
    "model-routing.yaml",
    "model-routing.yml",
})
GLM_ALLOWED_NAMES: frozenset[str] = frozenset({"glm-models.json"})

_FORBIDDEN_DIR_NAMES: frozenset[str] = frozenset({
    ".aws",
    ".ssh",
    ".gnupg",
    ".kube",
    "keychains",
})
_FORBIDDEN_FILE_NAMES: frozenset[str] = frozenset({
    "settings.json",
    "settings.local.json",
    "credentials",
    "credentials.json",
})
_SAFE_SCALAR_ENV_KEYS: frozenset[str] = frozenset({
    "USER",
    "LOGNAME",
    "TERM",
    "LANG",
    "NO_COLOR",
    "CLICOLOR",
})
_SAFE_SCALAR_ENV_PREFIXES: tuple[str, ...] = ("LC_",)
_SAFE_SINGLE_PATH_ENV_KEYS: frozenset[str] = frozenset({
    "HOME",
    "SHELL",
    "TMPDIR",
    "TMP",
    "TEMP",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "SYSTEMROOT",
    "COMSPEC",
    "APPDATA",
    "LOCALAPPDATA",
})
_SAFE_SINGLE_PATH_ENV_PREFIXES: tuple[str, ...] = ("XDG_",)
_SAFE_PATH_LIST_ENV_KEYS: frozenset[str] = frozenset({
    "PATH",
    "XDG_DATA_DIRS",
    "XDG_CONFIG_DIRS",
})


def is_forbidden_filename(name: str) -> bool:
    low = name.lower()
    return low in _FORBIDDEN_FILE_NAMES or low.startswith(".env")


def _has_forbidden_dir(path: Path) -> bool:
    return any(part.lower() in _FORBIDDEN_DIR_NAMES for part in path.parts[:-1])


def _check_resolved_allowed(path: Path, allowed_names: frozenset[str]) -> bool:
    try:
        resolved = path.resolve(strict=True)
        parent_res = path.parent.resolve(strict=True)
    except OSError:
        return False
    return (
        resolved.name in allowed_names
        and not is_forbidden_filename(resolved.name)
        and resolved.parent == parent_res
        and not _has_forbidden_dir(resolved)
    )


def _lstat_regular_allowed(
    path: Path, allowed_names: frozenset[str], max_bytes: int
) -> tuple[os.stat_result | None, str | None]:
    if (
        path.name not in allowed_names
        or is_forbidden_filename(path.name)
        or _has_forbidden_dir(path)
    ):
        return None, "disallowed_path"
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        return None, "not_found"
    except OSError:
        return None, "stat_failed"
    if stat.S_ISLNK(lst.st_mode):
        return None, "symlink_rejected"
    if not stat.S_ISREG(lst.st_mode):
        return None, "not_regular_file"
    if lst.st_size > max_bytes:
        return None, "file_too_large"
    if not _check_resolved_allowed(path, allowed_names):
        return None, "disallowed_path"
    return lst, None


def validate_safe_file_path(
    path: Path, allowed_names: frozenset[str], *, max_bytes: int = 2_097_152
) -> bool:
    """Return True only when path is a regular non-symlink allowlisted file."""
    lst, err = _lstat_regular_allowed(path, allowed_names, max_bytes)
    return lst is not None and err is None


def read_safe_regular_file(
    path: Path, allowed_names: frozenset[str], *, max_bytes: int = 2_097_152
) -> tuple[str | None, str | None]:
    """Read a regular non-symlink allowlisted UTF-8 file without blocking.

    Returns (text, None) on success or (None, controlled_error_code) on failure.
    Never calls os.open on symlinks, FIFOs, sockets, directories, or disallowed names.
    """
    lst, err = _lstat_regular_allowed(path, allowed_names, max_bytes)
    if lst is None:
        return None, err

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        return None, "open_failed"
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (
            lst.st_dev,
            lst.st_ino,
        ):
            return None, "not_regular_file"
        if fst.st_size > max_bytes:
            return None, "file_too_large"
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
    except OSError:
        return None, "read_failed"
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > max_bytes:
        return None, "file_too_large"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "invalid_utf8"


def _git_root_for(directory: str) -> str | None:
    cur = directory
    while True:
        if os.path.lexists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _is_inside(candidate: str, root: str) -> bool:
    if root == os.path.sep:
        return True
    return candidate == root or candidate.startswith(root + os.sep)


def _add_forbidden(roots: list[str], path_str: str, *, allow_fs_root: bool) -> None:
    real = os.path.realpath(path_str)
    if not allow_fs_root and real == os.path.sep:
        return
    if real not in roots:
        roots.append(real)
    git_root = _git_root_for(real)
    if git_root and git_root not in roots and (allow_fs_root or git_root != os.path.sep):
        roots.append(git_root)


def safe_discovery_cwd(target_root: Path | str | None = None) -> str | None:
    """Return a canonical directory outside target_root, cwd, and any git checkout.

    Returns None if no candidate satisfies containment (callers must refuse to
    run discovery rather than execute inside the target checkout).
    """
    forbidden: list[str] = []
    if target_root is not None:
        _add_forbidden(forbidden, str(target_root), allow_fs_root=True)
    try:
        _add_forbidden(forbidden, os.getcwd(), allow_fs_root=False)
    except OSError:
        pass

    candidates: list[str] = []
    try:
        candidates.append(tempfile.gettempdir())
    except (FileNotFoundError, PermissionError, OSError):
        pass
    candidates.extend(("/tmp", "/var/tmp", os.path.sep))

    seen: set[str] = set()
    for cand in candidates:
        real = os.path.realpath(cand)
        if real in seen:
            continue
        seen.add(real)
        if not os.path.isdir(real):
            continue
        if any(_is_inside(real, root) for root in forbidden):
            continue
        if _git_root_for(real) is not None:
            continue
        return real
    return None


def _is_safe_env_path(value: str, forbidden: list[str]) -> bool:
    if not value or not os.path.isabs(value):
        return False
    real = os.path.realpath(value)
    if any(_is_inside(real, root) for root in forbidden):
        return False
    return _git_root_for(real) is None


def _is_safe_scalar_env(value: str) -> bool:
    if os.sep in value:
        return False
    return os.altsep is None or os.altsep not in value


def _sanitize_path_list(value: str, forbidden: list[str]) -> str | None:
    safe_parts = [
        part for part in value.split(os.pathsep)
        if part and _is_safe_env_path(part, forbidden)
    ]
    return os.pathsep.join(safe_parts) if safe_parts else None


def safe_child_env(cwd: str, target_root: Path | str | None = None) -> dict[str, str]:
    """Build a minimal allowlisted child environment that never leaks repo paths or secrets."""
    forbidden: list[str] = []
    if target_root is not None:
        _add_forbidden(forbidden, str(target_root), allow_fs_root=True)
    try:
        _add_forbidden(forbidden, os.getcwd(), allow_fs_root=False)
    except OSError:
        pass
    env: dict[str, str] = {}
    for key, val in os.environ.items():
        if key in _SAFE_PATH_LIST_ENV_KEYS:
            if (safe_list := _sanitize_path_list(val, forbidden)) is not None:
                env[key] = safe_list
        elif key in _SAFE_SINGLE_PATH_ENV_KEYS or key.startswith(_SAFE_SINGLE_PATH_ENV_PREFIXES):
            if _is_safe_env_path(val, forbidden):
                env[key] = val
        elif key in _SAFE_SCALAR_ENV_KEYS or key.startswith(_SAFE_SCALAR_ENV_PREFIXES):
            if _is_safe_scalar_env(val):
                env[key] = val
    if _is_safe_env_path(cwd, forbidden):
        env["PWD"] = cwd
    return env


def validate_private_output_path(
    output_path: Path | str, target_root: Path | str, *, label: str = "output"
) -> tuple[Path, Path]:
    """Validate output_path resolves outside target_root and its git root, returning (parent, target)."""
    out = Path(output_path).expanduser()
    real_target = os.path.realpath(str(target_root))
    target_git = _git_root_for(real_target)
    real_parent = os.path.realpath(str(out.parent))
    real_out = os.path.join(real_parent, out.name)
    real_resolved_out = os.path.realpath(str(out))
    for candidate in (real_out, real_resolved_out):
        if _is_inside(candidate, real_target):
            raise ValueError(f"{label}_inside_target_checkout_refused: {out}")
        if target_git and target_git != os.path.sep and _is_inside(candidate, target_git):
            raise ValueError(f"{label}_inside_target_git_root_refused: {out}")
    resolved_out = Path(real_out)
    if resolved_out.is_symlink():
        raise ValueError(f"{label}_symlink_target_refused: {out}")
    return Path(real_parent), resolved_out


def write_private_json(
    payload: Mapping[str, Any],
    output_path: Path | str,
    target_root: Path | str,
    *,
    prefix: str = ".rr-private-",
    label: str = "output",
) -> Path:
    """Atomically write JSON with 0o600 permissions strictly outside the target repo checkout."""
    resolved_parent, resolved_out = validate_private_output_path(output_path, target_root, label=label)
    resolved_parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(resolved_parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        os.replace(tmp_name, str(resolved_out))  # single-writer: private artifact # path-contained: verified outside target_root via realpath
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return resolved_out
