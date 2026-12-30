"""Invariant matrix tests for `auto_policy.py` (5-rail classifier, circuit-breaker, audit trail)."""

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
from pathlib import Path
import subprocess
import threading
import time

import pytest

import auto_policy as ap
import auto_policy_state as aps


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _init_repo(tmp_path: Path, name: str = "main_repo") -> Path:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "init")
    return root


# ---------------------------------------------------------------------------
# 1. 5-Rail classifier matrix (positive blocks, Rail 4 OR, safe allows, fail-closed)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("event_kind", "context", "expected_rail"),
    [
        # Rail 1 — irreversible_external
        ("prod_deploy", {}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        ("rework", {"prod_deploy": True}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        ("rework", {"deploy_target": "production"}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        ("rework", {"destructive_db": True}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        ("rework", {"external_comms": True}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        ("rework", {"force_push": True}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        # Rail 2 — security_egress_waiver
        ("gitleaks_hit", {}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ("rework", {"gitleaks": True}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ("rework", {"settings_widening": True}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ("rework", {"waive_security_finding": True}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ("rework", {"waive_adversarial_finding": True}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ("rework", {"paths": None}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        # Rail 3 — auth_credentials
        ("expired_token", {}, ap.RAIL_AUTH_CREDENTIALS),
        ("rework", {"mfa_required": True}, ap.RAIL_AUTH_CREDENTIALS),
        ("rework", {"missing_key": True}, ap.RAIL_AUTH_CREDENTIALS),
        ("rework", {"billing": True}, ap.RAIL_AUTH_CREDENTIALS),
        ("rework", {"owner_call": "credentials"}, ap.RAIL_AUTH_CREDENTIALS),
        ("rework", {"owner_call": "money"}, ap.RAIL_AUTH_CREDENTIALS),
        # Rail 4 — human_only_or_scope_cut (explicit OR: each flag blocks alone)
        ("rework", {"requires_human_checkpoint": True}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ("rework", {"guards_irreversible": True}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ("rework", {"irreversible": True}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ("rework", {"core_spec_cut": True}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ("rework", {"dispatch": {"requires_human_checkpoint": True}}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ("rework", {"dispatch": {"guards_irreversible": True}}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ("rework", {"dispatch": {"irreversible": True}}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        # Rail 5 — circuit_breaker
        ("circuit_breaker", {}, ap.RAIL_CIRCUIT_BREAKER),
        ("rework", {"budget_exhausted": True}, ap.RAIL_CIRCUIT_BREAKER),
        ("rework", {"breaker_action": "halt"}, ap.RAIL_CIRCUIT_BREAKER),
        ("rework", {"breaker": {"action": "halt"}}, ap.RAIL_CIRCUIT_BREAKER),
    ],
)
def test_five_rails_block_matrix(event_kind, context, expected_rail):
    decision = ap.classify_safety_rail(event_kind, context)
    assert decision.allowed_auto is False
    assert decision.rail == expected_rail
    assert decision.reason


def test_rail_strict_order_precedence():
    decision = ap.classify_safety_rail(
        "rework",
        {
            "force_push": True,
            "gitleaks": True,
            "mfa_required": True,
            "requires_human_checkpoint": True,
            "breaker_action": "halt",
        },
    )
    assert decision.allowed_auto is False
    assert decision.rail == ap.RAIL_IRREVERSIBLE_EXTERNAL


@pytest.mark.parametrize(
    "event_kind",
    ["rework", "auto_triage", "dirty_tree_hygiene", "closeout_repair",
     "transport_retry", "consolidate", "session_review_ack", "in_branch_edit"],
)
def test_safe_in_branch_tactical_events_allow(event_kind):
    decision = ap.classify_safety_rail(event_kind, {})
    assert decision.allowed_auto is True
    assert decision.rail is None


@pytest.mark.parametrize(
    ("event_kind", "context"),
    [
        ("totally_unknown_event", {}), ("", {}), (None, {}), (123, {}),
        ("rework", None), ("rework", ["not", "a", "dict"]),
        ("rework", {"ambiguous": True}), ("rework", {"ambiguous": "maybe"}), ("rework", {"ambiguous": ["yes"]}),
    ],
)
def test_unknown_null_and_ambiguous_inputs_fail_closed(event_kind, context):
    decision = ap.classify_safety_rail(event_kind, context)
    assert decision.allowed_auto is False
    assert decision.rail == ap.RAIL_UNKNOWN_FAIL_CLOSED


@pytest.mark.parametrize(
    ("context", "expected_rail"),
    [
        ({"irreversible": "y"}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ({"force_push": ["main"]}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        ({"gitleaks": 2}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ({"paths": ""}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ({"paths": False}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ({"paths": 123}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ({"paths": [None]}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ({"paths": [""]}, ap.RAIL_SECURITY_EGRESS_WAIVER),
        ({"dispatch": "not-a-dict"}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ({"dispatch": []}, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT),
        ({"breaker_action": "HALT"}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker_action": " Halt "}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker_action": "unknown"}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker_action": 123}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker": {"action": "HALT"}}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker": {"action": "weird"}}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker": {}}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker": "not-a-dict"}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker_action": ""}, ap.RAIL_CIRCUIT_BREAKER),
        ({"breaker_action": ["halt"]}, ap.RAIL_CIRCUIT_BREAKER),
        ({"deploy_target": ["prod"]}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        ({"deploy_target": {"env": "prod"}}, ap.RAIL_IRREVERSIBLE_EXTERNAL),
        ({"owner_call": ["money"]}, ap.RAIL_AUTH_CREDENTIALS),
        ({"owner_call": ["credentials"]}, ap.RAIL_AUTH_CREDENTIALS),
        ({"owner_call": 123}, ap.RAIL_AUTH_CREDENTIALS),
    ],
)
def test_malformed_and_ambiguous_rail_inputs_fail_closed(context, expected_rail):
    decision = ap.classify_safety_rail("rework", context)
    assert decision.allowed_auto is False
    assert decision.rail == expected_rail


def test_strict_false_and_case_insensitive_safe_breaker_actions_allow():
    assert ap.classify_safety_rail("rework", {"irreversible": "n", "ambiguous": "no"}).allowed_auto is True
    assert ap.classify_safety_rail("rework", {"breaker_action": "CONTINUE"}).allowed_auto is True
    assert ap.classify_safety_rail("rework", {"breaker": {"action": "Consolidate"}}).allowed_auto is True


# ---------------------------------------------------------------------------
# 2. SECRET_PATH_PATTERNS, sensitive_paths, and tamper-proof linked worktree
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "secret_path",
    [
        ".env", "apps/api/.env", ".env.local", "config/.env.prod",
        "certs/server.pem", "keys/private.key", "certs/app.p12", "certs/app.pfx",
        "id_rsa", "keys/id_rsa.pub", "id_ed25519", "config/aws_credentials.json",
        "deploy/app_secret.yaml", ".aws/config", "home/.aws/credentials",
        ".ssh/authorized_keys", ".netrc",
    ],
)
def test_secret_path_patterns_block(tmp_path, secret_path):
    root = _init_repo(tmp_path)
    assert ap.is_restricted_or_secret_path([secret_path], root) is True
    decision = ap.classify_safety_rail("rework", {"paths": [secret_path], "plan_dir": str(root)})
    assert decision.allowed_auto is False
    assert decision.rail == ap.RAIL_SECURITY_EGRESS_WAIVER


def test_sensitive_paths_and_safe_path_in_main_checkout(tmp_path):
    root = _init_repo(tmp_path)
    (root / ".claude").mkdir()
    (root / ".claude" / "sensitive-paths.txt").write_text("billing/*\n")
    # Self-permission / policy files stay hard-blocked in Rail 2.
    assert ap.is_restricted_or_secret_path(["settings.json"], root) is True
    assert ap.is_restricted_or_secret_path([".claude/settings.local.json"], root) is True
    assert ap.is_restricted_or_secret_path([".claude/sensitive-paths.txt"], root) is True
    # Review-elevated source paths (hooks/*, .github/workflows/*, custom sensitive-paths) are NOT hard-blocked.
    assert ap.is_restricted_or_secret_path(["hooks/dispatch.py"], root) is False
    assert ap.is_restricted_or_secret_path([".github/workflows/ci.yml"], root) is False
    assert ap.is_restricted_or_secret_path(["billing/charge.py"], root) is False
    assert ap.is_restricted_or_secret_path(["src/app.py"], root) is False
    ok = ap.classify_safety_rail("rework", {"paths": ["hooks/dispatch.py"], "plan_dir": str(root)})
    assert ok.allowed_auto is True


def test_rail2_path_canonicalization_traversal_outside_and_case_folding(tmp_path):
    root = _init_repo(tmp_path, "canon")

    blocked_paths = [
        str(root / "settings.json"), str(root / ".claude" / "settings.json"),
        str(root / "src" / ".." / "settings.json"),
        "src/../settings.json", "src/../.env", "../outside.py", "src/../../outside.py",
        "/etc/passwd", "Settings.json", ".CLAUDE/SENSITIVE-PATHS.TXT", "", "   ", ".",
    ]
    for bad in blocked_paths:
        assert ap.is_restricted_or_secret_path([bad], root) is True, bad
        dec = ap.classify_safety_rail("rework", {"paths": [bad], "plan_dir": str(root)})
        assert dec.allowed_auto is False, bad
        assert dec.rail == ap.RAIL_SECURITY_EGRESS_WAIVER, bad

    for good in (str(root / "src" / "app.py"), "src/./app.py", "src/sub/../app.py", "hooks/x.py"):
        assert ap.is_restricted_or_secret_path([good], root) is False, good
        assert ap.classify_safety_rail("rework", {"paths": [good], "plan_dir": str(root)}).allowed_auto is True


def test_linked_worktree_policy_edits_have_no_effect(tmp_path):
    main_root = _init_repo(tmp_path, "main")
    (main_root / ".claude").mkdir()
    (main_root / ".claude" / "sensitive-paths.txt").write_text("billing/*\n")
    _git(main_root, "add", ".claude/sensitive-paths.txt")
    _git(main_root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "policy")

    wt_dir = tmp_path / "linked_wt"
    _git(main_root, "worktree", "add", "-q", "-b", "wt-branch", str(wt_dir))

    resolved = ap.resolve_main_checkout_root(wt_dir)
    assert resolved == main_root.resolve()
    assert resolved != wt_dir.resolve()
    # Hard-restricted paths still block from a linked worktree; normal/review-elevated paths pass.
    assert ap.is_restricted_or_secret_path([".claude/sensitive-paths.txt"], wt_dir) is True
    assert ap.is_restricted_or_secret_path([str(wt_dir / "settings.json")], wt_dir) is True
    assert ap.is_restricted_or_secret_path(["src/normal.py"], wt_dir) is False
    assert ap.is_restricted_or_secret_path([str(wt_dir / "src" / "normal.py")], wt_dir) is False


def test_nested_linked_worktree_cannot_bypass_root_anchored_globs(tmp_path):
    main_root = _init_repo(tmp_path, "nested_main")
    (main_root / ".claude").mkdir()
    (main_root / ".claude" / "sensitive-paths.txt").write_text("billing/*\n")
    _git(main_root, "add", ".claude/sensitive-paths.txt")
    _git(main_root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "policy")

    nested_wt = main_root / ".plan-worktrees" / "slug"
    nested_wt.parent.mkdir(parents=True, exist_ok=True)
    _git(main_root, "worktree", "add", "-q", "-b", "nested-wt-branch", str(nested_wt))

    blocked = [
        str(nested_wt / "settings.json"),
        str(nested_wt / ".claude" / "sensitive-paths.txt"),
        str(nested_wt / ".env"),
        ".plan-worktrees/slug/settings.json",
        ".plan-worktrees/slug/.claude/sensitive-paths.txt",
        ".plan-worktrees/slug",
    ]
    for plan_dir in (nested_wt, main_root):
        for bad in blocked:
            assert ap.is_restricted_or_secret_path([bad], plan_dir) is True, (plan_dir, bad)
            dec = ap.classify_safety_rail("rework", {"paths": [bad], "plan_dir": str(plan_dir)})
            assert dec.allowed_auto is False, (plan_dir, bad)
            assert dec.rail == ap.RAIL_SECURITY_EGRESS_WAIVER, (plan_dir, bad)
        for good in (str(nested_wt / "src" / "app.py"), ".plan-worktrees/slug/src/app.py"):
            assert ap.is_restricted_or_secret_path([good], plan_dir) is False, (plan_dir, good)
            dec = ap.classify_safety_rail("rework", {"paths": [good], "plan_dir": str(plan_dir)})
            assert dec.allowed_auto is True, (plan_dir, good)


def test_rail2_directory_paths_blocked_and_safe_dirs_allowed(tmp_path):
    root = _init_repo(tmp_path, "dir_paths")
    blocked_dirs = [
        ".ssh/", ".aws/",
        ".ssh", ".aws",
        "home/.ssh/", "home/.ssh",
    ]
    for bad in blocked_dirs:
        assert ap.is_restricted_or_secret_path([bad], root) is True, bad
        dec = ap.classify_safety_rail("rework", {"paths": [bad], "plan_dir": str(root)})
        assert dec.allowed_auto is False, bad
        assert dec.rail == ap.RAIL_SECURITY_EGRESS_WAIVER, bad

    for good in ("src", "src/app.py", "hooks", "githooks", "skills/plan-execute/scripts/foo.py"):
        assert ap.is_restricted_or_secret_path([good], root) is False, good
        dec = ap.classify_safety_rail("rework", {"paths": [good], "plan_dir": str(root)})
        assert dec.allowed_auto is True, good


def test_rail2_directory_contents_screened_and_c_quoted_fail_closed(tmp_path):
    root = _init_repo(tmp_path, "dir_contents")
    (root / "config").mkdir()
    (root / "config" / ".env").write_text("SECRET=1\n")
    (root / "certs").mkdir()
    (root / "certs" / "server.pem").write_text("PEM\n")
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text("{}\n")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('ok')\n")

    for bad in ("config/", "config", "certs/", ".claude/", "missing_dir/", '"a b/.env"', '"my dir/server.pem"'):
        assert ap.is_restricted_or_secret_path([bad], root) is True, bad
        dec = ap.classify_safety_rail("dirty_tree_hygiene", {"paths": [bad], "plan_dir": str(root)})
        assert dec.allowed_auto is False, bad
        assert dec.rail == ap.RAIL_SECURITY_EGRESS_WAIVER, bad

    for good in ("src/", "src", str(root / "src")):
        assert ap.is_restricted_or_secret_path([good], root) is False, good
        dec = ap.classify_safety_rail("dirty_tree_hygiene", {"paths": [good], "plan_dir": str(root)})
        assert dec.allowed_auto is True, good


def test_rail2_absolute_and_relative_symlinks_preserve_lexical_name(tmp_path):
    root = _init_repo(tmp_path, "abs_sym")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('ok')\n")
    (root / ".env").symlink_to("src/app.py")
    (root / "settings.json").symlink_to("src/app.py")

    for bad in (".env", str(root / ".env"), "settings.json", str(root / "settings.json")):
        assert ap.is_restricted_or_secret_path([bad], root) is True, bad
        dec = ap.classify_safety_rail("rework", {"paths": [bad], "plan_dir": str(root)})
        assert dec.allowed_auto is False, bad
        assert dec.rail == ap.RAIL_SECURITY_EGRESS_WAIVER, bad


def test_linked_worktree_relative_symlinks_fail_closed(tmp_path):
    main_root = _init_repo(tmp_path, "sym_main")
    wt_dir = tmp_path / "sym_linked_wt"
    _git(main_root, "worktree", "add", "-q", "-b", "sym-wt", str(wt_dir))

    (wt_dir / "src").mkdir(parents=True, exist_ok=True)
    (wt_dir / ".claude").mkdir(parents=True, exist_ok=True)
    (wt_dir / ".env").write_text("SECRET=1\n")
    (wt_dir / ".claude" / "settings.json").write_text("{}\n")
    (wt_dir / "src" / "innocent").symlink_to("../.env")
    (wt_dir / "src" / "out").symlink_to("/etc/passwd")
    (wt_dir / "src" / "c").symlink_to("../.claude")

    for bad in ("src/innocent", "src/out", "src/c/settings.json", "src/c"):
        assert ap.is_restricted_or_secret_path([bad], wt_dir) is True, bad
        dec = ap.classify_safety_rail("rework", {"paths": [bad], "plan_dir": str(wt_dir)})
        assert dec.allowed_auto is False, bad
        assert dec.rail == ap.RAIL_SECURITY_EGRESS_WAIVER, bad

    ok = ap.classify_safety_rail("rework", {"paths": ["src/normal.py"], "plan_dir": str(wt_dir)})
    assert ok.allowed_auto is True


def test_rail2_literal_backslash_paths_fail_closed(tmp_path):
    root = _init_repo(tmp_path, "backslash")
    for bad in ("foo\\.env", ".env\\bar", "src\\app.py"):
        assert ap.is_restricted_or_secret_path([bad], root) is True, bad
        dec = ap.classify_safety_rail("rework", {"paths": [bad], "plan_dir": str(root)})
        assert dec.allowed_auto is False, bad
        assert dec.rail == ap.RAIL_SECURITY_EGRESS_WAIVER, bad


def test_unverifiable_main_root_or_corrupt_policy_fails_closed(tmp_path):
    non_git = tmp_path / "not_a_repo"
    non_git.mkdir()
    assert ap.resolve_main_checkout_root(non_git) is None
    assert ap.is_restricted_or_secret_path(["src/app.py"], non_git) is True
    assert ap.is_restricted_or_secret_path(["src/app.py"], None) is True


# ---------------------------------------------------------------------------
# 3. Circuit-breaker budgets, stagnation, flapping, consolidation precedence
# ---------------------------------------------------------------------------
def test_circuit_breaker_defaults_ceiling_and_scaled_budget():
    cfg = ap.CircuitBreakerConfig()
    assert cfg.max_rework == 2  # the owner's limit for all plans, 2026-12-28
    assert cfg.consolidation_round == 1
    assert cfg.stagnation_limit == 2
    assert cfg.session_wall_min == 45.0
    assert cfg.plan_wall_min == 600.0
    assert cfg.max_session_auto_actions == 8
    assert cfg.max_plan_auto_actions == 25

    assert ap.CircuitBreakerConfig(max_rework=5).max_rework == 5
    with pytest.raises(ValueError, match="max_rework"):
        ap.CircuitBreakerConfig(max_rework=6)

    assert ap.plan_action_budget(1) == 25
    assert ap.plan_action_budget(6) == 25
    assert ap.plan_action_budget(7) == 28
    assert ap.plan_action_budget(10) == 40
    assert ap.CircuitBreakerConfig(total_sessions=10).max_plan_auto_actions == 40
    assert ap.CircuitBreakerConfig(total_sessions=4).max_plan_auto_actions == 25


def test_breaker_monotone_shrinkage_continues_and_two_non_shrinking_halts():
    cfg = ap.CircuitBreakerConfig(max_rework=4)
    shrinking = ap.CircuitBreakerState(
        rework_round=3,
        findings_by_gate={"review": [{"count": 5, "signature": "a"}, {"count": 4, "signature": "b"}, {"count": 3, "signature": "c"}]},
    )
    res = ap.evaluate_breaker(shrinking, cfg)
    assert res["action"] == "continue"
    assert res["rail"] is None

    stagnant = ap.CircuitBreakerState(
        rework_round=3,
        findings_by_gate={"review": [5, 5, 5]},
        esc_state={"ladder_exhausted": False, "remaining": [{"model": "opus", "reasoning": "high"}]},
    )
    res2 = ap.evaluate_breaker(stagnant, cfg)
    assert res2["action"] == "halt"
    assert res2["rail"] == ap.RAIL_CIRCUIT_BREAKER

    # Trailing-only streak: genuine progress after prior stagnation ([5, 5, 5, 3]) continues.
    recovered = ap.CircuitBreakerState(
        rework_round=3,
        findings_by_gate={"review": [5, 5, 5, 3]},
        esc_state={"ladder_exhausted": False, "remaining": [{"model": "opus", "reasoning": "high"}]},
    )
    res3 = ap.evaluate_breaker(recovered, cfg)
    assert res3["action"] == "continue"
    assert res3["rail"] is None


def test_breaker_converged_gate_continues_while_stagnant_and_flapping_halt():
    cfg = ap.CircuitBreakerConfig(max_rework=4)
    for converged in (
        {"g": [0, 0, 0]},
        {"g": [[], ["x"], []]},
        {"g": [{"findings": []}, {"findings": ["x"]}, {"findings": []}]},
        {"g": [0, 0, 1]},
    ):
        state = ap.CircuitBreakerState(rework_round=3, findings_by_gate=converged, esc_state=None)
        res = ap.evaluate_breaker(state, cfg)
        assert res["action"] == "continue", converged

    for halting in ({"g": [2, 2, 2]}, {"g": [["a"], ["b"], ["a"]]}):
        state = ap.CircuitBreakerState(rework_round=3, findings_by_gate=halting, esc_state=None)
        res = ap.evaluate_breaker(state, cfg)
        assert res["action"] == "halt", halting
        assert res["rail"] == ap.RAIL_CIRCUIT_BREAKER


def test_breaker_aba_flapping_respects_escalation_ladder_exhaustion():
    cfg = ap.CircuitBreakerConfig(max_rework=4)
    # Decreasing counts (so count stagnation doesn't fire), but A->B->A signature flapping.
    flapping_history = {
        "adversarial-review": [
            {"count": 5, "signature": "sig-A"},
            {"count": 4, "signature": "sig-B"},
            {"count": 3, "signature": "sig-A"},
        ]
    }
    # Before ladder exhausted: remaining non-empty & ladder_exhausted=False -> continues.
    before = ap.CircuitBreakerState(
        rework_round=3,
        findings_by_gate=flapping_history,
        esc_state={"ladder_exhausted": False, "remaining": [{"model": "opus", "reasoning": "high"}]},
    )
    assert ap.evaluate_breaker(before, cfg)["action"] == "continue"

    # After ladder exhausted via remaining=[] while ladder_exhausted=False -> halts.
    empty_remaining = ap.CircuitBreakerState(
        rework_round=3,
        findings_by_gate=flapping_history,
        esc_state={"ladder_exhausted": False, "remaining": []},
    )
    res_empty = ap.evaluate_breaker(empty_remaining, cfg)
    assert res_empty["action"] == "halt"
    assert res_empty["rail"] == ap.RAIL_CIRCUIT_BREAKER

    # After ladder_exhausted=True -> halts.
    flag_true = ap.CircuitBreakerState(
        rework_round=3,
        findings_by_gate=flapping_history,
        esc_state={"ladder_exhausted": True, "remaining": [{"model": "opus", "reasoning": "xhigh"}]},
    )
    assert ap.evaluate_breaker(flag_true, cfg)["action"] == "halt"

    # Fail-closed when esc_state is None.
    no_esc = ap.CircuitBreakerState(rework_round=3, findings_by_gate=flapping_history, esc_state=None)
    assert ap.evaluate_breaker(no_esc, cfg)["action"] == "halt"


def test_breaker_cross_gate_non_interference():
    cfg = ap.CircuitBreakerConfig()
    state = ap.CircuitBreakerState(
        rework_round=1,
        findings_by_gate={
            "code-review-gate": [5, 5],
            "adversarial-review": [2, 2],
        },
    )
    assert ap.evaluate_breaker(state, cfg)["action"] == "continue"


@pytest.mark.parametrize("session,plan,scope", [(8, 8, "session"), (0, 25, "plan"), (8, 25, "plan")])
def test_exhausted_plan_budget_prevents_continuing_another_session(session, plan, scope):
    state = ap.CircuitBreakerState(session_auto_actions=session, plan_auto_actions=plan)
    verdict = ap.evaluate_breaker(state)
    assert verdict["action"] == "halt" and verdict["kind"] == "action_budget"
    assert verdict["budget_scope"] == scope


def test_breaker_round2_consolidation_and_hard_cap_precedence():
    cfg = ap.CircuitBreakerConfig(max_rework=4)
    eligible = ap.CircuitBreakerState(rework_round=2, failing_review=True)
    res = ap.evaluate_breaker(eligible, cfg)
    assert res["action"] == "consolidate"
    assert res["rail"] is None

    # Non-failing review at round 2 does NOT consolidate.
    not_failing = ap.CircuitBreakerState(rework_round=2, failing_review=False)
    assert ap.evaluate_breaker(not_failing, cfg)["action"] == "continue"

    # Hard caps ALWAYS take precedence over round-2 consolidation.
    for state in (
        ap.CircuitBreakerState(rework_round=2, failing_review=True, session_auto_actions=8),
        ap.CircuitBreakerState(rework_round=2, failing_review=True, plan_auto_actions=25),
        ap.CircuitBreakerState(rework_round=2, failing_review=True, plan_active_elapsed_s=1200 * 60),
    ):
        out = ap.evaluate_breaker(state, cfg)
        assert out["action"] == "halt", state
        assert out["rail"] == ap.RAIL_CIRCUIT_BREAKER
    # The session clock is a notice, not a cap: past 45 min the breaker still consolidates.
    over = ap.CircuitBreakerState(rework_round=2, failing_review=True, session_active_elapsed_s=100 * 60)
    assert ap.evaluate_breaker(over, cfg)["action"] == "consolidate"
    assert ap.evaluate_breaker(ap.CircuitBreakerState(session_active_elapsed_s=100 * 60), cfg)["action"] == "continue"


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"session_active_elapsed_s": float("nan")}, {"session_active_elapsed_s": float("inf")},
        {"session_active_elapsed_s": float("-inf")}, {"session_active_elapsed_s": -1.0},
        {"session_active_elapsed_s": True}, {"session_active_elapsed_s": "10"},
        {"plan_active_elapsed_s": float("nan")}, {"plan_active_elapsed_s": float("inf")},
        {"plan_active_elapsed_s": -1.0}, {"session_auto_actions": -1},
        {"session_auto_actions": True}, {"session_auto_actions": 1.5},
        {"plan_auto_actions": -1}, {"plan_auto_actions": False}, {"plan_auto_actions": "3"},
    ],
)
def test_breaker_invalid_state_halts_before_consolidate_or_continue(bad_kwargs):
    cfg = ap.CircuitBreakerConfig()
    state = ap.CircuitBreakerState(rework_round=2, failing_review=True, **bad_kwargs)
    out = ap.evaluate_breaker(state, cfg)
    assert out["action"] == "halt", bad_kwargs
    assert out["rail"] == ap.RAIL_CIRCUIT_BREAKER
    assert "invalid breaker state" in out["reason"]


# ---------------------------------------------------------------------------
# 4. Persisted active clock (overlapping parallel sessions + pause/resume)
# ---------------------------------------------------------------------------
def test_active_clock_union_parallel_sessions_and_pause_resume(tmp_path):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()

    # Parallel sessions: s01 runs [0, 60], s02 runs [30, 90] -> union is [0, 90] = 90s (not 120s).
    ap.clock_start(plan_dir, "s01", now=0.0)
    ap.clock_start(plan_dir, "s02", now=30.0)
    ap.clock_pause(plan_dir, "s01", now=60.0)
    snap = ap.clock_elapsed(plan_dir, "s01", now=90.0)
    assert snap["session_active_elapsed_s"] == pytest.approx(60.0)
    assert snap["plan_active_elapsed_s"] == pytest.approx(90.0)

    # Plan-wide pause across human checkpoint / halt / --resume at t=90.
    ap.clock_pause(plan_dir, now=90.0)
    paused = ap.clock_elapsed(plan_dir, "s02", now=18090.0)
    assert paused["paused"] is True
    assert paused["session_active_elapsed_s"] == pytest.approx(60.0)
    assert paused["plan_active_elapsed_s"] == pytest.approx(90.0)

    # Resume 5 hours later with s03 for 60s -> plan elapsed is 90 + 60 = 150s.
    ap.clock_resume(plan_dir, "s03", now=18090.0)
    resumed = ap.clock_elapsed(plan_dir, "s03", now=18150.0)
    assert resumed["paused"] is False
    assert resumed["session_active_elapsed_s"] == pytest.approx(60.0)
    assert resumed["plan_active_elapsed_s"] == pytest.approx(150.0)


# ---------------------------------------------------------------------------
# 5. Shared action budget counter, auto_mode persistence, and atomic audit trail
# ---------------------------------------------------------------------------
def test_shared_action_budget_charged_vs_zero_cost(tmp_path):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()

    for kind in ("retry", "rework", "repair", "triage", "hygiene_commit", "hygiene_quarantine"):
        r = ap.charge_auto_action(plan_dir, "s01", kind)
        assert r["charged"] is True

    counts = ap.get_auto_action_counts(plan_dir, "s01")
    assert counts == {"session_auto_actions": 6, "plan_auto_actions": 6}

    for free_kind in ("closeout_case_normalization", "or03_ack", "gate_auto_continue"):
        r = ap.charge_auto_action(plan_dir, "s01", free_kind)
        assert r["charged"] is False

    assert ap.get_auto_action_counts(plan_dir, "s01") == {"session_auto_actions": 6, "plan_auto_actions": 6}

    with pytest.raises(ValueError, match="unknown auto action kind"):
        ap.charge_auto_action(plan_dir, "s01", "made_up_action")


def test_auto_mode_persistence_and_cli_override(tmp_path):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()

    assert ap.get_auto_mode(plan_dir) is False
    ap.set_auto_mode(plan_dir, True)
    assert ap.get_auto_mode(plan_dir) is True

    # Explicit CLI overrides persisted state (BooleanOptionalAction & dual-flag styles).
    assert ap.get_auto_mode(plan_dir, Namespace(auto=False)) is False
    assert ap.get_auto_mode(plan_dir, Namespace(auto=False, no_auto=True)) is False
    assert ap.get_auto_mode(plan_dir, Namespace(auto=None)) is True
    assert ap.get_auto_mode(plan_dir, Namespace(auto=False, no_auto=False)) is True

    ap.set_auto_mode(plan_dir, False)
    assert ap.get_auto_mode(plan_dir) is False
    assert ap.get_auto_mode(plan_dir, Namespace(auto=True)) is True
    assert ap.get_auto_mode(plan_dir, {"auto": True}) is True
    assert ap.get_auto_mode(plan_dir, {"auto": False, "no_auto": False}) is False


@pytest.mark.parametrize(
    "bad_payload",
    [
        "{corrupt json",
        "[]",
        '{"paused": false}',
        json.dumps({"schema_version": 1, "paused": False, "sessions": {"s01": {"intervals": [[0.0]]}}}),
        json.dumps({"schema_version": 1, "paused": False, "sessions": {"s01": {"intervals": [{"start": 0}]}}}),
        json.dumps({"schema_version": 1, "paused": False, "sessions": {"s01": {"intervals": ["x"]}}}),
        json.dumps({"schema_version": 1, "paused": False, "sessions": {"s01": {"intervals": [[10.0, 5.0]]}}}),
        json.dumps({"schema_version": 1, "paused": False, "sessions": {"s01": {"intervals": [[True, 1.0]]}}}),
        json.dumps({"schema_version": 1, "paused": False, "sessions": {"s01": {"intervals": [[0.0, False]]}}}),
    ],
)
def test_corrupt_clock_state_raises_and_never_overwrites(tmp_path, bad_payload):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    clock_path = plan_dir / "_auto_clock.json"
    clock_path.write_text(bad_payload, encoding="utf-8")

    with pytest.raises(ap.CorruptStateError):
        ap.clock_elapsed(plan_dir, "s01", now=100.0)
    with pytest.raises(ap.CorruptStateError):
        ap.clock_start(plan_dir, "s01", now=100.0)
    with pytest.raises(ap.CorruptStateError):
        ap.clock_pause(plan_dir, "s01", now=100.0)
    with pytest.raises(ap.CorruptStateError):
        ap.clock_resume(plan_dir, "s01", now=100.0)
    assert clock_path.read_text(encoding="utf-8") == bad_payload


@pytest.mark.parametrize(
    "bad_payload",
    [
        "{corrupt json", "[]", '{"auto_actions": "bad"}',
        '{"auto_mode": "false"}', '{"auto_mode": 1}', '{"auto_mode": null}',
        '{"auto_actions": {"plan": -1, "sessions": {}}}',
        '{"auto_actions": {"plan": true, "sessions": {}}}',
        '{"auto_actions": {"plan": "2", "sessions": {}}}',
        '{"auto_actions": {"plan": 1, "sessions": {"s01": -1}}}',
        '{"auto_actions": {"plan": 1, "sessions": {"s01": false}}}',
        '{"auto_actions": {"plan": 1, "sessions": {"s01": "1"}}}',
    ],
)
def test_corrupt_run_state_raises_and_never_overwrites(tmp_path, bad_payload):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    state_path = plan_dir / "run_state.json"
    state_path.write_text(bad_payload, encoding="utf-8")

    with pytest.raises(ap.CorruptStateError):
        ap.get_auto_action_counts(plan_dir, "s01")
    with pytest.raises(ap.CorruptStateError):
        ap.charge_auto_action(plan_dir, "s01", "retry")
    with pytest.raises(ap.CorruptStateError):
        ap.set_auto_mode(plan_dir, True)
    with pytest.raises(ap.CorruptStateError):
        ap.get_auto_mode(plan_dir)
    assert state_path.read_text(encoding="utf-8") == bad_payload


def test_record_auto_decision_atomic_monotonic_and_ndjson(tmp_path):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    rail = ap.classify_safety_rail("auto_triage", {})

    p1 = ap.record_auto_decision(
        plan_dir, "s01", "auto_triage", "retry_with_feedback",
        ["retry_with_feedback", "halt"], rail, "Single test failure isolated in unit test.",
    )
    p2 = ap.record_auto_decision(
        plan_dir, "s01", "hygiene_commit", "commit_in_branch",
        ["commit_in_branch", "quarantine"], rail.to_dict(), "Clean uncommitted edits in branch.",
    )

    assert p1.name == "s01.auto-1.md"
    assert p2.name == "s01.auto-2.md"
    text1 = p1.read_text(encoding="utf-8")
    assert text1.startswith("---\n")
    assert 'kind: "auto_triage"' in text1
    assert "sequence: 1" in text1
    assert "allowed_auto: true" in text1

    lines = (plan_dir / "run.ndjson").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    ev1, ev2 = json.loads(lines[0]), json.loads(lines[1])
    assert ev1["event"] == "auto_decision"
    assert ev1["kind"] == "auto_triage"
    assert ev1["sequence"] == 1
    assert ev1["decision_file"] == "_decisions/s01.auto-1.md"
    assert ev2["sequence"] == 2

    with pytest.raises(ValueError, match="rail_check"):
        ap.record_auto_decision(plan_dir, "s01", "auto_triage", "x", ["x"], None, "missing rail")
    with pytest.raises(ValueError):
        ap.record_auto_decision(plan_dir, "../escape", "auto_triage", "x", ["x"], rail, "bad sid")


def test_record_auto_decision_rolls_back_file_on_log_event_error(tmp_path, monkeypatch):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    rail = ap.classify_safety_rail("auto_triage", {})

    def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(aps.rsi, "log_event", _boom)
    with pytest.raises(OSError, match="disk full"):
        ap.record_auto_decision(
            plan_dir, "s01", "auto_triage", "retry", ["retry", "halt"], rail, "Testing rollback.",
        )
    assert list((plan_dir / "_decisions").glob("s01.auto-*.md")) == []


# ---------------------------------------------------------------------------
# 6. Exclusive flock lifecycle & concurrent writer serialization
# ---------------------------------------------------------------------------
def test_state_lock_blocks_concurrent_writer_and_releases_on_error(tmp_path):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    done = threading.Event()
    with aps.state_lock(plan_dir, "run_state.json"):
        with open(plan_dir / "run_state.json.lock", "a", encoding="utf-8") as probe:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker = threading.Thread(
            target=lambda: (ap.charge_auto_action(plan_dir, "s01", "retry"), done.set()),
        )
        worker.start()
        time.sleep(0.05)
        assert not done.is_set()
    worker.join(timeout=2.0)
    assert done.is_set()
    assert ap.get_auto_action_counts(plan_dir, "s01") == {"session_auto_actions": 1, "plan_auto_actions": 1}

    with pytest.raises(RuntimeError, match="boom"):
        with aps.state_lock(plan_dir, "run_state.json"):
            raise RuntimeError("boom")
    with open(plan_dir / "run_state.json.lock", "a", encoding="utf-8") as probe:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(probe, fcntl.LOCK_UN)


def test_concurrent_clock_actions_and_decisions_serialize_without_loss(tmp_path):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    rail = ap.classify_safety_rail("auto_triage", {})
    workers = 8
    barrier = threading.Barrier(workers)

    def _run(idx: int) -> Path:
        barrier.wait()
        ap.clock_start(plan_dir, f"s{idx}", now=float(idx * 10))
        for _ in range(3):
            ap.charge_auto_action(plan_dir, f"s{idx % 2}", "retry")
        return ap.record_auto_decision(
            plan_dir, "s01", "auto_triage", f"opt-{idx}", [f"opt-{idx}"], rail, f"worker {idx}",
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        paths = list(pool.map(_run, range(workers)))

    assert sorted(p.name for p in paths) == [f"s01.auto-{i}.md" for i in range(1, workers + 1)]
    assert ap.get_auto_action_counts(plan_dir, "s0") == {"session_auto_actions": 12, "plan_auto_actions": 24}
    assert ap.get_auto_action_counts(plan_dir, "s1") == {"session_auto_actions": 12, "plan_auto_actions": 24}
    clock_data = json.loads((plan_dir / "_auto_clock.json").read_text(encoding="utf-8"))
    assert sorted(clock_data["sessions"]) == [f"s{i}" for i in range(workers)]
    seqs = sorted(json.loads(line)["sequence"] for line in (plan_dir / "run.ndjson").read_text().splitlines())
    assert seqs == list(range(1, workers + 1))
