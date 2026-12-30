#!/usr/bin/env python3
"""Two-stage automatic authorized cross-vendor Council fallback for /trust-review (GC-01).

Stage 1 (`select_auto_council_reviewer`) evaluates static eligibility without requiring
a pre-approved `PrivacyConfig` before the evidence bundle exists.
Stage 2 (`make_auto_council_reviewer`) delegates to `council_reviewer.make_council_reviewer`
with a `pre_dispatch_fn` hook that re-clears the constructed final prompt bundle on every
round immediately before `run_one_shot`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
for _p in (str(HERE), str(SKILL_ROOT / "references" / "scripts"), str(SKILL_ROOT.parent / "council" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import callers as council_callers  # noqa: E402  # ty: ignore[unresolved-import]
import council_reviewer as cr  # noqa: E402
import manifest_gate  # noqa: E402
import policy_auto  # noqa: E402  # ty: ignore[unresolved-import]
import providers as council_providers  # noqa: E402  # ty: ignore[unresolved-import]
from loop_controller import ReviewerUnavailableError  # noqa: E402

_BUILDER_VENDOR_TO_GUEST: dict[str, str] = {"anthropic": "codex", "openai": "claude"}
_HIGH_RISK_VALUES: frozenset[str] = frozenset({"high", "critical"})


def _blocked(reason: str) -> dict[str, Any]:
    return {"eligible": False, "blocked": True, "reason": reason}


def _travel_class_activates(manifest: dict[str, Any]) -> tuple[bool, str]:
    tc_obj = cr._as_dict(manifest, "travel_class")
    effective = str(tc_obj.get("effective") or "").strip().lower()
    if effective in ("board-regulatory", "board-or-regulatory"):
        return True, effective
    if effective == "travels":
        source = str(tc_obj.get("source") or "").strip().lower()
        risk = str(tc_obj.get("risk") or "").strip().lower()
        signals = tc_obj.get("escalation_signals")
        for flag in ("escalated", "high_risk"):
            if flag in tc_obj and not isinstance(tc_obj[flag], bool):
                raise ReviewerUnavailableError(f"travel_class.{flag} must be a boolean")
        if source == "escalated" or tc_obj.get("escalated") is True or tc_obj.get("high_risk") is True or risk in _HIGH_RISK_VALUES or (isinstance(signals, list) and len(signals) > 0):
            return True, "travels-escalated"
    return False, effective or "unknown"


def _verify_policy_allows_trust_review(ssot_path: Path | None) -> tuple[policy_auto.CouncilAutoPolicy, str]:
    policy, ssot_text = policy_auto.load_council_auto_policy(ssot_path=ssot_path)
    if "trust-review" not in policy.allowed_callers:
        raise ReviewerUnavailableError("caller 'trust-review' is not allowed by council_auto_policy")
    if "one_shot" not in policy.allowed_operations:
        raise ReviewerUnavailableError("operation 'one_shot' is not allowed by council_auto_policy")
    if policy.require_strict_isolation is not True:
        raise ReviewerUnavailableError("council_auto_policy.require_strict_isolation must be true")
    return policy, ssot_text


def _resolve_cross_vendor_guest(
    builder_vendor: Any,
    *,
    manifest: dict[str, Any] | None = None,
    policy: policy_auto.CouncilAutoPolicy,
    allowed_providers: tuple[str, ...] | frozenset[str] | list[str] | None,
) -> tuple[str, str]:
    if not isinstance(builder_vendor, str) or not builder_vendor.strip():
        raise ReviewerUnavailableError("builder_vendor must be a non-empty string")
    norm_vendor = builder_vendor.strip().lower()
    if isinstance(manifest, dict):
        raw_bm = cr._as_dict(manifest, "routing").get("builder_model")
        cands = (
            [str(raw_bm.get(k)).strip() for k in ("name", "version", "model", "id") if isinstance(raw_bm.get(k), str) and str(raw_bm.get(k)).strip()]
            if isinstance(raw_bm, dict) else ([raw_bm.strip()] if isinstance(raw_bm, str) and raw_bm.strip() else [])
        )
        known = False
        for cand in cands:
            m_vendor, _ = cr.infer_vendor_family(cand)
            if m_vendor == "conflict" or (m_vendor and m_vendor != "unknown" and m_vendor != norm_vendor):
                raise ReviewerUnavailableError(
                    f"builder_vendor {norm_vendor!r} conflicts with manifest routing.builder_model ({cand!r} -> {m_vendor!r})"
                )
            if m_vendor == norm_vendor:
                known = True
        if cands and not known:
            raise ReviewerUnavailableError(f"cannot verify builder_model vendor from manifest routing.builder_model {cands!r}")
    guest = _BUILDER_VENDOR_TO_GUEST.get(norm_vendor)
    if guest is None:
        raise ReviewerUnavailableError(f"unsupported builder_vendor {builder_vendor!r}: cross-vendor fallback supports only anthropic and openai")
    if guest == "gemini" or guest not in cr.ALLOWED_ONE_SHOT_GUESTS:
        raise ReviewerUnavailableError(f"forbidden cross-vendor guest {guest!r}")
    if cr._GUEST_EXPECTED_VENDOR.get(guest) == norm_vendor:
        raise ReviewerUnavailableError(f"same-vendor fallback refused ({norm_vendor!r} -> {guest!r})")
    if guest not in policy.allowed_guests:
        raise ReviewerUnavailableError(f"cross-vendor guest {guest!r} not allowed by council_auto_policy")
    norm_guest = cr._check_provider_authorization(guest, allowed_providers)
    return norm_vendor, norm_guest


def _verify_manifest_egress_static(manifest: dict[str, Any], *, guest: str, no_upload: bool) -> None:
    verdict = manifest_gate.gate(manifest)
    if verdict.get("status") != "ok":
        raise ReviewerUnavailableError(f"manifest gate blocked: {verdict.get('reason', 'invalid manifest')}")
    routing = cr._as_dict(manifest, "routing")
    if bool(routing.get("local_only")) or no_upload or bool(routing.get("no_upload")):
        raise ReviewerUnavailableError("local-only/no-upload mode: external Council reviewer not permitted")
    _, _, travel_class, waiver, src_policy = cr._parse_manifest_policy(manifest, guest=guest)
    if all(red == "local-only" for _, red in src_policy.values()):
        raise ReviewerUnavailableError("all manifest sources are local-only: external Council reviewer not permitted")
    for s_sens, s_red in src_policy.values():
        if s_red != "local-only":
            cr._check_effective_egress(s_sens, s_red, travel_class=travel_class, waiver=waiver, guest=guest)


def _verify_repo_egress_static(repo_root: Any, *, guest: str, ssot_text: str) -> None:
    if not isinstance(repo_root, (Path, str)) or not str(repo_root).strip():
        raise ReviewerUnavailableError("repo_root must be a valid directory path")
    real_repo = Path(os.path.realpath(str(repo_root)))
    if not real_repo.is_dir():
        raise ReviewerUnavailableError(f"repo_root does not exist: {repo_root}")
    egress, ssot_policy = council_providers._load_egress_modules()
    deny_terms = council_providers._blocked_default_terms(ssot_policy, [guest], ssot_text)
    for cand in (str(repo_root), os.path.abspath(str(repo_root)), str(real_repo)):
        if (hit := council_providers._find_deny_term(cand, deny_terms)):
            raise ReviewerUnavailableError(f"repo_root matched confidential denylist term {hit!r}")
    restricted_hit = egress._find_restricted(real_repo, ssot_policy._content_allowlist(ssot_text))
    codex_ok = bool(ssot_policy._egress_opt_in(ssot_text, real_repo))
    if not policy_auto._guest_cleared_for_repo(guest, restricted_hit, codex_ok):
        raise ReviewerUnavailableError(f"repo-level egress blocked for {guest!r}: {restricted_hit or 'not cleared'}")


def select_auto_council_reviewer(
    manifest: dict[str, Any],
    *,
    builder_vendor: str,
    primary_available: bool,
    repo_root: Path,
    allowed_providers: tuple[str, ...] | frozenset[str] | list[str] | None = None,
    no_upload: bool = False,
    ssot_path: Path | None = None,
) -> dict[str, Any]:
    """Stage 1: evaluate static eligibility for automatic cross-vendor Council fallback."""
    if primary_available:
        return {"eligible": False, "reason": "primary_available"}
    if not isinstance(manifest, dict):
        return _blocked("manifest missing: cannot evaluate automatic Council fallback")
    try:
        verdict = manifest_gate.gate(manifest)
        if verdict.get("status") != "ok":
            return _blocked(f"manifest gate blocked: {verdict.get('reason', 'invalid manifest')}")
        activates, tc_label = _travel_class_activates(manifest)
        if not activates:
            return {"eligible": False, "blocked": False, "reason": f"travel class {tc_label!r} does not activate automatic Council fallback"}
        council_callers.assert_not_recursive()
        policy, ssot_text = _verify_policy_allows_trust_review(ssot_path)
        _, guest = _resolve_cross_vendor_guest(builder_vendor, manifest=manifest, policy=policy, allowed_providers=allowed_providers)
        _verify_manifest_egress_static(manifest, guest=guest, no_upload=no_upload)
        _verify_repo_egress_static(repo_root, guest=guest, ssot_text=ssot_text)
    except (ReviewerUnavailableError, council_providers.CouncilError, OSError) as exc:
        return _blocked(str(exc))
    return {"eligible": True, "blocked": False, "guest": guest, "mode": "one_shot", "dispatch_mode": "policy-auto"}


def _build_pre_dispatch_clearance(
    *,
    builder_vendor: str,
    repo_root: Path,
    privacy: council_providers.PrivacyConfig,
    allowed_providers: tuple[str, ...] | frozenset[str] | list[str] | None,
    no_upload: bool,
    ssot_path: Path | None,
    artifact_path: str | None = None,
):
    def _clear_final_bundle(eff_manifest: dict[str, Any], bundle: dict[str, Any], norm_guest: str) -> None:
        try:
            verdict = manifest_gate.gate(eff_manifest)
            if verdict.get("status") != "ok":
                raise ReviewerUnavailableError(f"manifest gate blocked: {verdict.get('reason', 'invalid manifest')}")
            activates, tc_label = _travel_class_activates(eff_manifest)
            if not activates:
                raise ReviewerUnavailableError(f"travel class {tc_label!r} no longer activates automatic Council fallback")
            checked_guest = cr.check_dispatch_gates(
                eff_manifest, guest=norm_guest, privacy=privacy, allowed_providers=allowed_providers, no_upload=no_upload,
            )
            policy, ssot_text = _verify_policy_allows_trust_review(ssot_path)
            _, expected_guest = _resolve_cross_vendor_guest(builder_vendor, manifest=eff_manifest, policy=policy, allowed_providers=allowed_providers)
            if checked_guest != expected_guest:
                raise ReviewerUnavailableError(f"guest mismatch before dispatch: got {checked_guest!r}, expected {expected_guest!r}")
            prompt = bundle.get("prompt") if isinstance(bundle, dict) else None
            if not isinstance(prompt, str) or not prompt.strip():
                raise ReviewerUnavailableError("final evidence bundle missing non-empty prompt")
            art_list: list[Path] = [Path(artifact_path)] if artifact_path else []
            m_art = cr._as_dict(eff_manifest, "artifact").get("path") or eff_manifest.get("artifact_path")
            if isinstance(m_art, str) and m_art.strip():
                art_list.append(Path(m_art.strip()))
            _, _, egress_err = policy_auto._check_auto_egress(Path(repo_root), prompt, [checked_guest], ssot_text, artifact_paths=(art_list or None))
            if egress_err is not None:
                raise ReviewerUnavailableError(f"final bundle clearance blocked: {egress_err}")
        except ReviewerUnavailableError:
            raise
        except (council_providers.CouncilError, OSError) as exc:
            raise ReviewerUnavailableError(f"final bundle clearance blocked: {exc}") from exc

    return _clear_final_bundle


def make_auto_council_reviewer(
    *,
    manifest: dict[str, Any],
    builder_vendor: str,
    primary_available: bool,
    repo_root: Path,
    approved_evidence: list[dict[str, Any]],
    claims: list[dict[str, Any]] | None = None,
    allowed_providers: tuple[str, ...] | frozenset[str] | list[str] | None = None,
    model: str | None = None,
    effort: str | None = None,
    executable: str | None = None,
    budget_token: str | None = None,
    state_root: Path | None = None,
    artifact_label: str = "artifact",
    artifact_path: str | None = None,
    checklist: str | None = None,
    surface: str = "both",
    fmt: str | None = None,
    timeout_s: int = council_providers.DEFAULT_TIMEOUT_S,
    no_upload: bool = False,
    banned_tokens: tuple[str, ...] = (),
    evidence_fn: Any = None,
    simulated: bool = False,
    ssot_path: Path | None = None,
):
    """Stage 2: wrap `council_reviewer.make_council_reviewer` with per-round final-bundle clearance."""
    selection = select_auto_council_reviewer(
        manifest,
        builder_vendor=builder_vendor,
        primary_available=primary_available,
        repo_root=Path(repo_root),
        allowed_providers=allowed_providers,
        no_upload=no_upload,
        ssot_path=ssot_path,
    )
    if not selection.get("eligible"):
        reason = str(selection.get("reason") or "automatic Council fallback not eligible")

        def _refused_reviewer(_state: Any, _provenance: Any, _round_no: int, _active_manifest: dict[str, Any] | None = None,
                              _repair_context: dict[str, Any] | None = None) -> dict[str, Any]:
            raise ReviewerUnavailableError(f"automatic cross-vendor Council fallback blocked: {reason}")

        setattr(_refused_reviewer, "_accepts_manifest", True)
        setattr(_refused_reviewer, "_accepts_repair_context", True)
        return _refused_reviewer

    privacy = council_providers.PrivacyConfig(
        brief_approved=True,
        payload_clearance_token=council_providers.NON_CONFIDENTIAL_TOKEN,
        deny_terms=council_providers.DEFAULT_DENY_TERMS,
        isolation_mode="strict",
    )
    pre_dispatch_fn = _build_pre_dispatch_clearance(
        builder_vendor=builder_vendor,
        repo_root=Path(repo_root),
        privacy=privacy,
        allowed_providers=allowed_providers,
        no_upload=no_upload,
        ssot_path=ssot_path,
        artifact_path=artifact_path,
    )
    return cr.make_council_reviewer(
        manifest=manifest,
        guest=selection["guest"],
        repo_root=Path(repo_root),
        privacy=privacy,
        approved_evidence=approved_evidence,
        claims=claims,
        allowed_providers=allowed_providers,
        model=model,
        effort=effort,
        executable=executable,
        budget_token=budget_token,
        state_root=state_root,
        artifact_label=artifact_label,
        artifact_path=artifact_path,
        checklist=checklist,
        surface=surface,
        fmt=fmt,
        timeout_s=timeout_s,
        no_upload=no_upload,
        banned_tokens=banned_tokens,
        evidence_fn=evidence_fn,
        simulated=simulated,
        pre_dispatch_fn=pre_dispatch_fn,
    )
