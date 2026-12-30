"""Portable review gates, through the registry and recorded CLI processes."""
import json

import pytest

import egress
import llm_review_gate as gate
import review_routing as routing
import test_verifier_wiring as wiring

shim = wiring.shim
claude_shim = wiring.claude_shim
deployed_home = wiring.deployed_home
PASS = {"verdict": "PASS", "reviewed": ["a.py"], "findings": [], "priors": []}


@pytest.fixture
def agy(tmp_path, monkeypatch):
    record = tmp_path / "agy.jsonl"
    bindir = tmp_path / "abin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", str(bindir), prepend=":")

    def install(payload=PASS, error=None):
        exe = bindir / "agy"
        exe.write_text(f'''#!/usr/bin/env python3
import json, pathlib, sys
with open({str(record)!r}, "a") as out:
    out.write(json.dumps(sys.argv) + "\\n")
assert pathlib.Path("review.txt").read_text().count("return n + 2") == 1
assert not pathlib.Path("a.py").exists()
print(json.dumps(dict(status={"'ERROR'" if error else "'SUCCESS'"}, error={error!r},
                      structured_output={payload!r})))
''')
        exe.chmod(0o755)
        return record

    return install


@pytest.mark.parametrize("name", [wiring.LLM_GATE_ID, wiring.GATE_ID])
def test_openai_to_google(tmp_path, deployed_home, monkeypatch, agy, claude_shim, shim, name):
    plan = wiring._fixture_tree(tmp_path, restricted=False, gate=name)
    wiring._codex_harness(plan)
    log = agy()
    claude = claude_shim()
    monkeypatch.setenv("PLAN_EXECUTE_REVIEWER", "google")
    out = wiring._run_the_registry_gate(plan, "gate:" + name)
    assert out["action"] == "passed", out
    argv = json.loads(log.read_text())
    assert argv[argv.index("--mode") + 1] == "plan" and "--sandbox" in argv
    assert "--dangerously-skip-permissions" not in argv and "--json-schema" in argv
    assert not wiring._reviews(shim) and not wiring._claude_runs(claude)


def _policy(tmp_path, monkeypatch, order="anthropic, google", approve="true"):
    path = tmp_path / "policy.yaml"
    text = (wiring.REPO / "model-routing.yaml").read_text()
    path.write_text(text.replace("openai: [anthropic, google]", f"openai: [{order}]")
                    .replace("claude_verifier_under_codex_harness: false",
                             f"claude_verifier_under_codex_harness: {approve}"))
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(path))
    return path


@pytest.mark.parametrize("first", ["google", "anthropic"])
def test_quota_only_switches_to_other_allowed_family(
        tmp_path, deployed_home, monkeypatch, agy, claude_shim, shim, first):
    plan = wiring._fixture_tree(tmp_path, restricted=False, gate=wiring.LLM_GATE_ID)
    wiring._codex_harness(plan)
    second = "google" if first == "anthropic" else "anthropic"
    _policy(tmp_path, monkeypatch, f"{first}, {second}")
    log = agy(error="RESOURCE_EXHAUSTED: quota exceeded" if first == "google" else None)
    claude = claude_shim("quota" if first == "anthropic" else "clean")
    out = wiring._run_the_registry_gate(plan, wiring.LLM_GATE)
    assert out["action"] == "passed", out
    assert len(log.read_text().splitlines()) == len(wiring._claude_runs(claude)) == 1
    assert not wiring._reviews(shim)


@pytest.mark.parametrize("executor", ["google", "openai", "anthropic", "zai"])
def test_same_family_is_never_an_override(executor):
    with pytest.raises(ValueError):
        routing.choices({executor}, executor)


def test_land_excludes_all_authors_and_rejects_bad_fallback(tmp_path, monkeypatch):
    assert routing.choices({"openai", "anthropic"}, None) == ["google"]
    with pytest.raises(ValueError):
        routing.choices({"openai", "anthropic", "google"}, None)
    _policy(tmp_path, monkeypatch, "google, openai")
    with pytest.raises(ValueError):
        routing.choices({"openai"}, None)


@pytest.mark.parametrize("payload,rc", [
    (PASS, 0),
    (dict(PASS, verdict="FINDINGS", findings=[dict(file="a.py", line=2, severity="high",
                                                   title="wrong result", why="off by one", rule=None,
                                                   impact="normal-use")]), 1),
    (dict(PASS, verdict="FINDINGS"), 2),
    (dict(PASS, reviewed=["other.py"]), 2),
    (dict(PASS, findings=[{}], verdict="FINDINGS"), 2),
    (dict(PASS, priors=None), 2),
])
def test_gemini_enforces_schema_and_paths(tmp_path, monkeypatch, agy, claude_shim, capsys, payload, rc):
    plan = wiring._fixture_tree(tmp_path, restricted=False)
    wiring._codex_harness(plan)
    log = agy(payload)
    claude = claude_shim()
    monkeypatch.setenv("PLAN_EXECUTE_REVIEWER", "anthropic")
    args = ["--level", "high", "--cwd", str(plan.parent.parent), "--reviewer", "google",
            "--plan-dir", str(plan), "--session", wiring.SID]
    assert gate.main(args) == rc
    out = capsys.readouterr().out
    assert out.count("VERIFIER: cross_family") == 1 and "REVIEWED_FILES: 1" in out
    assert log.exists() and not wiring._claude_runs(claude)


@pytest.mark.parametrize("reviewer", ["google", "openai"])
def test_other_providers_opt_in_cannot_clear_restricted_tree(
        tmp_path, deployed_home, monkeypatch, agy, shim, claude_shim, reviewer):
    plan = wiring._fixture_tree(tmp_path, restricted=True, gate=wiring.LLM_GATE_ID)
    if reviewer == "google":
        wiring._codex_harness(plan)
    key = "egress_opt_ins" if reviewer == "google" else "google_egress_opt_ins"
    ssot = tmp_path / "policy.yaml"
    ssot.write_text(f'{key}:\n  - {{ repo_path: "{plan.parent.parent}", expiry: 2099-01-01 }}\n')
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(ssot))
    monkeypatch.setenv("PLAN_EXECUTE_REVIEWER", reviewer)
    log = agy()
    claude = claude_shim()
    out = wiring._run_the_registry_gate(plan, wiring.LLM_GATE)
    assert out["action"] == "awaits-review" and out["rework_count"] == 0, out
    assert out["cause"] == ("google_egress" if reviewer == "google" else "cross_family")
    assert not log.exists() and not wiring._reviews(shim) and not wiring._claude_runs(claude)


@pytest.mark.parametrize("pin", ["google", None])
def test_quota_cannot_bypass_pin_or_claude_consent(
        tmp_path, deployed_home, monkeypatch, agy, claude_shim, pin):
    plan = wiring._fixture_tree(tmp_path, restricted=False, gate=wiring.LLM_GATE_ID)
    wiring._codex_harness(plan)
    _policy(tmp_path, monkeypatch, "google, anthropic", "true" if pin else "false")
    if pin:
        monkeypatch.setenv("PLAN_EXECUTE_REVIEWER", pin)
    log = agy(error="quota exceeded")
    claude = claude_shim()
    out = wiring._run_the_registry_gate(plan, wiring.LLM_GATE)
    assert out["action"] == "awaits-review", out
    assert out["cause"] == ("cross_family_unavailable" if pin else "codex_harness_no_claude_verifier")
    assert len(log.read_text().splitlines()) == 1 and not wiring._claude_runs(claude)


def test_google_approval_only_clears_the_named_tree(tmp_path, monkeypatch, agy, capsys):
    plan = wiring._fixture_tree(tmp_path, restricted=False)
    root = plan.parent.parent
    (root / ".env").write_text("TEST=fixture\n")
    wiring._codex_harness(plan)
    log = agy()
    config = tmp_path / "policy.yaml"
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(config))
    args = ["--level", "low", "--cwd", str(root), "--reviewer", "google",
            "--plan-dir", str(plan), "--session", wiring.SID]
    for repo in [tmp_path, root]:
        config.write_text(f'google_egress_opt_ins:\n  - {{ repo_path: "{repo}", expiry: 2099-01-01 }}\n')
        if repo == tmp_path:
            assert gate.main(args) == 2
            assert not log.exists() and "DEGRADED_FROM: google_egress" in capsys.readouterr().out
        else:
            assert gate.main(args) == 0
            assert log.exists() and "VERIFIER: cross_family" in capsys.readouterr().out


def test_newest_dispatch_wins_even_with_a_stale_harness(tmp_path, monkeypatch, shim, claude_shim):
    plan = wiring._fixture_tree(tmp_path, restricted=False)
    wiring._codex_harness(plan)
    wiring.rsi.log_event(plan, "dispatch_families", session_ids=[wiring.SID],
                         families={wiring.SID: "google"})
    claude = claude_shim()
    args = ["--level", "low", "--cwd", str(plan.parent.parent), "--harness", "codex",
            "--plan-dir", str(plan), "--session", wiring.SID]
    monkeypatch.setenv("PLAN_EXECUTE_REVIEWER", "google")
    assert gate.main(args) == 2 and not wiring._reviews(shim)
    assert gate.main([*args, "--reviewer", "openai"]) == 0
    assert len(wiring._reviews(shim)) == 1 and not wiring._claude_runs(claude)


@pytest.mark.planted("skills/plan-execute/scripts/agy_review_backend.py",
                     "if not reason and not ssot_policy._google_egress_opt_in(text, root):",
                     "if not reason and not ssot_policy.client_approved_names(text, 'google'):")
@pytest.mark.parametrize("plant", ["env", "secret", "no_scanner"])
def test_client_approval_never_clears_the_google_scan(tmp_path, monkeypatch, agy, capsys, plant):
    """A client approval clears a client name. It is no key past `.env*`, gitleaks or a missing scanner."""
    base = tmp_path / "acme-project"
    base.mkdir()
    plan = wiring._fixture_tree(base, restricted=False)
    root = plan.parent.parent
    wiring._codex_harness(plan)
    log = agy()
    config = tmp_path / "policy.yaml"
    config.write_text("codex_peer:\n  data_sensitivity_guard:\n    client_model_approvals:\n"
                      '      - { client: "acme", names: "acme", vendors: "google", approved_by: "Owner", date: 2026-12-30 }\n')
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(config))
    if plant == "env":
        (root / ".env").write_text("TEST=fixture\n")
    elif plant == "secret":
        (root / "b.py").write_text('T = "' + "".join(["gh", "p_", "aB3dE6gH9jK2mN5pQ8rS", "1tU4vW7xY0zA2bC4"]) + '"\n')
    else:
        real = egress.shutil.which
        monkeypatch.setattr(egress.shutil, "which", lambda name, *a, **k: None if name == "gitleaks" else real(name, *a, **k))
    rc = gate.main(["--level", "low", "--cwd", str(root), "--reviewer", "google",
                    "--plan-dir", str(plan), "--session", wiring.SID])
    out = capsys.readouterr().out
    assert rc == 2 and not log.exists() and "DEGRADED_FROM: google_egress" in out
