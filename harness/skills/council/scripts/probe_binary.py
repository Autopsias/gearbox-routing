#!/usr/bin/env python3
"""Production provider binary attestation for /council Stage 2 host probes.

Standard-library only. Resolves a guest binary from PATH without trusting
ambient PATH classification: rejects relative PATH entries, world-writable
paths, temporary/project locations, scripts/test doubles, unsigned or
wrong-vendor binaries (on macOS via /usr/bin/codesign), and mismatched
--version outputs. Returns a pinned canonical native executable path.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import platform
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from proc_runner import private_temp_dir  # noqa: E402

DEFAULT_GUEST_BINARIES: dict[str, str] = {
    "claude": "claude",
    "codex": "codex",
    "gemini": "agy",
}
_DARWIN_TEAM_IDS: dict[str, str] = {
    "claude": "Q6L2SF6YDW",
    "codex": "2DC432GLL2",
    "gemini": "EQHXZ8M8AV",
}
_VERSION_PATTERNS: dict[str, re.Pattern[str]] = {
    "claude": re.compile(r"^\d+\.\d+\.\d+\b.*\(Claude Code\)"),
    "codex": re.compile(r"^codex-cli\s+\d+\.\d+\.\d+"),
    "gemini": re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?$"),
}
_NATIVE_MAGICS: tuple[bytes, ...] = (
    b"\xcf\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xce",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
    b"\x7fELF",
)
_CODEX_PLATFORM_MAP: dict[tuple[str, str], tuple[str, str]] = {
    ("darwin", "arm64"): ("codex-darwin-arm64", "aarch64-apple-darwin"),
    ("darwin", "x86_64"): ("codex-darwin-x64", "x86_64-apple-darwin"),
    ("linux", "x86_64"): ("codex-linux-x64", "x86_64-unknown-linux-musl"),
    ("linux", "aarch64"): ("codex-linux-arm64", "aarch64-unknown-linux-musl"),
    ("linux", "arm64"): ("codex-linux-arm64", "aarch64-unknown-linux-musl"),
}


@dataclass(frozen=True)
class AttestedBinary:
    """Verified production native provider binary pinned before dispatch."""

    guest: str
    exec_path: Path
    sha256: str
    version: str
    team_id: str | None

    def redacted_summary(self) -> str:
        team_part = f", team={self.team_id}" if self.team_id else ""
        return f"attested native `{self.exec_path.name}` (version={self.version}{team_part}, sha256={self.sha256[:16]})"


def _forbidden_binary_roots(repo_root: Path) -> tuple[Path, ...]:
    raw_roots: list[str] = [
        str(repo_root),
        "/tmp",
        "/private/tmp",
        "/var/tmp",
        "/private/var/tmp",
        "/var/folders",
        "/private/var/folders",
    ]
    for env_key in ("TMPDIR", "TEMP", "TMP"):
        val = os.environ.get(env_key, "").strip()
        if val:
            raw_roots.append(val)
    cached = tempfile.tempdir
    if isinstance(cached, (str, bytes, os.PathLike)):
        val = os.fsdecode(cached).strip()
        if val:
            raw_roots.append(val)
    with contextlib.suppress(AttributeError, ValueError, OSError):
        darwin_tmp = os.confstr("CS_DARWIN_USER_TEMP_DIR")
        if isinstance(darwin_tmp, str) and darwin_tmp.strip():
            raw_roots.append(darwin_tmp.strip())
    roots: list[Path] = []
    seen: set[Path] = set()
    for raw in raw_roots:
        for resolved in (Path(os.path.abspath(raw)), Path(os.path.realpath(raw))):
            if resolved not in seen:
                seen.add(resolved)
                roots.append(resolved)
    return tuple(roots)


def _is_under_any(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


def _find_first_on_path(bin_name: str, path_env: str) -> Path:
    if not path_env:
        raise RuntimeError(f"production binary {bin_name!r} cannot be resolved from empty PATH")
    for raw_entry in path_env.split(os.pathsep):
        entry_dir = Path(raw_entry) if raw_entry else Path(".")
        cand = entry_dir / bin_name
        if cand.exists() and not cand.is_dir() and os.access(cand, os.X_OK):
            if not raw_entry or not os.path.isabs(raw_entry):
                raise RuntimeError(f"production binary {bin_name!r} resolved from relative PATH entry {raw_entry!r}")
            return cand
    raise RuntimeError(f"production binary {bin_name!r} not found on PATH")


def _assert_safe_binary_location(path: Path, forbidden: tuple[Path, ...], label: str) -> Path:
    if not path.is_absolute():
        raise RuntimeError(f"{label} must be an absolute path")
    abs_path = Path(os.path.abspath(str(path)))
    real_parent = Path(os.path.realpath(str(abs_path.parent)))
    if _is_under_any(abs_path, forbidden) or _is_under_any(real_parent, forbidden):
        raise RuntimeError(f"{label} resides inside a forbidden temporary or project root")
    try:
        parent_st = os.stat(real_parent)
    except OSError as exc:
        raise RuntimeError(f"{label} parent directory is unreadable: {exc}") from exc
    if (parent_st.st_mode & 0o002) != 0:
        raise RuntimeError(f"{label} parent directory is world-writable")
    real_path = Path(os.path.realpath(str(abs_path)))
    if _is_under_any(real_path, forbidden) or _is_under_any(real_path.parent, forbidden):
        raise RuntimeError(f"{label} resolves inside a forbidden temporary or project root")
    try:
        st = os.stat(real_path)
        real_parent_st = os.stat(real_path.parent)
    except OSError as exc:
        raise RuntimeError(f"{label} is unreadable: {exc}") from exc
    if not stat.S_ISREG(st.st_mode) or not os.access(real_path, os.X_OK):
        raise RuntimeError(f"{label} is not an executable regular file")
    if (st.st_mode & 0o002) != 0 or (real_parent_st.st_mode & 0o002) != 0:
        raise RuntimeError(f"{label} or its directory is world-writable")
    return real_path


def _has_native_magic(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(4)
    except OSError:
        return False
    return head in _NATIVE_MAGICS


def _resolve_codex_npm_native(real_launcher: Path) -> Path:
    pkg_root = real_launcher.parent.parent
    is_npm_codex = (
        real_launcher.name == "codex.js"
        and real_launcher.parent.name == "bin"
        and pkg_root.name == "codex"
        and pkg_root.parent.name == "@openai"
    )
    if not is_npm_codex:
        raise RuntimeError("codex on PATH is a script outside @openai/codex/bin/codex.js")
    target = _CODEX_PLATFORM_MAP.get((sys.platform, platform.machine().lower()))
    if target is None:
        raise RuntimeError(f"unsupported platform for codex native attestation: {sys.platform}/{platform.machine()}")
    plat_pkg, triple = target
    candidates = (
        pkg_root / "node_modules" / "@openai" / plat_pkg / "vendor" / triple / "bin" / "codex",
        pkg_root / "node_modules" / "@openai" / plat_pkg / "vendor" / triple / "codex" / "codex",
        pkg_root.parent / plat_pkg / "vendor" / triple / "bin" / "codex",
        pkg_root.parent / plat_pkg / "vendor" / triple / "codex" / "codex",
    )
    for cand in candidates:
        if cand.exists() and not cand.is_dir():
            return cand
    raise RuntimeError("could not locate native codex vendor binary alongside @openai/codex")


def _verify_darwin_codesign(guest: str, native_path: Path) -> str:
    expected_team = _DARWIN_TEAM_IDS[guest]
    verify_proc = subprocess.run(
        ["/usr/bin/codesign", "--verify", "--strict", "--", str(native_path)],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if verify_proc.returncode != 0:
        raise RuntimeError(
            f"codesign --verify failed for {guest!r}: {(verify_proc.stderr or verify_proc.stdout).strip()[:160]}"
        )
    info_proc = subprocess.run(
        ["/usr/bin/codesign", "-dv", "--", str(native_path)],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if info_proc.returncode != 0:
        raise RuntimeError(f"codesign -dv failed for {guest!r}")
    combined = f"{info_proc.stderr}\n{info_proc.stdout}"
    team_id = ""
    for line in combined.splitlines():
        if line.startswith("TeamIdentifier="):
            team_id = line.split("=", 1)[1].strip()
            break
    if not team_id or team_id == "not set" or team_id != expected_team:
        raise RuntimeError(
            f"codesign TeamIdentifier mismatch for {guest!r}: expected {expected_team!r}, got {team_id!r}"
        )
    return team_id


def _verify_version_output(guest: str, native_path: Path, repo_root: Path) -> str:
    pattern = _VERSION_PATTERNS[guest]
    with private_temp_dir("council-bin-ver-", forbidden_roots=(repo_root,), error_cls=RuntimeError) as ver_dir:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["TMPDIR"] = str(ver_dir)
        env["TEMP"] = str(ver_dir)
        env["TMP"] = str(ver_dir)
        proc = subprocess.run(
            [str(native_path), "--version"],
            capture_output=True, text=True, timeout=15, check=False, cwd=str(ver_dir), env=env,
        )
    if proc.returncode != 0:
        raise RuntimeError(f"production binary {guest!r} failed --version (rc={proc.returncode})")
    first_line = next((ln.strip() for ln in proc.stdout.splitlines() if ln.strip()), "")
    if not pattern.match(first_line):
        raise RuntimeError(f"unexpected --version output for {guest!r}: {first_line!r}")
    return first_line


def _sha256_file_stream(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def verify_production_guest_binary(
    guest: str, *, repo_root: Path, path_env: str | None = None,
) -> AttestedBinary:
    """Resolve and cryptographically attest the real native provider CLI on PATH."""
    if guest not in DEFAULT_GUEST_BINARIES:
        raise RuntimeError(f"unsupported guest for binary attestation: {guest!r}")
    effective_path = os.environ.get("PATH", "") if path_env is None else path_env
    matched = _find_first_on_path(DEFAULT_GUEST_BINARIES[guest], effective_path)
    forbidden = _forbidden_binary_roots(repo_root)
    real_match = _assert_safe_binary_location(matched, forbidden, f"{guest} PATH binary")
    if _has_native_magic(real_match):
        native_path = real_match
    elif guest == "codex":
        native_cand = _resolve_codex_npm_native(real_match)
        native_path = _assert_safe_binary_location(native_cand, forbidden, "codex native vendor binary")
        if not _has_native_magic(native_path):
            raise RuntimeError("codex vendor binary is not a native executable")
    else:
        raise RuntimeError(
            f"production binary for {guest!r} is not a native executable (refusing script or test double on PATH)"
        )
    team_id = _verify_darwin_codesign(guest, native_path) if sys.platform == "darwin" else None
    version = _verify_version_output(guest, native_path, repo_root)
    digest = _sha256_file_stream(native_path)
    return AttestedBinary(
        guest=guest, exec_path=native_path, sha256=digest, version=version, team_id=team_id,
    )
