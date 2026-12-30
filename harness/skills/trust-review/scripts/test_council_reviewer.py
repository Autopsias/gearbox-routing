#!/usr/bin/env python3
"""Tests for /trust-review Council reviewer adapter and loop_controller hardening (S11)."""
from __future__ import annotations

import datetime as _dt
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

def _rel_date(days: int) -> str:
    return (_dt.datetime.now(_dt.timezone.utc).date() + _dt.timedelta(days=days)).isoformat()

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
REPO_ROOT = SKILL_ROOT.parents[1]
COUNCIL_SCRIPTS = REPO_ROOT / "skills" / "council" / "scripts"
TRUST_RUN_EVAL = REPO_ROOT / "skills" / "trust-run" / "scripts" / "eval_checks.py"
TRUST_REVIEW_EVAL = HERE / "eval_checks.py"

for _p in (str(HERE), str(SKILL_ROOT / "references" / "scripts"), str(COUNCIL_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import callers as council_callers  # noqa: E402  # ty: ignore[unresolved-import]
import council_reviewer as cr  # noqa: E402
import loop_controller as lc  # noqa: E402
import probe_binary  # noqa: E402  # ty: ignore[unresolved-import]
import providers as council_providers  # noqa: E402  # ty: ignore[unresolved-import]


def _attest_fakes(monkeypatch: pytest.MonkeyPatch, binaries: dict[str, Path]) -> None:
    """Explicitly stub binary attestation ONLY in synthetic unit tests exercising verified flow."""
    versions = {"codex": ("codex-cli 0.179.0", "2DC432GLL2"), "claude": ("2.1.353 (Claude Code)", "Q6L2SF6YDW")}

    def _fake_verify(guest: str, *, repo_root: Path, path_env: str | None = None) -> probe_binary.AttestedBinary:
        ver, team = versions[guest]
        return probe_binary.AttestedBinary(guest=guest, exec_path=binaries[guest], sha256="a" * 64, version=ver, team_id=team)

    monkeypatch.setattr(cr.probe_binary, "verify_production_guest_binary", _fake_verify)


def _edit(eid: str, loc: str, etype: str, severity: str = "must-fix", human: bool = True) -> dict[str, Any]:
    return {
        "id": eid, "location": loc, "type": etype, "severity": severity,
        "evidence": f"evidence for {eid}", "suggested_repair": f"fix {eid}",
        "human_review": human, "status": "open",
    }


def _manifest(
    *, travel_class: str = "board-regulatory", sensitivity: str = "internal", redaction_default: str = "excerpt",
    local_only: bool = False, no_upload: bool = False, waiver: dict[str, Any] | None = None,
    include_sensitivity: bool = True, builder_model: dict[str, str] | None = None, omit_builder_model: bool = False,
) -> dict[str, Any]:
    routing: dict[str, Any] = {"policy": f"{travel_class}/{sensitivity}", "local_only": local_only, "no_upload": no_upload, "reviewer_model": {"name": "Sonnet", "version": "5"}}
    if not omit_builder_model:
        routing["builder_model"] = builder_model or {"name": "Opus", "version": "5.5"}
    if waiver is not None:
        routing["waiver"] = waiver
    m: dict[str, Any] = {
        "manifest_version": "1.0", "run_id": "2026-12-19T1000_s11test", "created": "2026-12-19T10:00:00Z",
        "artifact": {"path": "board_memo.md", "sha256": "a" * 64, "kind": "document"},
        "travel_class": {"effective": travel_class}, "routing": routing,
    }
    if include_sensitivity:
        m["sensitivity"] = {"run_max": sensitivity, "redaction_default": redaction_default,
                            "sources": [{"source_id": "S1", "sensitivity": sensitivity, "redaction": redaction_default}]}
    return m


def _privacy() -> council_providers.PrivacyConfig:
    return council_providers.PrivacyConfig(
        brief_approved=True, payload_clearance_token=council_providers.NON_CONFIDENTIAL_TOKEN, isolation_mode="strict",
    )


def _write_fake_codex(
    target_dir: Path, *, responses: list[str], served_model: str = "gpt-5.4",
    exit_code: int = 0, log_path: Path | None = None, name: str = "fake_codex.py",
) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    script = target_dir / name
    resp_file = target_dir / f"{name}.responses.json"
    state_file = target_dir / f"{name}.idx.txt"
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    state_file.write_text("0", encoding="utf-8")
    log_file = log_path or (target_dir / f"{name}.calls.jsonl")
    code = f"""#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
out_file = None
for i, a in enumerate(args):
    if a == "-o" and i + 1 < len(args):
        out_file = pathlib.Path(args[i + 1])
idx_path = pathlib.Path({str(state_file)!r})
idx = int(idx_path.read_text(encoding="utf-8").strip())
idx_path.write_text(str(idx + 1), encoding="utf-8")
resps = json.loads(pathlib.Path({str(resp_file)!r}).read_text(encoding="utf-8"))
ans = resps[min(idx, len(resps) - 1)]
with open({str(log_file)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"call": idx + 1, "args": args, "prompt": prompt}}) + "\\n")
if {exit_code} != 0:
    sys.stderr.write("codex provider unavailable\\n")
    sys.exit({exit_code})
if out_file is not None:
    out_file.write_text(ans, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "ephemeral-0", "model": {served_model!r}}}))
print(json.dumps({{"type": "turn.started", "thread_id": "ephemeral-0", "turn_id": "turn-0", "model": {served_model!r}}}))
print(json.dumps({{"type": "item.completed", "thread_id": "ephemeral-0", "turn_id": "turn-0", "item": {{"id": "item-0", "type": "agent_message", "text": ans, "model": {served_model!r}}}}}))
print(json.dumps({{"type": "turn.completed", "thread_id": "ephemeral-0", "turn_id": "turn-0", "model": {served_model!r}}}))
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _write_fake_claude(target_dir: Path, *, response: str, served_model: str = "claude-sonnet-5", name: str = "fake_claude.py") -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    script = target_dir / name
    code = f"""#!{sys.executable}
import json, sys
_ = sys.stdin.read()
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "session_id": "ephemeral-claude-0", "result": {response!r}, "modelUsage": {{{served_model!r}: {{"inputTokens": 10, "outputTokens": 10}}}}}}))
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _make_clean_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample_repo"
    repo.mkdir(exist_ok=True)
    (repo / "README.md").write_text("# Synthetic Office Packet Repo\n", encoding="utf-8")
    return repo


# =============================================================================
# 1. Reintroduced verified-fixed + severity upgrade + duplicate signature
# =============================================================================
def test_reintroduced_verified_fix_blocks_readiness(tmp_path: Path) -> None:
    """Exercise A->B->A, A->B->C, A->B->empty, polish->must-fix upgrade, and duplicate sig."""
    edit_a = _edit("R-A", "Board!B5", "unsupported-number")
    edit_b = _edit("R-B", "Board!C9", "formula-inconsistency")
    edit_c = _edit("R-C", "Board!D2", "hardcode-in-calc-zone")

    def _builder(state: dict[str, Any], open_edits: list[dict[str, Any]], round_no: int):
        return {**state, "round": round_no}, [e["sig"] for e in open_edits]

    # A -> B -> A (reintroduced verified-fixed reopens and blocks readiness)
    seq_aba = [[edit_a], [edit_b], [edit_a]]
    res_aba = lc.run_loop(
        reviewer=lambda _s, _p, k: seq_aba[k - 1], builder=_builder, initial_state={"v": 0},
        provenance={"readiness": "not-ready", "repair_plan": []}, out_dir=str(tmp_path / "aba"),
        manifest=_manifest(travel_class="travels"), max_rounds=3,
    )
    assert res_aba["readiness"] == "not-ready" and res_aba["converged"] is False
    finding_a = next(f for f in res_aba["findings"] if f["id"] == "R-A")
    assert [h["lifecycle"] for h in finding_a["history"]] == ["open", "fixed-claimed", "verified-fixed", "open", "still-open"]

    # A -> B -> C (new regression blocks readiness)
    seq_abc = [[edit_a], [edit_b], [edit_c]]
    res_abc = lc.run_loop(
        reviewer=lambda _s, _p, k: seq_abc[k - 1], builder=_builder, initial_state={"v": 0},
        provenance={"readiness": "not-ready", "repair_plan": []}, out_dir=str(tmp_path / "abc"),
        manifest=_manifest(travel_class="travels"), max_rounds=3,
    )
    assert res_abc["readiness"] == "not-ready" and 3 in res_abc["regression_caught_in_rounds"]

    # A -> B -> empty (clean convergence -> ready)
    seq_ab_empty = [[edit_a], [edit_b], []]
    res_ready = lc.run_loop(
        reviewer=lambda _s, _p, k: seq_ab_empty[k - 1], builder=_builder, initial_state={"v": 0},
        provenance={"readiness": "not-ready", "repair_plan": []}, out_dir=str(tmp_path / "ab_empty"),
        manifest=_manifest(travel_class="travels"), max_rounds=3,
    )
    assert res_ready["readiness"] == "ready" and res_ready["converged"] is True and res_ready["stop_round"] == 3

    # Severity escalation across rounds: R-B polish in R1 -> must-fix in R2 must block readiness
    seq_esc = [
        [edit_a, _edit("R-B", "Board!C9", "formula-inconsistency", severity="polish")],
        [_edit("R-B", "Board!C9", "formula-inconsistency", severity="must-fix")],
    ]
    res_esc = lc.run_loop(
        reviewer=lambda _s, _p, k: seq_esc[k - 1], builder=_builder, initial_state={"v": 0},
        provenance={}, out_dir=str(tmp_path / "esc"), manifest=_manifest(travel_class="travels"), max_rounds=2,
    )
    assert res_esc["readiness"] == "not-ready" and res_esc["converged"] is False
    assert "R-B" in res_esc["summary"]["must_fix_blocking"]

    # Same-round duplicate signature: must-fix followed by polish retains must-fix
    dup_round = [
        _edit("R-1", "Board!B5", "unsupported-number", severity="must-fix"),
        _edit("R-2", "Board!B5", "unsupported-number", severity="polish"),
    ]
    res_dup = lc.run_loop(
        reviewer=lambda _s, _p, _k: dup_round, initial_state={"v": 0}, provenance={},
        out_dir=str(tmp_path / "dup"), manifest=_manifest(travel_class="travels"), max_rounds=1,
    )
    assert res_dup["readiness"] == "not-ready" and res_dup["summary"]["must_fix_blocking"] == ["R-1"]

    # Bypass 7 + ID preservation: recurring/reintroduced finding keeps original ID and highest severity
    seq_down = [[edit_a], [_edit("R-B", "Board!B5", "unsupported-number", severity="polish")]]
    res_down = lc.run_loop(
        reviewer=lambda _s, _p, k: seq_down[k - 1], builder=_builder, initial_state={"v": 0}, provenance={},
        out_dir=str(tmp_path / "downgrade"), manifest=_manifest(travel_class="travels"), max_rounds=2,
    )
    assert res_down["readiness"] == "not-ready" and res_down["converged"] is False and res_down["summary"]["must_fix_blocking"] == ["R-A"]
    assert [f["id"] for f in res_down["findings"]] == ["R-A"]

    seq_reintro_down2 = [[edit_a], [edit_b], [_edit("R-Z", "Board!B5", "unsupported-number", severity="polish"), _edit("R-A", "Board!E1", "hardcode-in-calc-zone")]]
    res_rd2 = lc.run_loop(
        reviewer=lambda _s, _p, k: seq_reintro_down2[k - 1], builder=_builder, initial_state={"v": 0}, provenance={},
        out_dir=str(tmp_path / "reintro_down2"), manifest=_manifest(travel_class="travels"), max_rounds=3,
    )
    assert res_rd2["readiness"] == "not-ready" and res_rd2["converged"] is False
    assert "R-A" in res_rd2["summary"]["must_fix_blocking"] and "R-A-r3" in res_rd2["summary"]["must_fix_blocking"]
    assert len({f["id"] for f in res_rd2["findings"]}) == len(res_rd2["findings"])


# =============================================================================
# 2. Pre-dispatch gates, conflicting manifests, source overrides, waivers, prompt masking
# =============================================================================
def test_pre_dispatch_gates_and_bypass_defenses(tmp_path: Path) -> None:
    repo = _make_clean_repo(tmp_path)
    call_log = tmp_path / "never_called.jsonl"
    fake_codex = _write_fake_codex(tmp_path, responses=["[]"], log_path=call_log)
    evidence = [{"source_id": "S1", "locator": "p.1", "excerpt": "Q3 revenue grew 12%."}]

    # (a) Missing sensitivity, local-only, restricted without waiver, forbidden provider, missing evidence, conflicts, waivers, duplicates
    w_base = {"owner": "CFO", "scope": "s", "rationale": "r", "signoff": "approved"}
    m_exp = _manifest(sensitivity="restricted", redaction_default="mask", waiver={**w_base, "expiry": _rel_date(-30)})
    m_bad_exp = _manifest(sensitivity="restricted", redaction_default="mask", waiver={**w_base, "expiry": "never"})
    m_wrong_p = _manifest(sensitivity="restricted", redaction_default="mask", waiver={**w_base, "expiry": _rel_date(30), "provider": "claude"})
    m_rej_w = _manifest(travel_class="travels", sensitivity="restricted", redaction_default="mask", waiver={**w_base, "expiry": _rel_date(30), "signoff": "rejected"})
    m_dup_loc = {**_manifest(sensitivity="internal"), "sensitivity": {"run_max": "internal", "redaction_default": "excerpt", "sources": [{"source_id": "S1", "sensitivity": "internal", "redaction": "local-only"}, {"source_id": "S1", "sensitivity": "internal", "redaction": "excerpt"}]}}
    m_src_gt = {**_manifest(sensitivity="internal"), "sensitivity": {"run_max": "internal", "redaction_default": "excerpt", "sources": [{"source_id": "S1", "sensitivity": "restricted", "redaction": "mask"}]}}
    cases = [
        ("no_sens", _manifest(include_sensitivity=False), _manifest(include_sensitivity=False), "codex", None, evidence),
        ("local", _manifest(local_only=True), _manifest(local_only=True), "codex", None, evidence),
        ("restricted", _manifest(sensitivity="restricted", redaction_default="mask"), _manifest(sensitivity="restricted", redaction_default="mask"), "codex", None, evidence),
        ("gemini", _manifest(), _manifest(), "gemini", None, evidence), ("unlisted", _manifest(), _manifest(), "codex", ("claude",), evidence),
        ("no_ev", _manifest(), _manifest(), "codex", None, []), ("conflict_noupload", _manifest(no_upload=False), _manifest(no_upload=True), "codex", None, evidence),
        ("expired_w", m_exp, m_exp, "codex", None, evidence), ("bad_exp_w", m_bad_exp, m_bad_exp, "codex", None, evidence),
        ("wrong_prov_w", m_wrong_p, m_wrong_p, "codex", None, evidence), ("rejected_w", m_rej_w, m_rej_w, "codex", None, evidence),
        ("dup_src_local", m_dup_loc, m_dup_loc, "codex", None, evidence), ("manifest_src_gt_runmax", m_src_gt, m_src_gt, "codex", None, evidence),
        ("undeclared_sid", _manifest(), _manifest(), "codex", None, [{"source_id": "S99", "locator": "p.1", "excerpt": "secret"}]),
        ("downgrade_sens", _manifest(sensitivity="confidential", redaction_default="mask"), _manifest(sensitivity="confidential", redaction_default="mask"), "codex", None,
         [{"source_id": "S1", "locator": "p.1", "excerpt": "secret", "sensitivity": "public", "redaction": "none"}]),
        ("upgrade_past_runmax", _manifest(sensitivity="internal"), _manifest(sensitivity="internal"), "codex", None,
         [{"source_id": "S1", "locator": "p.1", "excerpt": "secret", "sensitivity": "restricted", "redaction": "mask"}]),
    ]
    for name, ad_m, run_m, guest, allow, ev in cases:
        res = lc.run_loop(
            reviewer=cr.make_council_reviewer(manifest=ad_m, guest=guest, allowed_providers=allow, repo_root=repo, privacy=_privacy(), approved_evidence=ev, executable=str(fake_codex), state_root=tmp_path / f"st_{name}"),
            initial_state={}, provenance={}, out_dir=str(tmp_path / f"out_{name}"), manifest=run_m,
        )
        assert res["status"] == "blocked" and res["readiness"] == "not-ready" and (tmp_path / f"out_{name}" / "review-result.json").is_file(), f"case {name}: {res}"
    assert not call_log.exists(), "blocked pre-dispatch gates must make zero provider calls"

    # Prompt-field sanitization + Bypass 2 (banned token in IDs/checklist) + Bypass 3 (malformed claims)
    waiver = {"owner": "CFO", "scope": "masked", "rationale": "board", "expiry": _rel_date(30), "signoff": "approved"}
    restr_m = _manifest(sensitivity="restricted", redaction_default="mask", waiver=waiver)
    bundle = cr.build_evidence_bundle(
        manifest=restr_m,
        approved_evidence=[{"source_id": "S1", "locator": "Project Falcon tab", "excerpt": "Project Falcon EUR 48.2M"}],
        claims=[
            {"claim_id": "C1", "locator": "Falcon p.1", "source_id": "S1", "text": "Project Falcon made EUR 48.2M"},
            {"claim_id": "C2", "locator": "Falcon p.2", "source_id": "S99", "text": "Unapproved Falcon secret EUR 99M"},
        ],
        artifact_label="Falcon_board_memo.md", banned_tokens=("Falcon",),
    )
    assert "Falcon" not in bundle["prompt"] and "48.2M" not in bundle["prompt"] and "99M" not in bundle["prompt"] and "Unapproved" not in bundle["prompt"]
    assert len(bundle["not_reviewed_claims"]) == 1

    # Bypass 2: banned/non-canonical identifier fields or checklist banned token fail closed
    with pytest.raises(lc.ReviewerUnavailableError, match="canonical C<n>"):
        cr.build_evidence_bundle(
            manifest=restr_m, approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "safe"}],
            claims=[{"claim_id": "Falcon", "locator": "p.1", "source_id": "S1", "text": "rev"}], banned_tokens=("Falcon",),
        )
    with pytest.raises(lc.ReviewerUnavailableError, match="canonical S<n>"):
        cr.build_evidence_bundle(
            manifest={**restr_m, "sensitivity": {**restr_m["sensitivity"], "sources": [{"source_id": "Falcon", "sensitivity": "restricted", "redaction": "mask"}]}},
            approved_evidence=[{"source_id": "Falcon", "locator": "p.1", "excerpt": "safe"}], banned_tokens=("Falcon",),
        )
    with pytest.raises(lc.ReviewerUnavailableError, match="banned token"):
        cr.build_evidence_bundle(
            manifest=restr_m, approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "safe"}],
            checklist="Check Falcon directly", banned_tokens=("Falcon",),
        )

    # Bypass 3: non-dict claims, non-list claims, and empty-text/missing-locator covered claims fail closed
    bad_claim_cases: list[Any] = [
        ["raw string"],
        {"C1": "not a list"},
        [{"claim_id": "C1", "locator": "p.1", "source_id": "S1", "text": ""}],
        [{"claim_id": "C1", "locator": "", "source_id": "S1", "text": "ok"}],
    ]
    for bad_claims in bad_claim_cases:
        with pytest.raises(lc.ReviewerUnavailableError):
            cr.build_evidence_bundle(
                manifest=_manifest(), approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "safe"}],
                claims=bad_claims,
            )

    with pytest.raises(council_callers.CallerPolicyError, match="trust-review"):
        council_callers.resolve_caller_policy("trust-run")


# =============================================================================
# 3. Independence integrity: executable double, same-family, stale meta, builder identity
# =============================================================================
def test_independence_hardening_and_builder_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    evidence = [{"source_id": "S1", "locator": "p.1", "excerpt": "Q3 margin held at 18%."}]

    # (a) Explicit executable override AND PATH-injected test double (Bypass 4) both blocked without cross-vendor
    fake_codex = _write_fake_codex(tmp_path / "override", responses=["[]"], served_model="gpt-5.4")
    res_exe = lc.run_loop(
        reviewer=cr.make_council_reviewer(
            manifest=_manifest(travel_class="board-regulatory"), guest="codex", model="gpt-5.4",
            repo_root=repo, privacy=_privacy(), approved_evidence=evidence,
            executable=str(fake_codex), state_root=tmp_path / "st_exe",
        ),
        initial_state={}, provenance={}, out_dir=str(tmp_path / "exe_override"),
        manifest=_manifest(travel_class="board-regulatory"), builder_model="opus",
    )
    assert res_exe["status"] == "blocked" and res_exe["readiness"] == "not-ready"
    assert res_exe["reviewer_independence"]["level"] != "cross-vendor"

    path_log = tmp_path / "path_double.jsonl"
    path_bin = tmp_path / "path_bin"
    _write_fake_codex(path_bin, responses=["[]"], served_model="gpt-5.4", log_path=path_log, name="codex")
    monkeypatch.setenv("PATH", f"{path_bin}:{os.environ.get('PATH', '')}")
    res_path_double = lc.run_loop(
        reviewer=cr.make_council_reviewer(
            manifest=_manifest(travel_class="board-regulatory"), guest="codex", model="gpt-5.4",
            repo_root=repo, privacy=_privacy(), approved_evidence=evidence, state_root=tmp_path / "st_path_double",
        ),
        initial_state={}, provenance={}, out_dir=str(tmp_path / "path_double"),
        manifest=_manifest(travel_class="board-regulatory"), builder_model="opus",
    )
    assert res_path_double["status"] == "blocked" and res_path_double["readiness"] == "not-ready"
    assert "attestation" in res_path_double["status_reason"].lower() and not path_log.exists()

    # (b) Same-family via attested synthetic claude (even with misleading static cross_vendor_model label)
    bin_dir = tmp_path / "bin_attested"
    fc = _write_fake_claude(bin_dir, response="[]", served_model="claude-sonnet-5", name="claude")
    fx = _write_fake_codex(bin_dir, responses=["[]"], served_model="gpt-5.4", name="codex")
    _attest_fakes(monkeypatch, {"claude": fc, "codex": fx})

    res_same = lc.run_loop(
        reviewer=cr.make_council_reviewer(
            manifest=_manifest(travel_class="board-regulatory"), guest="claude", model="sonnet",
            repo_root=repo, privacy=_privacy(), approved_evidence=evidence, state_root=tmp_path / "st_same",
        ),
        initial_state={}, provenance={}, out_dir=str(tmp_path / "same_family"),
        manifest=_manifest(travel_class="board-regulatory"), builder_model="opus",
        reviewer_vendor="openai", reviewer_provider_id="cross_vendor_model",
    )
    assert res_same["status"] == "blocked" and res_same["readiness"] == "not-ready"
    assert res_same["reviewer_independence"]["level"] == "same-family"

    # Same-family with named-owner signoff caps at ready-with-limitations
    signoff = {"owner": "CFO", "decision": "accept same-family", "due_date": _rel_date(30), "signoff": "approved", "rationale": "outage"}
    res_signed = lc.run_loop(
        reviewer=cr.make_council_reviewer(
            manifest=_manifest(travel_class="board-regulatory"), guest="claude", model="sonnet",
            repo_root=repo, privacy=_privacy(), approved_evidence=evidence, state_root=tmp_path / "st_signed",
        ),
        initial_state={}, provenance={}, out_dir=str(tmp_path / "same_signed"),
        manifest=_manifest(travel_class="board-regulatory"), builder_model="opus", independence_signoff=signoff,
    )
    assert res_signed["readiness"] == "ready-with-limitations" and res_signed["reviewer_independence"]["level"] == "same-family"


def test_builder_identity_and_context_isolation_bypasses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    evidence = [{"source_id": "S1", "locator": "p.1", "excerpt": "Q3 margin held at 18%."}]
    bin_dir = tmp_path / "bin_id"
    fx = _write_fake_codex(bin_dir, responses=["[]"], served_model="gpt-5.4", name="codex")
    _attest_fakes(monkeypatch, {"codex": fx})

    # (c) Manifest builder=gpt-5.4 + omitted builder_model arg + verified gpt-5.4 reviewer -> same-family BLOCKED
    gpt_manifest = _manifest(travel_class="board-regulatory", builder_model={"name": "gpt-5.4", "version": "gpt-5.4"})
    res_same_gpt = lc.run_loop(
        reviewer=cr.make_council_reviewer(
            manifest=gpt_manifest, guest="codex", model="gpt-5.4",
            repo_root=repo, privacy=_privacy(), approved_evidence=evidence, state_root=tmp_path / "st_gpt",
        ),
        initial_state={}, provenance={}, out_dir=str(tmp_path / "same_gpt"), manifest=gpt_manifest,
    )
    assert res_same_gpt["status"] == "blocked" and res_same_gpt["readiness"] == "not-ready"
    assert res_same_gpt["reviewer_independence"]["level"] != "cross-vendor"

    # (d) Conflicting builder_model, dict vendor/version spoofs, compound names, and vendor without model
    spoof_dict = {"name": "gpt-5.4", "version": "gpt-5.4", "vendor": "anthropic"}
    ver_spoof_1 = {"name": "Opus", "version": "gpt-5.4"}
    ver_spoof_2 = {"name": "gpt-5.4", "version": "claude-5"}
    unk_m = _manifest(travel_class="board-regulatory", omit_builder_model=True)
    for tag, bm, bv, bf, man in (
        ("conflict_model", "opus", None, None, gpt_manifest),
        ("conflict_vendor", None, "anthropic", None, gpt_manifest),
        ("conflict_family", None, None, "claude", gpt_manifest),
        ("conflict_m_vendor", None, None, None, {**gpt_manifest, "routing": {**gpt_manifest["routing"], "builder_vendor": "anthropic"}}),
        ("spoof_arg_dict", spoof_dict, None, None, unk_m),
        ("spoof_man_dict", None, None, None, _manifest(travel_class="board-regulatory", builder_model=spoof_dict)),
        ("ver_spoof_man", None, None, None, _manifest(travel_class="board-regulatory", builder_model=ver_spoof_1)),
        ("ver_spoof_arg", ver_spoof_2, None, None, unk_m),
        ("compound_name", "gpt-5.4-claude", None, None, unk_m),
        ("vendor_no_model", None, "anthropic", None, unk_m),
    ):
        res_cb = lc.run_loop(
            reviewer=cr.make_council_reviewer(manifest=man, guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(), approved_evidence=evidence, state_root=tmp_path / f"st_{tag}"),
            initial_state={}, provenance={}, out_dir=str(tmp_path / tag), manifest=man, builder_model=bm, builder_vendor=bv, builder_family=bf,
        )
        assert res_cb["status"] == "blocked" and res_cb["readiness"] == "not-ready", f"{tag} failed: {res_cb}"

    # String manifest builder_model="gpt-5.4" + unknown builder identity both block cross-vendor
    str_gpt_m = {**_manifest(travel_class="board-regulatory", omit_builder_model=True)}
    str_gpt_m["routing"]["builder_model"] = "gpt-5.4"
    for tag, man in (("str_gpt", str_gpt_m), ("unk_b", _manifest(travel_class="board-regulatory", omit_builder_model=True))):
        res_b = lc.run_loop(
            reviewer=cr.make_council_reviewer(manifest=man, guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(), approved_evidence=evidence, state_root=tmp_path / f"st_{tag}"),
            initial_state={}, provenance={}, out_dir=str(tmp_path / tag), manifest=man,
        )
        assert res_b["status"] == "blocked" and res_b["readiness"] == "not-ready"

    # (f) Earlier verified cross-vendor meta does NOT survive a later unverified plain-list round
    r1_edit = _edit("R-1", "p.1", "unsupported-number")
    good_meta = {"actual_provider": "openai", "actual_family": "gpt", "actual_model": "gpt-5.4", "model_verified": True,
                 "simulated": False, "binary_attested": True, "fresh_context": True, "reusable_transcript": False, "room_id": None}
    res_mixed = lc.run_loop(
        reviewer=lambda _s, _p, k: ({"status": "ok", "edits": [r1_edit], "runtime_metadata": good_meta} if k == 1 else []),
        builder=lambda s, edits, k: ({**s, "r": k}, [e["sig"] for e in edits]),
        initial_state={"v": 0}, provenance={}, out_dir=str(tmp_path / "mixed"), manifest=_manifest(travel_class="board-regulatory"), builder_model="opus", max_rounds=2,
    )
    assert res_mixed["status"] == "blocked" and res_mixed["readiness"] == "not-ready" and res_mixed["reviewer_independence"]["level"] != "cross-vendor"

    # (g) Bypass 8: reused context / reusable transcript / shared room / unattested binary / conflicting actual_model block independence
    for tag, bad_patch in (
        ("reused_ctx", {"fresh_context": False}), ("reusable_tx", {"reusable_transcript": True}), ("shared_room", {"room_id": "room-1"}),
        ("unattested_bin", {"binary_attested": False}), ("spoofed_prov", {"actual_model": "claude-sonnet-5", "actual_provider": "openai"}),
        ("compound_rev", {"actual_model": "gpt-5.4-claude"}), ("ver_conflict_rev", {"actual_model": {"name": "gpt-5.4", "version": "claude-5"}}),
    ):
        res_iso = lc.run_loop(
            reviewer=lambda _s, _p, _k, m={**good_meta, **bad_patch}: {"status": "ok", "edits": [], "runtime_metadata": m},
            initial_state={}, provenance={}, out_dir=str(tmp_path / tag), manifest=_manifest(travel_class="board-regulatory"), builder_model="opus",
        )
        assert res_iso["status"] == "blocked" and res_iso["readiness"] == "not-ready" and res_iso["reviewer_independence"]["level"] != "cross-vendor", f"{tag} not blocked"


# =============================================================================
# 4. Malformed edits, failed/absent reviews, stale repair evidence, unavailability
# =============================================================================
def test_malformed_failed_absent_and_stale_repair_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    evidence = [{"source_id": "S1", "locator": "p.1", "excerpt": "Revenue 48.2M."}]

    # Malformed polish edit rejected before normalization
    res_mal = lc.run_loop(
        reviewer=lambda _s, _p, _k: [{"id": "P-01", "location": "slide 2", "type": "wording", "severity": "polish"}],
        initial_state={}, provenance={}, out_dir=str(tmp_path / "mal"), manifest=_manifest(travel_class="travels"),
    )
    assert res_mal["status"] == "failed" and res_mal["readiness"] == "not-ready" and "missing required field" in res_mal["status_reason"]

    # Bypass 6: failed/missing/null-status or error-bearing reviewer dicts and max_rounds=0 cannot produce ready
    for tag, bad_env in (
        ("fail_status", {"status": "failed", "edits": []}), ("missing_status_err", {"edits": [], "error": "timeout"}),
        ("null_status", {"status": None, "edits": []}), ("ok_with_err", {"status": "ok", "edits": [], "error": "partial failure"}),
        ("ok_false", {"status": "ok", "edits": [], "ok": False}), ("bad_meta", {"status": "ok", "edits": [], "runtime_metadata": "bad"}),
    ):
        res_bad = lc.run_loop(reviewer=lambda _s, _p, _k, env=bad_env: env, initial_state={}, provenance={}, out_dir=str(tmp_path / tag), manifest=_manifest())
        assert res_bad["status"] == "blocked" and res_bad["readiness"] == "not-ready", f"{tag} was not blocked"
    res_zero = lc.run_loop(reviewer=lambda _s, _p, _k: [], initial_state={}, provenance={}, out_dir=str(tmp_path / "zero_rounds"), manifest=_manifest(), max_rounds=0)
    assert res_zero["status"] == "blocked" and res_zero["readiness"] == "not-ready" and res_zero["rounds_run"] == 0

    # Subprocess failure -> ReviewerUnavailableError -> blocked/not-ready
    failing_codex = _write_fake_codex(tmp_path / "fail_bin", responses=["[]"], exit_code=1)
    res_unavail = lc.run_loop(
        reviewer=cr.make_council_reviewer(manifest=_manifest(), guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(), approved_evidence=evidence, executable=str(failing_codex), state_root=tmp_path / "st_unavail"),
        initial_state={}, provenance={}, out_dir=str(tmp_path / "unavail"), manifest=_manifest(),
    )
    assert res_unavail["status"] == "blocked" and res_unavail["readiness"] == "not-ready" and res_unavail["rounds_run"] == 0

    # Repaired artifact without evidence_fn OR with stale evidence_fn blocks instead of returning ready
    r1_edit, bin_dir = _edit("R-1", "p.1", "unsupported-number"), tmp_path / "bin_stale"
    for tag, ev_fn in (("no_evfn", None), ("stale_evfn", lambda _s, _p, _k: (evidence, None))):
        fx_stale = _write_fake_codex(bin_dir, responses=[json.dumps([r1_edit]), "[]"], served_model="gpt-5.4", name=f"codex_{tag}")
        _attest_fakes(monkeypatch, {"codex": fx_stale})
        res_st = lc.run_loop(
            reviewer=cr.make_council_reviewer(manifest=_manifest(), guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(), approved_evidence=evidence, evidence_fn=ev_fn, state_root=tmp_path / f"st_{tag}"),
            builder=lambda s, edits, k: ({**s, "v": k}, [e["sig"] for e in edits]),
            initial_state={"v": 0}, provenance={}, out_dir=str(tmp_path / tag), manifest=_manifest(), max_rounds=2,
        )
        assert res_st["status"] == "blocked" and res_st["readiness"] == "not-ready"
        if tag == "stale_evfn":
            assert "stale evidence" in res_st["status_reason"].lower()


# =============================================================================
# 5. Authorized independent Council review + fresh repair evidence + E1 & trust-run E4/E5
# =============================================================================
def test_authorized_independent_council_review_and_eval_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    waiver = {"owner": "CFO", "scope": "masked Q3 excerpts", "rationale": "board signoff", "expiry": _rel_date(30), "signoff": "approved"}
    manifest = _manifest(travel_class="board-regulatory", sensitivity="restricted", redaction_default="mask", waiver=waiver)
    r1_finding = _edit("R-01", "p.1", "unsupported-number", "must-fix")

    # Part A: With uncovered claim citing S99 -> run_loop itself returns readiness='not-ready', E1 + E4 + E5 pass
    bin_a = tmp_path / "bin_a"
    call_log_a = tmp_path / "codex_a.jsonl"
    fx_a = _write_fake_codex(bin_a, responses=[json.dumps([r1_finding]), "[]"], served_model="gpt-5.4", log_path=call_log_a, name="codex")
    _attest_fakes(monkeypatch, {"codex": fx_a})

    def _ev_uncovered(state: dict[str, Any], _prov: Any, _k: int):
        ev = [{"source_id": "S1", "locator": "Outputs!B14", "excerpt": f"Project Falcon rev EUR 48.2M rev={state['v']} margin 12%."}]
        cl = [
            {"claim_id": "C1", "file": "board_memo.md", "locator": "p.1", "source_id": "S1", "text": f"Revenue grew 12% (v{state['v']})."},
            {"claim_id": "C2", "file": "board_memo.md", "locator": "p.2", "source_id": "S99", "text": "Headcount rose 5%."},
        ]
        return ev, cl

    run_dir = tmp_path / "council_board_uncovered"
    res_unc = lc.run_loop(
        reviewer=cr.make_council_reviewer(
            manifest=manifest, guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(),
            approved_evidence=[], allowed_providers=("codex",), state_root=tmp_path / "st_a",
            artifact_label="board_memo.md", surface="doc", fmt="md", banned_tokens=("Falcon",), evidence_fn=_ev_uncovered,
        ),
        builder=lambda s, edits, k: ({**s, "v": k}, [e["sig"] for e in edits]),
        initial_state={"v": 0}, provenance={"surface": "doc", "format": "md"},
        out_dir=str(run_dir), manifest=manifest, builder_model="opus", reviewer_model="sonnet",
        surface="doc", fmt="md", max_rounds=3,
    )
    assert res_unc["readiness"] == "not-ready"
    assert res_unc["reviewer_independence"]["level"] == "cross-vendor"
    assert len(res_unc["not_reviewed_claims"]) == 1 and res_unc["not_reviewed_claims"][0]["source"] == "S99"

    calls = [json.loads(line) for line in call_log_a.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(calls) == 2 and calls[0]["prompt"] != calls[1]["prompt"]
    for c in calls:
        assert "--ephemeral" in c["args"] and "Falcon" not in c["prompt"] and "48.2M" not in c["prompt"]

    saved_manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert saved_manifest["rounds"][0]["prompt_hashes"]["input_artifact_sha256"] != saved_manifest["rounds"][1]["prompt_hashes"]["input_artifact_sha256"]

    e1 = subprocess.run([sys.executable, str(TRUST_REVIEW_EVAL), "--run-dir", str(run_dir)], capture_output=True, text=True, check=False)
    assert e1.returncode == 0 and "E1 PASS" in e1.stdout, e1.stdout + e1.stderr

    for fname in ("travel-class-router.json", "source-packet.json", "claim-audit.json", "evidence-map.json", "human-gate-digest.json"):
        (run_dir / fname).write_text("{}", encoding="utf-8")
    summary = {
        "travel_class": "board-regulatory",
        "verdict": res_unc["readiness"],  # derived directly from actual controller result!
        "reviewer_independence": res_unc["reviewer_independence"]["level"],
        "not_reviewed_claims": res_unc["not_reviewed_claims"],
        "fix_list": [{"severity": "must-fix", "file": "board_memo.md", "locator": "p.2"}],
    }
    (run_dir / "trust-run-summary.json").write_text(json.dumps(summary), encoding="utf-8")
    tr_eval = subprocess.run([sys.executable, str(TRUST_RUN_EVAL), "--run-dir", str(run_dir)], capture_output=True, text=True, check=False)
    assert tr_eval.returncode == 0 and "E4 PASS" in tr_eval.stdout and "E5 PASS" in tr_eval.stdout, tr_eval.stdout + tr_eval.stderr

    # Part B: Fully covered claims + fresh repaired evidence -> readiness='ready' + cross-vendor + E1 PASS
    bin_b = tmp_path / "bin_b"
    fx_b = _write_fake_codex(bin_b, responses=[json.dumps([r1_finding]), "[]"], served_model="gpt-5.4", name="codex")
    _attest_fakes(monkeypatch, {"codex": fx_b})

    def _ev_covered(state: dict[str, Any], _prov: Any, _k: int):
        ev = [{"source_id": "S1", "locator": "Outputs!B14", "excerpt": f"Project Falcon rev EUR 48.2M rev={state['v']} margin 12%."}]
        cl = [{"claim_id": "C1", "file": "board_memo.md", "locator": "p.1", "source_id": "S1", "text": f"Revenue grew 12% (v{state['v']})."}]
        return ev, cl

    run_dir_b = tmp_path / "council_board_clean"
    res_clean = lc.run_loop(
        reviewer=cr.make_council_reviewer(
            manifest=manifest, guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(),
            approved_evidence=[], allowed_providers=("codex",), state_root=tmp_path / "st_b",
            artifact_label="board_memo.md", surface="doc", fmt="md", banned_tokens=("Falcon",), evidence_fn=_ev_covered,
        ),
        builder=lambda s, edits, k: ({**s, "v": k}, [e["sig"] for e in edits]),
        initial_state={"v": 0}, provenance={"surface": "doc", "format": "md"},
        out_dir=str(run_dir_b), manifest=manifest, builder_model="opus", reviewer_model="sonnet",
        surface="doc", fmt="md", max_rounds=3,
    )
    assert res_clean["status"] == "ok" and res_clean["readiness"] == "ready"
    assert res_clean["reviewer_independence"]["level"] == "cross-vendor"
    e1_b = subprocess.run([sys.executable, str(TRUST_REVIEW_EVAL), "--run-dir", str(run_dir_b)], capture_output=True, text=True, check=False)
    assert e1_b.returncode == 0 and "E1 PASS" in e1_b.stdout


# =============================================================================
# 6. 17-criterion rubric bounds + failing control + preserved offline/SME/waivers
# =============================================================================
def _check_council_skill_integration(tr_review_text: str, tr_run_text: str, tr_run_codex_text: str) -> list[str]:
    problems: list[str] = []
    for label, text, reqs in (
        ("trust-review/SKILL.md", tr_review_text, ("council_reviewer.py", "--caller trust-review --one-shot", "ReviewerUnavailableError")),
        ("trust-run/SKILL.md", tr_run_text, ("council_reviewer.py", "--caller trust-review --one-shot", "trust-run` never calls Council directly")),
        ("trust-run/codex/SKILL.md", tr_run_codex_text, ("council_reviewer.py", "fresh context per round", "blocked or simulated")),
    ):
        if len(text.splitlines()) > 300:
            problems.append(f"{label} exceeds 300 lines")
        if not text.startswith("---\nname: "):
            problems.append(f"{label} missing frontmatter")
        for token in reqs:
            if token not in text:
                problems.append(f"{label} missing {token!r}")
    return problems


def test_edited_skills_rubric_bounds_and_failing_control() -> None:
    tr_review = (REPO_ROOT / "skills" / "trust-review" / "SKILL.md").read_text(encoding="utf-8")
    tr_run = (REPO_ROOT / "skills" / "trust-run" / "SKILL.md").read_text(encoding="utf-8")
    tr_codex = (REPO_ROOT / "skills" / "trust-run" / "codex" / "SKILL.md").read_text(encoding="utf-8")
    assert _check_council_skill_integration(tr_review, tr_run, tr_codex) == []
    stripped = tr_review.replace("council_reviewer.py", "").replace("--caller trust-review --one-shot", "")
    assert _check_council_skill_integration(stripped, tr_run, tr_codex)


def test_preserves_reference_reviewer_sme_waivers_and_recursion_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    verdict = {"readiness": "not-ready", "repair_plan": [{"check": "source_packet_link", "sheet": "Board", "locator": "B5", "severity": "must-fix", "action": "add source for B5"}]}
    waiver_res = {"resolutions": [{"finding_id": "R-01", "lifecycle": "waived-by-human", "waiver": {"owner": "CFO", "decision": "accept Q3 estimate", "due_date": _rel_date(30), "signoff": "approved", "rationale": "board approved"}}]}
    res = lc.run_loop(
        reviewer=lc._verdict_reviewer(verdict), initial_state={"from": "verdict"}, provenance=verdict,
        out_dir=str(tmp_path / "ref_sme"), manifest=_manifest(travel_class="board-regulatory"),
        resolutions=waiver_res, sme={"owner": "VP Finance", "signoff": "approved"},
    )
    assert res["readiness"] == "ready-with-limitations" and res["reviewer_independence"]["level"] == "named-human-SME" and res["limitations"]

    monkeypatch.setenv(council_providers.COUNCIL_RECURSION_GUARD_ENV, "1")
    with pytest.raises(lc.ReviewerUnavailableError, match="recursion|recursive"):
        cr.check_dispatch_gates(_manifest(), guest="codex", privacy=_privacy())


def test_source_masking_monotonic_uncovered_claims_and_council_empty_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Negative + positive matrix for whole-bundle masking, canonical claim identity, and empty edit fields."""
    repo = _make_clean_repo(tmp_path)
    # 1. Whole-bundle masking: missing locator on weaker source S2 uses masked safe_label; claim mask & custom checklist also mask
    m_mask = {**_manifest(travel_class="travels", sensitivity="internal", redaction_default="excerpt"),
              "sensitivity": {"run_max": "internal", "redaction_default": "excerpt", "sources": [
                  {"source_id": "S1", "sensitivity": "internal", "redaction": "mask"},
                  {"source_id": "S2", "sensitivity": "internal", "redaction": "excerpt"},
              ]}}
    b_mask = cr.build_evidence_bundle(
        manifest=m_mask,
        approved_evidence=[
            {"source_id": "S1", "locator": "Project Falcon tab", "excerpt": "Project Falcon EUR 48.2M"},
            {"source_id": "S2", "excerpt": "Public headline margin 12%."},  # missing locator -> must use masked safe_label!
        ],
        claims=[
            {"claim_id": "C1", "locator": "Project Falcon EUR 48.2M", "source_id": "S1", "text": "Project Falcon EUR 48.2M"},
            {"claim_id": "C2", "locator": "Project Orion EUR 77.0M", "source_id": "S99", "text": "Project Orion EUR 77.0M"},
        ],
        artifact_label="Project Falcon EUR 99.0M.md", checklist="Check Project Alpha EUR 55.0M",
    )
    for leak in ("Falcon", "48.2M", "Alpha", "55.0M", "Orion", "77.0M", "99.0M"):
        assert leak not in b_mask["prompt"], f"unmasked token {leak!r} leaked into prompt"
    assert all("Falcon" not in item["locator"] and "99.0M" not in item["locator"] for item in b_mask["inputs_seen"])
    # Claim-level mask override on an internal/excerpt manifest also masks artifact_label
    b_cmask = cr.build_evidence_bundle(
        manifest=_manifest(travel_class="travels", sensitivity="internal", redaction_default="excerpt"),
        approved_evidence=[{"source_id": "S1", "excerpt": "safe"}],
        claims=[{"claim_id": "C1", "locator": "p.1", "source_id": "S1", "text": "Project Zenith EUR 15.0M", "redaction": "mask"}],
        artifact_label="Project Zenith EUR 88.0M.md",
    )
    assert all(tok not in b_cmask["prompt"] for tok in ("Zenith", "15.0M", "88.0M"))
    with pytest.raises(lc.ReviewerUnavailableError, match="local-only"):
        cr.build_evidence_bundle(manifest=m_mask, approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "ok"}],
                                 claims=[{"claim_id": "C1", "locator": "p.1", "source_id": "S99", "text": "x", "redaction": "local-only"}])
    # Duplicate claim_id in the same round fails closed before dispatch
    with pytest.raises(lc.ReviewerUnavailableError, match="duplicate claim_id"):
        cr.build_evidence_bundle(
            manifest=m_mask, approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "ok"}],
            claims=[{"claim_id": "C1", "locator": "p.1", "source_id": "S99", "text": "uncovered"},
                    {"claim_id": "C1", "locator": "p.2", "source_id": "S1", "text": "covered"}],
        )

    # 2. Canonical (claim_id, file, locator) identity: locator/file spoof, unseen source, dict shape, and duplicate IDs all block/retain
    r1_edit = _edit("R-1", "p.1", "unsupported-number")
    r1_meta = {"not_reviewed_claims": [{"claim_id": "C2", "file": "m.md", "locator": "p.2", "source": "S99"}], "inputs_seen": [{"source_id": "S1"}]}
    for tag, r2_meta in (
        ("unseen_src", {"reviewed_claims": [{"claim_id": "C2", "file": "m.md", "locator": "p.2", "source_id": "S99"}], "inputs_seen": [{"source_id": "S1"}]}),
        ("wrong_loc", {"reviewed_claims": [{"claim_id": "C2", "file": "m.md", "locator": "p.9", "source_id": "S1"}], "inputs_seen": [{"source_id": "S1"}]}),
        ("wrong_file", {"reviewed_claims": [{"claim_id": "C2", "file": "other.md", "locator": "p.2", "source_id": "S1"}], "inputs_seen": [{"source_id": "S1"}]}),
        ("legacy_dict", {"reviewed_claims": {"C2": "S1"}, "inputs_seen": [{"source_id": "S1"}]}),
        ("dup_unc", {"not_reviewed_claims": [{"claim_id": "C2", "file": "m.md", "locator": "p.2", "source": "S99"},
                                             {"claim_id": "C2", "file": "m.md", "locator": "p.3", "source": "S98"}]}),
    ):
        res_sp = lc.run_loop(
            reviewer=lambda _s, _p, k, m2=r2_meta: ({"status": "ok", "edits": [r1_edit], "runtime_metadata": r1_meta} if k == 1
                                                    else {"status": "ok", "edits": [], "runtime_metadata": m2}),
            builder=lambda s, edits, k: ({**s, "v": k}, [e["sig"] for e in edits]),
            initial_state={"v": 0}, provenance={}, out_dir=str(tmp_path / f"sp_{tag}"), manifest=_manifest(travel_class="travels"), max_rounds=2,
        )
        assert res_sp["readiness"] == "not-ready" and any(c["locator"] == "p.2" for c in res_sp["not_reviewed_claims"]), f"{tag} cleared C2"

    # 3. Council reviewer returning empty evidence/suggested_repair on polish finding fails before normalization
    m_two = {**_manifest(travel_class="board-regulatory", sensitivity="internal"),
             "sensitivity": {"run_max": "internal", "redaction_default": "excerpt", "sources": [
                 {"source_id": "S1", "sensitivity": "internal", "redaction": "excerpt"},
                 {"source_id": "S2", "sensitivity": "internal", "redaction": "excerpt"},
             ]}}
    bad_polish = [{"id": "P-1", "location": "p.1", "type": "wording", "severity": "polish", "evidence": "", "suggested_repair": "x", "human_review": False}]
    fx_bad = _write_fake_codex(tmp_path / "bin_bp", responses=[json.dumps(bad_polish)], served_model="gpt-5.4", name="codex_bad")
    _attest_fakes(monkeypatch, {"codex": fx_bad})
    res_bp = lc.run_loop(
        reviewer=cr.make_council_reviewer(manifest=m_two, guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(),
                                          approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "safe"}], state_root=tmp_path / "st_bp"),
        initial_state={}, provenance={}, out_dir=str(tmp_path / "bad_polish"), manifest=m_two, builder_model="opus",
    )
    assert res_bp["status"] == "failed" and res_bp["readiness"] == "not-ready"


def test_repair_continuity_and_cli_builder_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Repair continuity rejects dropped claims & unrelated prompt edits; CLI preserves manifest builder_model."""
    repo = _make_clean_repo(tmp_path)
    m_two = {**_manifest(travel_class="board-regulatory", sensitivity="internal"),
             "sensitivity": {"run_max": "internal", "redaction_default": "excerpt", "sources": [
                 {"source_id": "S1", "sensitivity": "internal", "redaction": "excerpt"},
                 {"source_id": "S2", "sensitivity": "internal", "redaction": "excerpt"},
             ]}}
    r1_edit = _edit("R-1", "p.1", "unsupported-number")
    base_ev = [{"source_id": "S1", "locator": "Outputs!B14", "excerpt": "Rev grew 12%."}, {"source_id": "S2", "locator": "Outputs!B20", "excerpt": "Margin 18%."}]
    base_cl = [{"claim_id": "C1", "file": "m.md", "locator": "p.1", "source_id": "S1", "text": "Rev 12% (v0)."},
               {"claim_id": "C2", "file": "m.md", "locator": "p.2", "source_id": "S2", "text": "Margin 18% (v0)."}]

    # Negative continuity cases: drop covered C2, drop uncovered C2, mutate unrelated S2, mutate unrelated C2, unlinked slide 9
    bad_modes = (
        ("drop_covered", r1_edit, lambda _s, _p, k: (base_ev, [{**base_cl[0], "text": f"Rev 12% (v{k})."}] if k > 1 else base_cl)),
        ("drop_uncovered", r1_edit, lambda _s, _p, k: ([base_ev[0]], [{**base_cl[0], "text": f"Rev 12% (v{k})."}] if k > 1 else [base_cl[0], {**base_cl[1], "source_id": "S99"}])),
        ("unrelated_excerpt", r1_edit, lambda _s, _p, k: ([base_ev[0], {"source_id": "S2", "locator": "Outputs!B20", "excerpt": f"Margin 18% r{k}."}], base_cl)),
        ("unrelated_claim", r1_edit, lambda _s, _p, k: (base_ev, [base_cl[0], {**base_cl[1], "text": f"Margin 18% (v{k})."}])),
        ("unlinked_loc", _edit("R-9", "slide 9", "unsupported-number"), lambda _s, _p, k: (base_ev, [{**base_cl[0], "text": f"Rev 12% (v{k})."}, base_cl[1]])),
    )
    for tag, finding, ev_fn in bad_modes:
        clog = tmp_path / f"clog_{tag}.jsonl"
        fx = _write_fake_codex(tmp_path / f"bin_{tag}", responses=[json.dumps([finding]), "[]"], served_model="gpt-5.4", log_path=clog, name=f"codex_{tag}")
        _attest_fakes(monkeypatch, {"codex": fx})
        res = lc.run_loop(
            reviewer=cr.make_council_reviewer(manifest=m_two, guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(),
                                              approved_evidence=[], evidence_fn=ev_fn, state_root=tmp_path / f"st_{tag}"),
            builder=lambda s, edits, k: ({**s, "v": k}, [e["sig"] for e in edits]),
            initial_state={"v": 0}, provenance={}, out_dir=str(tmp_path / f"out_{tag}"), manifest=m_two, builder_model="opus", max_rounds=2,
        )
        assert res["status"] == "blocked" and res["readiness"] == "not-ready", f"{tag} not blocked: {res}"
        assert len(clog.read_text(encoding="utf-8").splitlines()) == 1, f"{tag} dispatched round 2 despite invalid repair evidence"

    # Positive control: updating repaired C1 @ p.1 while keeping C2 @ p.2 and supplying S2 for uncovered C2 -> ready
    fx_ok = _write_fake_codex(tmp_path / "bin_ok", responses=[json.dumps([r1_edit]), "[]"], served_model="gpt-5.4", name="codex_ok")
    _attest_fakes(monkeypatch, {"codex": fx_ok})
    res_ok = lc.run_loop(
        reviewer=cr.make_council_reviewer(
            manifest=m_two, guest="codex", model="gpt-5.4", repo_root=repo, privacy=_privacy(), approved_evidence=[], state_root=tmp_path / "st_ok",
            evidence_fn=lambda s, _p, k: (base_ev if k >= 2 else [base_ev[0]],
                                          [{**base_cl[0], "text": f"Rev 12% (v{s['v']})."}, {**base_cl[1], "source_id": "S2" if k >= 2 else "S99"}]),
        ),
        builder=lambda s, edits, k: ({**s, "v": k}, [e["sig"] for e in edits]),
        initial_state={"v": 0}, provenance={}, out_dir=str(tmp_path / "out_ok"), manifest=m_two, builder_model="opus", max_rounds=3,
    )
    assert res_ok["readiness"] == "ready" and res_ok["converged"] is True and res_ok["not_reviewed_claims"] == []
    assert res_ok["reviewer_independence"]["level"] == "cross-vendor"

    # CLI default --builder-model=None preserves manifest builder_model (no unintended opus override); explicit conflict still blocks
    v_path, m_path = tmp_path / "v.json", tmp_path / "gpt_m.json"
    v_path.write_text(json.dumps({"readiness": "ready", "repair_plan": []}), encoding="utf-8")
    m_path.write_text(json.dumps(_manifest(travel_class="travels", builder_model={"name": "gpt-5.4", "version": "gpt-5.4"})), encoding="utf-8")
    out_cli_ok, out_cli_bad = tmp_path / "cli_ok", tmp_path / "cli_bad"
    assert lc._main(["--verdict", str(v_path), "--manifest", str(m_path), "--out", str(out_cli_ok)]) == 0
    assert json.loads((out_cli_ok / "review-result.json").read_text(encoding="utf-8"))["routing"]["builder_model"]["name"] == "gpt-5.4"
    assert lc._main(["--verdict", str(v_path), "--manifest", str(m_path), "--out", str(out_cli_bad), "--builder-model", "opus"]) == 3
    assert json.loads((out_cli_bad / "review-result.json").read_text(encoding="utf-8"))["status"] == "blocked"
