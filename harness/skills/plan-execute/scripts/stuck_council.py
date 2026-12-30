"""SSOT-governed Council diagnosis eligibility, atomic episode reservation, and host dispatch.

Kept separate from ``stuck_protocol.armed()`` so existing stuck-protocol,
research-pass, and escalation semantics stay untouched while Council diagnosis
remains fail-closed on policy-auto SSOT, governance exclusions, closeout/halt
state, egress clearance, and per-episode caps.
"""
from __future__ import annotations

import contextlib
import importlib
import os
import re
import sys
from pathlib import Path
from typing import Any

import auto_policy_state as aps
import run_state_io as rsi
import safe_json as sj
import untrusted_block as ub

TRIGGER_AT = 2
COUNCIL_AUTO_ENV = "PLAN_EXECUTE_COUNCIL_AUTO"
_DISABLED_ENV_VALUES = frozenset({"0", "false", "no", "off"})
_DIAGNOSIS_HEADING = "## Council diagnosis (falsifiable hypothesis — verify locally, never waive)"
_SAFE_TOKEN_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_NON_TECH_CLASSES = frozenset(("", "unclassified", "review-findings"))
_ALWAYS_NON_TECH = frozenset(("", "unclassified"))
_VALID_NON_BLOCKED_CLOSEOUTS = frozenset({"DONE", "PARTIAL"})
_UNREADABLE_CLOSEOUT = "__UNREADABLE__"
_SKIP_REASON_TO_AUTO: dict[str, str] = {
    "opt_in_required": "policy_disabled", "disabled_by_env": "policy_disabled",
    "policy_disabled": "policy_disabled", "policy_malformed": "policy_malformed",
    "caller_not_allowed": "caller_not_allowed", "guest_not_allowed": "guest_not_allowed",
    "episode_cap_reached": "trigger_already_consumed", "trigger_already_consumed": "trigger_already_consumed",
    "egress_refused": "egress_refused", "recursion_blocked": "recursion_blocked",
    "shared_budget_exhausted": "shared_budget_exhausted", "unsupported_mode": "unsupported_mode",
}
_MATCH_FIELDS = (
    "sig", "class", "locus", "armable",
    "attempts", "consecutive", "technical_consecutive", "council_exclusion", "halt_clears",
)
_ERROR_CLASS_CI = re.compile(
    r"\b([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*(?:error|exception|failure))\b", re.I,
)
_CAMEL_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_ID_SEP = re.compile(r"[_.\-/]+")

_CLASS_STEMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("excluded_blocked_closeout", ("blockedcloseout",)),
    ("excluded_permission", ("permission", "authoriz", "authoris", "authz", "forbidden", "accessdenied", "privacygate", "privilege", "sandbox", "entitle", "rbac", "acl", "insufficientscope", "invalidscope", "missingscope", "scopeviolation", "notpermitted", "unapproved", "disallowed", "eacces", "eperm", "erofs")),
    ("excluded_auth", ("authenticat", "authn", "autherror", "authfail", "credential", "unauthenticated", "tokenexpired", "invalidtoken", "oauth", "login", "apikey")),
    ("excluded_indeterminate", ("indeterminate", "missingreviewer", "noreviewer")),
    ("excluded_policy", ("callerpolicy", "budgetexceeded", "recursionguard", "policy", "egress", "lockedcheck")),
)
_CODE_PFX = r"(?:http(?:/\d(?:\.\d)?)?|status(?:[_\s]?code)?|error|code|response|returned|got)\s*(?:==|[:=(#])?\s*"
_EXCLUSION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("excluded_blocked_closeout", re.compile(
        r"""(?:["']?(?:result|status|closeout(?:_result)?|outcome)["']?\s*[:=]\s*["']?blocked["']?\b|"""
        r"""\bblocked[-_\s]+closeout\b|\bcloseout[-_\s]+blocked\b|\b(?:owner_call|decision_brief|halt_notice)\b|"""
        r"""\b(?:closeout|closed?|session|worker|returned|reported)\b[^\n]{0,30}\bblocked\b|"""
        r"""\bblocked\b[^\n]{0,30}\b(?:closeout|decision_brief|owner_call|halt|checkpoint)\b|(?:^|[\n:]\s*)blocked(?:\s*[:—\-]|\s*$))""", re.I)),
    ("excluded_indeterminate", re.compile(
        r"\bindeterminate\b|\bno\s+parseable\s+(?:verdict|findings|block|json|output)\b|\bcould\s+not\s+(?:decide|reach\s+a?\s*verdict)\b|"
        r"\binconclusive\s+(?:verdict|review|gate)\b|\b(?:missing|no|absent|unavailable|offline|unreachable)\s+(?:\w+\s+)?reviewer\b|"
        r"\breviewer\b[^\n]{0,40}\b(?:missing|unavailable|offline|absent|not\s+found|timed?\s*out|timeout|unreachable|failed|could\s+not|crashed|errored)\b", re.I)),
    ("excluded_auth", re.compile(
        rf"\b(?:un)?authenticat\w*\b|\bauthn\b|\bcredentials?\b|\bapi[\s_-]?keys?\b|\bbearer\b|\boauth\w*\b|\b(?:jwt|sso|mfa|2fa|oidc|saml)\b|"
        rf"{_CODE_PFX}(?:401|407)\b|\b401\s*(?:[:\-]|client\s+error|unauthorized|unauthenticated|error)\b|"
        r"\bauth\b[\s:_-]+(?:fail\w*|error|denied|refused|rejected|required|missing|invalid|expired|timeout|paused|check|violation|blocked)\b|"
        r"\b(?:fail\w*|invalid|missing|bad|expired|no)\s+auth\b|\bcould\s+not\s+read\s+(?:username|password|credentials?)\b|"
        r"\b(?:login|log[\s_-]?in|logged[\s_-]?in|sign[\s_-]?in|signed[\s_-]?in|signed[\s_-]?out|passphrase|keychain|publickey|password|secret[\s_-]?key|client[\s_-]?secret|(?:access|refresh|id|auth)[\s_-]?token)\b|"
        r"\btoken\b[^\n]{0,30}\b(?:expired|invalid|missing|revoked|rejected|denied|required|error|fail\w*|bad)\b|"
        r"\b(?:expired|invalid|missing|revoked|rejected|bad|no)\s+(?:\w+\s+)?token\b|\bsession\s+(?:expired|invalid|revoked|unauthenticated)\b", re.I)),
    ("excluded_permission", re.compile(
        rf"\bpermissions?\b|\b(?:un)?authori[sz]\w*\b|\bauthz\b|\bforbidden\b|\bdenied\b|\bprivileg\w*\b|\bentitle\w*\b|\bsandbox\w*\b|"
        rf"{_CODE_PFX}403\b|\b403\s*(?:[:\-]|client\s+error|forbidden|access\s+denied|unauthorized|error)\b|"
        r"\b(?:eacces|eperm|erofs)\b|\berrno\s*[:=]?\s*(?:1|13|30)\b|\bread[- ]only\s+(?:file\s*system|filesystem|fs)\b|"
        r"\b(?:operation\s+not\s+permitted|not\s+(?:permitted|allowed|approved|granted|accessible)|disallowed|prohibited|unpermitted|protected\s+branch)\b|"
        r"\b(?:unapproved|approval|approve[-_]?brief|brief[-_]?approved|payload[-_]?clearance|consent\s+(?:required|missing|denied))\b|"
        r"\baccess\b[^\n]{0,40}\b(?:refused|blocked|restricted|revoked|rejected|violation|control|error|fail\w*|not\s+allowed|not\s+permitted|required|missing|insufficient)\b|"
        r"\b(?:refused|blocked|restricted|revoked|rejected|no|without|lacks?|insufficient|missing)\s+(?:\w+\s+)?access\b|"
        r"\bcannot\s+(?:\w+\s+)?access\b(?!\s+local\s+variable\b)|"
        r"\b(?:insufficient|missing|no|lacks?|without|invalid|wrong|bad|required|denied|refused)\s+(?:\w+\s+)?(?:rights?|scopes?|roles?|grants?|clearance|entitlements?|capabilities?)\b|"
        r"\b(?:access\s+rights?|(?:rights?|scopes?|roles?|grants?|clearance|entitlements?)\s+(?:insufficient|missing|required|invalid|wrong|bad|error|fail\w*|denied|refused|violation|mismatch|exceeded))\b|"
        r"\b(?:rbac|iam|acl)\b[^\n]{0,40}\b(?:refused|blocked|error|fail\w*|missing|required|insufficient)\b|"
        r"\b(?:sudo|root|admin(?:istrator)?)\s+(?:required|needed|privileges?|access|only)\b|\bmust\s+run\s+as\s+root\b", re.I)),
    ("excluded_policy", re.compile(
        r"\bpolicy\b|\b(?:locked_check_edited|locked\s+check\s+edited|callerpolicy\w*|budgetexceeded\w*|recursionguard\w*|privacygate\w*)\b|"
        r"\begress\b[^\n]{0,30}\b(?:guard|refused|blocked|error|fail\w*|policy)\b|\b(?:blocked|refused)\s+by\s+egress\b|"
        r"\b(?:restricted_hit|gitleaks|budget\s+exceeded|recursive\s+council|unknown\s+caller|human\s+checkpoint|awaits_review|abort\s+condition|hard\s+constraint|confidential\s+(?:payload|data|file|document))\b", re.I)),
)


def _decompound(text: str) -> str:
    """Split CamelCase, PascalCase, snake_case, kebab-case, and dot/slash identifiers into words."""
    s = _CAMEL_1.sub(r"\1 \2", text)
    s = _CAMEL_2.sub(r"\1 \2", s)
    return _ID_SEP.sub(" ", s)


def _match_class_stems(rec_class: str, haystack: str) -> str | None:
    """Match ``rec_class`` and every exception class in ``haystack`` against governance stems."""
    candidates = [rec_class] if rec_class else []
    candidates.extend(_ERROR_CLASS_CI.findall(haystack))
    for raw in candidates:
        leaf = raw.strip().lower().rsplit(".", 1)[-1].replace("_", "")
        if not leaf:
            continue
        for reason, stems in _CLASS_STEMS:
            if any(s in leaf for s in stems):
                return reason
    return None


def _load_state_strict(plan_dir: str | Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read ``run_state.json`` fail-closed: absent -> (None, None); unreadable/corrupt -> error reason."""
    path = Path(plan_dir) / "run_state.json"
    try:
        if not (path.exists() or path.is_symlink()):
            return None, None
        raw = path.read_bytes()
    except OSError:
        return None, "excluded_unreadable_state"
    state = sj.load_dict(raw)
    return (None, "excluded_unreadable_state") if state is None else (state, None)


def _read_closeout_status(plan_dir: str | Path, session_id: str) -> str | None:
    """Read persisted closeout result fail-closed: None only when genuinely absent."""
    try:
        path = sj.resolve_inside(Path(plan_dir) / "_closeouts", f"{session_id}.json")
        if not (path.exists() or path.is_symlink()):
            return None
        raw = path.read_bytes()
    except (OSError, ValueError):
        return _UNREADABLE_CLOSEOUT
    data = sj.load_dict(raw)
    raw_result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(raw_result, str) or not raw_result.strip():
        return _UNREADABLE_CLOSEOUT
    norm = raw_result.strip().upper()
    if norm == "BLOCKED":
        return "BLOCKED"
    return norm if norm in _VALID_NON_BLOCKED_CLOSEOUTS else _UNREADABLE_CLOSEOUT


def _is_halted(state: Any) -> bool:
    """Fail-closed halt check: only confirmed ``halt.set is False`` clears a present halt entry."""
    if state is None:
        return False
    if not isinstance(state, dict):
        return True
    if "halt" not in state:
        return False
    return sj.get_bool(sj.get_dict(state, "halt"), "set") is not False


def _gate_block_reason(closeout_result: str | None, halted: bool) -> str | None:
    if closeout_result == _UNREADABLE_CLOSEOUT:
        return "excluded_unreadable_closeout"
    if is_blocked_result(closeout_result):
        return "excluded_blocked_closeout"
    if halted:
        return "excluded_halted"
    return None


def _is_armed(rec: Any) -> bool:
    return bool(
        isinstance(rec, dict)
        and rec.get("armable", True)
        and sj.get_int(rec, "consecutive", 0) >= TRIGGER_AT
    )


def _matches_persisted(rec: Any, persisted: dict[str, Any]) -> bool:
    """True only when caller-supplied ``rec`` matches the authoritative persisted record."""
    return isinstance(rec, dict) and all(rec.get(k) == persisted.get(k) for k in _MATCH_FIELDS)


def is_blocked_result(value: Any) -> bool:
    """True when ``value`` names a BLOCKED closeout result."""
    return isinstance(value, str) and value.strip().upper() == "BLOCKED"


def session_gate_state(plan_dir: str | Path, session_id: str, state: Any, closeout_result: str | None = None) -> tuple[str | None, bool]:
    """Read effective closeout result (fail-closed union of caller + persisted) and halt flag."""
    halted = _is_halted(state)
    if is_blocked_result(closeout_result):
        return "BLOCKED", halted
    persisted = _read_closeout_status(plan_dir, session_id)
    if persisted in ("BLOCKED", _UNREADABLE_CLOSEOUT):
        return persisted, halted
    return (closeout_result or persisted), halted


def council_auto_enabled(opt_in: bool | None = None) -> bool:
    """True unless explicitly refused (`opt_in=False`) or disabled via `PLAN_EXECUTE_COUNCIL_AUTO=0`."""
    if opt_in is not None:
        return bool(opt_in)
    return os.environ.get(COUNCIL_AUTO_ENV, "").strip().lower() not in _DISABLED_ENV_VALUES


def _opt_in_block_reason(opt_in: bool | None) -> str | None:
    if opt_in is False:
        return "opt_in_required"
    return None if council_auto_enabled(opt_in) else "disabled_by_env"


def exclusion_reason(
    rec: Any, excerpt: str = "", *, closeout_result: str | None = None, halted: bool = False, stagnation_or_dissent: bool = False,
) -> str | None:
    """Classify one failure attempt: return exclusion reason or None if eligible."""
    if (gate_err := _gate_block_reason(closeout_result, halted)):
        return gate_err
    if not isinstance(rec, dict):
        return "excluded_non_technical"
    low = (rec.get("class") or "").strip().lower()
    if low == "review-indeterminate":
        return "excluded_indeterminate"
    if low in _ALWAYS_NON_TECH:
        return "excluded_non_technical"
    haystack = f"{excerpt or ''}\n{rec.get('locus') or ''}"
    if (stem_hit := _match_class_stems(low, haystack)):
        return stem_hit
    decomp = _decompound(haystack)
    for reason, pat in _EXCLUSION_PATTERNS:
        if pat.search(haystack) or pat.search(decomp):
            return reason
    if low == "review-findings" and not stagnation_or_dissent:
        return "excluded_non_technical"
    prev_excl = rec.get("council_exclusion")
    if isinstance(prev_excl, str) and prev_excl:
        if low == "review-findings" and stagnation_or_dissent and prev_excl == "excluded_non_technical":
            return None
        return prev_excl
    return None


def episode_id(rec: Any) -> str:
    """Stable identifier for one consecutive failure episode, or '' if absent."""
    if not isinstance(rec, dict) or not rec.get("sig"):
        return ""
    attempts, streak = sj.get_int(rec, "attempts", 0), sj.get_int(rec, "consecutive", 0)
    start = max(1, attempts - streak + 1) if attempts > 0 and streak > 0 else 1
    cls = str(rec.get("class") or "").strip().lower()
    return f"review-findings:{start}" if cls == "review-findings" else f"{rec['sig']}:{start}"


def diagnosis_reason(
    rec: Any, excerpt: str = "", *, opt_in: bool | None = None, closeout_result: str | None = None,
    episode_used: bool = False, halted: bool = False, stagnation_or_dissent: bool = False,
) -> str | None:
    """Pure eligibility check: return None if eligible, else a machine-readable reason."""
    if (opt_err := _opt_in_block_reason(opt_in)) or (opt_err := _gate_block_reason(closeout_result, halted)):
        return opt_err
    if not _is_armed(rec):
        return "not_armed"
    if episode_used:
        return "episode_cap_reached"
    if (excl := exclusion_reason(rec, excerpt, closeout_result=closeout_result, halted=halted, stagnation_or_dissent=stagnation_or_dissent)):
        return excl
    low = (rec.get("class") or "").strip().lower()
    if not (low == "review-findings" and stagnation_or_dissent) and sj.get_int(rec, "technical_consecutive", 0) < TRIGGER_AT:
        return "not_enough_technical_failures"
    return None


def diagnosis_used(plan_dir: str | Path, session_id: str, rec: Any) -> bool:
    """True when this session's current failure episode already used its 1 Council call."""
    ep = episode_id(rec)
    if not ep:
        return False
    state, state_err = _load_state_strict(plan_dir)
    if state_err:
        return True
    if state is None:
        return False
    return ep in sj.get_list(sj.get_dict(sj.get_dict(state, "council_diagnosis"), session_id), "episodes", [])


def can_request(
    plan_dir: str | Path, session_id: str, rec: Any, excerpt: str = "", *,
    opt_in: bool | None = None, closeout_result: str | None = None, stagnation_or_dissent: bool = False,
) -> tuple[bool, str]:
    """Check eligibility against authoritative persisted stuck, closeout, halt, and cap state."""
    if (opt_err := _opt_in_block_reason(opt_in)):
        return False, opt_err
    state, state_err = _load_state_strict(plan_dir)
    if state_err:
        return False, state_err
    eff_closeout, halted = session_gate_state(plan_dir, session_id, state, closeout_result)
    if (gate_err := _gate_block_reason(eff_closeout, halted)):
        return False, gate_err
    persisted = sj.get_dict(sj.get_dict(state, "stuck"), session_id)
    if persisted is None:
        return False, ("stale_failure_record" if _is_armed(rec) else "not_armed")
    episodes = sj.get_list(sj.get_dict(sj.get_dict(state, "council_diagnosis"), session_id), "episodes", [])
    ep = episode_id(persisted)
    reason = diagnosis_reason(
        persisted, excerpt, opt_in=True, closeout_result=eff_closeout,
        episode_used=bool(ep) and ep in episodes, halted=halted, stagnation_or_dissent=stagnation_or_dissent,
    )
    if reason is not None:
        return False, reason
    cur_clears = sj.get_int(sj.get_dict(state, "halt_clears"), session_id, 0)
    if sj.get_int(persisted, "halt_clears", -1) != cur_clears or not _matches_persisted(rec, persisted):
        return False, "stale_failure_record"
    return True, "eligible"


def _persist_episode(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], ep: str, guest: str, budget_token: str,
) -> dict[str, Any]:
    diag = state.setdefault("council_diagnosis", {})
    entry = dict(sj.get_dict(diag, session_id) or {})
    episodes = list(sj.get_list(entry, "episodes", []))
    if ep in episodes:
        raise ValueError(f"council diagnosis cap already reached for {session_id} episode {ep}")
    episodes.append(ep)
    entry.update({"episodes": episodes, "calls": sj.get_int(entry, "calls", 0) + 1, "last_episode": ep, "last_guest": str(guest), "last_budget_token": str(budget_token)})
    diag[session_id] = entry
    rsi.save_state(plan_dir, state)  # single-writer: caller holds run_state.json lock or host orchestrator
    return dict(entry)


def record_diagnosis(
    plan_dir: str | Path, session_id: str, rec: Any, *, guest: str, budget_token: str = "", stagnation_or_dissent: bool = False,
) -> dict[str, Any]:
    """Persist one Council diagnosis call for ``session_id``'s current failure episode."""
    state, state_err = _load_state_strict(plan_dir)
    if state_err or state is None:
        raise ValueError(f"cannot record council diagnosis: {state_err or 'missing run_state.json'}")
    persisted = sj.get_dict(sj.get_dict(state, "stuck"), session_id)
    if persisted is None or not _matches_persisted(rec, persisted):
        raise ValueError("cannot record council diagnosis for stale or missing failure record")
    ep = episode_id(persisted)
    if not ep:
        raise ValueError("cannot record council diagnosis without a failure episode signature")
    existing_eps = sj.get_list(sj.get_dict(sj.get_dict(state, "council_diagnosis"), session_id), "episodes", [])
    if ep in existing_eps:
        raise ValueError(f"council diagnosis cap already reached for {session_id} episode {ep}")
    ok, reason = can_request(plan_dir, session_id, rec, opt_in=True, stagnation_or_dissent=stagnation_or_dissent)
    if not ok:
        raise ValueError(f"cannot record council diagnosis: {reason}")
    return _persist_episode(plan_dir, session_id, state, ep, guest, budget_token)


def has_cross_family_dissent(state: dict[str, Any], gate: str) -> bool:
    """True when a failing review gate disagrees with a passing cross-family sibling review gate."""
    bare, gstatus = str(gate or "").removeprefix("gate:"), state.get("gate_status") or {}
    if bare.startswith("cross-family-review-"):
        return any(k.removeprefix("gate:").startswith("llm-review-") and v == "passed" for k, v in gstatus.items())
    if bare.startswith("llm-review-"):
        return any(k.removeprefix("gate:").startswith("cross-family-review-") and v == "passed" for k, v in gstatus.items())
    return False


def _load_policy_auto() -> Any:
    council_dir = str(Path(__file__).resolve().parents[2] / "council" / "scripts")
    if council_dir not in sys.path:
        sys.path.insert(0, council_dir)
    return importlib.import_module("policy_auto")


def _resolve_repo_root(plan_dir: str | Path, repo_root: str | Path | None) -> Path:
    if repo_root is not None:
        return Path(repo_root)
    pdir = Path(plan_dir).resolve()
    return pdir.parents[1] if pdir.parent.name == "_plans" else pdir


def _active_family() -> str | None:
    if os.environ.get("CODEX_THREAD_ID") and not os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return "openai"
    return "anthropic" if os.environ.get("CLAUDE_CODE_SESSION_ID") else None


def _budget_token(session_id: str, ep: str) -> str:
    return (_SAFE_TOKEN_CHARS.sub("-", f"pe-{session_id}-{ep}").strip("-") or "pe-diag")[:120]


def _log_skip(
    plan_dir: str | Path, session_id: str, repo: Path, state_root: Path | None, token: str, reason: str,
    *, stagnation_or_dissent: bool, pa: Any = None, egress_err: str | None = None,
    restricted: bool = False, google_ok: bool = False, guests: list[str] | None = None,
) -> dict[str, Any]:
    rsi.log_event(plan_dir, "council_diagnosis_skipped", session_ids=[session_id], reason=reason, trigger_kind="stuck_diagnosis", stagnation_or_dissent=bool(stagnation_or_dissent))
    with contextlib.suppress(Exception):
        (pa or _load_policy_auto()).append_auto_event(
            state_root=state_root, repo_root=repo, caller="plan-execute", trigger_kind="stuck_diagnosis",
            budget_token=token, status="skipped", providers_called=0, guests=list(guests or []),
            egress_cleared=False, egress_violation_reason=egress_err, restricted_hit=restricted,
            google_opt_in_verified=google_ok, skip_reason=_SKIP_REASON_TO_AUTO.get(reason, "other"),
        )
    return {"status": "skipped", "reason": reason, **({"detail": egress_err} if egress_err else {})}


def _preflight_policy_egress(
    pa: Any, plan_dir: str | Path, session_id: str, stuck_rec: Any, repo: Path, state_root: Path | None, stagnation_or_dissent: bool,
) -> tuple[list[str], str | None, str | None, bool, bool]:
    import stuck_protocol as sp  # noqa: PLC0415 — lazy: stuck_protocol imports stuck_council

    try:
        pa.assert_not_recursive()
        policy, ssot_text = pa.load_council_auto_policy()
    except pa.RecursionGuardError as exc:
        return [], "recursion_blocked", str(exc), False, False
    except pa.PolicyAutoSkipError as exc:
        return [], exc.skip_reason, str(exc), False, False
    if "plan-execute" not in policy.allowed_callers or "one_shot" not in policy.allowed_operations:
        return [], "caller_not_allowed", "plan-execute not allowed by council_auto_policy", False, False
    brief = sp.council_diagnosis_brief(stuck_rec, session_id=session_id, stagnation_or_dissent=stagnation_or_dissent)
    guests = pa.available_auto_guests(repo, exclude_family=_active_family())[:1]
    if not guests:
        return [], "egress_refused", "no policy-allowed, egress-cleared guests available", True, False
    restricted, google_ok, egress_err = pa._check_auto_egress(repo, brief, guests, ssot_text, artifact_paths=[Path(plan_dir) / "run_state.json"])
    if egress_err is not None:
        return guests, "egress_refused", egress_err, restricted, google_ok
    try:
        pa.verify_auto_events_writable(state_root, repo)
    except pa.PrivacyGateError as exc:
        return guests, "egress_refused", str(exc), restricted, google_ok
    return guests, None, None, restricted, google_ok


def _reserve_episode_atomic(
    plan_dir: str | Path, session_id: str, stuck_rec: Any, excerpt: str, guest: str, token: str, stagnation_or_dissent: bool,
) -> tuple[str | None, str | None]:
    with aps.state_lock(plan_dir, "run_state.json"):
        ok, reason = can_request(plan_dir, session_id, stuck_rec, excerpt, opt_in=None, stagnation_or_dissent=stagnation_or_dissent)
        if not ok:
            return None, reason
        state, state_err = _load_state_strict(plan_dir)
        if state_err or state is None:
            return None, state_err or "excluded_unreadable_state"
        ep = episode_id(sj.get_dict(sj.get_dict(state, "stuck"), session_id))
        if not ep:
            return None, "not_armed"
        _persist_episode(plan_dir, session_id, state, ep, guest, token)
        return ep, None


def _extract_answer(res: Any) -> tuple[str, str]:
    if not isinstance(res, dict) or res.get("status") != "ok" or res.get("egress_cleared") is not True or int(res.get("providers_called") or 0) < 1:
        return "", ""
    results = res.get("results")
    if isinstance(results, dict):
        for guest, item in results.items():
            if isinstance(item, dict) and item.get("status") == "ok" and isinstance(item.get("answer"), str) and item["answer"].strip():
                return str(guest), item["answer"].strip()
    return "", ""


def run_host_diagnosis(
    plan_dir: str | Path, session_id: str, stuck_rec: Any, excerpt: str, feedback_path: str | Path,
    *, stagnation_or_dissent: bool = False, repo_root: str | Path | None = None, dispatcher: Any = None, state_root: Path | None = None,
) -> dict[str, Any]:
    """Reserve episode atomically, invoke policy-auto one-shot diagnosis, and append to feedback."""
    repo, token = _resolve_repo_root(plan_dir, repo_root), _budget_token(session_id, episode_id(stuck_rec))
    ok, reason = can_request(plan_dir, session_id, stuck_rec, excerpt, opt_in=None, stagnation_or_dissent=stagnation_or_dissent)
    if not ok:
        return _log_skip(plan_dir, session_id, repo, state_root, token, reason, stagnation_or_dissent=stagnation_or_dissent)
    try:
        pa = _load_policy_auto()
    except ModuleNotFoundError:  # a copy without skills/council (the public export): the rework goes on
        return _log_skip(plan_dir, session_id, repo, state_root, token, "council_absent", stagnation_or_dissent=stagnation_or_dissent)
    guests, skip_reason, egress_err, restricted, google_ok = _preflight_policy_egress(pa, plan_dir, session_id, stuck_rec, repo, state_root, stagnation_or_dissent)
    if skip_reason:
        return _log_skip(plan_dir, session_id, repo, state_root, token, skip_reason, stagnation_or_dissent=stagnation_or_dissent, pa=pa, egress_err=egress_err, restricted=restricted, google_ok=google_ok, guests=guests)
    ep, lock_skip = _reserve_episode_atomic(plan_dir, session_id, stuck_rec, excerpt, guests[0], token, stagnation_or_dissent)
    if lock_skip or not ep:
        return _log_skip(plan_dir, session_id, repo, state_root, token, lock_skip or "not_armed", stagnation_or_dissent=stagnation_or_dissent, pa=pa, guests=guests)
    dispatch_fn = dispatcher or pa.dispatch_authorized_one_shot
    trigger_artifact = {"plan_dir": str(plan_dir), "session_id": session_id, "stagnation_or_dissent": bool(stagnation_or_dissent)}
    try:
        res = dispatch_fn(
            caller="plan-execute", trigger_kind="stuck_diagnosis", trigger_artifact=trigger_artifact,
            repo_root=repo, guests=guests, budget_token=token, state_root=state_root, isolation_mode="strict",
        )
    except Exception as exc:  # noqa: BLE001 — fail-open to original transition; episode stays consumed
        rsi.log_event(plan_dir, "council_diagnosis_failed", session_ids=[session_id], episode=ep, reason=f"{type(exc).__name__}: {exc}", trigger_kind="stuck_diagnosis")
        return {"status": "failed", "episode": ep, "reason": f"{type(exc).__name__}: {exc}"}
    guest, answer = _extract_answer(res)
    if not answer:
        fail_why = str(res.get("status") if isinstance(res, dict) else "invalid_response")
        rsi.log_event(plan_dir, "council_diagnosis_failed", session_ids=[session_id], episode=ep, reason=fail_why, trigger_kind="stuck_diagnosis")
        return {"status": "failed", "episode": ep, "reason": fail_why}
    fb = Path(feedback_path)
    existing = fb.read_text(encoding="utf-8") if fb.exists() else ""
    fenced = ub.untrusted_block(answer, label="COUNCIL DIAGNOSIS", source=f"one-shot guest ({guest})", max_chars=4000, keep="head")
    section = f"\n{_DIAGNOSIS_HEADING}\n\nCross-family guest `{guest}` returned one falsifiable hypothesis for episode `{ep}`. Verify locally with its discriminating test; never waive any finding.\n\n{fenced}\n"
    rsi._atomic_write(fb, existing + section)  # single-writer: per-session verify feedback file
    called = int(res.get("providers_called") or 1)
    rsi.log_event(plan_dir, "council_diagnosis_completed", session_ids=[session_id], episode=ep, guest=guest, providers_called=called, egress_cleared=True, trigger_kind="stuck_diagnosis", stagnation_or_dissent=bool(stagnation_or_dissent))
    return {"status": "ok", "episode": ep, "guest": guest, "providers_called": called, "egress_cleared": True}
