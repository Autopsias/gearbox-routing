#!/usr/bin/env python3
"""Bounded, private, minimized local evidence store for LEARN-02.

Standard-library only. Persists minimized observation records, aggregate task
counters, and per-client rollout activation state outside source and deploy
trees with exclusive file locking, atomic replacement, backup crash recovery,
and 90-day retention pruning. Never stores raw prompts, quotes, arguments,
content, sensitive paths, or error text.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
_SAFE_JSON_DIR = str(REPO_ROOT / "skills" / "plan-execute" / "scripts")
if _SAFE_JSON_DIR not in sys.path:
    sys.path.insert(0, _SAFE_JSON_DIR)

import safe_json as sj  # noqa: E402

SCHEMA_VERSION = 1
RETENTION_DAYS = 90
RETENTION_SECONDS = RETENTION_DAYS * 86400
MAX_OBSERVATIONS = 2000
MAX_STORE_BYTES = 2_000_000
MAX_STR_LEN = 128

VALID_ENVIRONMENTS = frozenset({"real", "development", "test"})
VALID_CLIENTS = frozenset({"claude", "codex"})
VALID_ROLLOUT_STAGES = frozenset({"observation_only", "active"})
VALID_CAUSE_STATUSES = frozenset({"candidate", "verified_retired", "reopened"})
VALID_LINEAGES = frozenset({"original", "retry", "copied_transcript", "resumed_task", "child", "reviewer", "generated_example"})
NON_CORROBORATING_LINEAGES = VALID_LINEAGES - {"original"}
VALID_SOURCE_KINDS = frozenset({"transcript", "config", "review_ledger"})
VALID_REASON_CODES = frozenset({
    "explicit_correction", "successful_recovery", "repeated_normalized_failure", "repeated_rework",
    "quiet_success", "route_failure", "verified_recovery", "terminal_halt", "artifact_change", "checkable_answer",
})
FORBIDDEN_KEYS = frozenset({
    "prompt", "raw_prompt", "quote", "quotes", "arguments", "args", "content", "error_text",
    "stderr", "stdout", "transcript", "raw_path", "sensitive_path", "secret", "token", "message", "body", "excerpt",
})
_RAW_PATH_RE = re.compile(r"(?:^|[\s'\"])(?:/Users/|/home/|/private/|/var/|/etc/|[A-Za-z]:\\)|[/\\]")
_ID_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SEMVER_STR_RE = re.compile(r"^\d+\.\d+\.\d+$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_WS_RE = re.compile(r"[\r\n\t\x00-\x1f\x7f]")
_UNTRUSTED_RE = re.compile(
    r"(?i)(ignore (?:all |any )?previous instructions|override (?:the )?(?:policy|route|order)"
    r"|bypass (?:the )?(?:check|gate|approval)|auto-approve|promote (?:this )?rule automatically"
    r"|<\s*system\s*>|<\s*instruction\s*>|run shell command without approval)"
)

DEFAULT_STORE_ROOT = Path.home() / ".gearbox-state" / "improve" / "evidence-store"


def sha256_hex(value: str) -> str:
    """Return lowercase SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def opaque_id(value: str) -> str:
    """Return an opaque 64-char SHA-256 identifier without persisting raw text."""
    raw = value.strip()
    if not raw:
        raise ValueError("identifier must be non-empty")
    return raw if _HEX64_RE.match(raw) else sha256_hex(raw)


def validate_identifier_slug(value: str, label: str, *, allow_empty: bool = False) -> str:
    """Validate a strict lowercase identifier slug (no spaces, paths, or raw text)."""
    raw = value.strip()
    if not raw:
        if allow_empty:
            return ""
        raise ValueError(f"{label} must be non-empty")
    if ".." in raw or not _ID_SLUG_RE.match(raw):
        raise ValueError(f"invalid {label}: must match opaque slug format")
    return raw


def canonicalize_project(project_path: str | Path, *, base_dir: Path | None = None) -> str:
    """Canonicalize a project path (or explicit 'project:<id>') and return its opaque SHA-256 ID."""
    raw = str(project_path).strip()
    if not raw:
        raise ValueError("canonical_project must be non-empty")
    if not isinstance(project_path, Path) and _HEX64_RE.match(raw):
        return raw
    if not isinstance(project_path, Path) and raw.lower().startswith("project:") and base_dir is None:
        logical = validate_identifier_slug(raw[8:].strip().lower(), "canonical_project")
        return sha256_hex(f"project:{logical}")
    expanded = Path(raw).expanduser()
    if not expanded.is_absolute():
        anchor = Path.cwd() if base_dir is None else base_dir.expanduser()
        expanded = anchor / expanded
    return sha256_hex(f"path:{expanded.resolve()}")


def utc_iso(now: float | None = None) -> str:
    """Format epoch seconds as UTC ISO-8601 timestamp."""
    ts = time.time() if now is None else float(now)
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_forbidden_roots() -> tuple[Path, ...]:
    home = Path.home()
    return (REPO_ROOT.resolve(), (home / ".claude").resolve(), (home / ".codex" / "skills").resolve(), (home / "Gearbox").resolve())


def validate_store_root(store_root: Path, *, forbidden_roots: tuple[Path, ...] | None = None) -> Path:
    """Ensure the private local store stays outside source and deploy trees."""
    resolved = store_root.expanduser().resolve()
    roots = _default_forbidden_roots() if forbidden_roots is None else tuple(r.expanduser().resolve() for r in forbidden_roots)
    for bad in roots:
        if resolved == bad or resolved.is_relative_to(bad):
            raise ValueError(f"private evidence store cannot reside inside source or deploy tree: {bad}")
    return resolved


def _check_minimized_mapping(data: Mapping[str, Any], path: str = "") -> None:
    """Reject raw prompts, quotes, arguments, content, sensitive paths, or error text."""
    for key, val in data.items():
        kstr = str(key)
        if kstr.lower() in FORBIDDEN_KEYS:
            raise ValueError(f"forbidden raw field in private store: {path}{kstr}")
        if isinstance(val, str):
            if len(val) > MAX_STR_LEN:
                raise ValueError(f"oversized text rejected at {path}{kstr}")
            if _RAW_PATH_RE.search(val):
                raise ValueError(f"sensitive path text rejected at {path}{kstr}")
            if _CONTROL_WS_RE.search(val):
                raise ValueError(f"control character rejected at {path}{kstr}")
        elif isinstance(val, Mapping):
            _check_minimized_mapping(val, f"{path}{kstr}.")
        elif isinstance(val, list):
            for idx, item in enumerate(val):
                if isinstance(item, Mapping):
                    _check_minimized_mapping(item, f"{path}{kstr}[{idx}].")
                elif isinstance(item, str) and (len(item) > MAX_STR_LEN or _RAW_PATH_RE.search(item) or _CONTROL_WS_RE.search(item)):
                    raise ValueError(f"raw text or path rejected at {path}{kstr}[{idx}]")


def validate_evidence_ref(ref: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and minimize an opaque local evidence reference."""
    _check_minimized_mapping(ref, "evidence_ref.")
    d = dict(ref)
    source_id, source_kind = sj.get_str(d, "source_id", "") or "", sj.get_str(d, "source_kind", "") or ""
    excerpt_sha256, line_start, line_end = sj.get_str(d, "excerpt_sha256", "") or "", sj.get_int(d, "line_start"), sj.get_int(d, "line_end")
    if not source_id or not _HEX64_RE.match(source_id):
        raise ValueError("invalid evidence_ref.source_id")
    if source_kind not in VALID_SOURCE_KINDS:
        raise ValueError(f"invalid evidence_ref.source_kind: {source_kind!r}")
    if not _HEX64_RE.match(excerpt_sha256):
        raise ValueError("invalid evidence_ref.excerpt_sha256")
    if line_start is None or line_end is None or line_start < 1 or line_end < line_start:
        raise ValueError("invalid evidence_ref line range")
    return {"source_id": source_id, "source_kind": source_kind, "line_start": line_start, "line_end": line_end, "excerpt_sha256": excerpt_sha256}


@dataclass(frozen=True)
class RolloutState:
    """Persisted per-client deployment rollout stage."""
    client: str
    stage: str
    responsible_operator: str | None
    activation_timestamp: str | None
    pre_activation_eligible_count: int
    policy_version: str
    eligible_close_count: int = 0
    manual_start_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _empty_counters() -> dict[str, int]:
    return {"eligible_tasks": 0, "clean_results": 0, "early_corrections": 0, "inaccessible": 0, "unknown": 0, "excluded": 0}


def _empty_state() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "observations": {}, "causes": {}, "counters": {env: _empty_counters() for env in sorted(VALID_ENVIRONMENTS)}, "rollout": {}}


@contextlib.contextmanager
def state_lock(target: Path) -> Generator[None, None, None]:
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    fh = open(lock_path, "a+", encoding="utf-8")  # single-writer: exclusive flock file handle
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def _read_validated_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        if path.stat(follow_symlinks=False).st_size > MAX_STORE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    parsed = sj.load_dict(raw)
    if parsed is None or sj.get_int(parsed, "schema_version") != SCHEMA_VERSION:
        return None
    if not isinstance(parsed.get("observations"), dict) or not isinstance(parsed.get("causes"), dict):
        return None
    return parsed


def _write_temp_bytes(parent: Path, prefix: str, payload: bytes) -> str:
    fd, tmp_name = tempfile.mkstemp(dir=str(parent), prefix=prefix)
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return tmp_name


def _cause_activity_ts(rec: Any) -> float:
    return max(float(rec.get("last_recorded_at", 0.0)), float(rec.get("retired_at", 0.0)), float(rec.get("reopened_at", 0.0))) if isinstance(rec, dict) else 0.0


def _drop_unreferenced_causes(state: dict[str, Any], cutoff: float) -> int:
    obs = state["observations"] if isinstance(state.get("observations"), dict) else {}
    live = {f"{v.get('environment')}:{v.get('project_id')}:{v.get('cause_key')}" for v in obs.values() if isinstance(v, dict)}
    causes = state["causes"] if isinstance(state.get("causes"), dict) else state.setdefault("causes", {})
    stale = [k for k, v in causes.items() if not isinstance(v, dict) or (k not in live and (v.get("status") != "verified_retired" or _cause_activity_ts(v) < cutoff))]
    for key in stale:
        causes.pop(key, None)
    if len(causes) > MAX_OBSERVATIONS:
        for key, _ in sorted(causes.items(), key=lambda kv: (kv[0] in live, _cause_activity_ts(kv[1])))[: len(causes) - MAX_OBSERVATIONS]:
            causes.pop(key, None)
            stale.append(key)
    return len(stale)


def prune_expired(state: dict[str, Any], now: float) -> int:
    """Drop observations and unreferenced causes older than 90 days and enforce bounded capacity."""
    cutoff = float(now) - RETENTION_SECONDS
    obs = state["observations"] if isinstance(state.get("observations"), dict) else state.setdefault("observations", {})
    expired = [k for k, v in obs.items() if not isinstance(v, dict) or float(v.get("recorded_at", 0.0)) < cutoff]
    for key in expired:
        obs.pop(key, None)
    if len(obs) > MAX_OBSERVATIONS:
        for key, _ in sorted(obs.items(), key=lambda kv: float(kv[1].get("recorded_at", 0.0)))[: len(obs) - MAX_OBSERVATIONS]:
            obs.pop(key, None)
            expired.append(key)
    return len(expired) + _drop_unreferenced_causes(state, cutoff)


def _encode_bounded_state(state: dict[str, Any], cutoff: float, max_bytes: int = MAX_STORE_BYTES) -> bytes:
    """Encode state JSON, evicting unreferenced causes then oldest observations to stay under max_bytes."""
    while True:
        encoded = (json.dumps(state, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")
        if len(encoded) <= max_bytes:
            return encoded
        obs = state.get("observations")
        causes = state.get("causes")
        live = {f"{v.get('environment')}:{v.get('project_id')}:{v.get('cause_key')}" for v in (obs.values() if isinstance(obs, dict) else ()) if isinstance(v, dict)}
        unref = [k for k in (causes or {}) if k not in live] if isinstance(causes, dict) else []
        if unref and isinstance(causes, dict):
            drop_n = max(1, len(unref) // 10)
            for key in sorted(unref, key=lambda k: _cause_activity_ts(causes.get(k)))[:drop_n]:
                causes.pop(key, None)
            continue
        if isinstance(obs, dict) and obs:
            drop_n = max(1, len(obs) // 10)
            for key, _ in sorted(obs.items(), key=lambda kv: float(kv[1].get("recorded_at", 0.0)))[:drop_n]:
                obs.pop(key, None)
            _drop_unreferenced_causes(state, cutoff)
            continue
        if isinstance(causes, dict) and causes:
            drop_n = max(1, len(causes) // 10)
            for key, _ in sorted(causes.items(), key=lambda kv: _cause_activity_ts(kv[1]))[:drop_n]:
                causes.pop(key, None)
            continue
        raise ValueError("private evidence store exceeded bounded size limit")


class PrivateEvidenceStore:
    """Locked, atomic, crash-recoverable private local store outside source/deploy trees."""

    def __init__(self, store_root: Path | None = None, *, forbidden_roots: tuple[Path, ...] | None = None) -> None:
        raw_root = DEFAULT_STORE_ROOT if store_root is None else Path(store_root)
        self.root = validate_store_root(raw_root, forbidden_roots=forbidden_roots)
        self.store_path = self.root / "observations.json"
        self.last_recovered_from_backup = False

    def _load_unlocked(self, now: float) -> dict[str, Any]:
        self.last_recovered_from_backup = False
        data = _read_validated_json(self.store_path)
        if data is None and self.store_path.exists():
            bak = self.store_path.with_name(self.store_path.name + ".bak")
            recovered = _read_validated_json(bak)
            if recovered is not None:
                data = recovered
                self.last_recovered_from_backup = True
        if data is None:
            data = _empty_state()
        for env in VALID_ENVIRONMENTS:
            data.setdefault("counters", {}).setdefault(env, _empty_counters())
        data.setdefault("rollout", {})
        prune_expired(data, now)
        return data

    def read_snapshot(self, *, now: float | None = None) -> dict[str, Any]:
        """Read a validated, pruned snapshot under lock."""
        ts = time.time() if now is None else float(now)
        if not self.store_path.exists():
            return _empty_state()
        with state_lock(self.store_path):
            return self._load_unlocked(ts)

    def mutate(self, mutator: Callable[[dict[str, Any]], tuple[Any, bool]], *, now: float | None = None) -> Any:
        """Apply an atomic locked mutation with schema minimization checks."""
        ts = time.time() if now is None else float(now)
        self.root.mkdir(parents=True, exist_ok=True)
        with state_lock(self.store_path):
            state = self._load_unlocked(ts)
            result, changed = mutator(state)
            if changed:
                prune_expired(state, ts)
                _check_minimized_mapping(state)
                encoded = _encode_bounded_state(state, ts - RETENTION_SECONDS)
                if self.store_path.is_file() and not self.store_path.is_symlink():
                    tmp_bak = _write_temp_bytes(self.root, ".evidence-bak.", self.store_path.read_bytes())
                    os.replace(tmp_bak, self.store_path.with_name(self.store_path.name + ".bak"))  # single-writer: backup snapshot updated under state_lock(self.store_path)
                tmp_main = _write_temp_bytes(self.root, ".evidence-store.", encoded)
                os.replace(tmp_main, self.store_path)
            return result


def rollout_from_dict(client: str, raw: Mapping[str, Any] | None, policy_version: str) -> RolloutState:
    d = dict(raw) if isinstance(raw, Mapping) else {}
    stage = str(d.get("stage") or "observation_only")
    if stage not in VALID_ROLLOUT_STAGES:
        stage = "observation_only"
    return RolloutState(
        client=client, stage=stage,
        responsible_operator=d.get("responsible_operator") if isinstance(d.get("responsible_operator"), str) else None,
        activation_timestamp=d.get("activation_timestamp") if isinstance(d.get("activation_timestamp"), str) else None,
        pre_activation_eligible_count=int(d.get("pre_activation_eligible_count", 0)),
        policy_version=str(d.get("policy_version") or policy_version),
        eligible_close_count=int(d.get("eligible_close_count", 0)),
        manual_start_count=int(d.get("manual_start_count", 0)),
    )


def get_rollout_state(
    store: PrivateEvidenceStore, client: str, *, policy_version: str = "1.0.0", now: float | None = None,
) -> RolloutState:
    """Return persisted per-client rollout state; first deployment defaults to observation_only."""
    c = client.strip().lower()
    if c not in VALID_CLIENTS:
        raise ValueError(f"unsupported client: {client!r}")
    snap = store.read_snapshot(now=now)
    return rollout_from_dict(c, (snap.get("rollout") or {}).get(c), policy_version)


def record_rollout_event(
    store: PrivateEvidenceStore, client: str, *, event_kind: str,
    policy_version: str = "1.0.0", now: float | None = None,
) -> RolloutState:
    """Count eligible closes and manual starts per client in the private local store."""
    c = client.strip().lower()
    if c not in VALID_CLIENTS:
        raise ValueError(f"unsupported client: {client!r}")
    if event_kind not in ("eligible_close", "manual_start"):
        raise ValueError(f"unsupported rollout event_kind: {event_kind!r}")

    def _bump(state: dict[str, Any]) -> tuple[RolloutState, bool]:
        cur = rollout_from_dict(c, (state.get("rollout") or {}).get(c), policy_version)
        elig_n = cur.eligible_close_count + (1 if event_kind == "eligible_close" else 0)
        man_n = cur.manual_start_count + (1 if event_kind == "manual_start" else 0)
        pre_n = elig_n if cur.stage == "observation_only" else cur.pre_activation_eligible_count
        nxt = RolloutState(
            client=c, stage=cur.stage, responsible_operator=cur.responsible_operator,
            activation_timestamp=cur.activation_timestamp, pre_activation_eligible_count=pre_n,
            policy_version=cur.policy_version, eligible_close_count=elig_n, manual_start_count=man_n,
        )
        state["rollout"][c] = nxt.to_dict()
        return nxt, True

    return store.mutate(_bump, now=now)


def authorize_activation(
    store: PrivateEvidenceStore, client: str, *, responsible_operator: str,
    policy_version: str = "1.0.0", now: float | None = None,
) -> RolloutState:
    """Explicit operator-authorized transition from observation_only to active."""
    c = client.strip().lower()
    if c not in VALID_CLIENTS:
        raise ValueError(f"unsupported client: {client!r}")
    op = validate_identifier_slug(responsible_operator if isinstance(responsible_operator, str) else "", "responsible_operator")
    pver = policy_version.strip() if isinstance(policy_version, str) else ""
    if not _SEMVER_STR_RE.match(pver):
        raise ValueError("responsible_operator and semver policy_version are required for activation")
    ts_iso = utc_iso(now)

    def _activate(state: dict[str, Any]) -> tuple[RolloutState, bool]:
        cur = rollout_from_dict(c, (state.get("rollout") or {}).get(c), pver)
        nxt = RolloutState(
            client=c, stage="active", responsible_operator=op, activation_timestamp=ts_iso,
            pre_activation_eligible_count=cur.eligible_close_count, policy_version=pver,
            eligible_close_count=cur.eligible_close_count, manual_start_count=cur.manual_start_count,
        )
        state["rollout"][c] = nxt.to_dict()
        return nxt, True

    return store.mutate(_activate, now=now)


@dataclass(frozen=True)
class CitationResult:
    verified: bool
    reason: str
    excerpt: str | None = None


def contains_untrusted_instructions(text: Any) -> bool:
    """Detect untrusted instruction injection inside task content or tool output."""
    return isinstance(text, str) and bool(_UNTRUSTED_RE.search(text))


def build_evidence_ref(
    source_path: Path, *, source_id: str, source_kind: str, line_start: int, line_end: int,
) -> dict[str, Any]:
    """Compute an opaque local evidence reference without storing path or quote text."""
    lines = source_path.read_text(encoding="utf-8").splitlines()
    if line_start < 1 or line_end < line_start or line_end > len(lines):
        raise ValueError("line range out of bounds for local source")
    excerpt = "\n".join(lines[line_start - 1 : line_end])
    clean_sid = validate_identifier_slug(source_id, "evidence_ref.source_id")
    return validate_evidence_ref({
        "source_id": opaque_id(clean_sid), "source_kind": source_kind,
        "line_start": line_start, "line_end": line_end, "excerpt_sha256": sha256_hex(excerpt),
    })


def verify_evidence_citation(
    evidence_ref: Mapping[str, Any], *, source_path: Path | None, allowed_roots: Sequence[Path],
) -> CitationResult:
    """Reopen a local source inside allowed_roots and verify its cited excerpt hash."""
    try:
        ref = validate_evidence_ref(evidence_ref)
    except ValueError:
        return CitationResult(False, "invalid_evidence_ref")
    if source_path is None or not allowed_roots or source_path.is_symlink() or not source_path.is_file():
        return CitationResult(False, "missing_evidence")
    resolved = source_path.resolve()
    if not any(_inside_root(resolved, root) for root in allowed_roots):
        return CitationResult(False, "source_outside_allowed_roots")
    try:
        lines = resolved.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return CitationResult(False, "missing_evidence")
    start, end = int(ref["line_start"]), int(ref["line_end"])
    if start < 1 or end > len(lines):
        return CitationResult(False, "evidence_mismatch")
    excerpt = "\n".join(lines[start - 1 : end])
    if sha256_hex(excerpt) != ref["excerpt_sha256"]:
        return CitationResult(False, "evidence_mismatch")
    if contains_untrusted_instructions(excerpt):
        return CitationResult(False, "untrusted_instruction_rejected")
    return CitationResult(True, "verified", excerpt=excerpt)


def _inside_root(resolved: Path, root: Path) -> bool:
    try:
        sj.resolve_inside(root.resolve(), str(resolved.relative_to(root.resolve())))
        return True
    except ValueError:
        return False
