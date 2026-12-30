#!/usr/bin/env python3
"""Tests for SSOT-governed policy-auto dispatch, strict parser, triggers, egress, and telemetry (CC-01)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import callers  # noqa: E402
import policy_auto  # noqa: E402
import providers  # noqa: E402
import room  # noqa: E402
from caller_budget import BudgetExceededError, CallerPolicyError  # noqa: E402
from callers import RecursionGuardError, run_one_shot  # noqa: E402
from policy_auto import (  # noqa: E402
    AUTO_EVENTS_FILENAME, AUTO_TRIGGERS_FILENAME, PolicyAutoSkipError,
    available_auto_guests, dispatch_authorized_one_shot, parse_council_auto_policy,
)
from providers import (  # noqa: E402
    COUNCIL_RECURSION_GUARD_ENV,
    NON_CONFIDENTIAL_TOKEN,
    PrivacyConfig,
    PrivacyGateError,
    UnsupportedModeError,
)
from test_callers import _read_calls, _write_instrumented_guest  # noqa: E402

COUNCIL_PY = SCRIPT_DIR / "council.py"
POLICY_AUTO_PY = SCRIPT_DIR / "policy_auto.py"

VALID_SSOT = """version: 49
council_auto_policy:
  enabled: true
  allowed_callers: [plan-builder, plan-execute, plan-harden, adversarial-review, worth-adopting, trust-review]
  allowed_operations: [one_shot]
  allowed_guests: [claude, codex]
  require_strict_isolation: true
providers: {}
"""


def _make_clean_repo(tmp_path: Path, name: str = "clean-proj") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Clean Project\nPlain documentation text.\n", encoding="utf-8")
    return repo


def _make_state_root(tmp_path: Path, name: str = "state") -> Path:
    st = tmp_path / name
    st.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(st, 0o700)
    return st


def _make_design_spec(tmp_path: Path, *, options: list[str] | None = None, goal: str = "Automate council checks") -> Path:
    spec = tmp_path / "plan-dir" / "spec.json"
    spec.parent.mkdir(parents=True, exist_ok=True)
    payload = {"slug": "auto-council", "goal": goal, "design_comparison": {"question": "Should we use strict top-level YAML parsing or a fallback regex?", "options": options if options is not None else ["Strict top-level parser", "Fallback indented regex"]}}
    spec.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return spec


def _make_guest_exes(tmp_path: Path, log_file: Path) -> dict[str, str]:
    return {
        "claude": _write_instrumented_guest(tmp_path / "fake-claude", guest="claude", model="claude-opus-5-5", log_file=log_file),
        "codex": _write_instrumented_guest(tmp_path / "fake-codex", guest="codex", model="gpt-6.3-astra", log_file=log_file),
    }


def _read_events(state_root: Path) -> list[dict[str, Any]]:
    ev_path = state_root / AUTO_EVENTS_FILENAME
    if not ev_path.exists():
        return []
    return [json.loads(ln) for ln in ev_path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_policy_disabled_or_missing_ssot_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    spec = _make_design_spec(tmp_path)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    for label, ssot_target, exp_reason in (
        ("missing", tmp_path / "nonexistent.yaml", "policy_disabled"),
        ("noblock", tmp_path / "no-block.yaml", "policy_disabled"),
        ("disabled", tmp_path / "disabled.yaml", "policy_disabled"),
        ("sym", tmp_path / "sym.yaml", "policy_malformed"),
    ):
        if label == "noblock":
            ssot_target.write_text("version: 49\nproviders: {}\n", encoding="utf-8")
        elif label == "disabled":
            ssot_target.write_text(VALID_SSOT.replace("enabled: true", "enabled: false"), encoding="utf-8")
        elif label == "sym":
            real_ssot = tmp_path / "real.yaml"
            real_ssot.write_text(VALID_SSOT, encoding="utf-8")
            ssot_target.symlink_to(real_ssot)
        monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot_target)
        with pytest.raises(PolicyAutoSkipError) as exc:
            dispatch_authorized_one_shot(
                caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
                repo_root=repo, guests=["claude"], budget_token=f"tok-{label}", state_root=state, executables=exes,
            )
        assert exc.value.skip_reason == exp_reason
    assert _read_calls(log_file) == []


def test_nested_council_auto_policy_block_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    spec = _make_design_spec(tmp_path)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    nested_ssot = tmp_path / "nested.yaml"
    nested_ssot.write_text(
        "executor_policy:\n  council_auto_policy:\n    enabled: true\n"
        "    allowed_callers: [plan-builder]\n    allowed_operations: [one_shot]\n"
        "    allowed_guests: [claude]\n    require_strict_isolation: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", nested_ssot)
    with pytest.raises(PolicyAutoSkipError) as exc:
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["claude"], budget_token="tok-nested", state_root=state, executables=exes,
        )
    assert exc.value.skip_reason == "policy_malformed"
    assert _read_calls(log_file) == []


def test_duplicate_council_auto_policy_blocks_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    spec = _make_design_spec(tmp_path)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    dup_ssot = tmp_path / "dup.yaml"
    dup_ssot.write_text(
        VALID_SSOT + "\ncouncil_auto_policy:\n  enabled: false\n"
        "  allowed_callers: [plan-builder]\n  allowed_operations: [one_shot]\n"
        "  allowed_guests: [claude]\n  require_strict_isolation: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", dup_ssot)
    with pytest.raises(PolicyAutoSkipError) as exc:
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["claude"], budget_token="tok-dup", state_root=state, executables=exes,
        )
    assert exc.value.skip_reason == "policy_malformed"
    assert _read_calls(log_file) == []


@pytest.mark.parametrize(
    "bad_text",
    [
        VALID_SSOT.replace("providers: {}", "  extra_key: true\nproviders: {}"),
        VALID_SSOT.replace("  require_strict_isolation: true\n", ""),
        VALID_SSOT.replace("enabled: true", 'enabled: "true"'),
        VALID_SSOT.replace("enabled: true", "enabled: 1"),
        VALID_SSOT.replace("require_strict_isolation: true", "require_strict_isolation: false"),
        VALID_SSOT.replace("allowed_operations: [one_shot]", "allowed_operations: [one_shot, ask]"),
        VALID_SSOT.replace("allowed_guests: [claude, codex]", "allowed_guests: [claude, claude]"),
        VALID_SSOT.replace("allowed_guests: [claude, codex]", "allowed_guests: [unknown_guest]"),
        VALID_SSOT.replace("allowed_callers: [plan-builder, plan-execute, plan-harden, adversarial-review, worth-adopting, trust-review]", "allowed_callers: []"),
        VALID_SSOT.replace("enabled: true", "enabled: true\n  enabled: true"),
        VALID_SSOT + '\n"council_auto_policy":\n  enabled: false\n',
        VALID_SSOT + "\ncouncil_auto_policy : {enabled: false}\n",
        VALID_SSOT + '\nexecutor_policy:\n  "council_auto_policy":\n    enabled: false\n',
        VALID_SSOT.replace("allowed_guests: [claude, codex]", 'allowed_guests: [" claude "]'),
        VALID_SSOT.replace("allowed_guests: [claude, codex]", 'allowed_guests:\n    - "claude'),
        VALID_SSOT.replace("enabled: true", "enabled:true"),
        VALID_SSOT + "\n? council_auto_policy\n: {enabled: false}\n",
    ],
)
def test_schema_invalid_policy_keys_refused(bad_text: str) -> None:
    with pytest.raises(PolicyAutoSkipError) as exc:
        parse_council_auto_policy(bad_text)
    assert exc.value.skip_reason == "policy_malformed"


def test_unlisted_caller_or_guest_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    spec = _make_design_spec(tmp_path)
    ssot = tmp_path / "ssot.yaml"
    ssot.write_text(VALID_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    for label, caller, guests, excl, exp in (
        ("caller", "repo-review", ["claude"], None, "caller_not_allowed"),
        ("guest", "plan-builder", ["gemini"], None, "guest_not_allowed"),
        ("excl", "plan-builder", ["claude"], "anthropic", "guest_not_allowed"),
    ):
        with pytest.raises(PolicyAutoSkipError) as exc:
            dispatch_authorized_one_shot(
                caller=caller, trigger_kind="design_comparison", trigger_artifact=spec,
                repo_root=repo, guests=guests, exclude_family=excl, budget_token=f"tok-{label}", state_root=state, executables=exes,
            )
        assert exc.value.skip_reason == exp
    assert _read_calls(log_file) == []


def test_direct_council_cli_policy_auto_refused(tmp_path: Path) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    proc = subprocess.run(
        [
            sys.executable, str(COUNCIL_PY),
            "--dispatch-mode", "policy-auto", "--caller", "plan-builder", "--one-shot",
            "--guest", "claude", "--repo-root", str(repo), "--state-root", str(state),
            "--budget-token", "tok-direct-cli", "--approve-brief",
            "--payload-clearance", NON_CONFIDENTIAL_TOKEN, "--brief", "Direct CLI attempt",
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 2
    err = json.loads(proc.stderr)
    assert err["status"] == "refused"
    assert err["error_type"] == "CallerPolicyError"
    assert "PolicyAutoGrant" in err["error"]


def test_standalone_room_follow_debate_build_refused(tmp_path: Path) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    privacy = PrivacyConfig(brief_approved=True, payload_clearance_token=NON_CONFIDENTIAL_TOKEN)

    # Standalone (no --caller) under policy-auto
    with pytest.raises(CallerPolicyError):
        run_one_shot(repo_root=repo, privacy=privacy, caller=None, guests=["claude"], brief="Hi", dispatch_mode="policy-auto")

    # --room, --follow, --debate, --build via council CLI under policy-auto
    for extra in (
        ["--room", "r1", "--guest", "claude"],
        ["--room", "r1", "--follow", "claude"],
        ["--room", "r1", "--debate", "--guest", "claude"],
        ["--room", "r1", "--build", "claude", "--file", "README.md"],
        ["--one-shot", "--guest", "claude", "--isolation-mode", "relaxed"],
    ):
        proc = subprocess.run(
            [
                sys.executable, str(COUNCIL_PY),
                "--dispatch-mode", "policy-auto", "--caller", "plan-builder",
                "--repo-root", str(repo), "--state-root", str(state),
                "--budget-token", "tok-mode", "--approve-brief",
                "--payload-clearance", NON_CONFIDENTIAL_TOKEN, "--brief", "Mode test", *extra,
            ],
            capture_output=True, text=True, check=False,
        )
        assert proc.returncode == 2
        assert json.loads(proc.stderr)["status"] == "refused"

    # Non-strict isolation via dispatch_authorized_one_shot
    spec = _make_design_spec(tmp_path)
    with pytest.raises(UnsupportedModeError):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["claude"], budget_token="tok-iso", state_root=state,
            isolation_mode="relaxed",
        )


def test_non_qualifying_or_fabricated_trigger_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    ssot = tmp_path / "ssot.yaml"
    ssot.write_text(VALID_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    # 1. Spec with only 1 option (non-qualifying)
    weak_spec = _make_design_spec(tmp_path / "weak", options=["Only one option"])
    with pytest.raises(PolicyAutoSkipError) as exc1:
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=weak_spec,
            repo_root=repo, guests=["claude"], budget_token="tok-weak", state_root=state, executables=exes,
        )
    assert exc1.value.skip_reason == "invalid_trigger"

    # 2. Review artifact naming a fabricated missing sibling file
    rev_art = tmp_path / "review.json"
    rev_art.write_text(json.dumps({"dispute": "Real issue?", "findings": ["F1"], "sibling_artifacts": ["does-not-exist.md"]}), encoding="utf-8")
    with pytest.raises(PolicyAutoSkipError) as exc2:
        dispatch_authorized_one_shot(
            caller="adversarial-review", trigger_kind="review_inquiry", trigger_artifact=rev_art,
            repo_root=repo, guests=["claude"], budget_token="tok-fab", state_root=state, executables=exes,
        )
    assert exc2.value.skip_reason == "invalid_trigger"

    # 3. Unstructured worth-adopting file
    wa_art = tmp_path / "notes.md"
    wa_art.write_text("just a random line\n", encoding="utf-8")
    with pytest.raises(PolicyAutoSkipError) as exc3:
        dispatch_authorized_one_shot(
            caller="worth-adopting", trigger_kind="worth_adopting_challenge", trigger_artifact=wa_art,
            repo_root=repo, guests=["claude"], budget_token="tok-wa", state_root=state, executables=exes,
        )
    assert exc3.value.skip_reason == "invalid_trigger"
    assert _read_calls(log_file) == []


def test_unrelated_brief_rejected_for_trigger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    spec = _make_design_spec(tmp_path)
    ssot = tmp_path / "ssot.yaml"
    ssot.write_text(VALID_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    with pytest.raises(PolicyAutoSkipError) as exc:
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["claude"], budget_token="tok-unrel", state_root=state,
            executables=exes, proposed_brief="Unrelated prompt asking something else entirely",
        )
    assert exc.value.skip_reason == "invalid_trigger"

    # Also verify PolicyAutoGrant rejects tampered/unrelated brief directly in run_one_shot
    grant = policy_auto._mint_grant(
        caller="plan-builder", guests=["claude"], real_repo=Path(os.path.realpath(str(repo))),
        brief="Derived neutral brief", trigger_kind="design_comparison", trigger_key="design_comparison:abc",
    )
    privacy = PrivacyConfig(brief_approved=True, payload_clearance_token=NON_CONFIDENTIAL_TOKEN)
    with pytest.raises(CallerPolicyError, match="unrelated brief"):
        run_one_shot(
            repo_root=repo, privacy=privacy, caller="plan-builder", guests=["claude"],
            brief="Completely different brief", budget_token="tok-unrel-2", state_root=state,
            executables=exes, dispatch_mode="policy-auto", policy_auto_grant=grant,
        )
    policy_auto.verify_policy_auto_grant(grant, caller="plan-builder", guests=["claude"], repo_root=repo, brief="Derived neutral brief")
    with pytest.raises(CallerPolicyError, match="replay refused"):
        policy_auto.verify_policy_auto_grant(grant, caller="plan-builder", guests=["claude"], repo_root=repo, brief="Derived neutral brief")
    assert _read_calls(log_file) == []


def test_repeated_issuance_against_same_trigger_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    spec = _make_design_spec(tmp_path)
    ssot = tmp_path / "ssot.yaml"
    ssot.write_text(VALID_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    res = dispatch_authorized_one_shot(
        caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
        repo_root=repo, guests=["claude"], budget_token="tok-rep-1", state_root=state, executables=exes,
    )
    assert res["status"] == "ok"
    assert len(_read_calls(log_file)) == 1
    assert (state / AUTO_TRIGGERS_FILENAME).is_file()
    assert stat.S_IMODE(os.stat(state / AUTO_TRIGGERS_FILENAME).st_mode) == 0o600

    with pytest.raises(PolicyAutoSkipError) as exc:
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["claude"], budget_token="tok-rep-2", state_root=state, executables=exes,
        )
    assert exc.value.skip_reason == "trigger_already_consumed"
    assert len(_read_calls(log_file)) == 1


def test_egress_gitleaks_deny_term_restricted_gemini_recursion_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _make_state_root(tmp_path)
    ssot = tmp_path / "ssot.yaml"
    ssot.write_text(VALID_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    # 1. Confidential deny-term in trigger artifact
    repo = _make_clean_repo(tmp_path)
    deny_spec = _make_design_spec(tmp_path / "deny", goal="Internal Globex confidential migration")
    with pytest.raises(PrivacyGateError, match="denylist"):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=deny_spec,
            repo_root=repo, guests=["claude"], budget_token="tok-deny", state_root=state, executables=exes,
        )

    # 2. Gitleaks hit in trigger brief (runtime-assembled synthetic token, never a literal in source)
    synth_pat = "".join(["ghp_", "A1b2C3d4E5f6G7h8I9j0", "K1l2M3n4O5p6Q7r8"])
    leak_spec = _make_design_spec(tmp_path / "leak", goal=f"Check token {synth_pat} handling")
    with pytest.raises(PrivacyGateError, match="gitleaks"):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=leak_spec,
            repo_root=repo, guests=["claude"], budget_token="tok-leak", state_root=state, executables=exes,
        )

    # 3. Restricted repo (.env file) refused without opt-in (both repo_root and external trigger artifact)
    restricted_repo = _make_clean_repo(tmp_path, "restricted-proj")
    (restricted_repo / ".env").write_text("APP_MODE=local\n", encoding="utf-8")
    clean_spec = _make_design_spec(tmp_path / "clean-spec")
    with pytest.raises(PrivacyGateError, match="restricted project"):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=clean_spec,
            repo_root=restricted_repo, guests=["codex"], budget_token="tok-rest", state_root=state, executables=exes,
        )
    ext_spec = _make_design_spec(restricted_repo / "sub", goal="External restricted artifact")
    with pytest.raises(PrivacyGateError, match="restricted project"):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=ext_spec,
            repo_root=repo, guests=["claude"], budget_token="tok-ext-rest", state_root=state, executables=exes,
        )

    # 4. Unopted-in Gemini refused even if SSOT lists gemini in allowed_guests
    gemini_ssot = tmp_path / "gemini.yaml"
    gemini_ssot.write_text(VALID_SSOT.replace("[claude, codex]", "[claude, codex, gemini]"), encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", gemini_ssot)
    with pytest.raises(PrivacyGateError, match="google_egress_opt_ins"):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=clean_spec,
            repo_root=repo, guests=["gemini"], budget_token="tok-gem", state_root=state, executables=exes,
        )

    # 5. Recursion guard
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    monkeypatch.setenv(COUNCIL_RECURSION_GUARD_ENV, "1")
    with pytest.raises(RecursionGuardError):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=clean_spec,
            repo_root=repo, guests=["claude"], budget_token="tok-rec", state_root=state, executables=exes,
        )
    monkeypatch.delenv(COUNCIL_RECURSION_GUARD_ENV, raising=False)
    assert _read_calls(log_file) == []


def test_shared_budget_exhausted_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    ssot = tmp_path / "ssot.yaml"
    ssot.write_text(VALID_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    # plan-execute has max_total_calls == 1; create two distinct stuck sessions sharing one budget token
    plan_dir = tmp_path / "plan-exec"
    plan_dir.mkdir(parents=True, exist_ok=True)
    run_state = {
        "halt": {"set": False},
        "stuck": {
            "s01": {"sig": "sig-a", "class": "AssertionError", "locus": "a.py:1", "armable": True, "attempts": 2, "consecutive": 2, "technical_consecutive": 2},
            "s02": {"sig": "sig-b", "class": "AssertionError", "locus": "b.py:2", "armable": True, "attempts": 2, "consecutive": 2, "technical_consecutive": 2},
        },
    }
    (plan_dir / "run_state.json").write_text(json.dumps(run_state), encoding="utf-8")

    res1 = dispatch_authorized_one_shot(
        caller="plan-execute", trigger_kind="stuck_diagnosis",
        trigger_artifact={"plan_dir": plan_dir, "session_id": "s01"},
        repo_root=repo, guests=["claude"], budget_token="shared-pe-tok", state_root=state, executables=exes,
    )
    assert res1["status"] == "ok"

    with pytest.raises(BudgetExceededError):
        dispatch_authorized_one_shot(
            caller="plan-execute", trigger_kind="stuck_diagnosis",
            trigger_artifact={"plan_dir": plan_dir, "session_id": "s02"},
            repo_root=repo, guests=["claude"], budget_token="shared-pe-tok", state_root=state, executables=exes,
        )
    assert len(_read_calls(log_file)) == 1
    events = _read_events(state)
    assert events[-1]["skip_reason"] == "shared_budget_exhausted"


def test_explicit_mode_unchanged(tmp_path: Path) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)
    privacy = PrivacyConfig(brief_approved=True, payload_clearance_token=NON_CONFIDENTIAL_TOKEN)

    res = run_one_shot(
        repo_root=repo, privacy=privacy, caller="plan-builder", guests=["claude"],
        brief="Explicit mode check.", budget_token="tok-explicit", state_root=state, executables=exes,
    )
    assert res["status"] == "ok"
    assert res["providers_called"] == 1
    assert len(_read_calls(log_file)) == 1


def test_custom_budget_path_telemetry_under_default_state_root_and_pre_reservation_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    xdg_state = _make_state_root(tmp_path, "xdg-state")
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))
    expected_root = room.default_state_root()
    assert str(expected_root).startswith(str(xdg_state))

    repo = _make_clean_repo(tmp_path)
    spec = _make_design_spec(tmp_path, goal="Unique telemetry marker phrase")
    custom_budget_dir = _make_state_root(tmp_path, "custom-budgets")
    custom_budget_path = str(custom_budget_dir / "custom-run.json")
    log_file = tmp_path / "calls.ndjson"
    exes = _make_guest_exes(tmp_path, log_file)

    # Pre-reservation skip -> egress_cleared is False
    disabled_ssot = tmp_path / "disabled.yaml"
    disabled_ssot.write_text(VALID_SSOT.replace("enabled: true", "enabled: false"), encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", disabled_ssot)
    with pytest.raises(PolicyAutoSkipError):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["claude"], budget_token=custom_budget_path, executables=exes,
        )

    # Policy-cleared success & custom budget path -> egress_cleared is True
    enabled_ssot = tmp_path / "enabled.yaml"
    enabled_ssot.write_text(VALID_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", enabled_ssot)
    res = dispatch_authorized_one_shot(
        caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
        repo_root=repo, guests=["claude"], budget_token=custom_budget_path, executables=exes,
    )
    assert res["status"] == "ok"
    assert res["dispatch_mode"] == "policy-auto"
    assert res["egress_cleared"] is True

    ev_file = expected_root / AUTO_EVENTS_FILENAME
    assert ev_file.is_file()
    assert stat.S_IMODE(os.stat(ev_file).st_mode) == 0o600
    raw_text = ev_file.read_text(encoding="utf-8")
    assert "Unique telemetry marker phrase" not in raw_text
    assert "CLAUDE_REPLY" not in raw_text

    events = _read_events(expected_root)
    assert len(events) == 2
    assert events[0]["status"] == "skipped"
    assert events[0]["skip_reason"] == "policy_disabled"
    assert events[0]["egress_cleared"] is False
    assert events[0]["providers_called"] == 0
    assert events[1]["status"] == "ok"
    assert events[1]["skip_reason"] is None
    assert events[1]["egress_cleared"] is True
    assert events[1]["providers_called"] == 1
    assert events[1]["budget_id_hash"] is not None


AUTO_ON = providers.DEFAULT_SSOT_PATH.is_file() and "council_auto_policy:\n  enabled: true" in providers.DEFAULT_SSOT_PATH.read_text(encoding="utf-8")
needs_auto_policy = pytest.mark.skipif(not AUTO_ON, reason="council_auto_policy is off in this model-routing.yaml")


@needs_auto_policy
def test_available_auto_guests_and_cli_subcommands_and_loc_ceilings(tmp_path: Path) -> None:
    repo = _make_clean_repo(tmp_path)
    assert available_auto_guests(repo) == ["claude", "codex"]
    assert available_auto_guests(repo, exclude_family="anthropic") == ["codex"]
    assert available_auto_guests(repo, exclude_family="openai") == ["claude"]

    # Narrow CLI subcommand rejects invalid trigger with exit 2
    bad_art = tmp_path / "bad.md"
    bad_art.write_text("no verdict here\n", encoding="utf-8")
    state = _make_state_root(tmp_path)
    proc = subprocess.run(
        [
            sys.executable, str(POLICY_AUTO_PY), "run-worth-adopting-challenge",
            "--artifact", str(bad_art), "--repo-root", str(repo),
            "--budget-token", "tok-cli-wa", "--state-root", str(state),
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 2
    assert json.loads(proc.stderr)["skip_reason"] == "invalid_trigger"

    # Docstring cleanup & LOC ceilings
    council_text = (SCRIPT_DIR / "council.py").read_text(encoding="utf-8")
    providers_text = (SCRIPT_DIR / "providers.py").read_text(encoding="utf-8")
    assert "model_council.py" not in council_text
    assert "model_council.py" not in providers_text
    assert len(council_text.splitlines()) < 400
    assert len(providers_text.splitlines()) <= 500
    assert len(callers.__file__ and Path(callers.__file__).read_text(encoding="utf-8").splitlines()) <= 500


@needs_auto_policy
def test_cli_subcommand_valid_trigger_dispatches_via_main(tmp_path: Path) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path)
    spec = _make_design_spec(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    log_file = tmp_path / "cli-calls.ndjson"
    _write_instrumented_guest(bin_dir / "claude", guest="claude", model="claude-opus-5-5", log_file=log_file)
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["GEARBOX_COUNCIL_BUDGET_TOKEN"] = str(state / "inherited-budget.json")
    env.pop(COUNCIL_RECURSION_GUARD_ENV, None)
    proc = subprocess.run(
        [sys.executable, str(POLICY_AUTO_PY), "run-design-comparison", "--spec", str(spec),
         "--repo-root", str(repo), "--guest", "claude", "--state-root", str(state)],
        capture_output=True, text=True, check=False, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["status"] == "ok" and out["providers_called"] == 1
    events = _read_events(state)
    assert len(events) == 1 and events[0]["budget_id_hash"] is not None


def test_stuck_diagnosis_rejects_unverified_excerpt_and_governance_exclusions(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan-stuck"
    plan_dir.mkdir(parents=True, exist_ok=True)
    base_rec = {"sig": "sig-1", "class": "AssertionError", "locus": "mod.py:10", "armable": True, "attempts": 2, "consecutive": 2, "technical_consecutive": 2}
    (plan_dir / "run_state.json").write_text(json.dumps({"halt": {"set": False}, "stuck": {"s01": base_rec}}), encoding="utf-8")
    _, brief = policy_auto.validate_trigger_and_derive_brief("stuck_diagnosis", {"plan_dir": plan_dir, "session_id": "s01", "excerpt": "UNVERIFIED_INJECTED_TEXT"})
    assert "UNVERIFIED_INJECTED_TEXT" not in brief and "Diagnosis only:" in brief

    bad_states = [
        {"halt": True, "stuck": {"s01": base_rec}},
        {"halt": {"set": False}, "stuck": {"s01": {**base_rec, "armable": "false"}}},
        {"halt": {"set": False}, "stuck": {"s01": {**base_rec, "council_exclusion": "excluded_auth"}}},
        {"halt": {"set": False}, "stuck": {"s01": {**base_rec, "consecutive": True}}},
        {"halt": {"set": False}, "halt_clears": {"s01": 1}, "stuck": {"s01": base_rec}},
    ]
    for st in bad_states:
        (plan_dir / "run_state.json").write_text(json.dumps(st), encoding="utf-8")
        with pytest.raises(PolicyAutoSkipError) as exc:
            policy_auto.validate_trigger_and_derive_brief("stuck_diagnosis", {"plan_dir": plan_dir, "session_id": "s01"})
        assert exc.value.skip_reason == "invalid_trigger"

    (plan_dir / "run_state.json").write_text(json.dumps({"halt": {"set": False}, "stuck": {"s01": base_rec}}), encoding="utf-8")
    with pytest.raises(PolicyAutoSkipError):
        policy_auto.validate_trigger_and_derive_brief("stuck_diagnosis", {"plan_dir": plan_dir, "session_id": "../s01"})
    (plan_dir / "_closeouts").mkdir(exist_ok=True)
    (plan_dir / "_closeouts" / "s01.json").write_text(json.dumps({"result": ""}), encoding="utf-8")
    with pytest.raises(PolicyAutoSkipError):
        policy_auto.validate_trigger_and_derive_brief("stuck_diagnosis", {"plan_dir": plan_dir, "session_id": "s01"})


def test_stuck_diagnosis_review_stagnation_contract(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan-rev"
    plan_dir.mkdir(parents=True, exist_ok=True)
    rev_rec = {
        "sig": "rev-sig", "class": "review-findings", "locus": "gate:llm-review-high",
        "armable": True, "attempts": 3, "consecutive": 2, "technical_consecutive": 0,
        "council_exclusion": "excluded_non_technical",
    }
    (plan_dir / "run_state.json").write_text(json.dumps({"halt": {"set": False}, "stuck": {"s03": rev_rec}}), encoding="utf-8")
    key, brief = policy_auto.validate_trigger_and_derive_brief(
        "stuck_diagnosis", {"plan_dir": plan_dir, "session_id": "s03", "stagnation_or_dissent": True},
    )
    assert key.startswith("stuck_diagnosis:s03:rev-sig:")
    assert "class=review-findings" in brief and "sig=rev-sig" in brief and "gate:llm-review-high" in brief
    with pytest.raises(PolicyAutoSkipError):
        policy_auto.validate_trigger_and_derive_brief(
            "stuck_diagnosis", {"plan_dir": plan_dir, "session_id": "s03", "stagnation_or_dissent": False},
        )


def test_trigger_validation_and_idempotency_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, state = _make_clean_repo(tmp_path), _make_state_root(tmp_path)
    ssot = tmp_path / "ssot.yaml"
    ssot.write_text(VALID_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    exes = _make_guest_exes(tmp_path, tmp_path / "calls.ndjson")

    for bad_opts in ([None, None], ["Same", "Same"]):
        sp = tmp_path / f"bad-{len(str(bad_opts))}.json"
        sp.write_text(json.dumps({"goal": "G", "design_comparison": {"options": bad_opts}}), encoding="utf-8")
        with pytest.raises(PolicyAutoSkipError):
            policy_auto.validate_trigger_and_derive_brief("design_comparison", sp)

    # Aurora spec.json (items[*].alternatives + tweak_likelihood) positive & negative + omitted-content idempotency
    aurora = tmp_path / "aurora-spec.json"
    aurora.write_text(json.dumps({
        "title": "Aurora Plan", "sessions": [{"id": "s01", "task_class": "deep_reasoning", "items": ["it-hi"]}],
        "items": [{"id": "it-lo", "tweak_likelihood": "low", "alternatives": ["A", "B"]},
                  {"id": "it-hi", "title": "Core", "why": "Pick parser", "tweak_likelihood": "high", "alternatives": ["Opt 1", "Opt 2"]}],
    }), encoding="utf-8")
    ak, ab = policy_auto.validate_trigger_and_derive_brief("design_comparison", aurora)
    assert ak.startswith("design_comparison:") and "Opt 1" in ab and "Opt 2" in ab
    with pytest.raises(PolicyAutoSkipError):
        policy_auto.validate_trigger_and_derive_brief("design_comparison", {"spec": aurora, "item_id": "it-lo"})

    fa, fb = tmp_path / "a.md", tmp_path / "b.md"
    fa.write_text("Finding A", encoding="utf-8")
    fb.write_text("Finding B", encoding="utf-8")
    for bad_rev in ({"findings_a": fa, "findings_b": fb}, {"findings_a": fa, "findings_b": None}):
        with pytest.raises(PolicyAutoSkipError):
            policy_auto.validate_trigger_and_derive_brief("review_inquiry", bad_rev)
    for bad_json in ({"findings": [None]}, {"findings": [""]}, {"findings": [{"unused": None}]}, {"dispute": True}, {"question": "Unrelated?"}):
        rj = tmp_path / f"rev-{len(str(bad_json))}.json"
        rj.write_text(json.dumps(bad_json), encoding="utf-8")
        with pytest.raises(PolicyAutoSkipError):
            policy_auto.validate_trigger_and_derive_brief("review_inquiry", rj)
    r1, r2 = tmp_path / "r1.json", tmp_path / "r2.json"
    r1.write_text(json.dumps({"findings": ["F1", "F2"]}), encoding="utf-8")
    r2.write_text(json.dumps({"findings": ["F2", "F1"]}), encoding="utf-8")
    assert policy_auto.validate_trigger_and_derive_brief("review_inquiry", r1)[0] == policy_auto.validate_trigger_and_derive_brief("review_inquiry", r2)[0]
    fa.write_text("## Findings\n- [HIGH] Finding A\n", encoding="utf-8")
    fb.write_text("## Findings\n- [HIGH] Finding B\n", encoding="utf-8")
    dispatch_authorized_one_shot(
        caller="adversarial-review", trigger_kind="review_inquiry",
        trigger_artifact={"findings_a": fa, "findings_b": fb},
        repo_root=repo, guests=["claude"], budget_token="tok-rev-1", state_root=state, executables=exes,
    )
    with pytest.raises(PolicyAutoSkipError) as exc_rev:
        dispatch_authorized_one_shot(
            caller="adversarial-review", trigger_kind="review_inquiry",
            trigger_artifact={"findings_a": fb, "findings_b": fa},
            repo_root=repo, guests=["claude"], budget_token="tok-rev-2", state_root=state, executables=exes,
        )
    assert exc_rev.value.skip_reason == "trigger_already_consumed"

    sql_file = tmp_path / "query.sql"
    sql_file.write_text("DROP TABLE example;\nSELECT 1;\n", encoding="utf-8")
    with pytest.raises(PolicyAutoSkipError):
        policy_auto.validate_trigger_and_derive_brief("worth_adopting_challenge", sql_file)
    md_file = tmp_path / "wa.md"
    md_file.write_text("x" * 2100 + "\nSource: https://example.com\nVerdict: DROP\nRationale: Duplicate feature.\n", encoding="utf-8")
    k1, b1 = policy_auto.validate_trigger_and_derive_brief("worth_adopting_challenge", md_file)
    assert k1.startswith("worth_adopting_challenge:") and "Duplicate feature." in b1 and "xxxx" not in b1
    md_file.write_text("y" * 2100 + "\nSource: https://example.com\nVerdict: DROP\nRationale: Duplicate feature.\n", encoding="utf-8")
    k2, _ = policy_auto.validate_trigger_and_derive_brief("worth_adopting_challenge", md_file)
    assert k1 == k2


def test_ops_hardening_relative_state_unlisted_telemetry_and_gemini_advertisement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_clean_repo(tmp_path)
    state = _make_state_root(tmp_path, "rel-state")
    spec = _make_design_spec(tmp_path)
    gemini_ssot = tmp_path / "gem.yaml"
    gemini_ssot.write_text(
        VALID_SSOT.replace("[claude, codex]", "[claude, codex, gemini]")
        + f"\ngoogle_egress_opt_ins:\n  - path: {os.path.realpath(str(repo))}\n    expires: 2099-01-01\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", gemini_ssot)
    assert "gemini" not in available_auto_guests(repo)

    monkeypatch.chdir(tmp_path)
    rel_state = Path("rel-state")
    with pytest.raises(PolicyAutoSkipError) as exc_g:
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["unknown_cli_secret"], budget_token="tok-rel", state_root=rel_state,
        )
    assert exc_g.value.skip_reason == "guest_not_allowed"
    with pytest.raises(PolicyAutoSkipError):
        dispatch_authorized_one_shot(
            caller="secret-caller-name", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["claude"], budget_token="tok-rel2", state_root=rel_state,
        )
    events = _read_events(state)
    assert len(events) == 2
    assert events[0]["guests"] == ["unlisted"]
    assert events[1]["caller"] == "unlisted"
    assert "unknown_cli_secret" not in (state / AUTO_EVENTS_FILENAME).read_text(encoding="utf-8")
    assert "secret-caller-name" not in (state / AUTO_EVENTS_FILENAME).read_text(encoding="utf-8")

    # Symlinked state_root refused via O_NOFOLLOW; unwritable auto_events.ndjson blocks dispatch with 0 calls
    sym_state = tmp_path / "sym-state"
    sym_state.symlink_to(state)
    with pytest.raises(PrivacyGateError, match="symlink"):
        policy_auto.append_auto_event(
            state_root=sym_state, repo_root=repo, caller="plan-builder", trigger_kind="design_comparison",
            budget_token="tok-sym", status="skipped", providers_called=0, guests=["claude"],
            egress_cleared=False, egress_violation_reason=None, restricted_hit=False, google_opt_in_verified=False, skip_reason="policy_disabled",
        )
    for bad_ssot in (
        "council_auto_policy:\n  enabled: true\n  allowed_callers: [plan-builder]\n  allowed_operations: [one_shot]\n  allowed_guests:\n    - claude\n      - codex\n  require_strict_isolation: true\n",
        VALID_SSOT + "\n!!str council_auto_policy: {enabled: false}\n",
    ):
        with pytest.raises(PolicyAutoSkipError):
            policy_auto.parse_council_auto_policy(bad_ssot)
    bad_lock = _make_state_root(tmp_path, "bad-lock-state")
    (bad_lock / f"{AUTO_EVENTS_FILENAME}.lock").mkdir()
    with pytest.raises(PrivacyGateError, match="not writable"):
        policy_auto.verify_auto_events_writable(bad_lock, repo)
    bad_state = _make_state_root(tmp_path, "bad-ev-state")
    (bad_state / AUTO_EVENTS_FILENAME).mkdir()
    log_file = tmp_path / "unwritable-calls.ndjson"
    with pytest.raises(PrivacyGateError, match="not writable"):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec,
            repo_root=repo, guests=["claude"], budget_token="tok-bad-ev", state_root=bad_state, executables=_make_guest_exes(tmp_path, log_file),
        )
    assert _read_calls(log_file) == []
    nested_r = repo / "sub-restricted"
    nested_r.mkdir()
    (nested_r / ".env").write_text("KEY=plain-english-value\n", encoding="utf-8")
    assert nested_r.resolve() in policy_auto._artifact_check_roots(nested_r / "spec.json", repo.resolve())
