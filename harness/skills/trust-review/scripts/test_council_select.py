#!/usr/bin/env python3
"""Tests for two-stage automatic authorized cross-vendor Council fallback (GC-01)."""
from __future__ import annotations

import datetime as _dt
import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
REPO_ROOT = SKILL_ROOT.parents[1]
COUNCIL_SCRIPTS = REPO_ROOT / "skills" / "council" / "scripts"

for _p in (str(HERE), str(SKILL_ROOT / "references" / "scripts"), str(COUNCIL_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import callers as council_callers  # noqa: E402  # ty: ignore[unresolved-import]
import council_reviewer as cr  # noqa: E402
import council_select as cs  # noqa: E402
import loop_controller as lc  # noqa: E402
import probe_binary  # noqa: E402  # ty: ignore[unresolved-import]
import providers as council_providers  # noqa: E402  # ty: ignore[unresolved-import]


def _rel_date(days: int) -> str:
    return (_dt.datetime.now(_dt.timezone.utc).date() + _dt.timedelta(days=days)).isoformat()


def _clean_repo(tmp_path: Path, name: str = "clean_repo") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Synthetic Office Packet\n", encoding="utf-8")
    return repo


def _write_ssot(
    tmp_path: Path,
    *,
    enabled: bool = True,
    callers: list[str] | None = None,
    operations: list[str] | None = None,
    guests: list[str] | None = None,
    strict: bool = True,
    filename: str = "model-routing.yaml",
) -> Path:
    c_list = callers if callers is not None else ["trust-review", "plan-builder"]
    o_list = operations if operations is not None else ["one_shot"]
    g_list = guests if guests is not None else ["claude", "codex"]
    text = (
        "version: 49\n"
        "council_auto_policy:\n"
        f"  enabled: {'true' if enabled else 'false'}\n"
        f"  allowed_callers: [{', '.join(c_list)}]\n"
        f"  allowed_operations: [{', '.join(o_list)}]\n"
        f"  allowed_guests: [{', '.join(g_list)}]\n"
        f"  require_strict_isolation: {'true' if strict else 'false'}\n"
    )
    path = tmp_path / filename
    path.write_text(text, encoding="utf-8")
    return path


def _manifest(
    *,
    travel_class: str = "board-regulatory",
    tc_extra: dict[str, Any] | None = None,
    sensitivity: str = "internal",
    redaction_default: str = "excerpt",
    source_redaction: str | None = None,
    local_only: bool = False,
    no_upload: bool = False,
    waiver: dict[str, Any] | None = None,
    builder_model: dict[str, str] | None = None,
) -> dict[str, Any]:
    routing: dict[str, Any] = {
        "policy": f"{travel_class}/{sensitivity}",
        "local_only": local_only,
        "no_upload": no_upload,
        "builder_model": builder_model or {"name": "Opus", "version": "5.5"},
        "reviewer_model": {"name": "Sonnet", "version": "5"},
    }
    if waiver is not None:
        routing["waiver"] = waiver
    tc_obj: dict[str, Any] = {"effective": travel_class}
    if tc_extra:
        tc_obj.update(tc_extra)
    eff_src_red = source_redaction if source_redaction is not None else redaction_default
    return {
        "manifest_version": "1.0",
        "run_id": "2026-12-19T1200_gc01test",
        "created": "2026-12-19T12:00:00Z",
        "artifact": {"path": "board_memo.md", "sha256": "a" * 64, "kind": "document"},
        "travel_class": tc_obj,
        "routing": routing,
        "sensitivity": {
            "run_max": sensitivity,
            "redaction_default": redaction_default,
            "sources": [{"source_id": "S1", "sensitivity": sensitivity, "redaction": eff_src_red}],
        },
    }


def _write_fake_codex(target_dir: Path, *, responses: list[str], log_path: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    script = target_dir / "fake_codex.py"
    resp_file = target_dir / "responses.json"
    idx_file = target_dir / "idx.txt"
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    idx_file.write_text("0", encoding="utf-8")
    code = f"""#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
out_file = None
for i, a in enumerate(args):
    if a == "-o" and i + 1 < len(args):
        out_file = pathlib.Path(args[i + 1])
idx_path = pathlib.Path({str(idx_file)!r})
idx = int(idx_path.read_text(encoding="utf-8").strip())
idx_path.write_text(str(idx + 1), encoding="utf-8")
resps = json.loads(pathlib.Path({str(resp_file)!r}).read_text(encoding="utf-8"))
ans = resps[min(idx, len(resps) - 1)]
with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"call": idx + 1, "prompt": prompt}}) + "\\n")
if out_file is not None:
    out_file.write_text(ans, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "ephemeral-0", "model": "gpt-5.4"}}))
print(json.dumps({{"type": "turn.started", "thread_id": "ephemeral-0", "turn_id": "t0", "model": "gpt-5.4"}}))
print(json.dumps({{"type": "item.completed", "thread_id": "ephemeral-0", "turn_id": "t0", "item": {{"id": "i0", "type": "agent_message", "text": ans, "model": "gpt-5.4"}}}}))
print(json.dumps({{"type": "turn.completed", "thread_id": "ephemeral-0", "turn_id": "t0", "model": "gpt-5.4"}}))
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _attest_codex(monkeypatch: pytest.MonkeyPatch, binary: Path) -> None:
    def _fake_verify(guest: str, *, repo_root: Path, path_env: str | None = None) -> probe_binary.AttestedBinary:
        assert guest == "codex"
        return probe_binary.AttestedBinary(
            guest="codex", exec_path=binary, sha256="a" * 64, version="codex-cli 0.179.0", team_id="2DC432GLL2",
        )

    monkeypatch.setattr(cr.probe_binary, "verify_production_guest_binary", _fake_verify)


# =============================================================================
# 1. Core two-stage test: Stage-1 passes, Stage-2 pre_dispatch_fn rejects final bundle
# =============================================================================
def test_auto_fallback_rechecks_final_evidence_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _clean_repo(tmp_path)
    ssot = _write_ssot(tmp_path)
    manifest = _manifest(travel_class="board-regulatory", sensitivity="internal", redaction_default="excerpt")

    # Stage 1 succeeds without any PrivacyConfig before the evidence bundle exists
    sel = cs.select_auto_council_reviewer(
        manifest, builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot,
    )
    assert sel["eligible"] is True
    assert sel["guest"] == "codex"
    assert sel["mode"] == "one_shot"
    assert sel["dispatch_mode"] == "policy-auto"

    # Spy on run_one_shot to prove 0 provider calls when pre_dispatch_fn rejects
    dispatch_calls: list[dict[str, Any]] = []
    real_run_one_shot = council_callers.run_one_shot

    def _spy_run_one_shot(**kwargs: Any) -> dict[str, Any]:
        dispatch_calls.append(kwargs)
        return real_run_one_shot(**kwargs)

    monkeypatch.setattr(cr.council_callers, "run_one_shot", _spy_run_one_shot)

    call_log = tmp_path / "never_called.jsonl"
    fake_codex = _write_fake_codex(tmp_path / "bin_deny", responses=["[]"], log_path=call_log)

    # (a) Deny-term present in the final evidence bundle -> blocked before run_one_shot, 0 provider calls
    deny_evidence = [{"source_id": "S1", "locator": "p.1", "excerpt": "Marked strictly-confidential for internal eyes."}]
    reviewer_deny = cs.make_auto_council_reviewer(
        manifest=manifest, builder_vendor="anthropic", primary_available=False, repo_root=repo,
        approved_evidence=deny_evidence, executable=str(fake_codex), state_root=tmp_path / "st_deny", ssot_path=ssot,
    )
    with pytest.raises(lc.ReviewerUnavailableError, match="final bundle clearance blocked"):
        reviewer_deny({"v": 0}, {}, 1)

    res_deny = lc.run_loop(
        reviewer=reviewer_deny, initial_state={"v": 0}, provenance={},
        out_dir=str(tmp_path / "out_deny"), manifest=manifest,
    )
    assert res_deny["status"] == "blocked"
    assert res_deny["readiness"] == "not-ready"
    assert dispatch_calls == []
    assert not call_log.exists()

    # (b) Runtime-assembled secret token in final evidence bundle -> gitleaks blocks before run_one_shot
    assembled_key = "".join(("AKIA", "Z9X8C7V6", "B5N4M3K2"))
    secret_evidence = [{"source_id": "S1", "locator": "p.2", "excerpt": f"Backup api_key={assembled_key} noted."}]
    reviewer_secret = cs.make_auto_council_reviewer(
        manifest=manifest, builder_vendor="anthropic", primary_available=False, repo_root=repo,
        approved_evidence=secret_evidence, executable=str(fake_codex), state_root=tmp_path / "st_secret", ssot_path=ssot,
    )
    res_secret = lc.run_loop(
        reviewer=reviewer_secret, initial_state={"v": 0}, provenance={},
        out_dir=str(tmp_path / "out_secret"), manifest=manifest,
    )
    assert res_secret["status"] == "blocked"
    assert res_secret["readiness"] == "not-ready"
    assert "gitleaks" in res_secret["status_reason"].lower() or "final bundle clearance" in res_secret["status_reason"].lower()
    assert dispatch_calls == []
    assert not call_log.exists()

    # (c) Round 1 clean -> succeeds; Round 2 introduces a deny-term -> pre_dispatch_fn blocks Round 2 before run_one_shot
    r1_edit = {
        "id": "R-01", "location": "p.1", "type": "unsupported-number", "severity": "must-fix",
        "evidence": "Q3 growth figure needs source", "suggested_repair": "cite S1", "human_review": True, "status": "open",
    }
    r2_log = tmp_path / "r2_calls.jsonl"
    fx_r2 = _write_fake_codex(tmp_path / "bin_r2", responses=[json.dumps([r1_edit]), "[]"], log_path=r2_log)
    _attest_codex(monkeypatch, fx_r2)

    def _ev_fn(_state: Any, _prov: Any, round_no: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if round_no == 1:
            return ([{"source_id": "S1", "locator": "p.1", "excerpt": "Q3 revenue grew 12 percent."}], [])
        return ([{"source_id": "S1", "locator": "p.1", "excerpt": "Q3 revenue grew 12 percent (do-not-distribute)."}], [])

    reviewer_r2 = cs.make_auto_council_reviewer(
        manifest=manifest, builder_vendor="anthropic", primary_available=False, repo_root=repo,
        approved_evidence=[], model="gpt-5.4", evidence_fn=_ev_fn, state_root=tmp_path / "st_r2", ssot_path=ssot,
    )
    res_r2 = lc.run_loop(
        reviewer=reviewer_r2,
        builder=lambda s, edits, k: ({**s, "v": k}, [e["sig"] for e in edits]),
        initial_state={"v": 0}, provenance={}, out_dir=str(tmp_path / "out_r2"),
        manifest=manifest, builder_model="opus", max_rounds=2,
    )
    assert res_r2["status"] == "blocked"
    assert res_r2["readiness"] == "not-ready"
    assert len(dispatch_calls) == 1  # Round 1 ran; Round 2 blocked before run_one_shot


# =============================================================================
# 2. Primary-available no-op and travel-class activation rules
# =============================================================================
def test_primary_available_noop_and_travel_class_rules(tmp_path: Path) -> None:
    repo = _clean_repo(tmp_path)
    ssot = _write_ssot(tmp_path)

    # Primary available -> no-op
    res_primary = cs.select_auto_council_reviewer(
        _manifest(), builder_vendor="anthropic", primary_available=True, repo_root=repo, ssot_path=ssot,
    )
    assert res_primary == {"eligible": False, "reason": "primary_available"}

    # Board-or-Regulatory: anthropic -> codex, openai -> claude
    res_anth = cs.select_auto_council_reviewer(
        _manifest(travel_class="board-regulatory"), builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot,
    )
    assert res_anth["eligible"] is True and res_anth["guest"] == "codex"

    res_oai = cs.select_auto_council_reviewer(
        _manifest(travel_class="board-regulatory", builder_model={"name": "gpt-5.4", "version": "gpt-5.4"}),
        builder_vendor="openai", primary_available=False, repo_root=repo, ssot_path=ssot,
    )
    assert res_oai["eligible"] is True and res_oai["guest"] == "claude"

    # High-risk / escalated Travels activates
    for tc_extra in ({"source": "escalated"}, {"escalation_signals": ["financial-metric"]}, {"high_risk": True}, {"risk": "high"}):
        res_esc = cs.select_auto_council_reviewer(
            _manifest(travel_class="travels", tc_extra=tc_extra),
            builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot,
        )
        assert res_esc["eligible"] is True and res_esc["guest"] == "codex", f"expected eligible for {tc_extra}: {res_esc}"

    # Plain Travels and Internal do NOT activate
    for tc in ("travels", "internal"):
        res_low = cs.select_auto_council_reviewer(
            _manifest(travel_class=tc), builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot,
        )
        assert res_low["eligible"] is False and res_low.get("blocked") is False


# =============================================================================
# 3. Policy-disabled, same-vendor, and Gemini refusals
# =============================================================================
def test_policy_disabled_same_vendor_and_gemini_refusals(tmp_path: Path) -> None:
    repo = _clean_repo(tmp_path)
    m = _manifest(travel_class="board-regulatory")

    # Policy disabled / caller not allowed / missing policy block
    ssot_off = _write_ssot(tmp_path, enabled=False, filename="off.yaml")
    ssot_no_caller = _write_ssot(tmp_path, callers=["plan-builder"], filename="nocaller.yaml")
    ssot_missing = tmp_path / "missing_block.yaml"
    ssot_missing.write_text("version: 49\n", encoding="utf-8")
    for path in (ssot_off, ssot_no_caller, ssot_missing):
        res = cs.select_auto_council_reviewer(m, builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=path)
        assert res["eligible"] is False and res["blocked"] is True, f"expected blocked for {path.name}: {res}"

    # Same-vendor refusal (allowed_providers or policy.allowed_guests only permits same vendor)
    ssot_ok = _write_ssot(tmp_path, filename="ok.yaml")
    res_same_a = cs.select_auto_council_reviewer(
        m, builder_vendor="anthropic", primary_available=False, repo_root=repo, allowed_providers=("claude",), ssot_path=ssot_ok,
    )
    assert res_same_a["eligible"] is False and res_same_a["blocked"] is True

    res_same_o = cs.select_auto_council_reviewer(
        m, builder_vendor="openai", primary_available=False, repo_root=repo, allowed_providers=("codex",), ssot_path=ssot_ok,
    )
    assert res_same_o["eligible"] is False and res_same_o["blocked"] is True

    ssot_only_claude = _write_ssot(tmp_path, guests=["claude"], filename="only_claude.yaml")
    res_same_pol = cs.select_auto_council_reviewer(
        m, builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot_only_claude,
    )
    assert res_same_pol["eligible"] is False and res_same_pol["blocked"] is True

    # Gemini refusal (via allowed_providers, builder_vendor, or policy)
    res_gem_allow = cs.select_auto_council_reviewer(
        m, builder_vendor="anthropic", primary_available=False, repo_root=repo, allowed_providers=("gemini",), ssot_path=ssot_ok,
    )
    assert res_gem_allow["eligible"] is False and res_gem_allow["blocked"] is True

    for bv in ("gemini", "google", "unknown", ""):
        res_bv = cs.select_auto_council_reviewer(
            m, builder_vendor=bv, primary_available=False, repo_root=repo, ssot_path=ssot_ok,
        )
        assert res_bv["eligible"] is False and res_bv["blocked"] is True

    ssot_only_gem = _write_ssot(tmp_path, guests=["gemini"], filename="only_gem.yaml")
    res_gem_pol = cs.select_auto_council_reviewer(
        m, builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot_only_gem,
    )
    assert res_gem_pol["eligible"] is False and res_gem_pol["blocked"] is True


# =============================================================================
# 4. Local-only, unwaived restricted, confidential+none, waivers, recursion, repo egress
# =============================================================================
def test_sensitivity_waiver_recursion_and_repo_egress_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _clean_repo(tmp_path)
    ssot = _write_ssot(tmp_path)
    w_base = {"owner": "CFO", "scope": "masked excerpts", "rationale": "board review", "signoff": "approved"}

    refused_manifests = [
        ("local_only_flag", _manifest(local_only=True)),
        ("no_upload_flag", _manifest(no_upload=True)),
        ("redaction_local_only", _manifest(redaction_default="local-only")),
        ("all_sources_local_only", _manifest(redaction_default="excerpt", source_redaction="local-only")),
        ("unwaived_restricted", _manifest(sensitivity="restricted", redaction_default="mask")),
        ("unwaived_confidential_none", _manifest(sensitivity="confidential", redaction_default="none")),
        ("expired_waiver", _manifest(sensitivity="restricted", redaction_default="mask", waiver={**w_base, "expiry": _rel_date(-5)})),
        ("unsigned_waiver", _manifest(sensitivity="restricted", redaction_default="mask", waiver={"owner": "CFO", "scope": "s", "rationale": "r", "expiry": _rel_date(15)})),
        ("wrong_provider_waiver", _manifest(sensitivity="restricted", redaction_default="mask", waiver={**w_base, "expiry": _rel_date(15), "provider": "claude"})),
    ]
    for tag, bad_m in refused_manifests:
        res = cs.select_auto_council_reviewer(bad_m, builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot)
        assert res["eligible"] is False and res["blocked"] is True, f"case {tag} should be blocked: {res}"

    # Valid signed waiver on restricted+mask is eligible
    good_waiver = {**w_base, "expiry": _rel_date(15), "provider": "codex"}
    res_waived = cs.select_auto_council_reviewer(
        _manifest(sensitivity="restricted", redaction_default="mask", waiver=good_waiver),
        builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot,
    )
    assert res_waived["eligible"] is True and res_waived["guest"] == "codex"

    # Repo path with deny-term is refused
    denied_repo = _clean_repo(tmp_path, name="strictly-confidential-pack")
    res_repo_deny = cs.select_auto_council_reviewer(
        _manifest(), builder_vendor="anthropic", primary_available=False, repo_root=denied_repo, ssot_path=ssot,
    )
    assert res_repo_deny["eligible"] is False and res_repo_deny["blocked"] is True

    # Recursion guard blocks Stage 1
    monkeypatch.setenv(council_providers.COUNCIL_RECURSION_GUARD_ENV, "1")
    res_rec = cs.select_auto_council_reviewer(
        _manifest(), builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot,
    )
    assert res_rec["eligible"] is False and res_rec["blocked"] is True


# =============================================================================
# 5. pre_dispatch_fn hook contract & doc integration
# =============================================================================
def test_pre_dispatch_fn_hook_invoked_before_run_one_shot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _clean_repo(tmp_path)
    manifest = _manifest()
    privacy = council_providers.PrivacyConfig(
        brief_approved=True, payload_clearance_token=council_providers.NON_CONFIDENTIAL_TOKEN, isolation_mode="strict",
    )
    seen: list[tuple[dict[str, Any], str, str]] = []
    called_run: list[bool] = []

    def _hook(eff_manifest: dict[str, Any], bundle: dict[str, Any], norm_guest: str) -> None:
        seen.append((eff_manifest, bundle["prompt"], norm_guest))
        raise lc.ReviewerUnavailableError("custom pre-dispatch rejection")

    monkeypatch.setattr(cr.council_callers, "run_one_shot", lambda **_kw: called_run.append(True) or {})
    reviewer = cr.make_council_reviewer(
        manifest=manifest, guest="codex", repo_root=repo, privacy=privacy,
        approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "Revenue rose 10 percent."}],
        pre_dispatch_fn=_hook, state_root=tmp_path / "st_hook",
    )
    with pytest.raises(lc.ReviewerUnavailableError, match="custom pre-dispatch rejection"):
        reviewer({"v": 0}, {}, 1)
    assert len(seen) == 1 and seen[0][2] == "codex" and "Revenue rose 10 percent." in seen[0][1]
    assert called_run == []


def test_doc_integration_preserves_direct_call_ban() -> None:
    tr_review = (REPO_ROOT / "skills" / "trust-review" / "SKILL.md").read_text(encoding="utf-8")
    tr_run = (REPO_ROOT / "skills" / "trust-run" / "SKILL.md").read_text(encoding="utf-8")
    tr_codex = (REPO_ROOT / "skills" / "trust-run" / "codex" / "SKILL.md").read_text(encoding="utf-8")
    assert "council_select.py" in tr_review and "pre_dispatch_fn" in tr_review
    assert "council_select.py" in tr_run and "trust-run` never calls Council directly" in tr_run
    assert "council_select.py" in tr_codex and "trust-run` never" in tr_codex


def test_auto_fallback_rejects_builder_vendor_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, ssot, called = _clean_repo(tmp_path), _write_ssot(tmp_path), []
    monkeypatch.setattr(cr.council_callers, "run_one_shot", lambda **_kw: called.append(True) or {})
    res_oai = cs.select_auto_council_reviewer(
        _manifest(travel_class="board-regulatory", builder_model={"name": "gpt-5.4", "version": "gpt-5.4"}),
        builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot,
    )
    res_anth = cs.select_auto_council_reviewer(
        _manifest(travel_class="board-regulatory", builder_model={"name": "claude-opus-5-5", "version": "claude-opus-5-5"}),
        builder_vendor="openai", primary_available=False, repo_root=repo, ssot_path=ssot,
    )
    assert res_oai["eligible"] is False and res_oai["blocked"] is True
    assert res_anth["eligible"] is False and res_anth["blocked"] is True
    assert called == []


def test_auto_fallback_rejects_removed_escalation_and_nonboolean_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, ssot, called = _clean_repo(tmp_path), _write_ssot(tmp_path), []
    monkeypatch.setattr(cr.council_callers, "run_one_shot", lambda **_kw: called.append(True) or {})
    for bad in ("false", "0", False):
        r = cs.select_auto_council_reviewer(
            _manifest(travel_class="travels", tc_extra={"high_risk": bad}),
            builder_vendor="anthropic", primary_available=False, repo_root=repo, ssot_path=ssot,
        )
        assert r["eligible"] is False, f"expected ineligible for high_risk={bad!r}: {r}"
    reviewer = cs.make_auto_council_reviewer(
        manifest=_manifest(travel_class="travels", tc_extra={"high_risk": True}),
        builder_vendor="anthropic", primary_available=False, repo_root=repo,
        approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "Clean line."}],
        state_root=tmp_path / "st_esc", ssot_path=ssot,
    )
    with pytest.raises(lc.ReviewerUnavailableError, match="no longer activates"):
        reviewer({"v": 0}, {}, 1, _manifest(travel_class="travels"))
    assert called == []


def test_auto_fallback_rejects_restricted_artifact_path_outside_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, ssot, called = _clean_repo(tmp_path), _write_ssot(tmp_path), []
    ext = tmp_path / "ext-restricted"
    ext.mkdir()
    (ext / ".env").write_text("KEY=plain-english-value\n", encoding="utf-8")
    art = ext / "board.md"
    art.write_text("Plain summary.\n", encoding="utf-8")
    monkeypatch.setattr(cr.council_callers, "run_one_shot", lambda **_kw: called.append(True) or {})
    reviewer = cs.make_auto_council_reviewer(
        manifest=_manifest(travel_class="board-regulatory"),
        builder_vendor="anthropic", primary_available=False, repo_root=repo,
        approved_evidence=[{"source_id": "S1", "locator": "p.1", "excerpt": "Clean line."}],
        artifact_path=str(art), state_root=tmp_path / "st_art", ssot_path=ssot,
    )
    with pytest.raises(lc.ReviewerUnavailableError, match="final bundle clearance blocked"):
        reviewer({"v": 0}, {}, 1)
    assert called == []


# =============================================================================
# Client approval (owner decision): one line per client, client names only
# =============================================================================
def test_client_approval_clears_names_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ssot = _write_ssot(tmp_path)
    plain = ssot.read_text(encoding="utf-8")

    def approve(vendors: str) -> None:
        ssot.write_text(
            plain + "codex_peer:\n  data_sensitivity_guard:\n    client_model_approvals:\n"
            f'      - {{ client: "globex", names: "globex", vendors: "{vendors}", approved_by: "Tester", date: 2026-12-30 }}\n',
            encoding="utf-8",
        )

    def select(repo: Path, builder: str = "anthropic") -> dict[str, Any]:
        model = {"name": "GPT", "version": "5.4"} if builder == "openai" else None
        return cs.select_auto_council_reviewer(
            _manifest(builder_model=model), builder_vendor=builder, primary_available=False, repo_root=repo, ssot_path=ssot,
        )

    repo = _clean_repo(tmp_path, "globex_repo")
    assert "denylist" in select(repo)["reason"]  # no approval
    approve("openai")
    assert select(repo)["eligible"] is True  # anthropic builds, codex reviews
    assert "denylist" in select(repo, "openai")["reason"]  # openai builds, claude reviews: not approved
    assert "strictly-confidential" in select(_clean_repo(tmp_path, "globex_strictly-confidential"))["reason"]
    (repo / ".env").write_text("APP_MODE=local\n", encoding="utf-8")
    assert "repo-level egress blocked" in select(repo)["reason"]

    # The final text: the name passes, a mark behind it does not.
    clean = _clean_repo(tmp_path)
    clear = cs._build_pre_dispatch_clearance(
        builder_vendor="anthropic", repo_root=clean, allowed_providers=None, no_upload=False, ssot_path=ssot,
        privacy=council_providers.PrivacyConfig(brief_approved=True, payload_clearance_token=council_providers.NON_CONFIDENTIAL_TOKEN),
    )
    clear(_manifest(), {"prompt": "Check the Globex numbers."}, "codex")
    with pytest.raises(lc.ReviewerUnavailableError, match="do-not-distribute"):
        clear(_manifest(), {"prompt": "Check the Globex numbers (do-not-distribute)."}, "codex")
    approve("zai")
    with pytest.raises(lc.ReviewerUnavailableError, match="denylist"):
        clear(_manifest(), {"prompt": "Check the Globex numbers."}, "codex")
