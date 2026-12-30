#!/usr/bin/env python3
"""Council reviewer adapter for /trust-review (S11).

Wraps `/council` one-shot (`--caller trust-review --one-shot`) with fail-closed
gates, monotonic whole-bundle sanitization, repair continuity, and attestation.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
for _p in (str(HERE), str(SKILL_ROOT / "references" / "scripts"), str(SKILL_ROOT.parent / "council" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import callers as council_callers  # noqa: E402  # ty: ignore[unresolved-import]
import egress_sanitizer  # noqa: E402
import manifest_gate  # noqa: E402
import probe_binary  # noqa: E402  # ty: ignore[unresolved-import]
import providers as council_providers  # noqa: E402  # ty: ignore[unresolved-import]
import review_contract as rc  # noqa: E402
from loop_controller import ReviewerUnavailableError, infer_vendor_family  # noqa: E402

ALLOWED_ONE_SHOT_GUESTS: frozenset[str] = frozenset({"codex", "claude"})
_GUEST_EXPECTED_VENDOR = {"codex": "openai", "claude": "anthropic"}
_ALLOWED_SURFACES, _ALLOWED_FORMATS = frozenset({"both", "excel", "ppt", "doc"}), frozenset({"docx", "pdf", "md", "html"})
_SENSITIVITY_RANK = {"public": 0, "internal": 1, "confidential": 2, "restricted": 3}
_REDACTION_RANK = {"none": 0, "excerpt": 1, "mask": 2, "local-only": 3}
_REDACTION_EXPOSURE = {"none": "full", "excerpt": "excerpt", "mask": "masked-excerpt", "local-only": "redacted"}
_REQUIRED_STR_FIELDS = ("id", "location", "type", "evidence", "suggested_repair")
_WAIVER_REQUIRED = ("owner", "scope", "rationale", "expiry")
_SOURCE_ID_RE, _CLAIM_ID_RE = re.compile(r"^S[0-9]{1,6}$", re.ASCII), re.compile(r"^C[0-9]{1,6}$", re.ASCII)
_DATE_ONLY_RE, _FENCE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII), re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)

def _join(rank: dict[str, int], a: str, b: str) -> str:
    return a if rank[a] >= rank[b] else b
def _as_dict(parent: dict[str, Any], key: str) -> dict[str, Any]:
    val = parent.get(key)
    if val is not None and not isinstance(val, dict):
        raise ReviewerUnavailableError(f"manifest.{key} must be an object")
    return val or {}
def infer_provider_from_model(actual_model: Any) -> tuple[str, str]:
    """Infer (vendor, family) strictly from the actual served model identifier."""
    v, f = infer_vendor_family(actual_model)
    return ("unknown", "unknown") if v in ("unknown", "conflict") else (v, f)
def _parse_iso_expiry(raw: str) -> _dt.datetime | None:
    text = raw.strip()
    try:
        if _DATE_ONLY_RE.match(text):
            d = _dt.date.fromisoformat(text)
            return _dt.datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=_dt.timezone.utc)
        dt = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(_dt.timezone.utc) if dt.tzinfo is not None else None
def _check_waiver_scope(waiver: dict[str, Any], travel_class: str, sensitivity: str, guest: str) -> list[str]:
    vendors = ({guest, _GUEST_EXPECTED_VENDOR.get(guest, "")} - {""}) if guest else set()
    for key, expected in (("travel_class", {travel_class} if travel_class else set()), ("sensitivity", {sensitivity} if sensitivity else set()),
                          ("guest", {guest} if guest else set()), ("provider", vendors)):
        val = waiver.get(key)
        if val is not None and (not isinstance(val, str) or not val.strip() or (expected and val.strip().lower() not in expected)):
            return [f"routing waiver {key} {val!r} incompatible with {sorted(expected)!r}"]
    return []
def _validate_routing_waiver(waiver: Any, travel_class: str, *, sensitivity: str = "", guest: str = "") -> tuple[bool, list[str]]:
    if not isinstance(waiver, dict):
        return False, ["no routing waiver"]
    missing = [k for k in _WAIVER_REQUIRED if not isinstance(waiver.get(k), str) or not waiver[k].strip()]
    if missing:
        return False, [f"routing waiver missing {', '.join(missing)}"]
    exp_dt = _parse_iso_expiry(waiver["expiry"])
    if exp_dt is None or exp_dt < _dt.datetime.now(_dt.timezone.utc):
        return False, [f"routing waiver expiry {waiver['expiry']!r} is malformed or expired"]
    if (rc.waiver_needs_signoff(travel_class) or "signoff" in waiver) and waiver.get("signoff") != "approved":
        return False, ["routing waiver requires signoff='approved'"]
    probs = _check_waiver_scope(waiver, travel_class, sensitivity, guest)
    return (not probs), probs
def _get_routing_waiver(manifest: dict[str, Any]) -> Any:
    r_w, s_w = _as_dict(manifest, "routing").get("waiver"), _as_dict(manifest, "sensitivity").get("waiver")
    if r_w is not None and s_w is not None and r_w != s_w:
        raise ReviewerUnavailableError("conflicting routing waivers in manifest.routing and manifest.sensitivity")
    return r_w if r_w is not None else s_w
def _check_effective_egress(sensitivity: str, redaction: str, *, travel_class: str, waiver: Any, guest: str = "") -> None:
    if sensitivity not in _SENSITIVITY_RANK or redaction not in _REDACTION_RANK:
        raise ReviewerUnavailableError(f"invalid sensitivity/redaction ({sensitivity!r}, {redaction!r})")
    if redaction == "local-only":
        raise ReviewerUnavailableError("local-only redaction: external Council reviewer not permitted")
    if sensitivity == "restricted":
        ok_w, probs = _validate_routing_waiver(waiver, travel_class, sensitivity="restricted", guest=guest)
        if not ok_w:
            raise ReviewerUnavailableError(f"restricted sensitivity blocked without valid routing waiver: {'; '.join(probs)}")
        if not egress_sanitizer.decide_egress("restricted", travel_class, waiver=waiver).get("egress_allowed") or redaction != "mask":
            raise ReviewerUnavailableError(f"restricted egress requires allowed policy and redaction='mask', got {redaction!r}")
    elif sensitivity == "confidential" and redaction == "none":
        ok_w, probs = _validate_routing_waiver(waiver, travel_class, sensitivity="confidential", guest=guest)
        if not ok_w:
            raise ReviewerUnavailableError(f"confidential material cannot use redaction='none' without waiver: {'; '.join(probs)}")
def _check_provider_authorization(guest: Any, allowed_providers: tuple[str, ...] | frozenset[str] | list[str] | None) -> str:
    if not isinstance(guest, str) or not guest.strip():
        raise ReviewerUnavailableError("explicit authorized Council reviewer guest is required")
    norm = guest.strip().lower()
    if norm not in ALLOWED_ONE_SHOT_GUESTS:
        raise ReviewerUnavailableError(f"forbidden provider {guest!r}: allowed {', '.join(sorted(ALLOWED_ONE_SHOT_GUESTS))}")
    if allowed_providers is not None and norm not in {str(p).strip().lower() for p in allowed_providers if str(p).strip()}:
        raise ReviewerUnavailableError(f"provider {norm!r} not in allowed_providers")
    return norm

def _parse_manifest_source(idx: int, s: Any, *, run_max: str, default_red: str) -> tuple[str, tuple[str, str]]:
    if not isinstance(s, dict):
        raise ReviewerUnavailableError(f"manifest.sensitivity.sources[{idx}] must be an object")
    raw_sid, raw_sens, raw_red = s.get("source_id"), s.get("sensitivity"), s.get("redaction")
    sid, s_sens = (raw_sid.strip() if isinstance(raw_sid, str) else ""), (raw_sens.strip().lower() if isinstance(raw_sens, str) else "")
    if not _SOURCE_ID_RE.fullmatch(sid) or s_sens not in _SENSITIVITY_RANK:
        raise ReviewerUnavailableError(f"manifest source {raw_sid!r} has invalid source_id (expected canonical S<n>) or sensitivity {raw_sens!r}")
    if _SENSITIVITY_RANK[s_sens] > _SENSITIVITY_RANK[run_max]:
        raise ReviewerUnavailableError(f"manifest source {sid} sensitivity {s_sens!r} exceeds run_max {run_max!r}")
    if raw_red is None or (isinstance(raw_red, str) and not raw_red.strip()):
        return sid, (s_sens, default_red)
    if isinstance(raw_red, str) and raw_red.strip().lower() in _REDACTION_RANK:
        return sid, (s_sens, _join(_REDACTION_RANK, default_red, raw_red.strip().lower()))
    raise ReviewerUnavailableError(f"manifest source {sid} has invalid redaction {raw_red!r}")

def _parse_manifest_policy(manifest: dict[str, Any], *, guest: str = "") -> tuple[str, str, str, Any, dict[str, tuple[str, str]]]:
    sens = _as_dict(manifest, "sensitivity")
    travel_class = str(_as_dict(manifest, "travel_class").get("effective") or "").strip().lower()
    run_max, raw_def = str(sens.get("run_max") or "").strip().lower(), sens.get("redaction_default")
    if raw_def is not None and not isinstance(raw_def, str):
        raise ReviewerUnavailableError("manifest.sensitivity.redaction_default must be a string")
    default_red = raw_def.strip().lower() if isinstance(raw_def, str) and raw_def.strip() else ("mask" if run_max in ("confidential", "restricted") else "excerpt")
    waiver = _get_routing_waiver(manifest)
    _check_effective_egress(run_max, default_red, travel_class=travel_class, waiver=waiver, guest=guest)
    sources = sens.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ReviewerUnavailableError("manifest.sensitivity.sources must be a non-empty list")
    src_policy: dict[str, tuple[str, str]] = {}
    for idx, s in enumerate(sources):
        sid, pol = _parse_manifest_source(idx, s, run_max=run_max, default_red=default_red)
        if sid in src_policy:
            raise ReviewerUnavailableError(f"duplicate source_id {sid!r} in manifest.sensitivity.sources")
        src_policy[sid] = pol
    return run_max, default_red, travel_class, waiver, src_policy

def _assert_manifests_consistent(bound: dict[str, Any], active: dict[str, Any]) -> None:
    if not isinstance(bound, dict) or not isinstance(active, dict):
        raise ReviewerUnavailableError("manifest conflict: both bound and active manifests must be objects")
    b_tc, a_tc = str(_as_dict(bound, "travel_class").get("effective") or "").strip().lower(), str(_as_dict(active, "travel_class").get("effective") or "").strip().lower()
    b_r, a_r = _as_dict(bound, "routing"), _as_dict(active, "routing")
    if (b_tc != a_tc or _as_dict(bound, "sensitivity") != _as_dict(active, "sensitivity") or bool(b_r.get("local_only")) != bool(a_r.get("local_only"))
            or bool(b_r.get("no_upload")) != bool(a_r.get("no_upload")) or b_r.get("waiver") != a_r.get("waiver")):
        raise ReviewerUnavailableError("manifest conflict: bound adapter policy differs from active run manifest")

def _check_dispatch_privacy(privacy: council_providers.PrivacyConfig | None) -> None:
    if privacy is None:
        raise ReviewerUnavailableError("council privacy configuration missing")
    try:
        council_providers.validate_privacy_config(privacy)
        council_callers.assert_not_recursive()
    except council_providers.CouncilError as exc:
        raise ReviewerUnavailableError(f"council privacy/recursion gate blocked: {exc}") from exc
    if privacy.brief_approved is not True or privacy.payload_clearance_token != council_providers.NON_CONFIDENTIAL_TOKEN:
        raise ReviewerUnavailableError("council brief approval or payload clearance token missing/invalid")

def check_dispatch_gates(manifest: dict[str, Any], *, guest: Any, privacy: council_providers.PrivacyConfig | None,
                         allowed_providers: tuple[str, ...] | frozenset[str] | list[str] | None = None, no_upload: bool = False) -> str:
    """Enforce manifest, travel class, sensitivity, redaction, no-upload and provider gates."""
    if not isinstance(manifest, dict):
        raise ReviewerUnavailableError("manifest missing: cannot dispatch Council reviewer")
    verdict = manifest_gate.gate(manifest)
    if verdict.get("status") != "ok":
        raise ReviewerUnavailableError(f"manifest gate blocked: {verdict.get('reason', 'invalid manifest')}")
    routing = _as_dict(manifest, "routing")
    if bool(routing.get("local_only")) or no_upload or bool(routing.get("no_upload")):
        raise ReviewerUnavailableError("local-only/no-upload mode: external Council reviewer not permitted")
    norm_guest = _check_provider_authorization(guest, allowed_providers)
    _parse_manifest_policy(manifest, guest=norm_guest)
    _check_dispatch_privacy(privacy)
    return norm_guest

def _resolve_override_policy(label: str, entry: dict[str, Any], base_pol: tuple[str, str], *, run_max: str) -> tuple[str, str]:
    eff_s, eff_r = base_pol
    for key, rank, cur in (("sensitivity", _SENSITIVITY_RANK, eff_s), ("redaction", _REDACTION_RANK, eff_r)):
        raw = entry.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        if not isinstance(raw, str) or raw.strip().lower() not in rank:
            raise ReviewerUnavailableError(f"{label} has invalid {key} {raw!r}")
        val = raw.strip().lower()
        if rank[val] < rank[cur]:
            raise ReviewerUnavailableError(f"{label} cannot downgrade {key} {cur!r} -> {val!r}")
        eff_s, eff_r = (val, eff_r) if key == "sensitivity" else (eff_s, val)
    if _SENSITIVITY_RANK[eff_s] > _SENSITIVITY_RANK[run_max]:
        raise ReviewerUnavailableError(f"{label} sensitivity {eff_s!r} exceeds manifest run_max {run_max!r}")
    return eff_s, eff_r

def _prepare_evidence_items(approved_evidence: list[dict[str, Any]], src_policy: dict[str, tuple[str, str]],
                            *, run_max: str, travel_class: str, waiver: Any, guest: str) -> tuple[list[tuple[str, str, str]], dict[str, tuple[str, str]]]:
    parsed, evidence_policy = [], {}
    for idx, item in enumerate(approved_evidence):
        if not isinstance(item, dict):
            raise ReviewerUnavailableError(f"approved_evidence[{idx}] must be an object")
        raw_sid, raw_excerpt, raw_loc = item.get("source_id"), item.get("excerpt"), item.get("locator")
        sid = raw_sid.strip() if isinstance(raw_sid, str) else ""
        if not _SOURCE_ID_RE.fullmatch(sid) or sid not in src_policy:
            raise ReviewerUnavailableError(f"invalid or undeclared source_id {raw_sid!r}: expected canonical S<n> in manifest")
        if not isinstance(raw_excerpt, str) or not raw_excerpt.strip() or (raw_loc is not None and not isinstance(raw_loc, str)):
            raise ReviewerUnavailableError(f"approved evidence entry {sid} missing non-empty excerpt or valid locator")
        pol = _resolve_override_policy(f"source {sid}", item, src_policy[sid], run_max=run_max)
        prev = evidence_policy.get(sid)
        evidence_policy[sid] = pol if prev is None else (_join(_SENSITIVITY_RANK, prev[0], pol[0]), _join(_REDACTION_RANK, prev[1], pol[1]))
        parsed.append((sid, (raw_loc or "").strip(), raw_excerpt.strip()))
    for es, er in evidence_policy.values():
        _check_effective_egress(es, er, travel_class=travel_class, waiver=waiver, guest=guest)
    return parsed, evidence_policy

def _assert_no_banned_tokens(text: str, banned_tokens: tuple[str, ...]) -> None:
    lowered, compact = text.lower(), " ".join(text.lower().split())
    for tok in banned_tokens:
        if isinstance(tok, str) and tok.strip() and (tok.strip().lower() in lowered or " ".join(tok.strip().lower().split()) in compact):
            raise ReviewerUnavailableError(f"banned token {tok!r} survived prompt sanitization")
def _sanitize_text(text: str, *, sensitivity: str, redaction: str, banned_tokens: tuple[str, ...] = ()) -> tuple[str, str]:
    if redaction == "local-only":
        raise ReviewerUnavailableError("source marked local-only cannot be included in external prompt")
    mode = egress_sanitizer.MODE_MASK_REQUIRED if (sensitivity in ("confidential", "restricted") or redaction == "mask") else egress_sanitizer.MODE_ALLOW_LIGHT
    res = egress_sanitizer.EgressSanitizer(banned_tokens=banned_tokens).sanitize(text, sensitivity=sensitivity, mode=mode)
    if res.blocked or res.skipped:
        raise ReviewerUnavailableError(f"redaction guard blocked prompt text ({res.block_reason})")
    return res.egressed_query, ("masked-excerpt" if mode == egress_sanitizer.MODE_MASK_REQUIRED else _REDACTION_EXPOSURE.get(redaction, "excerpt"))
def _hash_artifact_state(state: Any, artifact_path: str | None = None) -> str:
    payload: dict[str, Any] = {"state": state, **({"file_sha256": rc.sha256_file(artifact_path)} if artifact_path and os.path.isfile(artifact_path) else {})}
    return rc.sha256_text(json.dumps(payload, sort_keys=True, default=str))

def _parse_claim_entry(idx: int, cl: Any, default_file: str) -> tuple[str, str, str, str, str]:
    if not isinstance(cl, dict):
        raise ReviewerUnavailableError(f"claim[{idx}] must be an object")
    raw_cid, raw_loc = cl.get("claim_id") if cl.get("claim_id") is not None else cl.get("id"), cl.get("locator") if cl.get("locator") is not None else cl.get("location")
    raw_text, raw_src, raw_file = cl.get("text") if cl.get("text") is not None else cl.get("claim_text"), cl.get("source_id") if cl.get("source_id") is not None else cl.get("source"), cl.get("file")
    if not isinstance(raw_cid, str) or not _CLAIM_ID_RE.fullmatch(raw_cid.strip()):
        raise ReviewerUnavailableError(f"claim[{idx}] has invalid claim_id {raw_cid!r}: expected canonical C<n>")
    if not isinstance(raw_loc, str) or not raw_loc.strip() or not isinstance(raw_text, str) or not raw_text.strip():
        raise ReviewerUnavailableError(f"claim {raw_cid.strip()} missing non-empty locator or text")
    if (raw_src is not None and not isinstance(raw_src, str)) or (raw_file is not None and not isinstance(raw_file, str)):
        raise ReviewerUnavailableError(f"claim {raw_cid.strip()} source_id/file must be strings")
    return raw_cid.strip(), raw_loc.strip(), (raw_src or "").strip(), raw_text.strip(), (raw_file or "").strip() or default_file

def _prepare_claims(claims: list[dict[str, Any]] | None, evidence_policy: dict[str, tuple[str, str]],
                    *, run_max: str, default_redaction: str, travel_class: str, waiver: Any, guest: str, default_file: str) -> list[tuple[Any, ...]]:
    if claims is not None and not isinstance(claims, list):
        raise ReviewerUnavailableError("claims must be a list of claim objects")
    prepared, seen_cids = [], set()
    for idx, cl in enumerate(claims or []):
        cid, raw_loc, src, raw_text, cfile = _parse_claim_entry(idx, cl, default_file)
        if cid in seen_cids:
            raise ReviewerUnavailableError(f"duplicate claim_id {cid!r} in claims")
        seen_cids.add(cid)
        covered = bool(src and src in evidence_policy)
        base = (_join(_SENSITIVITY_RANK, run_max, evidence_policy[src][0]), _join(_REDACTION_RANK, default_redaction, evidence_policy[src][1])) if covered else (run_max, default_redaction)
        es, er = _resolve_override_policy(f"claim {cid}", cl, base, run_max=run_max)
        if er == "local-only":
            raise ReviewerUnavailableError(f"claim {cid} marked local-only cannot be included in external prompt")
        if covered:
            _check_effective_egress(es, er, travel_class=travel_class, waiver=waiver, guest=guest)
        prepared.append((cid, raw_loc, src, raw_text, cfile, covered, es, er))
    return prepared

def _bundle_ceiling(run_max: str, default_red: str, src_policy: dict[str, tuple[str, str]],
                    evidence_policy: dict[str, tuple[str, str]], parsed_claims: list[tuple[Any, ...]]) -> tuple[str, str]:
    bs, br = run_max, default_red
    for ps, pr in list(src_policy.values()) + list(evidence_policy.values()) + [(c[6], c[7]) for c in parsed_claims]:
        bs, br = _join(_SENSITIVITY_RANK, bs, ps), _join(_REDACTION_RANK, br, "mask" if pr == "local-only" else pr)
    return bs, br

def _format_claims(parsed_claims: list[tuple[Any, ...]], source_hashes: dict[str, tuple[str, ...]],
                   *, bundle_sens: str, banned_tokens: tuple[str, ...]) -> tuple[list[str], list[dict[str, str]], list[dict[str, str]], dict[tuple[str, str, str], tuple[Any, ...]]]:
    claim_lines, uncovered, reviewed_claims, snapshots = [], [], [], {}
    for cid, raw_loc, src, raw_text, cfile, covered, eff_sens, eff_red in parsed_claims:
        if not covered:
            safe_loc = _sanitize_text(raw_loc, sensitivity=_join(_SENSITIVITY_RANK, bundle_sens, "confidential"), redaction="mask", banned_tokens=banned_tokens)[0] or "(redacted-locator)"
            uncovered.append({"claim_id": cid, "file": cfile, "locator": raw_loc, "source": src or "missing-source"})
            snapshots[(cid, cfile, raw_loc)] = ("", False, "", (), safe_loc)
            claim_lines.append(f"- {cid} @ {safe_loc} (cites unprovided source; text withheld pending approved evidence)")
            continue
        safe_loc = _sanitize_text(raw_loc, sensitivity=eff_sens, redaction=eff_red, banned_tokens=banned_tokens)[0] or "(redacted-locator)"
        safe_ctext, _ = _sanitize_text(raw_text, sensitivity=eff_sens, redaction=eff_red, banned_tokens=banned_tokens)
        if not safe_ctext.strip():
            raise ReviewerUnavailableError(f"claim {cid} text empty after sanitization")
        chash = rc.sha256_text(safe_ctext)
        reviewed_claims.append({"claim_id": cid, "file": cfile, "locator": raw_loc, "source_id": src, "text_sha256": chash})
        snapshots[(cid, cfile, raw_loc)] = (src, True, chash, source_hashes.get(src, ()), safe_loc)
        claim_lines.append(f"- {cid} @ {safe_loc} (cites {src}): {safe_ctext}")
    return claim_lines, uncovered, reviewed_claims, snapshots

def build_evidence_bundle(
    *, manifest: dict[str, Any], approved_evidence: list[dict[str, Any]], claims: list[dict[str, Any]] | None = None,
    artifact_label: str = "artifact", checklist: str | None = None, surface: str = "both", fmt: str | None = None,
    banned_tokens: tuple[str, ...] = (), artifact_state_hash: str | None = None, guest: str = "",
) -> dict[str, Any]:
    """Assemble approved-evidence-only prompt, real content hashes, and claim coverage."""
    if not isinstance(approved_evidence, list) or not approved_evidence:
        raise ReviewerUnavailableError("missing approved evidence: reviewer requires approved evidence excerpts")
    if not isinstance(artifact_label, str) or not artifact_label.strip() or surface not in _ALLOWED_SURFACES or (fmt is not None and fmt not in _ALLOWED_FORMATS):
        raise ReviewerUnavailableError(f"invalid artifact_label/surface/format ({artifact_label!r}, {surface!r}, {fmt!r})")
    if checklist is not None and not isinstance(checklist, str):
        raise ReviewerUnavailableError("checklist must be a string")
    run_max, default_red, travel_class, waiver, src_policy = _parse_manifest_policy(manifest, guest=guest)
    parsed_items, evidence_policy = _prepare_evidence_items(approved_evidence, src_policy, run_max=run_max, travel_class=travel_class, waiver=waiver, guest=guest)
    parsed_claims = _prepare_claims(claims, evidence_policy, run_max=run_max, default_redaction=default_red, travel_class=travel_class, waiver=waiver, guest=guest, default_file=artifact_label.strip())
    bundle_sens, bundle_red = _bundle_ceiling(run_max, default_red, src_policy, evidence_policy, parsed_claims)
    safe_label = _sanitize_text(artifact_label, sensitivity=bundle_sens, redaction=bundle_red, banned_tokens=banned_tokens)[0] or "(redacted-artifact)"
    inputs_seen, excerpt_lines = [], []
    src_hash_lists: dict[str, list[str]] = {}
    ex_hash_lists: dict[tuple[str, str], tuple[list[str], str]] = {}
    for sid, raw_loc, raw_excerpt in parsed_items:
        sens, red = evidence_policy[sid]
        sent_text, exposure = _sanitize_text(raw_excerpt, sensitivity=sens, redaction=red, banned_tokens=banned_tokens)
        if not sent_text.strip():
            raise ReviewerUnavailableError(f"approved evidence {sid} empty after sanitization")
        safe_loc = (_sanitize_text(raw_loc, sensitivity=sens, redaction=red, banned_tokens=banned_tokens)[0] or "(redacted-locator)") if raw_loc else safe_label
        shash = rc.sha256_text(sent_text)
        src_hash_lists.setdefault(sid, []).append(shash)
        ex_hash_lists.setdefault((sid, raw_loc or artifact_label.strip()), ([], safe_loc))[0].append(shash)
        inputs_seen.append({"source_id": sid, "exposure": exposure, "locator": safe_loc, "sha256": shash})
        excerpt_lines.append(f"- [{sid}] ({safe_loc}, {exposure}): {sent_text}")
    source_hashes = {k: tuple(sorted(v)) for k, v in src_hash_lists.items()}
    excerpt_snapshots = {k: (tuple(sorted(v[0])), v[1]) for k, v in ex_hash_lists.items()}
    claim_lines, uncovered, reviewed_claims, claim_snapshots = _format_claims(parsed_claims, source_hashes, bundle_sens=bundle_sens, banned_tokens=banned_tokens)
    provenance_summary = "\n".join(["Approved source excerpts (evidence only — no builder reasoning):"] + excerpt_lines + (
        ["\nClaims to verify (nothing is out of scope):"] + claim_lines if claim_lines else []))
    if checklist is not None:
        _assert_no_banned_tokens(checklist, banned_tokens)
    eff_checklist = _sanitize_text(checklist, sensitivity=bundle_sens, redaction=bundle_red, banned_tokens=banned_tokens)[0] if checklist is not None else rc.checklist_text(surface)
    prompt = rc.build_reviewer_prompt(provenance_summary=provenance_summary, artifact_label=safe_label, checklist=eff_checklist, surface=surface, fmt=fmt)
    _assert_no_banned_tokens(prompt, banned_tokens)
    return {
        "prompt": prompt, "submitted_prompt_sha256": rc.sha256_text(prompt), "inputs_seen": inputs_seen,
        "provenance_record_sha256": rc.sha256_text(provenance_summary), "source_packet_sha256": rc.sha256_text("\n".join(excerpt_lines)),
        "input_artifact_sha256": artifact_state_hash or rc.sha256_text(json.dumps({"label": safe_label, "claims": claim_lines}, sort_keys=True)),
        "not_reviewed_claims": uncovered, "reviewed_claims": reviewed_claims,
        "_claim_snapshots": claim_snapshots, "_excerpt_snapshots": excerpt_snapshots, "_source_hashes": source_hashes,
    }

def validate_raw_edits(raw_edits: Any) -> tuple[bool, list[str]]:
    """Strictly validate raw reviewer edit dicts BEFORE normalization."""
    if not isinstance(raw_edits, list):
        return False, ["edit list is not an array"]
    _, problems = rc.validate_edit_list(raw_edits)
    extra = list(problems) + [f"edit[{i}]: required field {f!r} must be a non-empty string" for i, item in enumerate(raw_edits) if isinstance(item, dict)
                              for f in _REQUIRED_STR_FIELDS if not isinstance(item.get(f), str) or not item[f].strip()]
    return (not extra), extra

def parse_reviewer_response(raw_text: Any) -> list[dict[str, Any]]:
    """Parse reviewer JSON edit-list text without normalizing away missing fields."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ReviewerUnavailableError("reviewer returned empty response")
    body = m.group(1).strip() if (m := _FENCE_RE.match(raw_text.strip())) else raw_text.strip()
    try:
        parsed = json.loads(body)
    except ValueError as exc:
        raise ValueError(f"reviewer output is not valid JSON: {exc}") from exc
    if not isinstance(parsed, list):
        raise ValueError(f"reviewer output must be a JSON array, got {type(parsed).__name__}")
    return parsed

def _resolve_dispatch_executable(guest: str, *, repo_root: Path, executable: str | None, simulated: bool) -> tuple[str | None, bool, dict[str, Any]]:
    if simulated or executable is not None:
        return executable, True, {"binary_attested": False}
    try:
        attested = probe_binary.verify_production_guest_binary(guest, repo_root=repo_root)
    except RuntimeError as exc:
        raise ReviewerUnavailableError(f"production binary attestation failed for {guest!r}: {exc}") from exc
    return str(attested.exec_path), False, {"binary_attested": True, "binary_sha256": attested.sha256, "binary_version": attested.version, "binary_team_id": attested.team_id}

def _fetch_round_evidence(evidence_fn: Any, state: Any, provenance: Any, round_no: int, approved_evidence: list[dict[str, Any]], claims: list[dict[str, Any]] | None):
    if round_no > 1 and evidence_fn is None:
        raise ReviewerUnavailableError("repaired artifact cannot be reviewed without fresh evidence_fn")
    if evidence_fn is None:
        return approved_evidence, claims
    try:
        pair = evidence_fn(state, provenance, round_no)
    except ReviewerUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001 — fail closed if evidence callback errors
        raise ReviewerUnavailableError(f"evidence_fn failed on round {round_no}: {exc}") from exc
    if not isinstance(pair, tuple) or len(pair) != 2:
        raise ReviewerUnavailableError("evidence_fn must return a (approved_evidence, claims) 2-tuple")
    return pair

def _loc_matches(target: str, *, item_loc: str, item_file: str = "", item_id: str = "") -> bool:
    t, loc, f = target.strip().lower(), item_loc.strip().lower(), item_file.strip().lower()
    return bool(t and ((loc and t == loc) or (item_id and t == item_id.strip().lower()) or (f and loc and t in (f"{f}:{loc}", f"{f}!{loc}", f"{f} {loc}"))))
def _location_updated(loc: str, bundle: dict[str, Any], round_state: dict[str, Any]) -> bool:
    prev_claims, cur_claims = round_state["prev_claims"], bundle["_claim_snapshots"]
    for k, v in cur_claims.items():
        if (_loc_matches(loc, item_loc=k[2], item_file=k[1], item_id=k[0]) or _loc_matches(loc, item_loc=v[4], item_file=k[1])) and prev_claims.get(k, ())[:4] != v[:4]:
            return True
    prev_ex, cur_ex = round_state["prev_excerpts"], bundle["_excerpt_snapshots"]
    return any((_loc_matches(loc, item_loc=k[1], item_id=k[0]) or _loc_matches(loc, item_loc=v[1])) and prev_ex.get(k, (None,))[0] != v[0] for k, v in cur_ex.items())
def _verify_round_continuity(round_no: int, bundle: dict[str, Any], round_state: dict[str, Any], repair_context: dict[str, Any] | None) -> None:
    if round_no <= 1 or round_state["prev_prompt_hash"] is None:
        return
    if bundle["submitted_prompt_sha256"] == round_state["prev_prompt_hash"]:
        raise ReviewerUnavailableError("stale evidence: artifact changed after repair but submitted prompt did not update")
    missing_claims = sorted(set(round_state["prev_claims"]) - set(bundle["_claim_snapshots"]))
    if missing_claims:
        raise ReviewerUnavailableError(f"incomplete evidence: previously reviewed claim(s) dropped in round {round_no}: {missing_claims[:3]}")
    missing_sources = sorted(set(round_state["prev_sources"]) - set(bundle["_source_hashes"]))
    if missing_sources:
        raise ReviewerUnavailableError(f"incomplete evidence: previously reviewed source(s) dropped in round {round_no}: {missing_sources}")
    ctx = repair_context if isinstance(repair_context, dict) else {}
    target_locs = ctx.get("claimed_locations") or ctx.get("open_must_fix_locations") or round_state["prev_finding_locs"]
    stale_locs = [loc for loc in target_locs if not _location_updated(loc, bundle, round_state)]
    if stale_locs:
        raise ReviewerUnavailableError(f"stale evidence: round {round_no} did not update evidence or claim for repaired location(s) {stale_locs}")
def _record_round_state(round_state: dict[str, Any], bundle: dict[str, Any], raw_edits: list[dict[str, Any]]) -> None:
    mf_locs = sorted({e["location"] for e in raw_edits if isinstance(e, dict) and e.get("severity") == "must-fix" and e.get("location")})
    all_locs = sorted({e["location"] for e in raw_edits if isinstance(e, dict) and e.get("location")})
    round_state.update({"prev_prompt_hash": bundle["submitted_prompt_sha256"], "prev_claims": bundle["_claim_snapshots"],
                        "prev_excerpts": bundle["_excerpt_snapshots"], "prev_sources": bundle["_source_hashes"], "prev_finding_locs": mf_locs or all_locs})

def make_council_reviewer(
    *, manifest: dict[str, Any], guest: str, repo_root: Path, privacy: council_providers.PrivacyConfig,
    approved_evidence: list[dict[str, Any]], claims: list[dict[str, Any]] | None = None,
    allowed_providers: tuple[str, ...] | frozenset[str] | list[str] | None = None, model: str | None = None,
    effort: str | None = None, executable: str | None = None, budget_token: str | None = None, state_root: Path | None = None,
    artifact_label: str = "artifact", artifact_path: str | None = None, checklist: str | None = None, surface: str = "both",
    fmt: str | None = None, timeout_s: int = council_providers.DEFAULT_TIMEOUT_S, no_upload: bool = False,
    banned_tokens: tuple[str, ...] = (), evidence_fn: Any = None, simulated: bool = False, pre_dispatch_fn: Any = None,
):
    """Build a fresh-context Council reviewer callback for loop_controller.run_loop."""
    token = budget_token or f"trust-review-{manifest.get('run_id', 'run')}-{os.getpid()}"
    round_state: dict[str, Any] = {"prev_prompt_hash": None, "prev_claims": {}, "prev_excerpts": {}, "prev_sources": {}, "prev_finding_locs": []}

    def _reviewer(state: Any, provenance: Any, round_no: int, active_manifest: dict[str, Any] | None = None,
                  repair_context: dict[str, Any] | None = None) -> dict[str, Any]:
        if active_manifest is not None and not isinstance(active_manifest, dict):
            raise ReviewerUnavailableError("active_manifest must be an object")
        eff_manifest = active_manifest if isinstance(active_manifest, dict) else manifest
        if isinstance(active_manifest, dict):
            _assert_manifests_consistent(manifest, active_manifest)
        norm_guest = check_dispatch_gates(eff_manifest, guest=guest, privacy=privacy, allowed_providers=allowed_providers, no_upload=no_upload)
        cur_evidence, cur_claims = _fetch_round_evidence(evidence_fn, state, provenance, round_no, approved_evidence, claims)
        bundle = build_evidence_bundle(manifest=eff_manifest, approved_evidence=cur_evidence, claims=cur_claims, artifact_label=artifact_label,
                                       checklist=checklist, surface=surface, fmt=fmt, banned_tokens=banned_tokens,
                                       artifact_state_hash=_hash_artifact_state(state, artifact_path), guest=norm_guest)
        _verify_round_continuity(round_no, bundle, round_state, repair_context)
        if pre_dispatch_fn is not None:
            pre_dispatch_fn(eff_manifest, bundle, norm_guest)
        dispatch_exe, effective_simulated, attestation = _resolve_dispatch_executable(norm_guest, repo_root=Path(repo_root), executable=executable, simulated=simulated)
        try:
            res = council_callers.run_one_shot(
                repo_root=Path(repo_root), privacy=privacy, caller="trust-review", guests=[norm_guest], brief=bundle["prompt"],
                models=({norm_guest: model} if model else {}), efforts=({norm_guest: effort} if effort else {}),
                executables=({norm_guest: dispatch_exe} if dispatch_exe else {}), timeout_s=timeout_s,
                budget_token=token, state_root=Path(state_root) if state_root is not None else None,
            )
        except (council_providers.CouncilError, council_callers.BudgetExceededError, council_callers.CallerPolicyError) as exc:
            raise ReviewerUnavailableError(f"council dispatch failed: {exc}") from exc
        seat_res = (res.get("results") or {}).get(norm_guest)
        if not isinstance(seat_res, dict) or seat_res.get("status") != "ok":
            raise ReviewerUnavailableError(f"council reviewer {norm_guest!r} unavailable: {(seat_res or {}).get('error') if isinstance(seat_res, dict) else res.get('status')}")
        meta = _build_runtime_meta(norm_guest, seat_res, bundle, res, effective_simulated, attestation)
        try:
            raw_edits = parse_reviewer_response(seat_res.get("answer"))
        except ValueError as exc:
            return {"status": "ok", "edits": [{"_malformed_response": str(exc)}], "runtime_metadata": meta}
        ok_raw, raw_probs = validate_raw_edits(raw_edits)
        if not ok_raw and rc.validate_edit_list(raw_edits)[0]:
            return {"status": "ok", "edits": [{"_malformed_response": "; ".join(raw_probs)}], "runtime_metadata": meta}
        if ok_raw:
            _record_round_state(round_state, bundle, raw_edits)
        return {"status": "ok", "edits": raw_edits, "runtime_metadata": meta}

    setattr(_reviewer, "_accepts_manifest", True)
    setattr(_reviewer, "_accepts_repair_context", True)
    return _reviewer

def _build_runtime_meta(guest: str, seat_res: dict[str, Any], bundle: dict[str, Any], dispatch_res: dict[str, Any], simulated: bool, attestation: dict[str, Any]) -> dict[str, Any]:
    actual_model, binary_attested = seat_res.get("actual_model"), bool(attestation.get("binary_attested")) and not simulated
    model_verified = (seat_res.get("model_verified") is True) and binary_attested and not simulated
    vendor, family = infer_provider_from_model(actual_model) if model_verified else ("unknown", "unknown")
    if model_verified and vendor != _GUEST_EXPECTED_VENDOR.get(guest):
        model_verified, vendor, family = False, "unknown", "unknown"
    reusable, room_id = dispatch_res.get("reusable_transcript") is not False, dispatch_res.get("room_id")
    fresh_context = ((not reusable) and (not room_id) and (dispatch_res.get("mode") == "one_shot") and (dispatch_res.get("caller") == "trust-review")
                     and (not seat_res.get("session_id")) and (not seat_res.get("resume_command")))
    return {
        "guest": guest, "actual_provider": vendor, "actual_family": family, "actual_model": actual_model, "requested_model": seat_res.get("requested_model"),
        "model_verified": model_verified, "simulated": bool(simulated), "binary_attested": binary_attested, "binary_sha256": attestation.get("binary_sha256"),
        "binary_version": attestation.get("binary_version"), "binary_team_id": attestation.get("binary_team_id"), "fresh_context": fresh_context,
        "reusable_transcript": reusable, "room_id": room_id, "isolation_mode": dispatch_res.get("isolation_mode"),
        "submitted_prompt_sha256": bundle["submitted_prompt_sha256"], "inputs_seen": bundle["inputs_seen"], "input_artifact_sha256": bundle["input_artifact_sha256"],
        "provenance_record_sha256": bundle["provenance_record_sha256"], "source_packet_sha256": bundle["source_packet_sha256"],
        "not_reviewed_claims": bundle["not_reviewed_claims"], "reviewed_claims": bundle["reviewed_claims"], "budget": dispatch_res.get("budget"),
    }
