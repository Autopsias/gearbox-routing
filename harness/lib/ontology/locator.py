"""Shared 3-tier per-checkout domain-contract locator (stdlib-only)."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import subprocess
import tempfile
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

_CONTRACT_FILENAME = "domain-contract.json"
_CACHE_ENV_VAR = "ONTOLOGY_CONTRACT_CACHE_DIR"
_DEFAULT_CACHE_REL = Path(".cache") / "ontology-contracts"
_GIT_LOCATION_ENV = frozenset({
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
})


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}


def _is_inside_dir(target: Path, base: Path) -> bool:
    if target == base or target.is_relative_to(base):
        return True
    if not base.exists():
        return False
    for anc in (target, *target.parents):
        try:
            if anc.exists() and os.path.samefile(anc, base):
                return True
        except OSError:
            continue
    return False


@dataclass(frozen=True)
class ContractLocation:
    """Resolved domain-contract location and tier source."""

    path: Path
    source: str  # "repo_root" | "repo_claude" | "cache"


def _probe_dir(path: Path | str) -> Path:
    raw = Path(path).expanduser()
    if raw.exists() and not raw.is_dir():
        return raw.parent
    return raw


def _git_rev_parse(probe: Path, flag: str) -> Path | None:
    if not probe.exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(probe), "-c", "core.fsmonitor=false", "rev-parse", "--path-format=absolute", flag],
            capture_output=True,
            text=True,
            check=False,
            env=_clean_git_env(),
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout.strip()
    return Path(os.path.realpath(out)) if out else None


def checkout_root(path: Path | str) -> Path:
    """Resolve the active git checkout root (canonical realpath), falling back to resolved path."""
    probe = _probe_dir(path)
    top = _git_rev_parse(probe, "--show-toplevel")
    return top if top is not None else Path(os.path.realpath(probe))


def repo_cache_key(path: Path | str) -> str:
    """Return a SHA-256 hex key isolating each checkout (common git dir + NUL + active checkout)."""
    probe = _probe_dir(path)
    active = checkout_root(probe)
    common = _git_rev_parse(probe, "--git-common-dir") or active
    return hashlib.sha256(f"{common}\0{active}".encode()).hexdigest()


def _resolve_cache_root(checkout: Path, cache_root: Path | None) -> Path:
    if cache_root is not None:
        raw = Path(cache_root).expanduser()
    elif env_val := os.environ.get(_CACHE_ENV_VAR, "").strip():
        raw = Path(env_val).expanduser()
    else:
        raw = Path.home() / _DEFAULT_CACHE_REL
    if raw.is_symlink():
        raise ValueError(f"cache_root must not be a symlink: {raw}")
    resolved = Path(os.path.realpath(raw))
    if _is_inside_dir(resolved, checkout):
        raise ValueError(f"cache_root {resolved} must not resolve inside checkout_root {checkout}")
    return resolved


def cache_contract_path(path: Path | str, cache_root: Path | None = None) -> Path:
    """Return the per-checkout cache contract path, rejecting symlinks and in-checkout cache roots."""
    checkout = checkout_root(path)
    resolved_root = _resolve_cache_root(checkout, cache_root)
    candidate = resolved_root / f"{repo_cache_key(path)[:16]}.json"
    if candidate.is_symlink():
        raise ValueError(f"cache contract path must not be a symlink: {candidate}")
    resolved_cand = Path(os.path.realpath(candidate))
    if not _is_inside_dir(resolved_cand, resolved_root):
        raise ValueError(f"cache contract path escapes cache_root: {candidate}")
    return candidate


def _is_contained_repo_contract(candidate: Path, checkout: Path) -> bool:
    if not candidate.exists():
        return False
    resolved = Path(os.path.realpath(candidate))
    return _is_inside_dir(resolved, checkout) and resolved.is_file()


def locate_contract(
    path: Path | str,
    *,
    allow_cache: bool = True,
    cache_root: Path | None = None,
) -> ContractLocation | None:
    """Locate a checkout's contract: repo_root > repo_claude > cache (when allow_cache=True)."""
    checkout = checkout_root(path)
    for candidate, source in (
        (checkout / _CONTRACT_FILENAME, "repo_root"),
        (checkout / ".claude" / _CONTRACT_FILENAME, "repo_claude"),
    ):
        if _is_contained_repo_contract(candidate, checkout):
            return ContractLocation(path=candidate, source=source)
    if not allow_cache:
        return None
    resolved_root = _resolve_cache_root(checkout, cache_root)
    candidate = resolved_root / f"{repo_cache_key(path)[:16]}.json"
    if candidate.is_symlink() or not candidate.is_file():
        return None
    if not _is_inside_dir(Path(os.path.realpath(candidate)), resolved_root):
        return None
    return ContractLocation(path=candidate, source="cache")


def validate_external_io_path(path: Path | str, repo_root: Path | None = None) -> Path:
    """Reject symlinked target paths and escaping repo-internal symlinks; allow ordinary external paths."""
    raw = Path(path).expanduser()
    full = raw if raw.is_absolute() else Path.cwd() / raw
    root_real = Path(os.path.realpath(repo_root)) if repo_root is not None else None
    cur = Path(full.anchor)
    parts = full.parts[1:]
    for part in parts[:-1]:
        nxt = cur / part
        if root_real is not None and _is_inside_dir(cur, root_real) and nxt.is_symlink():
            if not _is_inside_dir(Path(os.path.realpath(nxt)), root_real):
                raise ValueError(f"Refusing symlink escaping repo_root: {nxt}")
        cur = Path(os.path.realpath(nxt))
    final = cur / parts[-1] if parts else cur
    if final.is_symlink():
        raise ValueError(f"Refusing symlink path: {raw}")
    return final


class ContractConflictError(RuntimeError):
    """Raised when compare-and-swap hash check fails or an existing output would be clobbered."""


@contextlib.contextmanager
def contract_file_lock(out_path: Path) -> Generator[None]:
    """Acquire an exclusive flock on the target's parent directory file descriptor."""
    parent_dir = out_path.parent
    parent_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(parent_dir), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _read_nofollow_bytes(path: Path) -> bytes | None:
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def _atomic_write_text(out_path: Path, text: str) -> None:
    if out_path.is_symlink():
        raise ValueError(f"Refusing symlink output path: {out_path}")
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=f".{out_path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, out_path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
