#!/usr/bin/env python3
"""Office Trust Layer — Trust Review · TR-02 (SAFE loop) + TR-03 (model split).

Drives the two-context build<->review loop: verify-prior + fresh-full passes,
reopening recurring verified-fixed findings, S02 manifest gate, per-round
independence hashes, §4 human-gate waivers, and §7.2 independence caps.
"""
from __future__ import annotations

import argparse
import copy
import datetime as _dt
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)
for _p in (HERE, os.path.join(SKILL_ROOT, "references", "scripts")):
    sys.path.insert(0, _p)

import manifest_gate  # noqa: E402  (S02 precondition gate — no try/except)
import review_contract as rc  # noqa: E402

_HAVE_GATE = True
BLOCKING_LIFECYCLE = {"open", "fixed-claimed", "still-open"}   # §1.4 / §1.5
NONTERMINAL = {"open", "fixed-claimed"}
TERMINAL = {"verified-fixed", "waived-by-human", "still-open"}
MODEL_VERSIONS = {"opus": {"name": "Opus", "version": "5.5"}, "sonnet": {"name": "Sonnet", "version": "5"}, "haiku": {"name": "Haiku", "version": "4.5"}}
DEFAULT_BUILDER_MODEL, DEFAULT_REVIEWER_MODEL = "opus", "sonnet"

def _model_nv(short_or_dict):
    return short_or_dict if isinstance(short_or_dict, dict) else MODEL_VERSIONS.get(short_or_dict, {"name": short_or_dict, "version": "?"})

def _now():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

class ReviewerUnavailableError(RuntimeError):
    """Raised when an independent reviewer cannot be dispatched or fails to answer."""

def _validate_raw_edits(raw_edits) -> tuple[bool, list[str]]:
    """Validate raw reviewer findings BEFORE normalization so missing fields never default."""
    if not isinstance(raw_edits, list):
        return False, ["edit list is not an array"]
    _, problems = rc.validate_edit_list(raw_edits)
    out = list(problems)
    for i, e in enumerate(raw_edits):
        if not isinstance(e, dict):
            continue
        for k in ("id", "location", "type"):
            if not isinstance(e.get(k), str) or not e[k].strip():
                out.append("edit[%d]: %r must be a non-empty string" % (i, k))
        for k in ("evidence", "suggested_repair"):
            if k in e and not isinstance(e.get(k), str):
                out.append("edit[%d]: %r must be a string" % (i, k))
    return (not out), out


_SEVERITY_RANK = {"must-fix": 3, "should-fix": 2, "polish": 1}
_VENDOR_TO_FAMILY = {"anthropic": "claude", "openai": "gpt", "google": "gemini"}
_FAMILY_TO_VENDOR = {"claude": "anthropic", "gpt": "openai", "gemini": "google"}
_ANTHROPIC_PREFIXES = ("anthropic", "claude", "opus", "sonnet", "haiku", "fable")
_OPENAI_PREFIXES = ("openai", "gpt", "codex", "chatgpt")
_OPENAI_EXACT = frozenset({"o1", "o3", "o4", "o1mini", "o1preview", "o3mini", "o3pro", "o4mini"})
_GOOGLE_PREFIXES = ("google", "gemini")
_ID_TOKEN_RE = re.compile(r"[a-z0-9]+", re.ASCII)

def _tok_matches(tok: str, prefixes: tuple[str, ...]) -> bool:
    return tok in prefixes or any(tok.startswith(p) and tok[len(p)].isdigit() for p in prefixes)

def _collect_text_identities(vendors: set[str], families: set[str], text) -> None:
    if not isinstance(text, str) or not text.strip():
        return
    for tok in _ID_TOKEN_RE.findall(text.lower()):
        if _tok_matches(tok, _ANTHROPIC_PREFIXES):
            _add_identity_pair(vendors, families, "anthropic", "claude")
        elif tok in _OPENAI_EXACT or _tok_matches(tok, _OPENAI_PREFIXES):
            _add_identity_pair(vendors, families, "openai", "gpt")
        elif _tok_matches(tok, _GOOGLE_PREFIXES):
            _add_identity_pair(vendors, families, "google", "gemini")

def infer_vendor_family(model_or_name, version: str = "") -> tuple[str, str]:
    """Scan ALL tokens of name and version; conflicting vendors/families -> ('conflict', 'conflict')."""
    vendors: set[str] = set()
    families: set[str] = set()
    if isinstance(model_or_name, dict):
        _collect_model_identity(vendors, families, model_or_name)
    else:
        _collect_text_identities(vendors, families, model_or_name)
    _collect_text_identities(vendors, families, version)
    if len(vendors) > 1 or len(families) > 1:
        return ("conflict", "conflict")
    return (next(iter(vendors), "unknown"), next(iter(families), "unknown"))

def _add_identity_pair(vendors: set[str], families: set[str], v: str, f: str) -> None:
    v, f = v.strip().lower(), f.strip().lower()
    if v and v != "unknown":
        vendors.add(v)
        if v in _VENDOR_TO_FAMILY:
            families.add(_VENDOR_TO_FAMILY[v])
    if f and f != "unknown":
        families.add(f)
        if f in _FAMILY_TO_VENDOR:
            vendors.add(_FAMILY_TO_VENDOR[f])

def _collect_model_identity(vendors: set[str], families: set[str], model) -> None:
    if isinstance(model, dict):
        _collect_text_identities(vendors, families, model.get("name"))
        _collect_text_identities(vendors, families, model.get("version"))
        _add_identity_pair(vendors, families, str(model.get("vendor") or ""), str(model.get("family") or ""))
        _add_identity_pair(vendors, families, str(model.get("provider") or ""), "")
    elif isinstance(model, str) and model.strip():
        _collect_text_identities(vendors, families, model)

def _normalize_named_model(raw) -> dict | None:
    if isinstance(raw, str) and raw.strip():
        return _model_nv(raw.strip())
    if isinstance(raw, dict) and str(raw.get("name") or "").strip():
        return {"name": str(raw["name"]).strip(), "version": str(raw.get("version") or "?")}
    return None

def _resolve_builder_identity(manifest, builder_model, builder_vendor, builder_family):
    """Resolve builder model+vendor from manifest/caller; reject any internal or cross-source conflict."""
    routing = manifest.get("routing") or {}
    existing = routing.get("builder_model")
    existing_nv, caller_nv = _normalize_named_model(existing), (_normalize_named_model(builder_model) if builder_model is not None else None)
    if existing_nv and caller_nv:
        ev, cv = existing_nv["version"].strip().lower(), caller_nv["version"].strip().lower()
        if existing_nv["name"].lower() != caller_nv["name"].lower() or (ev not in ("", "?") and cv not in ("", "?") and ev != cv):
            return None, "unknown", "unknown", "conflicting builder_model: manifest=%r vs caller=%r" % (existing_nv, caller_nv)
    vendors: set[str] = set()
    families: set[str] = set()
    _collect_model_identity(vendors, families, existing)
    _collect_model_identity(vendors, families, builder_model)
    _add_identity_pair(vendors, families, str(routing.get("builder_vendor") or ""), str(routing.get("builder_family") or ""))
    _add_identity_pair(vendors, families, str(routing.get("builder_provider") or ""), "")
    _add_identity_pair(vendors, families, str(builder_vendor or ""), str(builder_family or ""))
    if len(vendors) > 1 or len(families) > 1:
        return None, "unknown", "unknown", "conflicting builder identity: vendors=%s families=%s" % (sorted(vendors), sorted(families))
    builder_known = (existing_nv is not None) or (caller_nv is not None)
    if not builder_known and (vendors or families):
        return None, "unknown", "unknown", "builder_vendor/builder_family asserted without a recorded builder_model"
    b_nv = dict(existing_nv or caller_nv or _model_nv(DEFAULT_BUILDER_MODEL))
    if b_nv.get("version") in ("", "?") and caller_nv and caller_nv.get("version") not in ("", "?"):
        b_nv["version"] = caller_nv["version"]
    return b_nv, (next(iter(vendors), "unknown") if builder_known else "unknown"), (next(iter(families), "unknown") if builder_known else "unknown"), None

def _index_scan_by_sig(scan: list[dict]) -> dict[str, dict]:
    by_sig: dict[str, dict] = {}
    for e in scan:
        prev = by_sig.get(e["sig"])
        if prev is None:
            by_sig[e["sig"]] = dict(e)
        elif _SEVERITY_RANK.get(e["severity"], 0) > _SEVERITY_RANK.get(prev["severity"], 0):
            by_sig[e["sig"]] = {**e, "human_review": bool(prev.get("human_review") or e.get("human_review"))}
        elif e.get("human_review"):
            prev["human_review"] = True
    return by_sig

_BAD_ENVELOPE_KEYS = ("error", "error_kind", "blocked", "failed", "failure", "exception")

def _repair_context(registry: dict[str, Finding], k: int) -> dict | None:
    if k <= 1:
        return None
    claimed = sorted({f.edit["location"] for f in registry.values() if f.lifecycle == "fixed-claimed"})
    open_mf = sorted({f.edit["location"] for f in registry.values() if f.severity == "must-fix" and f.lifecycle in BLOCKING_LIFECYCLE})
    return {"claimed_locations": claimed, "open_must_fix_locations": open_mf}

def _invoke_reviewer(reviewer, state, provenance, round_no, manifest, repair_ctx=None) -> tuple[list, dict | None]:
    if getattr(reviewer, "_accepts_repair_context", False):
        raw = reviewer(state, provenance, round_no, manifest, repair_ctx)
    elif getattr(reviewer, "_accepts_manifest", False):
        raw = reviewer(state, provenance, round_no, manifest)
    else:
        raw = reviewer(state, provenance, round_no)
    if isinstance(raw, list):
        return raw, None
    if isinstance(raw, dict):
        meta = raw.get("runtime_metadata")
        has_err = any(raw.get(k) for k in _BAD_ENVELOPE_KEYS) or raw.get("ok") is False
        if raw.get("status") == "ok" and isinstance(raw.get("edits"), list) and not has_err and (meta is None or isinstance(meta, dict)):
            return raw["edits"], meta
    detail = raw.get("error") or raw.get("reason") or raw.get("status") if isinstance(raw, dict) else type(raw).__name__
    raise ReviewerUnavailableError("reviewer returned non-list or non-ok payload: %s" % detail)

def _merge_edit(prev_edit: dict, new_edit: dict) -> dict:
    """Update a tracked finding monotonically while preserving canonical finding ID."""
    merged = {**new_edit, "id": prev_edit["id"], "sig": prev_edit["sig"]}
    if _SEVERITY_RANK.get(prev_edit.get("severity", ""), 0) > _SEVERITY_RANK.get(merged.get("severity", ""), 0):
        merged["severity"] = prev_edit["severity"]
    if prev_edit.get("human_review"):
        merged["human_review"] = True
    return merged

def _unique_finding_id(candidate: str, existing_ids: set[str], round_no: int) -> str:
    if candidate not in existing_ids:
        return candidate
    base = "%s-r%d" % (candidate, round_no)
    if base not in existing_ids:
        return base
    n = 2
    while "%s-%d" % (base, n) in existing_ids:
        n += 1
    return "%s-%d" % (base, n)

def _reconcile_round(registry: dict[str, Finding], scan_by_sig: dict, k: int):
    """Verify-prior + new-findings pass. Reintroduced verified-fixed findings reopen with stable ID."""
    verify_prior = []
    for sig, f in registry.items():
        present = sig in scan_by_sig
        if f.lifecycle == "waived-by-human" or (f.lifecycle == "verified-fixed" and not present):
            continue
        if present:
            outcome = "reintroduced" if f.lifecycle == "verified-fixed" else "still-present"
            f.edit = _merge_edit(f.edit, scan_by_sig[sig])
            f.set("open", k)
            verify_prior.append({"sig": sig, "id": f.edit["id"], "outcome": outcome, "lifecycle": "open"})
        else:
            f.set("verified-fixed", k)
            verify_prior.append({"sig": sig, "id": f.edit["id"], "outcome": "confirmed-gone", "lifecycle": "verified-fixed"})
    existing_ids, new_findings = {f.edit["id"] for f in registry.values()}, []
    for sig, e in scan_by_sig.items():
        if sig not in registry:
            uid = _unique_finding_id(e["id"], existing_ids, k)
            existing_ids.add(uid)
            registry[sig] = Finding({**e, "id": uid}, k)
            new_findings.append(registry[sig])
    return verify_prior, new_findings, [f for f in new_findings if f.severity == "must-fix"]

def _claim_key(entry: dict) -> tuple[str, ...]:
    cid, cfile, loc = (str(entry.get(k) or "").strip() for k in ("claim_id", "file", "locator"))
    return (cid, cfile, loc) if (cid and cfile and loc) else (cid, cfile, loc, str(entry.get("source") or entry.get("source_id") or "").strip())

def _parse_reviewed_claims(raw_reviewed, seen_sids: set[str]) -> tuple[set[tuple[str, ...]], set[str]]:
    if raw_reviewed is None:
        return set(), set()
    if not isinstance(raw_reviewed, list) or any(not isinstance(e, dict) for e in raw_reviewed):
        raise ReviewerUnavailableError("runtime_metadata.reviewed_claims must be a list of claim objects")
    keys: set[tuple[str, ...]] = set()
    cids: set[str] = set()
    for e in raw_reviewed:
        cid, cfile, loc, sid = (str(e.get(k) or "").strip() for k in ("claim_id", "file", "locator", "source_id"))
        if not (cid and cfile and loc and sid) or cid in cids:
            raise ReviewerUnavailableError("invalid or duplicate reviewed_claims entry: %r" % (cid or e,))
        cids.add(cid)
        if sid in seen_sids:
            keys.add((cid, cfile, loc))
    return keys, cids

def _parse_uncovered_claims(raw_uncovered) -> tuple[list[tuple[tuple[str, ...], dict]], set[str]]:
    if raw_uncovered is None:
        return [], set()
    if not isinstance(raw_uncovered, list) or any(not isinstance(e, dict) for e in raw_uncovered):
        raise ReviewerUnavailableError("runtime_metadata.not_reviewed_claims must be a list of objects")
    items, cids = [], set()
    for e in raw_uncovered:
        cid = str(e.get("claim_id") or "").strip()
        if cid and cid in cids:
            raise ReviewerUnavailableError("duplicate claim_id %r in not_reviewed_claims" % cid)
        if cid:
            cids.add(cid)
        items.append((_claim_key(e), dict(e)))
    return items, cids

def _update_uncovered_claims(uncovered_registry: dict[tuple[str, ...], dict],
                             reviewed_registry: set[tuple[str, ...]], runtime_meta) -> None:
    """Monotonically retain unreviewed claims; clear only on exact (claim_id, file, locator) proof."""
    if not isinstance(runtime_meta, dict) or (reviewed_registry and runtime_meta.get("reviewed_claims") is None):
        if reviewed_registry:
            raise ReviewerUnavailableError("later round omitted reviewed_claims after earlier claim tracking")
        return
    inputs_seen = runtime_meta.get("inputs_seen")
    seen_sids = {str(x.get("source_id") or "").strip() for x in inputs_seen if isinstance(x, dict)} if isinstance(inputs_seen, list) else set()
    rev_keys, rev_cids = _parse_reviewed_claims(runtime_meta.get("reviewed_claims"), seen_sids)
    unc_items, unc_cids = _parse_uncovered_claims(runtime_meta.get("not_reviewed_claims"))
    if rev_cids & unc_cids:
        raise ReviewerUnavailableError("claim_id conflict across reviewed and not_reviewed_claims: %s" % sorted(rev_cids & unc_cids))
    unc_keys = {k for k, _ in unc_items}
    dropped = reviewed_registry - rev_keys - unc_keys
    if reviewed_registry and dropped:
        raise ReviewerUnavailableError("previously reviewed claim(s) missing in later round: %s" % sorted(dropped)[:3])
    for key in rev_keys - unc_keys:
        uncovered_registry.pop(key, None)
    reviewed_registry.update(rev_keys)
    uncovered_registry.update(unc_items)

def _runtime_model_nv(actual_model, fallback_model):
    if isinstance(actual_model, dict) and actual_model.get("name"):
        return {"name": str(actual_model["name"]), "version": str(actual_model.get("version") or actual_model["name"])}
    if isinstance(actual_model, str) and actual_model.strip():
        return {"name": actual_model.strip(), "version": actual_model.strip()}
    return _model_nv(fallback_model)

def _build_round_entry(k, provenance, artifact_path, provenance_path, source_packet_path,
                       sources_seen, reviewer_model, checklist, surface, fmt, runtime_meta):
    prompt = rc.build_reviewer_prompt(provenance_summary=_provenance_summary(provenance),
                                      artifact_label=(artifact_path or "artifact (in-memory state)"),
                                      checklist=checklist, surface=surface, fmt=fmt)
    eff_model = _runtime_model_nv((runtime_meta or {}).get("actual_model"), reviewer_model)
    entry = rc.independence_round(k, prompt, eff_model, artifact_path=artifact_path, provenance_path=provenance_path,
                                  source_packet_path=source_packet_path, sources_seen=((runtime_meta or {}).get("inputs_seen") or sources_seen))
    if runtime_meta:
        hashes = entry["prompt_hashes"]
        for key, mkey in (("submitted_prompt_sha256", "reviewer_prompt_sha256"), ("input_artifact_sha256", "input_artifact_sha256"),
                          ("provenance_record_sha256", "provenance_record_sha256"), ("source_packet_sha256", "source_packet_sha256")):
            if runtime_meta.get(key):
                hashes[mkey] = str(runtime_meta[key])
        entry["manifest"].update({"reviewer_prompt_hash": hashes["reviewer_prompt_sha256"], "artifact_hash": hashes["input_artifact_sha256"], "provenance_hash": hashes["provenance_record_sha256"]})
        entry["runtime_evidence"] = {
            "actual_provider": runtime_meta.get("actual_provider"), "actual_family": runtime_meta.get("actual_family"),
            "actual_model": runtime_meta.get("actual_model"), "model_verified": runtime_meta.get("model_verified") is True,
            "simulated": runtime_meta.get("simulated") is not False, "binary_attested": runtime_meta.get("binary_attested") is True,
            "fresh_context": runtime_meta.get("fresh_context") is True, "reusable_transcript": runtime_meta.get("reusable_transcript") is not False, "room_id": runtime_meta.get("room_id"),
        }
    return entry, eff_model

def _round_runtime_problem(m, builder_vendor: str, builder_family: str) -> str | None:
    if not isinstance(m, dict):
        return "round lacked runtime metadata"
    if m.get("model_verified") is not True or m.get("simulated") is not False or m.get("binary_attested") is not True:
        return "round lacked verified non-simulated attested runtime evidence"
    if m.get("fresh_context") is not True or m.get("reusable_transcript") is not False or m.get("room_id"):
        return "round lacked fresh-context isolation (reused context, room, or reusable transcript)"
    prov, fam = str(m.get("actual_provider") or "").strip().lower(), str(m.get("actual_family") or "").strip().lower()
    inf_v, inf_f = infer_vendor_family(m.get("actual_model") or "")
    if not prov or prov in ("unknown", "conflict") or inf_v in ("unknown", "conflict") or prov != inf_v or (fam and fam != inf_f):
        return "reviewer provider/family (%r, %r) does not match verified model %r" % (prov, fam, m.get("actual_model"))
    if builder_vendor == "unknown" or prov == builder_vendor or (builder_family != "unknown" and inf_f == builder_family):
        return "reviewer provider %r not independently verified against builder %r" % (prov, builder_vendor)
    return None

def _apply_independence(manifest, readiness, reason, travel_class, builder_model, reviewer_model,
                        *, reviewer_vendor, reviewer_family, builder_vendor, builder_family,
                        reviewer_independence, reviewer_provider_id, sme, independence_signoff, round_metas):
    has_runtime = any(m is not None for m in round_metas)
    if not has_runtime and all(x is None for x in (reviewer_vendor, reviewer_family, reviewer_independence, reviewer_provider_id, sme)):
        return readiness, reason, None, False
    r_model, r_vend, r_fam = reviewer_model, reviewer_vendor, reviewer_family
    p_id, explicit, extra_problems = reviewer_provider_id, reviewer_independence, []
    if has_runtime:
        last_meta = next((m for m in reversed(round_metas) if m is not None), None)
        r_nv = _runtime_model_nv((last_meta or {}).get("actual_model"), reviewer_model)
        probs = [p for m in round_metas if (p := _round_runtime_problem(m, builder_vendor, builder_family))]
        manifest["routing"]["reviewer_model"] = {**r_nv, "context": "reviewer", "independent": not bool(probs)}
        r_model, p_id, explicit = r_nv, None, None
        extra_problems.extend(probs[:1])
        r_vend = str((last_meta or {}).get("actual_provider") or "").strip().lower() or None
        r_fam = str((last_meta or {}).get("actual_family") or r_vend or "").strip().lower() or None
        if (not round_metas or probs) and not rc.named_sme_ok(sme):
            explicit = "same-family"
    elif builder_vendor == "unknown" and not rc.named_sme_ok(sme):
        explicit = "same-family"
        extra_problems.append("builder identity unknown; cannot claim cross-vendor independence")
    indep = rc.classify_reviewer_independence(builder_model, r_model, reviewer_vendor=r_vend, reviewer_family=r_fam,
                                              builder_vendor=builder_vendor, builder_family=builder_family,
                                              sme=sme, provider_id=p_id, explicit=explicit)
    if extra_problems:
        indep["problems"] = list(indep.get("problems", [])) + extra_problems
    block, cap = rc.reviewer_independence_block(indep, travel_class, signoff=independence_signoff)
    manifest["routing"].update({"reviewer_independence": block, "reviewer_vendor": indep["reviewer_vendor"], "independence_level": indep["level"]})
    blocked = False
    if cap:
        manifest.setdefault("degraded_status", []).append(cap)
        capped = rc.apply_readiness_cap(readiness, cap["capped_at"])
        if capped != readiness:
            readiness, reason = capped, "%s | %s" % (reason, cap["condition"])
        blocked = (not block["acceptable"] and cap["capped_at"] == "blocked")
    if any(isinstance(m, dict) and (m.get("fresh_context") is False or m.get("reusable_transcript") is True or bool(m.get("room_id"))) for m in round_metas):
        readiness, reason, blocked = "not-ready", "%s | context isolation violated (reused context, room, or reusable transcript)" % reason, True
    return readiness, reason, block, blocked

def _blocked_result(run_id, status_reason, readiness_reason, rounds_run, findings, out_dir, write_files, extra=None):
    res = {"run_id": run_id, "skill": "trust-review", "phase": "review-result", "status": "blocked",
           "status_reason": status_reason, "readiness": "not-ready", "readiness_reason": readiness_reason,
           "converged": False, "rounds_run": rounds_run, "findings": findings, "must_own": [], **(extra or {})}
    if write_files:
        _write(out_dir, "review-result.json", res)
    return res


class Finding:
    __slots__ = ("sig", "edit", "lifecycle", "first_round", "history")

    def __init__(self, edit: dict, round_no: int):
        self.sig, self.edit, self.lifecycle, self.first_round, self.history = edit["sig"], edit, "open", round_no, [(round_no, "open")]

    @property
    def severity(self) -> str:
        return self.edit["severity"]

    def set(self, lifecycle: str, round_no: int):
        if lifecycle != self.lifecycle:
            self.lifecycle = lifecycle
            self.history.append((round_no, lifecycle))

    def to_dict(self) -> dict:
        return {**{k: self.edit.get(k) for k in rc.EDIT_FIELDS}, "status": self.lifecycle,
                "first_round": self.first_round, "history": [{"round": r, "lifecycle": lc} for r, lc in self.history]}


def run_loop(*, reviewer, builder=None, initial_state, provenance, out_dir, manifest,
             builder_model=None, reviewer_model=DEFAULT_REVIEWER_MODEL, max_rounds: int = 5,
             run_id: str | None = None, artifact_path: str | None = None, provenance_path: str | None = None,
             source_packet_path: str | None = None, write_files: bool = True, resolutions: dict | None = None,
             checklist: str | None = None, surface: str = "both", fmt: str | None = None,
             reviewer_vendor: str | None = None, reviewer_family: str | None = None,
             builder_vendor: str | None = None, builder_family: str | None = None,
             reviewer_independence: str | None = None, reviewer_provider_id: str | None = None,
             sme: dict | None = None, independence_signoff: dict | None = None):
    """Drive the build<->review loop to a SAFE verdict. Returns the result dict."""
    run_id = run_id or (_now().replace(":", "").replace("-", "")[:13] + "_review")
    os.makedirs(out_dir, exist_ok=True)
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 1:
        return _blocked_result(run_id, "invalid max_rounds (%r): at least one review round is required" % (max_rounds,),
                               "at least one successful review round is required before readiness.", 0, [], out_dir, write_files)
    if not isinstance(manifest, dict):
        return _blocked_result(run_id, "manifest missing or invalid", "manifest object is required.", 0, [], out_dir, write_files)
    checklist = checklist if checklist is not None else rc.checklist_text(surface)
    manifest = copy.deepcopy(manifest)
    manifest.setdefault("routing", {})
    b_nv, eff_b_vend, eff_b_fam, b_conflict = _resolve_builder_identity(manifest, builder_model, builder_vendor, builder_family)
    if b_conflict:
        return _blocked_result(run_id, b_conflict, "conflicting builder identity — cannot establish independence.", 0, [], out_dir, write_files)
    r_nv = _model_nv(reviewer_model)
    manifest["routing"].update({
        "policy": manifest["routing"].get("policy") or "two-context hostile review (trust-review)", "two_context": True,
        "builder_model": {**b_nv, "context": "builder", "independent": True},
        "reviewer_model": {**r_nv, "context": "reviewer", "independent": True},
        "independence_note": "builder=%s %s / reviewer=%s %s via Agent model override; reviewer runs in a fresh context with no builder reasoning" % (
            b_nv["name"], b_nv["version"], r_nv["name"], r_nv["version"]),
    })
    manifest.setdefault("rounds", [])
    if _HAVE_GATE:
        verdict = manifest_gate.gate(manifest)
        if verdict["status"] == "blocked":
            return _blocked_result(run_id, "model-run loop gated: " + verdict.get("reason", ""),
                                   "precondition not met — sensitivity/routing/travel-class must be recorded before any model round (S02 gate).",
                                   0, [], out_dir, write_files, {"gate": verdict})
    sources_seen = _sources_seen(manifest, provenance_path or artifact_path)
    registry: dict[str, Finding] = {}
    round_logs, converged, stop_round = [], False, None
    round_metas: list[dict | None] = []
    uncovered_registry: dict[tuple[str, ...], dict] = {}
    reviewed_registry: set[tuple[str, ...]] = set()
    for k in range(1, max_rounds + 1):
        try:
            raw_edits, runtime_meta = _invoke_reviewer(reviewer, initial_state, provenance, k, manifest, _repair_context(registry, k))
        except ReviewerUnavailableError as exc:
            return _blocked_result(run_id, "reviewer unavailable: %s" % exc, "independent reviewer unavailable — cannot declare readiness.",
                                   len(round_logs), [f.to_dict() for f in registry.values()], out_dir, write_files,
                                   {"reviewer_error": str(exc), "not_reviewed_claims": list(uncovered_registry.values())})
        ok, problems = _validate_raw_edits(raw_edits)
        if not ok:
            result = {"run_id": run_id, "skill": "trust-review", "phase": "review-result", "status": "failed",
                      "status_reason": "reviewer produced an invalid edit list: %s" % problems, "readiness": "not-ready", "rounds_run": k,
                      "findings": [f.to_dict() for f in registry.values()], "must_own": [], "not_reviewed_claims": list(uncovered_registry.values())}
            if write_files:
                _write(out_dir, "review-result.json", result)
            return result
        try:
            _update_uncovered_claims(uncovered_registry, reviewed_registry, runtime_meta)
        except ReviewerUnavailableError as exc:
            return _blocked_result(run_id, "reviewer metadata invalid: %s" % exc, "invalid reviewer metadata — cannot declare readiness.",
                                   len(round_logs), [f.to_dict() for f in registry.values()], out_dir, write_files,
                                   {"reviewer_error": str(exc), "not_reviewed_claims": list(uncovered_registry.values())})
        round_metas.append(runtime_meta)
        scan = [rc.normalize_edit(e) for e in raw_edits]
        scan_by_sig, prior_sigs = _index_scan_by_sig(scan), set(registry.keys())
        verify_prior, new_findings, new_must_fix = _reconcile_round(registry, scan_by_sig, k)
        unresolved_must_fix = [f for f in registry.values() if f.severity == "must-fix" and f.lifecycle in BLOCKING_LIFECYCLE]
        safe_stop = (not unresolved_must_fix) and (not new_must_fix)
        naive_stop = not [registry[s] for s in prior_sigs if registry[s].severity == "must-fix" and registry[s].lifecycle in BLOCKING_LIFECYCLE]
        round_entry, eff_model = _build_round_entry(k, provenance, artifact_path, provenance_path, source_packet_path,
                                                    sources_seen, reviewer_model, checklist, surface, fmt, runtime_meta)
        manifest["rounds"].append(round_entry)
        rlog = {
            "round": k, "surface": surface, "format": fmt, "verify_prior": verify_prior,
            "fresh_full_findings": [{"id": e["id"], "location": e["location"], "type": e["type"], "severity": e["severity"], "new": (e["sig"] not in prior_sigs)} for e in scan],
            "new_findings": [{"id": f.edit["id"], "location": f.edit["location"], "severity": f.severity} for f in new_findings],
            "new_must_fix": [f.edit["id"] for f in new_must_fix], "unresolved_must_fix": [f.edit["id"] for f in unresolved_must_fix],
            "safe_stop": safe_stop, "naive_stop": naive_stop, "regression_caught": bool(naive_stop and not safe_stop),
            "model": eff_model, "timestamp": round_entry["timestamp"],
        }
        round_logs.append(rlog)
        if write_files:
            _write(out_dir, "review-round-%d.json" % k, rlog)
            _write_md(out_dir, "review-round-%d.md" % k, _round_md(rlog, k))
            if k == 1:
                _write(out_dir, "review-edits.json", {"run_id": run_id, "skill": "trust-review", "phase": "review-edits",
                                                      "manifest": round_entry["manifest"], "edits": [{kk: e.get(kk) for kk in rc.EDIT_FIELDS} for e in scan]})
                _write_md(out_dir, "review-edits.md", _edits_md(scan, round_entry))
        if safe_stop:
            converged, stop_round = True, k
            break
        if k == max_rounds or builder is None:
            break
        initial_state, claimed = builder(initial_state, [f.edit for f in registry.values() if f.lifecycle == "open"], k)
        for sig in (claimed or []):
            if sig in registry and registry[sig].lifecycle == "open":
                registry[sig].set("fixed-claimed", k)
    gate_travel = (manifest.get("travel_class") or {}).get("effective", "")
    waiver_problems, human_gate_records = _apply_resolutions(registry, resolutions, max_rounds, gate_travel) if resolutions else ([], [])
    manifest["human_gate"] = {
        "travel_class": gate_travel, "signoff_required": rc.waiver_needs_signoff(gate_travel), "records": human_gate_records,
        "problems": waiver_problems, "limitations": [r["limitation"] for r in human_gate_records if r.get("applied") and r.get("limitation")],
    }
    if not converged:
        for f in registry.values():
            if f.lifecycle in NONTERMINAL:
                f.set("still-open", max_rounds)
    uncovered_claims = list(uncovered_registry.values())
    if uncovered_claims:
        converged, stop_round = False, None
    readiness, reason, must_own = _readiness(registry, gate_travel, waiver_problems, uncovered_claims, len(round_logs))
    readiness, reason, independence_block, independence_blocked = _apply_independence(
        manifest, readiness, reason, gate_travel, b_nv, reviewer_model, reviewer_vendor=reviewer_vendor, reviewer_family=reviewer_family,
        builder_vendor=eff_b_vend, builder_family=eff_b_fam, reviewer_independence=reviewer_independence,
        reviewer_provider_id=reviewer_provider_id, sme=sme, independence_signoff=independence_signoff, round_metas=round_metas)
    status_reason = ("converged: verified-clean or human-gated" if converged else
                     ("completed with %d unreviewed claim(s)" % len(uncovered_claims) if uncovered_claims else "round cap (%d) reached with unresolved findings" % max_rounds))
    result = {
        "run_id": run_id, "skill": "trust-review", "phase": "review-result", "surface": surface, "format": fmt,
        "status": "blocked" if independence_blocked else ("ok" if converged else "ok-with-warnings"),
        "status_reason": ("reviewer independence: " + independence_block["reason"]) if independence_blocked else status_reason,
        "readiness": readiness, "readiness_reason": reason, "converged": converged, "stop_round": stop_round,
        "rounds_run": len(round_logs), "max_rounds": max_rounds, "routing": manifest["routing"],
        "findings": [f.to_dict() for f in registry.values()], "must_own": must_own, "not_reviewed_claims": uncovered_claims,
        "regression_caught_in_rounds": [r["round"] for r in round_logs if r["regression_caught"]],
        "summary": {
            "must_fix_total": sum(1 for f in registry.values() if f.severity == "must-fix"),
            "must_fix_blocking": [f.edit["id"] for f in registry.values() if f.severity == "must-fix" and f.lifecycle in BLOCKING_LIFECYCLE],
            "verified_fixed": [f.edit["id"] for f in registry.values() if f.lifecycle == "verified-fixed"],
            "waived": [f.edit["id"] for f in registry.values() if f.lifecycle == "waived-by-human"],
            "still_open": [f.edit["id"] for f in registry.values() if f.lifecycle == "still-open"],
        },
        "waiver_problems": waiver_problems, "human_gate": manifest["human_gate"], "limitations": manifest["human_gate"]["limitations"],
        "reviewer_independence": independence_block, "degraded_status": manifest.get("degraded_status", []),
    }
    if write_files:
        _write(out_dir, "review-result.json", result)
        _write_md(out_dir, "review-result.md", _result_md(result))
        _write(out_dir, "manifest.json", manifest)
    return result

def _readiness(registry, travel_class, waiver_problems, uncovered_claims=None, rounds_run=1):
    blocking = [f for f in registry.values() if f.severity == "must-fix" and f.lifecycle in BLOCKING_LIFECYCLE]
    waived = [f for f in registry.values() if f.severity == "must-fix" and f.lifecycle == "waived-by-human"]
    must_own = []
    for f in registry.values():
        if f.severity == "must-fix" and f.lifecycle in BLOCKING_LIFECYCLE:
            must_own.append({"kind": "open-must-fix", "ref": f.edit["id"], "what": "%s @ %s" % (f.edit["type"], f.edit["location"])})
        elif f.lifecycle == "waived-by-human":
            must_own.append({"kind": "waived", "ref": f.edit["id"], "what": "%s @ %s (risk accepted by human)" % (f.edit["type"], f.edit["location"])})
        elif f.edit.get("human_review"):
            must_own.append({"kind": "human-review", "ref": f.edit["id"], "what": "%s @ %s needs a human decision" % (f.edit["type"], f.edit["location"])})
    for c in (uncovered_claims or []):
        must_own.append({"kind": "uncovered-claim", "ref": c.get("claim_id", "?"), "what": "claim @ %s cites unprovided source %s" % (c.get("locator", "?"), c.get("source", "?"))})
    if rounds_run < 1:
        return ("not-ready", "no review round completed — cannot declare readiness.", must_own)
    if waiver_problems:
        return ("not-ready", "waiver(s) invalid or missing signoff (%s) — finding stays blocking." % "; ".join(waiver_problems), must_own)
    if blocking:
        return ("not-ready", "%d must-fix unresolved (open/fixed-claimed/still-open) — do not let it travel." % len(blocking), must_own)
    if uncovered_claims:
        return ("not-ready", "%d claim(s) not reviewed (source not provided) — cannot declare ready." % len(uncovered_claims), must_own)
    if waived:
        return ("ready-with-limitations", "%d must-fix waived by a human (§4) — named limitations travel with the file." % len(waived), must_own)
    return ("ready", "every must-fix is verified-fixed; no waivers in play.", must_own)

def _apply_resolutions(registry, resolutions, round_no, gate_travel=""):
    """Move findings to verified-fixed / waived-by-human per §4 and emit persisted records."""
    problems, records = [], []
    travel = gate_travel if rc.waiver_needs_signoff(gate_travel) else (resolutions.get("travel_class", "") or gate_travel)
    for r in resolutions.get("resolutions", []):
        fid, target = r.get("finding_id"), r.get("lifecycle")
        f = next((x for x in registry.values() if x.edit["id"] == fid), None)
        if f is None:
            continue
        finding = {k: f.edit.get(k) for k in rc.EDIT_FIELDS}
        if target == "verified-fixed":
            f.set("verified-fixed", round_no)
            records.append(rc.human_gate_record(fid, lifecycle="verified-fixed", waiver=None, travel_class=travel, applied=True, finding=finding))
        elif target == "waived-by-human":
            w = r.get("waiver") or {}
            wp = rc.validate_waiver(w, travel)
            if wp:
                problems.append("%s: %s" % (fid, "; ".join(wp)))
            else:
                f.set("waived-by-human", round_no)
            records.append(rc.human_gate_record(fid, lifecycle="waived-by-human", waiver=w, travel_class=travel, applied=not wp, problems=wp or None, finding=finding))
    return problems, records

def _sources_seen(manifest, fallback_path):
    srcs = ((manifest.get("sensitivity") or {}).get("sources")) or []
    norm = {"none": "full", "excerpt": "excerpt", "mask": "masked-excerpt", "local-only": "redacted"}
    seen = [{"source_id": s.get("source_id", "S1"), "exposure": norm.get(s.get("redaction", "excerpt"), "excerpt"),
             "locator": fallback_path or "(provenance)", "sha256": rc.sha256_text(s.get("source_id", "S1"))} for s in srcs]
    return seen or [{"source_id": "S1", "exposure": "excerpt", "locator": fallback_path or "(provenance)", "sha256": rc.sha256_text("S1")}]

def _provenance_summary(provenance) -> str:
    if isinstance(provenance, dict):
        rp = provenance.get("repair_plan")
        if rp is not None:
            return "Workbook Doctor verdict: readiness=%s; %d repair-plan finding(s); %d assumption(s)." % (
                provenance.get("readiness", "?"), len(rp), len(provenance.get("assumptions", [])))
        return json.dumps(provenance)[:400]
    return str(provenance)[:400]

def _write(out_dir, name, obj):
    with open(os.path.join(out_dir, name), "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2)
        fh.write("\n")

def _write_md(out_dir, name, text):
    with open(os.path.join(out_dir, name), "w", encoding="utf-8") as fh:
        fh.write(text)

def _edits_md(scan, round_entry):
    lines = ["# Trust Review — edit list (enumerate-only)\n",
             "Reviewer model: **%s**  ·  prompt hash `%s`\n" % (round_entry["manifest"]["model"], round_entry["manifest"]["reviewer_prompt_hash"][:12]),
             "\n| id | location | type | severity | human-review | suggested repair |", "|---|---|---|---|---|---|"]
    lines.extend("| %s | %s | %s | %s | %s | %s |" % (e["id"], e["location"], e["type"], e["severity"], "yes" if e["human_review"] else "no", (e["suggested_repair"] or "")[:60]) for e in scan)
    return "\n".join(lines) + "\n"

def _round_md(rlog, k):
    lines = ["# Trust Review — round %d\n" % k, "- verify-prior: %d finding(s) re-checked" % len(rlog["verify_prior"]),
             "- fresh-full: %d finding(s) seen, %d new" % (len(rlog["fresh_full_findings"]), len(rlog["new_findings"])),
             "- new must-fix this round: %s" % (rlog["new_must_fix"] or "none"), "- unresolved must-fix: %s" % (rlog["unresolved_must_fix"] or "none"),
             "- **SAFE stop:** %s   ·   naive (verify-only) stop: %s" % (rlog["safe_stop"], rlog["naive_stop"])]
    if rlog["regression_caught"]:
        lines.append("\n> ⚠️ **Regression caught:** fresh full pass found a new must-fix after repair. SAFE loop continues.")
    return "\n".join(lines) + "\n"

def _result_md(result):
    s = result["summary"]
    lines = ["# Trust Review — result\n", "**Readiness: %s** — %s\n" % (result["readiness"].upper(), result["readiness_reason"]),
             "- status: `%s` — %s" % (result["status"], result["status_reason"]),
             "- rounds run: %d / %d  ·  converged: %s  ·  stop round: %s" % (result["rounds_run"], result["max_rounds"], result["converged"], result["stop_round"]),
             "- model split: builder **%s %s** / reviewer **%s %s**" % (
                 result["routing"]["builder_model"]["name"], result["routing"]["builder_model"]["version"],
                 result["routing"]["reviewer_model"]["name"], result["routing"]["reviewer_model"]["version"]),
             "- must-fix: %d total · %d blocking · %d verified-fixed · %d waived · %d still-open" % (
                 s["must_fix_total"], len(s["must_fix_blocking"]), len(s["verified_fixed"]), len(s["waived"]), len(s["still_open"]))]
    if result["regression_caught_in_rounds"]:
        lines.append("- **regression(s) caught in round(s): %s**" % result["regression_caught_in_rounds"])
    if result["must_own"]:
        lines.extend(["\n## A human must still own"] + ["- [%s] %s — %s" % (m["kind"], m["ref"], m["what"]) for m in result["must_own"]])
    if result.get("limitations"):
        lines.extend(["\n## Limitations that travel with the file (§4)"] + ["- %s" % lim for lim in result["limitations"]])
    hg = result.get("human_gate") or {}
    if hg.get("problems"):
        lines.extend(["\n## Human-gate problems (waiver rejected — finding stays blocking)"] + ["- %s" % p for p in hg["problems"]])
    return "\n".join(lines) + "\n"

def _verdict_reviewer(verdict):
    """A reviewer that enumerates from a Workbook Doctor verdict (deterministic)."""
    edits = rc.edits_from_verdict(verdict)
    return lambda state, provenance, round_no: edits

def _main(argv):
    ap = argparse.ArgumentParser(description="TR-02/TR-03 trust-review loop (enumerate-only CLI)")
    ap.add_argument("--verdict", required=True, help="workbook-verdict.json (M1 provenance)")
    ap.add_argument("--manifest", help="manifest stub (travel_class + sensitivity); else a minimal stub")
    ap.add_argument("--out", required=True)
    ap.add_argument("--run-id")
    ap.add_argument("--builder-model", default=None)
    ap.add_argument("--reviewer-model", default=DEFAULT_REVIEWER_MODEL)
    ap.add_argument("--max-rounds", type=int, default=5)
    ap.add_argument("--surface", default=None, help="excel | ppt | doc | both")
    ap.add_argument("--format", default=None, help="docx | pdf | md | html")
    args = ap.parse_args(argv)
    with open(args.verdict, encoding="utf-8") as fh:
        verdict = json.load(fh)
    if args.manifest and os.path.isfile(args.manifest):
        with open(args.manifest, encoding="utf-8") as fh:
            manifest = json.load(fh)
    else:
        manifest = _minimal_manifest(verdict)
    result = run_loop(
        reviewer=_verdict_reviewer(verdict), builder=None, initial_state={"from": "verdict"}, provenance=verdict,
        out_dir=args.out, manifest=manifest, builder_model=args.builder_model, reviewer_model=args.reviewer_model,
        max_rounds=args.max_rounds, run_id=args.run_id, artifact_path=args.verdict, provenance_path=args.verdict,
        surface=(args.surface or verdict.get("surface") or "both"), fmt=(args.format or verdict.get("format")),
    )
    print(json.dumps({k: result[k] for k in ("status", "readiness", "rounds_run", "readiness_reason") if k in result}, indent=2))
    return 0 if result["status"] in ("ok", "ok-with-warnings") else 3

def _minimal_manifest(verdict):
    tc = (verdict.get("inputs") or {}).get("travel_class") or "Travels"
    eff = {"board": "board-regulatory", "regulatory": "board-regulatory", "travels": "travels", "internal": "internal"}.get(str(tc).lower(), "travels")
    return {
        "manifest_version": "1", "run_id": verdict.get("run_id", "review"), "created": _now(),
        "artifact": {"path": (verdict.get("inputs") or {}).get("workbook", "artifact"), "sha256": "0" * 64, "kind": "workbook"},
        "travel_class": {"effective": eff}, "sensitivity": {"run_max": "confidential", "sources": [{"source_id": "S1", "sensitivity": "confidential"}]},
        "routing": {"policy": "two-context hostile review (trust-review)"},
    }

if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
