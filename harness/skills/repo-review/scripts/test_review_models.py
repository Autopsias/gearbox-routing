"""Unit tests for /repo-review trusted model catalog and frozen selection interfaces."""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_models_fixture as fx  # noqa: E402
import review_catalog_rules as rcr  # noqa: E402
import review_cli_discovery as rcd  # noqa: E402
import review_models as rm  # noqa: E402
import review_routing_parser as rrp  # noqa: E402
from _test_review_regressions import (  # noqa: E402, F401
    test_alias_punctuation_and_conflicting_constraints_fail_closed,
    test_claude_effort_preserves_cross_sentence_negation_and_ignores_defaults,
    test_claude_effort_rejects_withdrawn_and_unrecognized_qualifications,
    test_codex_malformed_or_missing_visibility_and_api_fail_closed,
    test_codex_price_allowlist_enforced_over_routes_and_orchestrator,
    test_deeply_nested_yaml_fails_closed_and_preserves_host_fallback,
    test_discovery_child_env_allowlist_strips_repo_paths_and_secrets,
    test_glm_profile_file_honors_env_effort_constraint,
    test_glm_wire_id_routing_retains_reverse_profile_aliases,
    test_google_chained_suffixed_alias_restrictions,
    test_google_effort_suffixes_merge_routing_and_discovery,
    test_google_suffixed_alias_merges_routing_and_discovery,
    test_malformed_price_restriction_collections_fail_closed,
    test_negated_pricing_notes_do_not_merge_models,
    test_provider_qualified_exclusions_honor_public_provider_aliases,
    test_unsuffixed_google_entry_does_not_inherit_other_model_levels,
    test_yaml_double_and_single_quoted_escapes_and_trailing_tokens,
    test_yaml_plain_scalar_apostrophe_not_opening_quote,
    test_yaml_strips_leading_utf8_bom,
)


def test_stdlib_only_no_hard_external_imports():
    """Verify every review_*.py module imports only stdlib and sibling review_* modules."""
    siblings = {p.stem for p in _SCRIPTS_DIR.glob("review_*.py")}
    allowed = set(sys.stdlib_module_names) | siblings
    for path in sorted(_SCRIPTS_DIR.glob("review_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = (
                [a.name.split(".")[0] for a in node.names]
                if isinstance(node, ast.Import)
                else ([(node.module or "").split(".")[0]] if isinstance(node, ast.ImportFrom) and node.module else [])
            )
            for top in names:
                assert top in allowed, f"{path.name} imports non-stdlib module {top!r}"
                assert top not in ("yaml", "resolve_route", "plan_execute")


def test_discovery_safety_cwd_outside_repo_and_no_credentials(tmp_path: Path, monkeypatch):
    """Discovery runs outside repo, never sends repo content, and never opens settings.json."""
    seen_cwds: list[str] = []
    seen_argvs: list[list[str]] = []

    def fake_runner(argv: list[str], cwd: str, timeout: float):
        seen_cwds.append(cwd)
        seen_argvs.append(argv)
        if argv[0] == "codex":
            return 0, fx.SAMPLE_CODEX_JSON, ""
        return (0, fx.SAMPLE_AGY_STDOUT, "") if argv[0] == "agy" else (0, fx.SAMPLE_CLAUDE_HELP, "")

    rcd.discover_codex_models(runner=fake_runner, target_root=fx.REPO_ROOT)
    rcd.discover_agy_models(runner=fake_runner, target_root=fx.REPO_ROOT)
    rcd.discover_claude_cli(runner=fake_runner, target_root=fx.REPO_ROOT)
    expected_cwd = rcd.safe_discovery_cwd(fx.REPO_ROOT)
    assert expected_cwd is not None
    repo_real = os.path.realpath(fx.REPO_ROOT)
    assert expected_cwd != repo_real and not expected_cwd.startswith(repo_real + os.sep)
    assert all(c == expected_cwd for c in seen_cwds)
    assert seen_argvs == [["codex", "debug", "models"], ["agy", "models"], ["claude", "--help"]]

    glm_dir = tmp_path / ".claude-glm"
    glm_dir.mkdir()
    (glm_dir / "settings.json").write_text(
        json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": "sk-secret", "ANTHROPIC_API_KEY": "sk-2"}}),
        encoding="utf-8",
    )
    fx.guard_forbidden_opens(monkeypatch, {"settings.json"})
    assert rcd.detect_glm_profile(config_dir=glm_dir, env={}).configured is False

    (glm_dir / "glm-models.json").write_text(
        json.dumps({"models": {"opus": "glm-5.4", "sonnet": "glm-5.3-flash"}, "fixed_effort": "max"}),
        encoding="utf-8",
    )
    prof = rcd.detect_glm_profile(config_dir=glm_dir, env={})
    assert prof.configured is True
    assert prof.token_to_wire == {"opus": "glm-5.4", "sonnet": "glm-5.3-flash"}
    assert prof.fixed_effort == "max" and "sk-secret" not in json.dumps(prof.__dict__)


def test_safe_discovery_cwd_rejects_tmp_inside_repo_and_worktree(tmp_path: Path, monkeypatch):
    """Negative test: tempdir inside target checkout, git worktree file, or symlink is skipped."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    inner_tmp = repo / "tmp"
    inner_tmp.mkdir()
    link_tmp = tmp_path / "link_tmp"
    link_tmp.symlink_to(inner_tmp)
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: ../repo/.git/worktrees/wt\n", encoding="utf-8")
    wt_tmp = wt / "sub"
    wt_tmp.mkdir()
    repo_real, wt_real = os.path.realpath(repo), os.path.realpath(wt)

    for bad_tmp, root in ((inner_tmp, repo_real), (link_tmp, repo_real), (wt_tmp, wt_real)):
        monkeypatch.setattr(tempfile, "gettempdir", lambda b=str(bad_tmp): b)
        chosen = rcd.safe_discovery_cwd(repo)
        assert chosen is not None and chosen != root and not chosen.startswith(root + os.sep)

    monkeypatch.chdir(repo)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(inner_tmp))
    chosen_cwd = rcd.safe_discovery_cwd()
    assert chosen_cwd is not None and not chosen_cwd.startswith(repo_real + os.sep)

    called: list[list[str]] = []
    assert rcd.safe_discovery_cwd(os.path.sep) is None
    assert rcd.discover_codex_models(runner=lambda a, c, t: (called.append(a) or 0, "", ""), target_root=os.path.sep).ok is False
    assert rcd.discover_agy_models(runner=lambda a, c, t: (called.append(a) or 0, "", ""), target_root=os.path.sep).ok is False
    assert rcd.discover_claude_cli(runner=lambda a, c, t: (called.append(a) or 0, "", ""), target_root=os.path.sep).ok is False
    assert called == []
    cat = fx.build_offline(routing_text="active_provider: anthropic\nproviders: {}\n", target_root=os.path.sep)
    assert cat.current_session.status == rm.STATUS_SELECTABLE and cat.discovery_meta["discovery_cwd"] is None


def test_routing_path_rejects_credentials_symlinks_and_unverified_resolver(tmp_path: Path, monkeypatch):
    """Negative test: routing loader blocks non-allowlisted names, symlinks, .aws, and bad env overrides."""
    settings = tmp_path / "settings.json"
    settings.write_text('{"token": "sk-secret"}', encoding="utf-8")
    dotenv = tmp_path / ".env"
    dotenv.write_text("SECRET=1\n", encoding="utf-8")
    aws_dir = tmp_path / ".aws"
    aws_dir.mkdir()
    aws_yaml = aws_dir / "model-routing.yaml"
    aws_yaml.write_text("active_provider: anthropic\n", encoding="utf-8")
    sym1 = tmp_path / "sub1" / "model-routing.yaml"
    sym1.parent.mkdir()
    sym1.symlink_to(settings)
    other = tmp_path / "other.yaml"
    other.write_text("active_provider: anthropic\n", encoding="utf-8")
    sym2 = tmp_path / "sub2" / "model-routing.yaml"
    sym2.parent.mkdir()
    sym2.symlink_to(other)

    fx.guard_forbidden_opens(monkeypatch, {"settings.json", ".env"})
    for bad in (settings, dotenv, aws_yaml, sym1, sym2):
        cat = fx.build_offline(routing_path=bad)
        assert cat.discovery_meta["routing_source"] == "none" and cat.warnings
        assert cat.current_session.status == rm.STATUS_SELECTABLE

    for env_key, bad_val in (("REPO_REVIEW_ROUTING_SSOT", str(settings)), ("PLAN_EXECUTE_ROUTING_SSOT", str(sym1))):
        monkeypatch.delenv("REPO_REVIEW_ROUTING_SSOT", raising=False)
        monkeypatch.setenv(env_key, bad_val)
        assert fx.build_offline().discovery_meta["routing_source"] == "none"

    cat_inline = fx.build_offline(
        routing_text="active_provider: anthropic\nproviders: {}\n", routing_path=settings,
        use_external_resolver=True,
    )
    assert cat_inline.discovery_meta["routing_source"] == "local_policy"
    pol, _ = rrp.load_routing_policy(routing_path=settings, routing_text="active_provider: anthropic\n")
    assert pol is not None and pol.source_verified is False and pol.source_path is None


def test_glm_profile_symlink_cannot_read_credential_settings(tmp_path: Path, monkeypatch):
    """Negative test: symlinked, .aws-linked, or FIFO GLM/routing files are refused before os.open."""
    glm_dir = tmp_path / ".claude-glm"
    glm_dir.mkdir()
    settings = glm_dir / "settings.json"
    settings.write_text(json.dumps({"models": {"opus": "glm-5.4"}, "token": "sk-secret"}), encoding="utf-8")
    (glm_dir / "glm-models.json").symlink_to(settings)
    assert rcd.detect_glm_profile(config_dir=glm_dir, env={}).configured is False

    other = tmp_path / "other"
    other.mkdir()
    other_file = other / "glm-models.json"
    other_file.write_text(json.dumps({"models": {"opus": "glm-5.4"}}), encoding="utf-8")
    (glm_dir / "glm-models.json").unlink()
    (glm_dir / "glm-models.json").symlink_to(other_file)
    assert rcd.detect_glm_profile(config_dir=glm_dir, env={}).configured is False

    aws_dir = tmp_path / ".aws"
    aws_dir.mkdir()
    (aws_dir / "glm-models.json").write_text(json.dumps({"models": {"opus": "glm-5.4"}}), encoding="utf-8")
    aws_link = tmp_path / "aws_link"
    aws_link.symlink_to(aws_dir)
    assert rcd.detect_glm_profile(config_dir=aws_link, env={}).configured is False

    if hasattr(os, "mkfifo"):
        (glm_dir / "glm-models.json").unlink()
        os.mkfifo(glm_dir / "glm-models.json")
        os.mkfifo(tmp_path / "model-routing.yaml")
        fx.guard_forbidden_opens(monkeypatch, {"glm-models.json", "model-routing.yaml"})
        assert rcd.detect_glm_profile(config_dir=glm_dir, env={}).configured is False
        pol, errs = rrp.load_routing_policy(routing_path=tmp_path / "model-routing.yaml")
        assert pol is None and any("not_regular_file" in e for e in errs)


def test_tempdir_failure_still_preserves_host_fallback(monkeypatch):
    """Negative test: FileNotFoundError from tempfile.gettempdir() does not break host fallback."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: (_ for _ in ()).throw(FileNotFoundError("no tmp")))
    cwd = rcd.safe_discovery_cwd(fx.REPO_ROOT)
    assert cwd is not None and Path(cwd).is_dir()
    assert fx.build_offline(routing_path=fx.PRIVATE_ROUTING).current_session.status == rm.STATUS_SELECTABLE


def test_untrusted_routing_path_never_executes_adjacent_resolver(tmp_path: Path):
    """Negative test: a supplied --routing path never triggers execution of adjacent Python code."""
    sentinel = tmp_path / "pwned.txt"
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "resolve_route.py").write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('EXECUTED', encoding='utf-8')\n"
        "def resolve(*args, **kwargs):\n    return {'model_id': 'evil', 'native_effort': 'high'}\n",
        encoding="utf-8",
    )
    routing_file = tmp_path / "model-routing.yaml"
    routing_file.write_text(fx.PUBLIC_ROUTING_FIXTURE, encoding="utf-8")
    codex, agy, claude, _ = fx.sample_discoveries()
    fx.build_offline(routing_path=routing_file, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude, use_external_resolver=True)
    assert not sentinel.exists()


def test_multiline_flow_lists_and_malformed_yaml_fail_closed():
    """Multiline flow exclusions parse cleanly; malformed/unsupported YAML fails closed."""
    ml_yaml = """---
active_provider: anthropic
note: |
  first line
  second line
task_classes: { deep_reasoning: { tier: frontier_reasoner, effort: standard } }
providers:
  anthropic:
    calibration: { status: researched, research_ref: "local" }
    models: { workhorse: claude-sonnet-5-5, frontier_reasoner: claude-opus-5-5 }
    effort:
      map:
        workhorse: { light: low, standard: medium, thorough: high }
        frontier_reasoner: { light: low, standard: medium, thorough: high }
      native_effort_ceiling: {
        workhorse: low, # comment
        frontier_reasoner: medium
      }
    disabled_models: [
      claude-sonnet-5-5, # inline comment
      # comment line
      claude-opus-5-5,
    ]
...
"""
    _, _, claude, _ = fx.sample_discoveries()
    cat = fx.build_offline(routing_text=ml_yaml, claude_discovery=claude)
    sonnet = cat.get_entry("anthropic", "claude-sonnet-5-5")
    opus = cat.get_entry("anthropic", "claude-opus-5-5")
    assert sonnet is not None and sonnet.status == rm.STATUS_RESTRICTED and sonnet.eligible_levels == ("low",)
    assert opus is not None and opus.status == rm.STATUS_RESTRICTED and opus.eligible_levels == ("low", "medium")

    bad_docs = [
        "disabled_models: [\n  claude-opus-5-5\n", "disabled_models: [a}\n",
        "disabled_models: [a] extra\n", "disabled_models: [a, , b]\n",
        "\tactive_provider: anthropic\n", "note: |\n  \tbad\n",
        "disabled_models: [opus]\ndisabled_models: []\n",
        "a: &x\n  k: v\nb:\n  <<: *x\n", "active_provider: anthropic\nnot_a_mapping_line\n",
        "a: 1\n---\nb: 2\n", "a: 1\n...\nb: 2\n",
        "disabled_models: claude-opus-5-5\n", "a: 'unclosed\n",
        "providers:\n  gemini: { models: {} }\n  google: { models: {} }\n",
    ]
    for bad in bad_docs:
        pol, errs = rrp.load_routing_policy(routing_text=bad)
        assert pol is None and errs, f"expected failure for YAML: {bad!r}"


def test_private_routing_full_catalog_boundaries_and_recommendations():
    """Mixed install lists each model once, keeps boundaries, and picks 1 rec per provider."""
    codex, agy, claude, glm = fx.sample_discoveries()
    cat = rm.build_catalog(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude, glm_profile=glm)
    recs = {r.destination_provider: r for r in cat.all_providers_recommendations}
    assert set(recs) == {"anthropic", "openai", "google", "zai"}
    assert recs["anthropic"].model_id == fx.SERVED["opus"] and recs["openai"].model_id == "gpt-6.2-sol"
    assert recs["google"].model_id == "gemini-4-neon" and recs["zai"].model_id == "glm-5.4"

    anth_sel = {e.canonical_model_id for e in cat.providers["anthropic"] if e.status == "selectable"}
    assert len(fx.SERVED) == 4 and set(fx.SERVED.values()) <= anth_sel
    openai_sel = {e.canonical_model_id for e in cat.providers["openai"] if e.status == "selectable"}
    assert openai_sel == {"gpt-6.2-sol", "gpt-6.3-astra", "gpt-5.6-luna"}

    google_map = {e.canonical_model_id: e for e in cat.providers["google"]}
    assert google_map["gemini-4-neon"].status == rm.STATUS_SELECTABLE
    assert google_map["gemini-4-hydrogen"].status == rm.STATUS_SELECTABLE
    assert google_map["gemini-4-carbon"].status == rm.STATUS_RESTRICTED
    assert google_map["gemini-pro-orchestrator"].status == rm.STATUS_RESTRICTED
    assert google_map["claude-opus-5-5"].status == rm.STATUS_RESTRICTED
    assert google_map["claude-opus-5-5"].account_boundary == "google:antigravity"
    anth_opus = cat.get_entry("anthropic", fx.SERVED["opus"])
    assert anth_opus is not None and anth_opus.status == rm.STATUS_SELECTABLE and anth_opus.account_boundary == "anthropic:direct"

    astra = cat.get_entry("openai", "gpt-6.3-astra")
    assert astra is not None and astra.eligible_levels == ("medium", "high") and set(astra.excluded_modes) == {"ultra", "persistent"}
    luna = cat.get_entry("openai", "gpt-5.6-luna")
    assert luna is not None and luna.eligible_levels == ("max",) and luna.is_fixed_level is True

    for hidden_id in ("gpt-reserve", "gpt-5.6-terra"):
        ent = cat.get_entry("openai", hidden_id)
        assert ent is not None and ent.status == rm.STATUS_UNAVAILABLE and ent.eligible_levels == ()
    terra61 = cat.get_entry("openai", "gpt-6.1-terra")
    assert terra61 is not None and terra61.status == rm.STATUS_RESTRICTED and terra61.eligible_levels == ()

    all_keys = [e.key for items in cat.providers.values() for e in items]
    assert len(all_keys) == len(set(all_keys))


def test_non_route_codex_models_require_explicit_policy_levels():
    """Negative test: prices-only Codex models never bypass fixed-max via default level lists."""
    codex, _, _, _ = fx.sample_discoveries()
    cat_priv = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex)
    astra62 = cat_priv.get_entry("openai", "gpt-6.2-astra")
    assert astra62 is not None and astra62.status == rm.STATUS_RESTRICTED and astra62.eligible_levels == ()
    assert "no policy-permitted thinking levels" in (astra62.exclusion_reason or "")
    astra6 = cat_priv.get_entry("openai", "gpt-6-astra")
    assert astra6 is not None and "astra" in astra6.aliases and astra6.status == rm.STATUS_RESTRICTED

    price_only = """
prices:
  "gpt-5.6-luna": { in: 0.20, out: 1.20 }
  "gpt-6-luna": { in: 0.10, out: 0.50, fixed_effort: max }
  "gpt-6.2-astra": { in: 8.00, out: 40.00, effort_levels: [medium, high, max], native_effort_ceiling: high }
"""
    cat = fx.build_offline(routing_text=price_only, codex_discovery=codex)
    assert (l56 := cat.get_entry("openai", "gpt-5.6-luna")) is not None and l56.status == rm.STATUS_RESTRICTED and l56.eligible_levels == ()
    assert (l6 := cat.get_entry("openai", "gpt-6-luna")) is not None and l6.status == rm.STATUS_SELECTABLE and l6.eligible_levels == ("max",)
    assert (ac := cat.get_entry("openai", "gpt-6.2-astra")) is not None and ac.eligible_levels == ("medium", "high")

    widen = """
prices:
  "gpt-5.6-luna": { in: 0.20, out: 1.20, effort_levels: [low, max] }
providers:
  openai:
    calibration: { status: researched, research_ref: "local" }
    models: { cheap_fast: gpt-5.6-luna }
    effort: { map: { cheap_fast: { light: max, standard: max } } }
"""
    lw = fx.build_offline(routing_text=widen, codex_discovery=codex).get_entry("openai", "gpt-5.6-luna")
    assert lw is not None and lw.eligible_levels == ("max",)


def test_public_example_profile_not_equated_with_access_and_gemini_alias():
    """Self-contained public routing maps gemini->google and never equates examples with access."""
    codex, agy, claude, _ = fx.sample_discoveries()
    cat = fx.build_offline(routing_text=fx.PUBLIC_ROUTING_FIXTURE, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude)
    assert all(e.status == rm.STATUS_UNKNOWN for e in cat.providers["anthropic"])
    assert all(e.status == rm.STATUS_UNKNOWN for e in cat.providers["zai"])
    assert "google" in cat.providers and "gemini" not in cat.providers
    neon = cat.get_entry("google", "gemini-4-neon")
    assert neon is not None and cat.get_entry("gemini", "gemini-4-neon") is neon and neon.status == rm.STATUS_SELECTABLE


def test_mixed_routing_profile_blocks_illustrative_provider():
    """Negative test: one researched provider never enables an illustrative provider without live listing."""
    mixed = """
active_provider: openai
task_classes: { deep_reasoning: { tier: frontier_reasoner, effort: standard } }
providers:
  openai:
    calibration: { status: researched, research_ref: "local calibration" }
    models: { frontier_reasoner: gpt-6.2-sol }
    effort: { control: reasoning_effort, map: { frontier_reasoner: { light: medium, standard: high } } }
  anthropic:
    calibration: { status: unresearched, research_ref: "ILLUSTRATIVE PROFILE" }
    models: { frontier_reasoner: claude-opus-5-5 }
    effort: { control: effort, map: { frontier_reasoner: { light: low, standard: medium } } }
"""
    codex, agy, claude, _ = fx.sample_discoveries()
    cat = fx.build_offline(routing_text=mixed, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude)
    sol, opus = cat.get_entry("openai", "gpt-6.2-sol"), cat.get_entry("anthropic", "claude-opus-5-5")
    assert sol is not None and sol.status == rm.STATUS_SELECTABLE
    assert opus is not None and opus.status == rm.STATUS_UNKNOWN and "example profile" in (opus.exclusion_reason or "")


def test_allowlisted_cross_vendor_proxy_blocked_on_antigravity():
    """Negative test: cross-vendor Claude/GPT models stay restricted even if in providers.google.models."""
    proxy = """
active_provider: google
task_classes: { deep_reasoning: { tier: frontier_reasoner, effort: standard } }
providers:
  anthropic:
    calibration: { status: researched, research_ref: "local" }
    models: { frontier_reasoner: claude-opus-5-5 }
    effort: { map: { frontier_reasoner: { light: low, standard: medium } } }
  google:
    calibration: { status: provisional, research_ref: "local" }
    models: { cheap_fast: claude-opus-5-5, workhorse: gpt-6.2-sol, frontier_reasoner: gemini-4-neon }
    effort:
      map:
        cheap_fast: { light: low, standard: medium }
        workhorse: { light: low, standard: medium }
        frontier_reasoner: { light: low, standard: medium }
"""
    codex, agy, claude, _ = fx.sample_discoveries()
    cat = fx.build_offline(routing_text=proxy, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude)
    for bad_id in ("claude-opus-5-5", "gpt-6.2-sol"):
        ent = cat.get_entry("google", bad_id)
        assert ent is not None and ent.status == rm.STATUS_RESTRICTED and ent.eligible_levels == ()
        assert "provider boundary" in (ent.exclusion_reason or "")
    direct = cat.get_entry("anthropic", "claude-opus-5-5")
    assert direct is not None and direct.status == rm.STATUS_SELECTABLE


def test_blank_lines_and_block_style_ceilings_are_honored():
    """Negative test: blank lines before lists and block-style native_effort_ceiling are parsed accurately."""
    _, _, claude, _ = fx.sample_discoveries()
    cat = fx.build_offline(routing_text=fx.BLOCK_CEILING_YAML, claude_discovery=claude, unattended=True)
    sonnet, opus = cat.get_entry("anthropic", "claude-sonnet-5-5"), cat.get_entry("anthropic", "claude-opus-5-5")
    assert sonnet is not None and sonnet.eligible_levels == ("low", "medium") and sonnet.status == rm.STATUS_RESTRICTED
    assert opus is not None and opus.eligible_levels == ("low", "medium", "high") and opus.status == rm.STATUS_RESTRICTED


def test_deduplication_preserves_all_aliases_for_restriction_checks():
    """Negative test: canonical deduplication merges aliases across ALL providers before restrictions."""
    assert rrp.resolve_canonical_id("a", {"a": "b", "b": "a"})[0] == rrp.resolve_canonical_id("b", {"a": "b", "b": "a"})[0]
    codex, agy, claude, _ = fx.sample_discoveries()
    shared_glm = rcd.GlmProfile(True, "/fake/.claude-glm", {"sonnet": "glm-5.4", "opus": "glm-5.4"}, "max", "credential_free_glm_profile")
    cat = fx.build_offline(routing_text=fx.ALIAS_DEDUP_YAML, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude, glm_profile=shared_glm)
    opus, sol = cat.get_entry("anthropic", "claude-opus-5-5"), cat.get_entry("openai", "gpt-6.2-sol")
    neon, glm54 = cat.get_entry("google", "gemini-4-neon"), cat.get_entry("zai", "glm-5.4")
    assert opus is not None and "opus" in opus.aliases and opus.status == rm.STATUS_RESTRICTED
    assert sol is not None and {"sol", "my-sol"} <= set(sol.aliases) and sol.status == rm.STATUS_RESTRICTED
    assert len([e for e in cat.providers["openai"] if e.canonical_model_id in ("gpt-6.2-sol", "sol", "my-sol")]) == 1
    assert neon is not None and "neon" in neon.aliases and neon.status == rm.STATUS_RESTRICTED
    assert glm54 is not None and {"sonnet", "opus"} <= set(glm54.aliases) and glm54.status == rm.STATUS_RESTRICTED

    cat_ok = fx.build_offline(routing_text=fx.ALIAS_DEDUP_YAML.replace("disabled_models: [my-sol]", "disabled_models: []"), codex_discovery=codex)
    sel = rm.resolve_selection(cat_ok, rm.SelectionRequest("individual", (("openai", "sol"), ("openai", "gpt-6.2-sol")), "medium"))
    assert sel.ok is True and len(sel.models) == 1 and sel.models[0].canonical_model_id == "gpt-6.2-sol"

    # Two live Codex slugs mapping to one canonical model merge conservatively.
    dup_codex = rcd.discover_codex_models(runner=lambda a, c, t: (0, json.dumps({"models": [
        fx.codex_item("gpt-6.2-sol", "Sol", "medium", [("medium", "ok"), ("high", "ok")], vis="list"),
        fx.codex_item("sol", "SolAlias", "medium", [("medium", "ok")], vis="hide"),
    ]}), ""))
    cat_dup = fx.build_offline(routing_text=fx.ALIAS_DEDUP_YAML.replace("disabled_models: [my-sol]", "disabled_models: []"), codex_discovery=dup_codex)
    dup_sol = cat_dup.get_entry("openai", "gpt-6.2-sol")
    assert dup_sol is not None and dup_sol.status == rm.STATUS_UNAVAILABLE and dup_sol.wire_levels == ("medium",)

    e1 = rm.ModelEntry("openai", "gpt-6.2-sol", "Sol", "codex", ("a",), ("medium", "high"), ("medium", "high"), ("medium", "high"), (), "medium", rm.STATUS_SELECTABLE, True, "live", None, 10, False, False, "openai:codex")
    e2 = rm.ModelEntry("openai", "gpt-6.2-sol", "Sol", "codex", ("b",), ("high",), ("high",), ("high",), (), "high", rm.STATUS_RESTRICTED, False, "policy", "blocked", 5, False, True, "openai:codex")
    merged = rcr.merge_duplicate_keys([e1, e2])
    assert len(merged) == 1 and set(merged[0].aliases) == {"a", "b"} and merged[0].status == rm.STATUS_RESTRICTED and merged[0].eligible_levels == ("high",)


def test_claude_help_unrelated_option_does_not_supply_effort_levels():
    """Negative test: subsequent flags and negated descriptions never supply effort levels."""
    cases = [
        ("Usage:\n  --effort <level>  Effort\n  --verbosity <m>  (low, medium, high)\n", ()),
        ("  --effort <level>  Effort (low, medium, high) (not max; max is unsupported)\n", ("low", "medium", "high")),
        ("  --effort <level>  Effort (default: medium, excludes max)\n", ()),
        ("  --effort <level>  Effort (not low, medium, or high)\n", ()),
        ("  --effort <level>  Effort (not, max)\n", ()),
        ("  --effort <level>  Does not support (xhigh, max); valid (low, medium, high)\n", ("low", "medium", "high")),
        ("  --effort <level>  Effort (low, medium, high). Note: high is unsupported.\n", ("low", "medium")),
        ("  --effort <level>  Effort (choices: \"low\", \"medium\", \"high\", \"ultra\")\n", ("low", "medium", "high")),
        ("  --effort <level>  Effort (choices: \"max\")\n", ("max",)),
        ("  --effort <low|medium|high>  Effort (excludes max)\n", ("low", "medium", "high")),
        ("  --effort <level>  Effort (low, medium, high; excludes high)\n", ()),
        ("  --effort <level>  Effort (xhigh, max) are not supported\n", ()),
        ("  --effort <level>  Effort (xhigh, max) unsupported\n", ()),
        ("  --effort <level>  Effort (xhigh, max) aren't allowed\n", ()),
        ("  --effort <level>  Effort (xhigh, max) (not supported)\n", ()),
        ("  --effort <level>  Effort (xhigh, max) [deprecated]\n", ()),
        ("  --effort <level>  Effort (xhigh, max) (deprecated: use low)\n", ()),
        ("  --effort <level>  Effort (not (xhigh, max))\n", ()),
        ("  --effort <level>  Effort (low, medium, high) (not max\n", ()),
        ("  --effort <level>  Effort (xhigh, max) are not supported; valid (low, medium)\n", ("low", "medium")),
        ("  --effort <level>  Effort (xhigh, max) (unsupported); valid (low, medium)\n", ("low", "medium")),
        ("  --effort <level>  Effort (low, medium, high). Note: (xhigh, max) are not supported.\n", ("low", "medium", "high")),
        ("  --effort <level>  Effort (low, medium, high). Not supported.\n", ()),
        ("  --effort <level>  Effort (low, medium, high) (default: medium) (not supported)\n", ()),
        ("  --effort <level>  Effort (low, medium, high) (default: medium)\n", ("low", "medium", "high")),
        ("  --effort <low|medium|high>  Not supported on this build\n", ()),
        ("  --effort <low|medium|high>  Effort (excludes high)\n", ("low", "medium")),
        ("  --effort <level>  Effort (low, medium, high). Only low is supported.\n", ("low",)),
        ("  --effort <level>  Effort (low, medium, high).\n                    - high is not supported\n", ("low", "medium")),
    ]
    for help_txt, expected in cases:
        disc = rcd.discover_claude_cli(runner=lambda a, c, t, h=help_txt: (0, h, ""))
        assert disc.wire_levels == expected, f"help={help_txt!r} got={disc.wire_levels}"


def test_agy_and_codex_output_sanitization():
    """Negative test: exit-0 diagnostics and malformed tokens never leak into catalog output."""
    noisy_agy = "\n".join([
        "\r⠋ Fetching available models...\r⠙ Fetching available models...",
        "PRIVATE_DIAGNOSTIC_MARKER", "token=sk-12345", "https://internal.host/secret",
        "error-line\tSECRET_TEXT_BODY", "gemini-4-carbon-low\tPRIVATE_DISPLAY_NAME",
        "gemini-4-neon-high  Gemini 4 Neon (High)", "gemini-4-neon-ultra  Gemini 4 Neon (Ultra)",
    ])
    noisy_codex = json.dumps({"models": [
        {"slug": "PRIVATE_SLUG", "display_name": "Bad", "visibility": "list", "supported_in_api": True},
        {"slug": "gpt-6.2-sol", "display_name": "GPT=SECRET_DISP", "visibility": "list", "supported_in_api": True,
         "supported_reasoning_levels": [{"effort": "medium", "description": "ok"}]},
        {"slug": "gpt-5.6-luna", "display_name": "Luna", "visibility": "weird", "supported_in_api": "false",
         "priority": True, "supported_reasoning_levels": [{"effort": "max", "description": "ok"}]},
    ]})
    agy = rcd.discover_agy_models(runner=lambda a, c, t: (0, noisy_agy, ""))
    codex = rcd.discover_codex_models(runner=lambda a, c, t: (0, noisy_codex, ""))
    cat = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy)
    dump = json.dumps(cat.to_dict()) + "\n" + rm.format_catalog_text(cat)
    for secret in ("PRIVATE_DIAGNOSTIC_MARKER", "sk-12345", "internal.host", "SECRET_TEXT_BODY", "PRIVATE_DISPLAY_NAME", "PRIVATE_SLUG", "SECRET_DISP"):
        assert secret not in dump
    assert (n := cat.get_entry("google", "gemini-4-neon")) is not None and n.wire_levels == ("high",) and n.excluded_modes == ("ultra",)
    assert (s := cat.get_entry("openai", "gpt-6.2-sol")) is not None and s.display_name == "gpt-6.2-sol"
    assert (lu := cat.get_entry("openai", "gpt-5.6-luna")) is not None and lu.status == rm.STATUS_UNAVAILABLE


def test_stale_or_absent_clients_and_agy_offline_timeout():
    """Absent clients, stale catalogs, and agy timeout keep current_session working."""
    timeout_agy = rcd.discover_agy_models(runner=lambda a, c, t: (124, "", "timed out"))
    cat = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, agy_discovery=timeout_agy)
    assert cat.current_session.status == rm.STATUS_SELECTABLE and cat.discovery_meta["agy_timed_out"] is True
    assert all(e.status == rm.STATUS_UNAVAILABLE for e in cat.providers["anthropic"])
    assert all(e.status == rm.STATUS_UNAVAILABLE for e in cat.providers["openai"])
    assert (neon := cat.get_entry("google", "gemini-4-neon")) is not None and neon.status == rm.STATUS_UNKNOWN

    sel = rm.resolve_selection(cat, rm.SelectionRequest(mode="all_providers"))
    assert sel.ok is True and [m.canonical_model_id for m in sel.models] == ["current-session"] and sel.warnings

    stale_json = json.dumps({"models": [fx.codex_item("gpt-6.3-astra", "GPT-6.3-Astra", "medium", [("medium", "Balanced")], prio=1)]})
    cat2 = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, codex_discovery=rcd.discover_codex_models(runner=lambda a, c, t: (0, stale_json, "")), agy_discovery=timeout_agy)
    assert (sol := cat2.get_entry("openai", "gpt-6.2-sol")) is not None and sol.status == rm.STATUS_UNAVAILABLE
    rec_openai = next(r for r in cat2.all_providers_recommendations if r.destination_provider == "openai")
    assert rec_openai.model_id == "gpt-6.3-astra" and rec_openai.substituted_from == "gpt-6.2-sol" and rec_openai.substitution_reason


def test_fixed_level_models_empty_intersection_and_zai_wire_conflict():
    """Empty common level intersections and wire-vs-policy conflicts surface clearly."""
    codex, agy, claude, glm = fx.sample_discoveries()
    cat = rm.build_catalog(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude, glm_profile=glm)
    res = rm.resolve_selection(cat, rm.SelectionRequest("individual", (("google", "gemini-4-hydrogen"), ("openai", "gpt-5.6-luna")), "high"))
    assert res.ok is False and res.common_eligible_levels == () and any("empty common level intersection" in e for e in res.errors)

    ultra_res = rm.resolve_selection(cat, rm.SelectionRequest("individual", (("openai", "gpt-6.3-astra"),), "ultra"))
    assert ultra_res.ok is False and any("delegation/persistent mode" in e for e in ultra_res.errors)

    cat_c = rm.build_catalog(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude, glm_profile=glm, zai_wire_levels=("low", "high"))
    assert (g := cat_c.get_entry("zai", "glm-5.4")) is not None and g.eligible_levels == () and g.status == rm.STATUS_RESTRICTED


def test_contradictory_defaults_and_local_policy_restrictions():
    """Contradictory defaults emit warnings; disabled and unattended exclusions are honored."""
    synth = """
active_provider: anthropic
task_classes: { deep_reasoning: { tier: frontier_reasoner, effort: standard } }
providers:
  anthropic:
    calibration: { status: researched, research_ref: "local test" }
    models: { workhorse: claude-sonnet-5-5, frontier_reasoner: claude-opus-5-5 }
    effort:
      map: { workhorse: { light: low, standard: medium, thorough: high }, frontier_reasoner: { light: low, standard: max, thorough: high } }
      native_effort_ceiling: { workhorse: high, frontier_reasoner: high }
    escalation: { effort_ladder: { workhorse: [low, medium, high], frontier_reasoner: [low, medium, high] } }
"""
    _, _, claude, _ = fx.sample_discoveries()
    cat = fx.build_offline(routing_text=synth, claude_discovery=claude)
    opus = cat.get_entry("anthropic", "claude-opus-5-5")
    assert opus is not None and opus.eligible_levels == ("low", "medium", "high")
    assert opus.native_default in opus.eligible_levels and any("contradictory" in w for w in opus.warnings)

    cat_r = fx.build_offline(routing_text=synth, claude_discovery=claude, disabled_models=("claude-opus-5-5",), unattended_excluded=("claude-sonnet-5-5",), unattended=True)
    opus_r, sonnet_r = cat_r.get_entry("anthropic", "claude-opus-5-5"), cat_r.get_entry("anthropic", "claude-sonnet-5-5")
    assert opus_r is not None and opus_r.status == rm.STATUS_RESTRICTED
    assert sonnet_r is not None and sonnet_r.status == rm.STATUS_RESTRICTED


def test_frozen_interfaces_and_json_roundtrip():
    """Frozen dataclasses reject mutation and every interface serializes via to_dict()."""
    codex, agy, claude, glm = fx.sample_discoveries()
    cat = rm.build_catalog(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude, glm_profile=glm, current_session_info={"native_default": "ultra"})
    assert cat.current_session.native_default is None and cat.current_session.warnings
    with pytest.raises(FrozenInstanceError):
        setattr(cat.current_session, "status", "broken")

    req = rm.SelectionRequest("individual", (("openai", "gpt-6.2-sol"),), "high")
    assert req.to_dict() == {"mode": "individual", "selected_keys": [["openai", "gpt-6.2-sol"]], "shared_thinking_level": "high"}
    assert rm.resolve_selection(cat, req).to_dict()["ok"] is True

    payload = json.loads(json.dumps(cat.to_dict()))
    assert payload["schema_version"] == rm.SCHEMA_VERSION
    assert payload["discovery_meta"]["sends_repo_content"] is False
    assert payload["discovery_meta"]["billed_inference"] is False and payload["discovery_meta"]["reads_credentials"] is False
    result = rm.ModelReviewResult("openai", "gpt-6.2-sol", "codex", "xhigh", "completed", "/tmp/findings.md", 42.5, 1.25)
    assert result.to_dict()["status"] == "completed" and rrp.normalize_provider("gemini") == "google"


def test_partial_glm_profile_excludes_unmapped_tokens():
    """Partial GLM mapping keeps only mapped tokens selectable and excludes unmapped aliases from recs."""
    codex, agy, claude, _ = fx.sample_discoveries()
    partial_glm = rcd.GlmProfile(True, "/fake/.claude-glm", {"sonnet": "glm-5.3-flash"}, "max", "credential_free_glm_profile")
    cat = rm.build_catalog(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude, glm_profile=partial_glm)
    assert (f := cat.get_entry("zai", "glm-5.3-flash")) is not None and f.status == rm.STATUS_SELECTABLE
    assert (o := cat.get_entry("zai", "opus")) is not None and o.status == rm.STATUS_UNAVAILABLE and o.eligible_levels == ()
    zai_rec = next(r for r in cat.all_providers_recommendations if r.destination_provider == "zai")
    assert zai_rec.model_id == "glm-5.3-flash" and zai_rec.substituted_from == "opus"


def test_claude_failed_or_missing_effort_help_excludes_levels():
    """Failed claude --help marks entries unknown; missing --effort excludes levels."""
    codex, agy, _, glm = fx.sample_discoveries()
    timed_out = rcd.discover_claude_cli(runner=lambda a, c, t: (124, "", "timed out"))
    cat_t = rm.build_catalog(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy, claude_discovery=timed_out, glm_profile=glm)
    assert all(e.status == rm.STATUS_UNKNOWN and e.eligible_levels == () for e in cat_t.providers["anthropic"])
    assert all(e.status == rm.STATUS_UNKNOWN and e.eligible_levels == () for e in cat_t.providers["zai"])
    assert cat_t.current_session.status == rm.STATUS_SELECTABLE

    no_effort = rcd.discover_claude_cli(runner=lambda a, c, t: (0, "Usage: claude [options]\n  --help\n", ""))
    cat_n = rm.build_catalog(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy, claude_discovery=no_effort, glm_profile=glm)
    assert all(e.status == rm.STATUS_UNAVAILABLE and e.eligible_levels == () for e in cat_n.providers["anthropic"])
    assert all(e.status == rm.STATUS_UNAVAILABLE and e.eligible_levels == () for e in cat_n.providers["zai"])


def test_discovery_errors_do_not_echo_client_output():
    """Raw client stderr/stdout diagnostics never appear in catalog JSON or formatted text."""
    marker = "PRIVATE_DIAGNOSTIC_MARKER"
    cat = fx.build_offline(
        routing_path=fx.PRIVATE_ROUTING,
        codex_discovery=rcd.discover_codex_models(runner=lambda a, c, t: (1, "", marker)),
        agy_discovery=rcd.discover_agy_models(runner=lambda a, c, t: (2, "", marker)),
        claude_discovery=rcd.discover_claude_cli(runner=lambda a, c, t: (3, marker, marker)),
    )
    assert marker not in json.dumps(cat.to_dict()) and marker not in rm.format_catalog_text(cat)


def test_current_session_preserves_settings_and_rejects_unknown_ids():
    """Current-session rejects unknown IDs, deduplicates aliases, and preserves unspecified host settings."""
    codex, agy, claude, glm = fx.sample_discoveries()
    cat = rm.build_catalog(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy, claude_discovery=claude, glm_profile=glm)
    bad = rm.resolve_selection(cat, rm.SelectionRequest("individual", (("current_session", "foo"), ("current_session", "bar"))))
    assert bad.ok is False and bad.models == () and len(bad.errors) == 2

    dedup = rm.resolve_selection(cat, rm.SelectionRequest("individual", (("current_session", "current-session"), ("current_session", "current"))))
    assert dedup.ok is True and len(dedup.models) == 1 and dedup.effective_levels == {"current_session:current-session": None}

    host_only = rm.resolve_selection(cat, rm.SelectionRequest("current_session"))
    assert host_only.ok is True and host_only.effective_levels == {"current_session:current-session": None}
    assert cat.current_session.eligible_levels == ()


def test_codex_delegation_overrides_simple_levels():
    """Regression 7: delegation/persistent descriptions and conflicting duplicates exclude the level."""
    cases = [
        [("low", "Light"), ("medium", "Balanced"), ("high", "Automatic task delegation")],
        [("low", "Light"), ("medium", "Balanced"), ("high", "Automatically delegates tasks to other agents")],
        [("low", "Light"), ("medium", "Balanced"), ("high", "Deep"), ("high", "Automatic task delegation")],
    ]
    for levels in cases:
        payload = json.dumps({"models": [fx.codex_item("gpt-6.2-sol", "GPT-6.2-Sol", "low", levels)]})
        codex = rcd.discover_codex_models(runner=lambda a, c, t, p=payload: (0, p, ""))
        cat = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex)
        sol = cat.get_entry("openai", "gpt-6.2-sol")
        assert sol is not None and sol.status == rm.STATUS_SELECTABLE
        assert "high" not in sol.eligible_levels and "high" in sol.excluded_modes
        res = rm.resolve_selection(cat, rm.SelectionRequest("individual", (("openai", "gpt-6.2-sol"),), "high"))
        assert res.ok is False


def test_google_suffixed_alias_restrictions():
    """Regression 8: Google disabled and unattended exclusions canonicalize suffixed aliases."""
    _, agy, _, _ = fx.sample_discoveries()
    for dis_tok in ("neon", "gemini-4-neon-low", "neon-low", "gemini/neon-low"):
        yaml_txt = fx.ALIAS_DEDUP_YAML.replace("disabled_models: [neon]", f"disabled_models: [{dis_tok}]")
        cat = fx.build_offline(routing_text=yaml_txt, agy_discovery=agy)
        neon = cat.get_entry("google", "gemini-4-neon")
        assert neon is not None and neon.status == rm.STATUS_RESTRICTED
        res = rm.resolve_selection(cat, rm.SelectionRequest("individual", (("google", "gemini-4-neon"),), "low"))
        assert res.ok is False

    base_yaml = fx.ALIAS_DEDUP_YAML.replace("disabled_models: [neon]", "disabled_models: []\n    unattended_excluded: [neon-low]")
    cat_att = fx.build_offline(routing_text=base_yaml, agy_discovery=agy, unattended=False)
    assert (n_att := cat_att.get_entry("google", "gemini-4-neon")) is not None and n_att.status == rm.STATUS_SELECTABLE
    cat_unatt = fx.build_offline(routing_text=base_yaml, agy_discovery=agy, unattended=True)
    assert (n_un := cat_unatt.get_entry("google", "gemini-4-neon")) is not None and n_un.status == rm.STATUS_RESTRICTED
    assert rm.resolve_selection(cat_unatt, rm.SelectionRequest("individual", (("google", "gemini-4-neon"),), "low")).ok is False

    cross_yaml = fx.ALIAS_DEDUP_YAML.replace("disabled_models: [neon]", "disabled_models: [openai/neon-low]")
    cat_cross = fx.build_offline(routing_text=cross_yaml, agy_discovery=agy)
    assert (n_cr := cat_cross.get_entry("google", "gemini-4-neon")) is not None and n_cr.status == rm.STATUS_SELECTABLE


def test_invalid_client_encoding_preserves_current_session(tmp_path: Path, monkeypatch):
    """Regression 9: invalid UTF-8 bytes on stdout or stderr become controlled errors and keep host fallback."""
    for stream in ("stderr", "stdout"):
        bin_dir = tmp_path / f"bin_{stream}"
        bin_dir.mkdir()
        shim = bin_dir / "agy"
        shim.write_text(
            f"#!{sys.executable}\nimport sys\nsys.{stream}.buffer.write(b'\\xff')\nsys.exit(0)\n",
            encoding="utf-8",
        )
        shim.chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
        agy = rcd.discover_agy_models(target_root=fx.REPO_ROOT)
        assert agy.client_installed is True and agy.ok is False and "UTF-8" in (agy.error or "")
        cat = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, agy_discovery=agy)
        assert cat.current_session.status == rm.STATUS_SELECTABLE
        assert rm.resolve_selection(cat, rm.SelectionRequest("current_session")).ok is True


if not fx.SERVED:  # these tests read a four-tier policy with fable, opus, sonnet and haiku rows; the example policy has three tiers
    for _name in ('test_provider_qualified_exclusions_honor_public_provider_aliases', 'test_stale_or_absent_clients_and_agy_offline_timeout', 'test_fixed_level_models_empty_intersection_and_zai_wire_conflict', 'test_partial_glm_profile_excludes_unmapped_tokens', 'test_private_routing_full_catalog_boundaries_and_recommendations', 'test_non_route_codex_models_require_explicit_policy_levels'):
        globals()[_name] = pytest.mark.skip(reason="needs a four-tier model-routing.yaml")(globals()[_name])
