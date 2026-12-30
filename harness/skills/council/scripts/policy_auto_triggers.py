#!/usr/bin/env python3
"""Trigger validation, private 0700 trigger-idempotency ledger, and auto_events telemetry (CC-01).

Standard-library only. Leaf helper for policy_auto.py so each module stays well under the
500-LOC quality ceiling and every function stays below cyclomatic complexity 12.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from caller_budget import (  # noqa: E402
    COUNCIL_BUDGET_TOKEN_ENV, CallerPolicyError, _check_dir_fd_private, _check_regular_owned_file,
    _open_private_dir_fd, _validate_filename, file_lock,
)
from providers import SUPPORTED_GUESTS, PrivacyGateError  # noqa: E402
from room import default_state_root  # noqa: E402

TRIGGER_LEDGER_SCHEMA, AUTO_EVENTS_FILENAME, AUTO_TRIGGERS_FILENAME = "council.auto_triggers.v1", "auto_events.ndjson", "auto_triggers.json"
_VERDICT_RE = re.compile(r"\b(ADOPT|TRIAL|PARK|DROP)\b")
_WA_INLINE_RE = re.compile(r"(?i)^(?:\*\*)?(source|url|subject|verdict|rationale|proposals?|summary|why)(?:\*\*)?\s*:\s*(.+)$")
_WA_HEADING_RE = re.compile(r"(?i)^#{1,6}\s*(source|url|subject|verdict|rationale|proposals?|summary|why)\b")
_WA_GROUP = {"source": "src", "url": "src", "subject": "src", "verdict": "verdict", "rationale": "rat", "proposal": "rat", "proposals": "rat", "summary": "rat", "why": "rat"}
_REVIEW_MARKER_RE = re.compile(r"(?im)^(?:#{1,6}\s+.*?\b(?:findings?|review|issues?|blockers?|conflicts?|disputes?)\b|[-*]?\s*(?:\*\*)?\[(?:critical|high|medium|low|blocker|f\d+)\]|findings?\s*:|finding\s+\d+)")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_ALLOWED_TRIGGER_KINDS = frozenset({"design_comparison", "review_inquiry", "worth_adopting_challenge", "stuck_diagnosis"})
_ALLOWED_SKIP_REASONS = frozenset({"policy_disabled", "policy_malformed", "caller_not_allowed", "guest_not_allowed", "invalid_trigger", "trigger_already_consumed", "egress_refused", "recursion_blocked", "shared_budget_exhausted", "policy_refused", "unsupported_mode", "invalid_input"})
_EGRESS_REASON_MAP = (("google_egress_opt_ins", "gemini_opt_in_missing"), ("restricted project", "restricted_project"), ("gitleaks", "gitleaks_hit"), ("denylist", "denylist_hit"), ("does not exist", "repo_missing"), ("no policy-allowed", "no_cleared_guests"))
_GRANT_HMAC_KEY, _ACTIVE_GRANT_NONCES = secrets.token_bytes(32), set()


@dataclass(frozen=True)
class PolicyAutoGrant:
    caller: str
    operation: str
    guests: tuple[str, ...]
    repo_root: str
    brief_sha256: str
    trigger_kind: str
    trigger_key: str
    isolation_mode: str = "strict"
    nonce: str = ""
    _mac: str = field(default="", repr=False, compare=False)


def _grant_mac(g: PolicyAutoGrant) -> str:
    body = json.dumps({
        "caller": g.caller, "operation": g.operation, "guests": list(g.guests), "repo_root": g.repo_root,
        "brief_sha256": g.brief_sha256, "trigger_kind": g.trigger_kind, "trigger_key": g.trigger_key,
        "isolation_mode": g.isolation_mode, "nonce": g.nonce,
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(_GRANT_HMAC_KEY, body, hashlib.sha256).hexdigest()

def _mint_policy_auto_grant(*, caller: str, guests: list[str], real_repo: Path, brief: str, trigger_kind: str, trigger_key: str) -> PolicyAutoGrant:
    nonce = secrets.token_hex(16)
    base = PolicyAutoGrant(caller, "one_shot", tuple(guests), str(real_repo), hashlib.sha256(brief.encode("utf-8")).hexdigest(), trigger_kind, trigger_key, "strict", nonce)
    _ACTIVE_GRANT_NONCES.add(nonce)
    return replace(base, _mac=_grant_mac(base))

def verify_policy_auto_grant(grant: Any, *, caller: str, guests: list[str], repo_root: Path, brief: str, isolation_mode: str = "strict") -> None:
    """Verify and consume a single-use in-process HMAC-signed PolicyAutoGrant before provider dispatch."""
    if not isinstance(grant, PolicyAutoGrant) or not isinstance(grant._mac, str) or not grant._mac or not hmac.compare_digest(grant._mac, _grant_mac(grant)):
        raise CallerPolicyError("missing, invalid, or tampered in-process PolicyAutoGrant")
    if grant.operation != "one_shot" or grant.isolation_mode != "strict" or isolation_mode != "strict":
        raise CallerPolicyError("PolicyAutoGrant requires strict one_shot isolation")
    if grant.caller != caller or grant.guests != tuple(guests) or grant.repo_root != os.path.realpath(str(repo_root)):
        raise CallerPolicyError("PolicyAutoGrant caller, guests, or repo_root mismatch")
    if grant.brief_sha256 != hashlib.sha256(brief.encode("utf-8")).hexdigest():
        raise CallerPolicyError("PolicyAutoGrant brief digest mismatch (unrelated brief rejected)")
    if not grant.nonce or grant.nonce not in _ACTIVE_GRANT_NONCES:
        raise CallerPolicyError("PolicyAutoGrant already consumed (replay refused)")
    _ACTIVE_GRANT_NONCES.remove(grant.nonce)

class PolicyAutoSkipError(CallerPolicyError):
    def __init__(self, skip_reason: str, message: str) -> None:
        super().__init__(message)
        self.skip_reason = skip_reason

def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def read_regular_file_nofollow(path: Path, *, missing_reason: str, error_reason: str, label: str) -> str:
    """Open and read a regular UTF-8 file via O_NOFOLLOW; refuse symlinks and non-regular files."""
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError as exc:
        raise PolicyAutoSkipError(missing_reason, f"{label} not found: {path}") from exc
    except OSError as exc:
        raise PolicyAutoSkipError(error_reason, f"refusing symlinked or unreadable {label}: {path}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PolicyAutoSkipError(error_reason, f"{label} must be a regular file: {path}")
        with os.fdopen(fd, "rb") as fh:
            fd, raw = -1, fh.read()
    finally:
        if fd >= 0:
            os.close(fd)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PolicyAutoSkipError(error_reason, f"{label} is not valid UTF-8: {path}") from exc

def _parse_json_object(text: str, label: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise PolicyAutoSkipError("invalid_trigger", f"{label} is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise PolicyAutoSkipError("invalid_trigger", f"{label} must be a JSON object")
    return parsed

def _strict_non_empty_str_options(raw_opts: Any) -> list[str]:
    if not isinstance(raw_opts, list):
        return []
    out: list[str] = []
    for item in raw_opts:
        if not isinstance(item, str) or not (cleaned := item.strip()) or cleaned in out:
            return []
        out.append(cleaned)
    return out

def _req_path(val: Any, label: str) -> Path:
    if isinstance(val, (Path, str)) and str(val).strip():
        return val if isinstance(val, Path) else Path(val.strip())
    raise PolicyAutoSkipError("invalid_trigger", f"{label} must be a non-empty path")

def _extract_aurora_item_options(data: dict[str, Any], item_id: str | None) -> tuple[str, list[str]]:
    if not isinstance((items := data.get("items")), list):
        return "", []
    raw_sess = data.get("sessions")
    high_risk = {x for s in (raw_sess if isinstance(raw_sess, list) else ()) if isinstance(s, dict) and s.get("task_class") in {"deep_reasoning", "linchpin"} for x in (s.get("items") or ()) if isinstance(x, str)}
    cands = [(it, opts) for it in items if isinstance(it, dict) and it.get("tweak_likelihood") == "high" and len(opts := _strict_non_empty_str_options(it.get("alternatives"))) >= 2]
    if item_id is not None:
        cands = [(it, opts) for it, opts in cands if it.get("id") == item_id]
    if not cands:
        return "", []
    chosen, opts = next(((it, o) for it, o in cands if it.get("id") in high_risk), cands[0])
    parts = [chosen.get(k).strip() for k in ("title", "why", "deliverable") if isinstance(chosen.get(k), str) and chosen.get(k).strip()]
    return (": ".join(parts[:2]) if parts else ""), opts

def _extract_design_options(data: dict[str, Any], item_id: str | None = None) -> tuple[str, list[str]]:
    if item_id is not None:
        return _extract_aurora_item_options(data, item_id)
    dc = data.get("design_comparison")
    question = dc.get("question").strip() if isinstance(dc, dict) and isinstance(dc.get("question"), str) else ""
    options = _strict_non_empty_str_options(dc.get("options")) if isinstance(dc, dict) else []
    if len(options) < 2:
        options = next((cand for k in ("design_options", "architecture_options", "options") if len(cand := _strict_non_empty_str_options(data.get(k))) >= 2), options)
    if len(options) < 2:
        a_q, a_opts = _extract_aurora_item_options(data, None)
        if len(a_opts) >= 2:
            return question or a_q, a_opts
    if not question:
        dq, oqs = data.get("design_question"), data.get("open_questions")
        question = dq.strip() if isinstance(dq, str) and dq.strip() else (oqs[0].strip() if isinstance(oqs, list) and oqs and isinstance(oqs[0], str) else "")
    return question, options

def _brief_key(trigger_kind: str, brief: str) -> str:
    return f"{trigger_kind}:{hashlib.sha256(brief.encode('utf-8')).hexdigest()[:24]}"

def _read_trigger_file(path: Path, label: str) -> str:
    return read_regular_file_nofollow(path, missing_reason="invalid_trigger", error_reason="invalid_trigger", label=label)

def _validate_design_comparison(artifact: Any, paths: list[Path]) -> tuple[str, str]:
    item_id: str | None = None
    if isinstance(artifact, dict) and "spec" in artifact:
        path, raw_id = _req_path(artifact.get("spec"), "spec"), artifact.get("item_id")
        if raw_id is not None and (not isinstance(raw_id, str) or not raw_id.strip()):
            raise PolicyAutoSkipError("invalid_trigger", "design_comparison item_id must be a non-empty string")
        item_id = raw_id.strip() if isinstance(raw_id, str) else None
    else:
        path = _req_path(artifact, "spec artifact")
    path = path / "spec.json" if path.is_dir() else path
    paths.append(path)
    data = _parse_json_object(_read_trigger_file(path, "spec artifact"), "spec artifact")
    goal_raw = data.get("goal") or data.get("title") or data.get("slug")
    goal = goal_raw.strip() if isinstance(goal_raw, str) else ""
    question, options = _extract_design_options(data, item_id=item_id)
    if not goal or len(options) < 2:
        raise PolicyAutoSkipError("invalid_trigger", "design_comparison requires goal and at least 2 distinct non-empty string options")
    brief = f"Neutral design comparison.\nGoal: {goal[:400]}\nQuestion: {(question or 'Compare the candidate options and risks.')[:400]}\n" + "\n".join(f"- Option {i + 1}: {opt[:300]}" for i, opt in enumerate(options[:5]))
    return _brief_key("design_comparison", brief), brief

def _validate_review_pair(artifact: dict[str, Any], paths: list[Path]) -> tuple[str, str]:
    pa, pb = _req_path(artifact.get("findings_a"), "findings_a"), _req_path(artifact.get("findings_b"), "findings_b")
    paths.extend([pa, pb])
    ta, tb = _read_trigger_file(pa, "findings_a").strip(), _read_trigger_file(pb, "findings_b").strip()
    if not ta or not tb or os.path.realpath(str(pa)) == os.path.realpath(str(pb)) or ta == tb:
        raise PolicyAutoSkipError("invalid_trigger", "review_inquiry requires two distinct non-empty findings files with differing content")
    if not (_REVIEW_MARKER_RE.search(ta) and _REVIEW_MARKER_RE.search(tb)):
        raise PolicyAutoSkipError("invalid_trigger", "review_inquiry files must contain structured review finding markers")
    first, second = sorted([ta[:1200], tb[:1200]])
    brief = f"Neutral review dispute inquiry.\nReviewer A:\n{first}\n\nReviewer B:\n{second}"
    return _brief_key("review_inquiry", brief), brief

def _validate_review_findings(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PolicyAutoSkipError("invalid_trigger", "review artifact findings must be a list")
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append(item.strip()[:300])
        elif isinstance(item, dict) and any(isinstance(v, str) and v.strip() for v in item.values()):
            out.append(json.dumps(item, sort_keys=True)[:300])
        else:
            raise PolicyAutoSkipError("invalid_trigger", "review artifact findings entries must be non-empty strings or dicts")
    return out

def _validate_review_inquiry(artifact: Any, paths: list[Path]) -> tuple[str, str]:
    if isinstance(artifact, dict) and ("findings_a" in artifact or "findings_b" in artifact):
        return _validate_review_pair(artifact, paths)
    path = _req_path(artifact, "review artifact")
    paths.append(path)
    data = _parse_json_object(_read_trigger_file(path, "review artifact"), "review artifact")
    siblings = data.get("sibling_artifacts") or data.get("source_files") or []
    if not isinstance(siblings, list):
        raise PolicyAutoSkipError("invalid_trigger", "review artifact sibling_artifacts must be a list")
    for sib in siblings:
        sp = _req_path(sib, "sibling artifact")
        sp = sp if sp.is_absolute() else path.parent / sp
        paths.append(sp)
        _read_trigger_file(sp, "sibling artifact")
    if any(data.get(k) is not None and not isinstance(data.get(k), str) for k in ("dispute", "question")):
        raise PolicyAutoSkipError("invalid_trigger", "review artifact dispute/question must be a string")
    dispute, findings = (data.get("dispute") or data.get("question") or "").strip(), sorted(_validate_review_findings(data.get("findings")))
    if not findings:
        raise PolicyAutoSkipError("invalid_trigger", "review artifact must contain non-empty findings")
    brief = f"Neutral review inquiry.\nDispute: {(dispute or 'Assess finding validity and severity.')[:400]}\n" + "\n".join(f"- {f}" for f in findings[:6])
    return _brief_key("review_inquiry", brief), brief

def _extract_wa_md_fields(text: str) -> tuple[str, str, str]:
    fields: dict[str, list[str]] = {"src": [], "verdict": [], "rat": []}
    cur: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if (m := _WA_INLINE_RE.match(line)):
            fields[_WA_GROUP[m.group(1).lower()]].append(m.group(2).strip())
            cur = None
        elif (hm := _WA_HEADING_RE.match(line)):
            cur = _WA_GROUP[hm.group(1).lower()]
        elif line.startswith("#"):
            cur = None
        elif cur and line:
            fields[cur].append(line)
    src, vm, rat = " ".join(fields["src"]).strip(), _VERDICT_RE.search(" ".join(fields["verdict"])), " ".join(fields["rat"]).strip()
    if not (src and vm and rat):
        raise PolicyAutoSkipError("invalid_trigger", "worth-adopting text lacks non-empty structured source, verdict, and rationale fields")
    return src, vm.group(1), rat

def _validate_worth_adopting(artifact: Any, paths: list[Path]) -> tuple[str, str]:
    path = _req_path(artifact, "worth-adopting artifact")
    suffix = path.suffix.lower()
    if suffix not in {".json", ".md", ".txt"}:
        raise PolicyAutoSkipError("invalid_trigger", f"worth-adopting artifact must be .json, .md, or .txt, got {suffix!r}")
    paths.append(path)
    text = _read_trigger_file(path, "worth-adopting artifact")
    if suffix == ".json":
        data = _parse_json_object(text, "worth-adopting artifact")
        src_raw = data.get("source") or data.get("url") or data.get("title")
        source = src_raw.strip() if isinstance(src_raw, str) else ""
        proposals = [p.strip() for p in data["proposals"] if isinstance(p, str) and p.strip()] if isinstance(data.get("proposals"), list) else []
        verdict = data["verdict"].strip().upper() if isinstance(data.get("verdict"), str) else ""
        rationale = data["rationale"].strip() if isinstance(data.get("rationale"), str) else ""
        if not source or (not proposals and not (verdict in {"ADOPT", "TRIAL", "PARK", "DROP"} and rationale)):
            raise PolicyAutoSkipError("invalid_trigger", "worth-adopting JSON lacks source and proposals/verdict")
        body = "\n".join(f"- {p[:300]}" for p in proposals[:5]) if proposals else rationale[:500]
        brief = f"Neutral worth-adopting challenge.\nSource: {source[:300]}\nVerdict: {verdict or 'PENDING'}\n{body}"
        return _brief_key("worth_adopting_challenge", brief), brief
    src, verdict, rat = _extract_wa_md_fields(text)
    brief = f"Neutral worth-adopting challenge.\nSource: {src[:300]}\nVerdict: {verdict}\nRationale: {rat[:1000]}"
    return _brief_key("worth_adopting_challenge", brief), brief

def _strict_int(val: Any, name: str, *, default: int = 0) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int):
        raise PolicyAutoSkipError("invalid_trigger", f"stuck_diagnosis field {name!r} must be a strict int")
    return val

def _validate_stuck_closeout(plan_dir: Path, session_id: str, paths: list[Path]) -> None:
    cp = plan_dir / "_closeouts" / f"{session_id}.json"
    if not (cp.exists() or cp.is_symlink()):
        return
    paths.append(cp)
    res_raw = _parse_json_object(_read_trigger_file(cp, "closeout"), "closeout").get("result")
    if not isinstance(res_raw, str) or not res_raw.strip() or res_raw.strip().upper() == "BLOCKED":
        raise PolicyAutoSkipError("invalid_trigger", f"session {session_id!r} closeout is missing result or BLOCKED")

def _validate_stuck_record(rec: Any, artifact: dict[str, Any], session_id: str, cur_clears: int) -> tuple[str, str, int, int, int]:
    if not isinstance(rec, dict) or rec.get("armable") is not True or not isinstance(rec.get("sig"), str) or not rec["sig"].strip():
        raise PolicyAutoSkipError("invalid_trigger", f"session {session_id!r} has no armable stuck record")
    if cur_clears > 0 and _strict_int(rec.get("halt_clears"), "rec.halt_clears", default=-1) != cur_clears:
        raise PolicyAutoSkipError("invalid_trigger", f"session {session_id!r} stuck record predates halt clear")
    consecutive, tech_consecutive, attempts = _strict_int(rec.get("consecutive"), "consecutive"), _strict_int(rec.get("technical_consecutive"), "technical_consecutive"), _strict_int(rec.get("attempts"), "attempts")
    cls, excl = (rec.get("class") if isinstance(rec.get("class"), str) else ""), rec.get("council_exclusion")
    if cls == "review-findings":
        if artifact.get("stagnation_or_dissent") is not True or consecutive < 2 or excl not in (None, "", "excluded_non_technical"):
            raise PolicyAutoSkipError("invalid_trigger", f"session {session_id!r} review-findings stagnation criteria not met")
    elif excl or consecutive < 2 or tech_consecutive < 2:
        raise PolicyAutoSkipError("invalid_trigger", f"session {session_id!r} excluded or has fewer than 2 technical failures")
    return rec["sig"].strip(), cls or "unknown", consecutive, tech_consecutive, attempts

def _validate_stuck_diagnosis(artifact: Any, paths: list[Path]) -> tuple[str, str]:
    if not isinstance(artifact, dict) or not artifact.get("plan_dir") or not isinstance(artifact.get("session_id"), str):
        raise PolicyAutoSkipError("invalid_trigger", "stuck_diagnosis requires plan_dir and session_id")
    session_id = artifact["session_id"].strip()
    if not session_id or ".." in session_id or not _SESSION_ID_RE.fullmatch(session_id):
        raise PolicyAutoSkipError("invalid_trigger", f"invalid session_id {session_id!r}")
    plan_dir = _req_path(artifact["plan_dir"], "plan_dir")
    rs_path = plan_dir / "run_state.json"
    paths.append(rs_path)
    state = _parse_json_object(_read_trigger_file(rs_path, "run_state.json"), "run_state.json")
    if "halt" in state and not (isinstance(state["halt"], dict) and state["halt"].get("set") is False):
        raise PolicyAutoSkipError("invalid_trigger", "stuck_diagnosis refused while plan is halted")
    hc_map = state.get("halt_clears")
    cur_clears = _strict_int(hc_map.get(session_id), "halt_clears") if isinstance(hc_map, dict) and session_id in hc_map else 0
    rec = state["stuck"].get(session_id) if isinstance(state.get("stuck"), dict) else None
    sig, cls, consecutive, tech_consecutive, attempts = _validate_stuck_record(rec, artifact, session_id, cur_clears)
    _validate_stuck_closeout(plan_dir, session_id, paths)
    start = max(1, attempts - consecutive + 1) if attempts > 0 and consecutive > 0 else 1
    matches = consecutive if cls == "review-findings" else tech_consecutive
    locus = str(rec.get("locus") or "").strip()[:400] if isinstance(rec, dict) else ""
    kind_label = "review-findings stagnation" if cls == "review-findings" else "technical failure"
    brief = (
        f"Session {session_id}: Repeated {kind_label} ({matches} consecutive matches, class={cls}, sig={sig}).\n"
        f"Normalised locus:\n{locus}\nTask: provide ONE falsifiable root-cause diagnosis and ONE concrete test that confirms or disconfirms it. "
        "Diagnosis only: do not edit files, invoke another executor, clear a halt, or bypass verification."
    )
    return f"stuck_diagnosis:{session_id}:{sig}:{start}", brief

def validate_trigger_and_derive_brief(trigger_kind: str, trigger_artifact: Any, *, proposed_brief: str | None = None, artifact_paths: list[Path] | None = None) -> tuple[str, str]:
    """Validate an authentic on-disk trigger artifact and derive a neutral source-only brief."""
    fn = {"design_comparison": _validate_design_comparison, "review_inquiry": _validate_review_inquiry, "worth_adopting_challenge": _validate_worth_adopting, "stuck_diagnosis": _validate_stuck_diagnosis}.get(trigger_kind)
    if fn is None:
        raise PolicyAutoSkipError("invalid_trigger", f"unsupported trigger_kind {trigger_kind!r}")
    collected: list[Path] = []
    key, brief = fn(trigger_artifact, collected)
    if artifact_paths is not None:
        artifact_paths.extend(collected)
    if proposed_brief is not None and proposed_brief.strip() != brief.strip():
        raise PolicyAutoSkipError("invalid_trigger", "caller-supplied brief does not match trigger-derived neutral brief")
    return key, brief

def _trigger_ledger_key(caller: str, real_repo: Path, trigger_key: str) -> str:
    return hashlib.sha256(f"{caller}\0{real_repo}\0{trigger_key}".encode("utf-8")).hexdigest()

def _read_triggers_locked(dir_fd: int) -> dict[str, Any]:
    try:
        fd = os.open(AUTO_TRIGGERS_FILENAME, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0), dir_fd=dir_fd)
    except FileNotFoundError:
        return {"schema": TRIGGER_LEDGER_SCHEMA, "entries": {}}
    except OSError as exc:
        raise PrivacyGateError(f"unreadable or symlinked trigger ledger: {exc}") from exc
    with os.fdopen(fd, "rb") as fh:
        _check_regular_owned_file(os.fstat(fh.fileno()), "trigger ledger")
        raw = fh.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise CallerPolicyError(f"corrupt trigger ledger: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != TRIGGER_LEDGER_SCHEMA or not isinstance(data.get("entries"), dict):
        raise CallerPolicyError("invalid trigger ledger schema")
    return data

def _write_triggers_locked(dir_fd: int, data: dict[str, Any]) -> None:
    tmp_name = _validate_filename(f".{AUTO_TRIGGERS_FILENAME}.{secrets.token_hex(6)}.tmp", "trigger temp")
    payload = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=dir_fd)  # single-writer: exclusive file_lock # path-contained: validated temp in O_NOFOLLOW dir_fd
    try:
        os.write(fd, payload)
        os.fchmod(fd, 0o600)
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp_name, dir_fd=dir_fd)
        raise
    os.close(fd)
    os.replace(tmp_name, AUTO_TRIGGERS_FILENAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)  # single-writer: exclusive file_lock

def trigger_consumed(real_repo: Path, real_state: Path, caller: str, trigger_key: str) -> bool:
    with file_lock(real_state / AUTO_TRIGGERS_FILENAME, repo_root=real_repo) as dir_fd:
        return _trigger_ledger_key(caller, real_repo, trigger_key) in _read_triggers_locked(dir_fd)["entries"]

def claim_trigger(real_repo: Path, real_state: Path, caller: str, trigger_kind: str, trigger_key: str) -> None:
    entry_key = _trigger_ledger_key(caller, real_repo, trigger_key)
    with file_lock(real_state / AUTO_TRIGGERS_FILENAME, repo_root=real_repo) as dir_fd:
        data = _read_triggers_locked(dir_fd)
        if entry_key in data["entries"]:
            raise PolicyAutoSkipError("trigger_already_consumed", f"trigger already consumed for {caller}:{trigger_kind}")
        data["entries"][entry_key] = {"ts": utc_now(), "caller": caller, "trigger_kind": trigger_kind}
        _write_triggers_locked(dir_fd, data)

def release_trigger(real_repo: Path, real_state: Path, caller: str, trigger_key: str) -> None:
    entry_key = _trigger_ledger_key(caller, real_repo, trigger_key)
    with file_lock(real_state / AUTO_TRIGGERS_FILENAME, repo_root=real_repo) as dir_fd:
        data = _read_triggers_locked(dir_fd)
        if entry_key in data["entries"]:
            del data["entries"][entry_key]
            _write_triggers_locked(dir_fd, data)

def _sanitize_caller(caller: str | None) -> str | None:
    if caller is None:
        return None
    from callers import ALLOWED_CALLERS  # noqa: PLC0415
    norm = caller.strip().lower() if isinstance(caller, str) else ""
    return norm if norm in ALLOWED_CALLERS else "unlisted"

def _sanitize_egress_reason(reason: str | None) -> str | None:
    return None if reason is None else next((code for needle, code in _EGRESS_REASON_MAP if needle in str(reason).lower()), "egress_blocked")

def _normalize_state_target(state_root: Path | None) -> Path:
    raw_target = default_state_root() if state_root is None else state_root
    if ".." in Path(raw_target).parts:
        raise PrivacyGateError(f"state_root must not contain '..': {raw_target}")
    return Path(os.path.abspath(os.path.expanduser(str(raw_target))))

def _open_events_fd(dir_fd: int, name: str = AUTO_EVENTS_FILENAME, flags: int = os.O_WRONLY | os.O_CREAT | os.O_APPEND) -> int:
    try:
        ev_fd = os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=dir_fd)  # single-writer: caller holds flock or probes 0 bytes # path-contained: constant filename in O_NOFOLLOW dir_fd
    except OSError as exc:
        raise PrivacyGateError(f"audit log {name} is not writable: {exc}") from exc
    try:
        _check_regular_owned_file(os.fstat(ev_fd), name)
    except BaseException:
        os.close(ev_fd)
        raise
    return ev_fd

def verify_auto_events_writable(state_root: Path | None, repo_root: Path) -> None:
    """Verify state_root, auto_events.ndjson, and its .lock file are private, non-symlinked, and writable before dispatch."""
    real_repo = Path(os.path.realpath(str(repo_root))) if isinstance(repo_root, Path) else Path(os.path.realpath(str(Path.cwd())))
    dir_fd, _ = _open_private_dir_fd(_normalize_state_target(state_root), real_repo=real_repo, create=True)
    try:
        os.close(_open_events_fd(dir_fd, f"{AUTO_EVENTS_FILENAME}.lock", os.O_CREAT | os.O_RDWR))
        os.close(_open_events_fd(dir_fd))
    finally:
        os.close(dir_fd)

def append_auto_event(
    *, state_root: Path | None, repo_root: Path, caller: str | None, trigger_kind: str,
    budget_token: str | None, status: str, providers_called: int, guests: list[str],
    egress_cleared: bool, egress_violation_reason: str | None, restricted_hit: bool,
    google_opt_in_verified: bool, skip_reason: str | None, synthetic: bool = False,
) -> Path:
    """Append one metadata-only record to <state_root>/auto_events.ndjson under flock (0600)."""
    real_repo = Path(os.path.realpath(str(repo_root))) if isinstance(repo_root, Path) else Path(os.path.realpath(str(Path.cwd())))
    dir_fd, real_state = _open_private_dir_fd(_normalize_state_target(state_root), real_repo=real_repo, create=True)
    lock_fd: int | None = None
    eff_token = budget_token if (isinstance(budget_token, str) and budget_token.strip()) else (os.environ.get(COUNCIL_BUDGET_TOKEN_ENV) or "").strip()
    record = {
        "ts": utc_now(), "caller": _sanitize_caller(caller), "dispatch_mode": "policy-auto",
        "trigger_kind": trigger_kind if trigger_kind in _ALLOWED_TRIGGER_KINDS else "unlisted",
        "budget_id_hash": hashlib.sha256(eff_token.encode("utf-8")).hexdigest()[:16] if eff_token else None,
        "status": status if status in {"ok", "partial", "error", "skipped"} else "error",
        "providers_called": int(providers_called),
        "guests": [g if (isinstance(g, str) and g in SUPPORTED_GUESTS) else "unlisted" for g in guests],
        "egress_cleared": bool(egress_cleared), "egress_violation_reason": _sanitize_egress_reason(egress_violation_reason),
        "restricted_hit": bool(restricted_hit), "google_opt_in_verified": bool(google_opt_in_verified),
        "skip_reason": (skip_reason if skip_reason in _ALLOWED_SKIP_REASONS else "other") if skip_reason is not None else None,
        "synthetic": bool(synthetic),
    }
    line = (json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        lock_fd = _open_events_fd(dir_fd, f"{AUTO_EVENTS_FILENAME}.lock", os.O_CREAT | os.O_RDWR)  # single-writer: exclusive lock file
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            _check_dir_fd_private(dir_fd, real_state)
            ev_fd = _open_events_fd(dir_fd)
            try:
                os.write(ev_fd, line)
                os.fchmod(ev_fd, 0o600)
                os.fsync(ev_fd)
            finally:
                os.close(ev_fd)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(dir_fd)
    return real_state / AUTO_EVENTS_FILENAME
