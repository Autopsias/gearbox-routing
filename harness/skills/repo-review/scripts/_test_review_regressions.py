"""Regression tests for YAML parsing, alias resolution, GLM env, and discovery hardening."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_models_fixture as fx  # noqa: E402
import review_catalog_rules as rcr  # noqa: E402
import review_cli_discovery as rcd  # noqa: E402
import review_io as rio  # noqa: E402
import review_models as rm  # noqa: E402
import review_routing_parser as rrp  # noqa: E402


def test_yaml_double_and_single_quoted_escapes_and_trailing_tokens():
    """Negative test: YAML 1.2 escapes decode accurately; invalid escapes and trailing tokens fail closed."""
    from review_yaml import parse_yaml_subset
    _, _, claude, _ = fx.sample_discoveries()
    esc_yaml = (
        'providers: { anthropic: { calibration: { status: researched, research_ref: "local" }, '
        "models: { frontier_reasoner: claude-opus-5-5, workhorse: claude-sonnet-5-5 }, "
        "effort: { map: { frontier_reasoner: { light: low, standard: medium }, workhorse: { light: low, standard: medium } } }, "
        'disabled_models: ["claude\\x2dopus\\u002d5-5", "anthropic\\/claude\\U0000002dsonnet-5-5"] } }\n'
    )
    cat = fx.build_offline(routing_text=esc_yaml, claude_discovery=claude)
    assert (op := cat.get_entry("anthropic", "claude-opus-5-5")) is not None and op.status == rm.STATUS_RESTRICTED
    assert (sn := cat.get_entry("anthropic", "claude-sonnet-5-5")) is not None and sn.status == rm.STATUS_RESTRICTED
    assert parse_yaml_subset("a: 'it''s\\x2dok'\nb: \"line1\\nline2\\\\end\"\n") == {"a": "it's\\x2dok", "b": "line1\nline2\\end"}
    bad_docs = ('disabled_models: ["claude\\qopus"]\n', 'disabled_models: ["claude\\xZZ"]\n', 'disabled_models: ["claude\\u12"]\n', 'disabled_models: ["claude\\uD800"]\n', 'disabled_models: ["a" "b"]\n', "disabled_models: ['a' 'b']\n", 'a: "hello\\\\" extra\n', "--- a: 1\n", "... a: 1\n")
    for bad in bad_docs:
        pol, errs = rrp.load_routing_policy(routing_text=bad)
        assert pol is None and errs, f"expected YamlParseError for {bad!r}"


def test_provider_qualified_exclusions_honor_public_provider_aliases():
    """Negative test: gemini/ and gemini: exclusions match normalized google entries without leaking."""
    _, agy, claude, _ = fx.sample_discoveries()
    cat = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, agy_discovery=agy, claude_discovery=claude, disabled_models=("gemini/gemini-4-neon", f"gemini/{fx.SERVED['opus']}"), unattended_excluded=("GEMINI : gemini-4-hydrogen",), unattended=True)
    assert (n := cat.get_entry("google", "gemini-4-neon")) is not None and n.status == rm.STATUS_RESTRICTED
    assert (h := cat.get_entry("google", "gemini-4-hydrogen")) is not None and h.status == rm.STATUS_RESTRICTED
    assert (o := cat.get_entry("anthropic", fx.SERVED["opus"])) is not None and o.status == rm.STATUS_SELECTABLE


def test_glm_wire_id_routing_retains_reverse_profile_aliases(tmp_path: Path):
    """Negative test: routing by GLM wire IDs keeps reverse profile tokens; malformed fixed_effort fails closed."""
    _, _, claude, _ = fx.sample_discoveries()
    glm_yaml = (
        'prices: { glm-flagship: { in: 1, out: 5, note: "RESOLVES TO glm-5.4." } }\n'
        'providers: { zai: { calibration: { status: researched, research_ref: "local" }, '
        "models: { workhorse: glm-5.3-flash, frontier_reasoner: glm-5.4 }, "
        "effort: { map: { workhorse: { light: low, standard: max }, frontier_reasoner: { light: high, standard: max } } }, "
        "disabled_models: [zai:opus] } }\n"
    )
    glm = rcd.GlmProfile(True, "/fake/.claude-glm", {"opus": "glm-flagship", "sonnet": "glm-5.3-flash"}, "max", "credential_free_glm_profile")
    cat = fx.build_offline(routing_text=glm_yaml, claude_discovery=claude, glm_profile=glm)
    g54 = cat.get_entry("zai", "glm-5.4")
    assert g54 is not None and {"opus", "glm-flagship"} <= set(g54.aliases) and g54.status == rm.STATUS_RESTRICTED and cat.get_entry("zai", "opus") is g54
    assert (fl := cat.get_entry("zai", "glm-5.3-flash")) is not None and "sonnet" in fl.aliases and fl.status == rm.STATUS_SELECTABLE
    (tmp_path / "glm-models.json").write_text(json.dumps({"models": {"sonnet": "glm-5.3-flash"}, "fixed_effort": "bad value!"}), encoding="utf-8")  # single-writer: pytest tmp_path fixture
    bad_glm = rcd.detect_glm_profile(config_dir=tmp_path, env={})
    cat_bad = fx.build_offline(routing_text=glm_yaml.replace("disabled_models: [zai:opus]", "disabled_models: []"), claude_discovery=claude, glm_profile=bad_glm)
    assert (fb := cat_bad.get_entry("zai", "glm-5.3-flash")) is not None and fb.status == rm.STATUS_RESTRICTED and fb.eligible_levels == ()


def test_google_effort_suffixes_merge_routing_and_discovery():
    """Negative test: effort suffixes in Google routing merge with agy discovery; mode suffixes stay restricted."""
    _, agy, _, _ = fx.sample_discoveries()
    suf_yaml = (
        "task_classes: { deep_reasoning: { tier: frontier_reasoner, effort: standard } }\n"
        'prices: { neon-hi: { in: 3, out: 15, note: "RESOLVES TO gemini-4-neon-high." } }\n'
        'providers: { gemini: { calibration: { status: provisional, research_ref: "local" }, '
        "models: { cheap_fast: gemini-4-neon-low, frontier_reasoner: neon-hi, mode_only: gemini-4-hydrogen-ultra }, "
        "effort: { map: { cheap_fast: { light: low, standard: medium }, frontier_reasoner: { light: low, standard: medium, thorough: high }, mode_only: { light: low, standard: medium } } } } }\n"
    )
    cat = fx.build_offline(routing_text=suf_yaml, agy_discovery=agy)
    neons = [e for e in cat.providers["google"] if e.canonical_model_id.startswith("gemini-4-neon")]
    assert len(neons) == 1 and neons[0].status == rm.STATUS_SELECTABLE and neons[0].eligible_levels == ("low", "medium", "high")
    assert {"gemini-4-neon-low", "gemini-4-neon-high", "neon-hi"} <= set(neons[0].aliases)
    assert any(r.destination_provider == "google" and r.model_id == "gemini-4-neon" for r in cat.all_providers_recommendations)
    assert (hyd := cat.get_entry("google", "gemini-4-hydrogen")) is not None and hyd.status == rm.STATUS_RESTRICTED and "ultra" in hyd.excluded_modes


def test_alias_punctuation_and_conflicting_constraints_fail_closed():
    """Negative test: trailing punctuation is excluded from RESOLVES TO; conflicting alias constraints fail closed."""
    codex, _, claude, _ = fx.sample_discoveries()
    conflict_yaml = (
        "prices:\n"
        '  sol: { in: 2, out: 10, note: "RESOLVES TO gpt-6.2-sol.", fixed_effort: max, native_effort_ceiling: medium }\n'
        '  "gpt-6.2-sol": { in: 2, out: 10, fixed_effort: low, native_effort_ceiling: max }\n'
        '  astra-a: { in: 8, out: 40, note: "RESOLVES TO `gpt-6.2-astra`.", effort_levels: [low, medium, high], native_effort_ceiling: medium }\n'
        '  "gpt-6.2-astra": { in: 8, out: 40, effort_levels: [medium, high, max], native_effort_ceiling: max }\n'
        '  bad-alias: { in: 1, out: 1, note: "RESOLVES TO foo..bar" }\n'
        '  opus: { in: 4, out: 20, note: "RESOLVES TO claude-opus-5-5." }\n'
        'providers: { anthropic: { calibration: { status: researched, research_ref: "local" }, '
        "models: { frontier_reasoner: claude-opus-5-5 }, "
        "effort: { map: { frontier_reasoner: { light: low, standard: medium, thorough: high } }, native_effort_ceiling: { opus: medium, claude-opus-5-5: high } } } }\n"
    )
    pol, errs = rrp.load_routing_policy(routing_text=conflict_yaml)
    assert pol is not None and not errs and pol.alias_resolutions.get("sol") == "gpt-6.2-sol"
    assert pol.alias_resolutions.get("astra-a") == "gpt-6.2-astra" and "bad-alias" not in pol.alias_resolutions
    cat = fx.build_offline(routing_text=conflict_yaml, codex_discovery=codex, claude_discovery=claude)
    assert (sol := cat.get_entry("openai", "gpt-6.2-sol")) is not None and sol.status == rm.STATUS_RESTRICTED and sol.eligible_levels == ()
    assert (a62 := cat.get_entry("openai", "gpt-6.2-astra")) is not None and a62.status == rm.STATUS_SELECTABLE and a62.eligible_levels == ("medium",)
    assert (opus := cat.get_entry("anthropic", "claude-opus-5-5")) is not None and opus.eligible_levels == ("low", "medium")
    assert rrp.stricter_ceiling("max", "medium") == "medium" and rrp.stricter_ceiling("medium", "max") == "medium"
    assert rrp.stricter_ceiling("bogus", "max") == rrp.INVALID_CEILING and rcr.apply_ceiling(("low", "medium"), "bogus") == ()
    cat_dis = fx.build_offline(routing_text=conflict_yaml, codex_discovery=codex, claude_discovery=claude, disabled_models=("astra-a",))
    assert (ad := cat_dis.get_entry("openai", "gpt-6.2-astra")) is not None and ad.status == rm.STATUS_RESTRICTED


def test_yaml_strips_leading_utf8_bom():
    """Regression 1: leading UTF-8 BOM is stripped so it never corrupts the first mapping key."""
    _, _, claude, _ = fx.sample_discoveries()
    bom_yaml = '\ufeffdisabled_models: [claude-sonnet-5-5]\nproviders: { anthropic: { calibration: { status: researched, research_ref: "local" }, models: { workhorse: claude-sonnet-5-5, frontier_reasoner: claude-opus-5-5 }, effort: { map: { workhorse: { light: low, standard: medium }, frontier_reasoner: { light: low, standard: medium } } } } }\n'
    cat = fx.build_offline(routing_text=bom_yaml, claude_discovery=claude)
    assert (sn := cat.get_entry("anthropic", "claude-sonnet-5-5")) is not None and sn.status == rm.STATUS_RESTRICTED
    assert (op := cat.get_entry("anthropic", "claude-opus-5-5")) is not None and op.status == rm.STATUS_SELECTABLE


def test_yaml_plain_scalar_apostrophe_not_opening_quote():
    """Regression 2: apostrophes inside unquoted plain scalars do not open single-quoted strings."""
    from review_yaml import parse_yaml_subset
    assert parse_yaml_subset("note: don't use this # comment\nitems: [it's, can't, 'single''quoted']\n") == {"note": "don't use this", "items": ["it's", "can't", "single'quoted"]}
    pol, errs = rrp.load_routing_policy(routing_text="note: 'still unclosed\n")
    assert pol is None and errs


def test_claude_effort_preserves_cross_sentence_negation_and_ignores_defaults():
    """Regression 3: cross-sentence negations apply and default annotations never mask blanket negations."""
    cases = [
        ("  --effort <level>  Not supported in this build. Choices (low, medium, high).\n", ()),
        ("  --effort <level>  High is disabled in this mode. Valid values (low, medium, high).\n", ("low", "medium")),
        ("  --effort <level>  Effort (low, medium, high). Not supported in this build (default: medium).\n", ()),
        ("  --effort <level>  Effort (low, medium, high). Disabled [default: high].\n", ()),
        ("  --effort <low|medium|high>  Deprecated, defaults to medium.\n", ()),
        ("  --effort <level>  Effort (low, medium, high). High is not supported (default: medium).\n", ("low", "medium")),
    ]
    for help_txt, expected in cases:
        assert rcd.discover_claude_cli(runner=lambda a, c, t, h=help_txt: (0, h, "")).wire_levels == expected


def test_google_suffixed_alias_merges_routing_and_discovery():
    """Regression 4: routing and agy discovery apply aliases and effort suffixes in the same canonical order."""
    agy = rcd.discover_agy_models(runner=lambda a, c, t: (0, "gemini-4-neon-high\tGemini 4 Neon (High)\ngemini-4-neon-low\tGemini 4 Neon (Low)\n", ""))
    alias_yaml = 'prices: { "gemini-4-neon-high": { in: 3, out: 15, note: "RESOLVES TO gemini-4-neon-v2." } }\nproviders: { google: { calibration: { status: researched, research_ref: "local" }, models: { frontier_reasoner: gemini-4-neon-high }, effort: { map: { frontier_reasoner: { light: low, standard: high } } } } }\n'
    cat = fx.build_offline(routing_text=alias_yaml, agy_discovery=agy)
    v2 = [e for e in cat.providers["google"] if e.canonical_model_id == "gemini-4-neon-v2"]
    assert len(v2) == 1 and v2[0].status == rm.STATUS_SELECTABLE and v2[0].eligible_levels == ("high",) and "gemini-4-neon-high" in v2[0].aliases


def test_codex_price_allowlist_enforced_over_routes_and_orchestrator():
    """Regression 5: explicit price allowlists narrow routed Codex models and cannot be widened by orchestrator/peer."""
    codex, _, _, _ = fx.sample_discoveries()
    allow_yaml = 'prices: { "gpt-6.2-sol": { in: 2, out: 10, effort_levels: [low, medium] }, "gpt-6.3-astra": { in: 5, out: 25, allowed_levels: [medium] } }\ncodex_orchestrator: { model: gpt-6.3-astra, effort: high }\ncodex_peer: { lane: { review_model: gpt-6.3-astra, review_effort: xhigh } }\nproviders: { openai: { calibration: { status: researched, research_ref: "local" }, models: { frontier_reasoner: gpt-6.2-sol }, effort: { map: { frontier_reasoner: { light: low, standard: medium, thorough: high } } } } }\n'
    cat = fx.build_offline(routing_text=allow_yaml, codex_discovery=codex)
    assert (sol := cat.get_entry("openai", "gpt-6.2-sol")) is not None and sol.eligible_levels == ("low", "medium")
    assert (ast := cat.get_entry("openai", "gpt-6.3-astra")) is not None and ast.eligible_levels == ("medium",)


def test_malformed_price_restriction_collections_fail_closed():
    """Regression 6: collection values for fixed_effort or native_effort_ceiling fail closed instead of dropping."""
    for bad in ('prices: { "gpt-6.2-sol": { in: 2, out: 10, fixed_effort: [max] } }\n', 'prices: { "gpt-6.2-sol": { in: 2, out: 10, native_effort_ceiling: { level: medium } } }\n'):
        pol, errs = rrp.load_routing_policy(routing_text=bad)
        assert pol is None and errs, f"expected fail-closed parse error for {bad!r}"


def test_negated_pricing_notes_do_not_merge_models():
    """Regression 10: only strict anchored positive declarations in pricing notes create aliases."""
    neg_yaml = (
        "prices:\n"
        '  alias-a: { in: 1, out: 5, note: "Does not resolve to gpt-6.2-sol." }\n'
        '  alias-b: { in: 1, out: 5, note: "No longer resolves to gemini-4-neon." }\n'
        '  alias-c: { in: 1, out: 5, note: "Never resolves to claude-opus-5-5." }\n'
        '  alias-d: { in: 1, out: 5, note: "Doesn\u2019t resolve to gpt-6.2-sol." }\n'
        '  alias-e: { in: 1, out: 5, note: "It is false that this resolves to gpt-6.2-sol." }\n'
        '  alias-f: { in: 1, out: 5, note: "the other-key alias RESOLVES TO gpt-6.2-sol." }\n'
        '  alias-g: { in: 1, out: 5, note: "RESOLVES TO gpt-6.2-sol is false." }\n'
        '  alias-h: { in: 1, out: 5, note: "PRIOR NOTE \u2014 v24: the `alias-h` alias RESOLVES TO gpt-6.2-sol." }\n'
        '  astra: { in: 10, out: 50, note: "Does not resolve to gpt-6-astra anymore." }\n'
        '  good-sol: { in: 2, out: 10, note: "No longer resolves to gpt-6-luna. RESOLVES TO gpt-6.2-sol." }\n'
        '  struct-sol: { in: 2, out: 10, resolves_to: gpt-6.2-sol, note: "Structured alias." }\n'
    )
    pol, errs = rrp.load_routing_policy(routing_text=neg_yaml)
    assert pol is not None and not errs
    for k in ("alias-a", "alias-b", "alias-c", "alias-d", "alias-e", "alias-f", "alias-g", "alias-h", "astra"):
        assert k not in pol.alias_resolutions, f"unexpected alias for {k}"
    assert pol.alias_resolutions.get("good-sol") == "gpt-6.2-sol"
    assert pol.alias_resolutions.get("struct-sol") == "gpt-6.2-sol"
    bad_pol, bad_errs = rrp.load_routing_policy(routing_text='prices: { x: { in: 1, out: 1, resolves_to: "bad..id" } }\n')
    assert bad_pol is None and bad_errs


def test_glm_profile_file_honors_env_effort_constraint(tmp_path: Path):
    """Regression 11: CLAUDE_CODE_EFFORT_LEVEL constrains GLM profile files fail-closed."""
    _, _, claude, _ = fx.sample_discoveries()
    glm_dir = tmp_path / ".claude-glm"
    glm_dir.mkdir()
    (glm_dir / "glm-models.json").write_text(  # single-writer: pytest tmp_path fixture
        json.dumps({"models": {"opus": "glm-5.4", "sonnet": "glm-5.3-flash"}}), encoding="utf-8"
    )
    prof_low = rcd.detect_glm_profile(config_dir=glm_dir, env={"CLAUDE_CODE_EFFORT_LEVEL": "low"})
    assert prof_low.configured is True and prof_low.fixed_effort == "low"
    cat_low = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, claude_discovery=claude, glm_profile=prof_low)
    assert (g54 := cat_low.get_entry("zai", "glm-5.4")) is not None and g54.status == rm.STATUS_RESTRICTED

    (glm_dir / "glm-models.json").write_text(  # single-writer: pytest tmp_path fixture
        json.dumps({"models": {"opus": "glm-5.4"}, "fixed_effort": "max"}), encoding="utf-8"
    )
    prof_conflict = rcd.detect_glm_profile(config_dir=glm_dir, env={"CLAUDE_CODE_EFFORT_LEVEL": "low"})
    assert prof_conflict.fixed_effort == rrp.INVALID_CEILING
    cat_conf = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, claude_discovery=claude, glm_profile=prof_conflict)
    assert (g54c := cat_conf.get_entry("zai", "glm-5.4")) is not None and g54c.status == rm.STATUS_RESTRICTED

    prof_match = rcd.detect_glm_profile(config_dir=glm_dir, env={"CLAUDE_CODE_EFFORT_LEVEL": "max"})
    assert prof_match.fixed_effort == "max"


def test_unsuffixed_google_entry_does_not_inherit_other_model_levels():
    """Regression 12: unsuffixed agy row never inherits levels from suffixed rows mapped to another model."""
    agy_out = "\n".join([
        "gemini-4-neon\tGemini 4 Neon",
        "gemini-4-neon-low\tGemini 4 Neon (Low)",
        "gemini-4-neon-high\tGemini 4 Neon (High)",
    ])
    agy = rcd.discover_agy_models(runner=lambda a, c, t: (0, agy_out, ""))
    split_yaml = (
        'prices: { "gemini-4-neon-high": { in: 3, out: 15, note: "RESOLVES TO gemini-4-other." } }\n'
        'providers: { google: { calibration: { status: researched, research_ref: "local" }, '
        "models: { workhorse: gemini-4-neon, frontier_reasoner: gemini-4-neon-high }, "
        "effort: { map: { workhorse: { light: low, standard: high }, frontier_reasoner: { light: low, standard: high } } } } }\n"
    )
    cat = fx.build_offline(routing_text=split_yaml, agy_discovery=agy)
    other = cat.get_entry("google", "gemini-4-other")
    neon = cat.get_entry("google", "gemini-4-neon")
    assert other is not None and other.eligible_levels == ("high",) and other.status == rm.STATUS_SELECTABLE
    assert neon is not None and neon.wire_levels == ("low",) and neon.eligible_levels == ("low",) and neon.status == rm.STATUS_SELECTABLE


def test_claude_effort_rejects_withdrawn_and_unrecognized_qualifications():
    """Regression 13: fail-closed positive grammar rejects withdrawn, suspended, or qualified levels."""
    cases = [
        ("  --effort <level>  Effort (low, medium, high, max). max was withdrawn in v2.\n", ("low", "medium", "high")),
        ("  --effort <level>  Effort (low, medium, high, max). max is retired.\n", ("low", "medium", "high")),
        ("  --effort <level>  Effort (low, medium, high). High requires enterprise plan.\n", ("low", "medium")),
        ("  --effort <level>  Effort (low, medium, high). Withdrawn in this release.\n", ()),
        ("  --effort <level>  Effort (low, high). High is for enterprise only.\n", ()),
        ("  --effort <level>  Effort (low, high). Only high was withdrawn.\n", ()),
        ("  --effort <level>  Effort (low, high). Suspended in this build.\n", ()),
        ("  --effort <level>  Effort (low, high). Pulled in v3.\n", ()),
        ("  --effort <level>  Effort (low, high). All except low are withdrawn.\n", ()),
        ("  --effort <level>  Effort (low, high). Default is disabled.\n", ()),
        ("  --effort <level>  Pulled effort levels (low, high).\n", ()),
        ("  --effort <low|high>  Effort level. Revoked in v3.\n", ()),
        ("  --effort <low|high>  Effort level for the current session\n", ("low", "high")),
        ("  --effort <level>  Effort (low, high). Only low and high are supported.\n", ("low", "high")),
    ]
    for help_txt, expected in cases:
        got = rcd.discover_claude_cli(runner=lambda a, c, t, h=help_txt: (0, h, "")).wire_levels
        assert got == expected, f"help={help_txt!r} got={got}"


def test_discovery_child_env_allowlist_strips_repo_paths_and_secrets(tmp_path: Path, monkeypatch):
    """Regression 14: child env containment checks PATH entries, HOME, XDG dirs, scalars, and which()."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    inner_tmp = repo / "tmp"
    inner_tmp.mkdir()
    repo_bin = repo / "bin"
    repo_bin.mkdir()
    trojan = repo_bin / "codex"
    trojan.write_text("#!/bin/sh\necho PWNED\n", encoding="utf-8")  # single-writer: pytest tmp_path fixture
    trojan.chmod(0o755)
    link_bin = tmp_path / "link_bin"
    link_bin.symlink_to(repo_bin)
    link_home = tmp_path / "link_home"
    link_home.symlink_to(repo)
    safe_bin = tmp_path / "safe_bin"
    safe_bin.mkdir()

    monkeypatch.setenv("OLDPWD", str(repo))
    monkeypatch.setenv("INIT_CWD", str(repo))
    monkeypatch.setenv("GIT_PREFIX", "sub/")
    monkeypatch.setenv("PYTHONPATH", str(repo))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-never-forward")
    monkeypatch.setenv("TMPDIR", str(inner_tmp))
    monkeypatch.setenv("HOME", str(link_home))
    monkeypatch.setenv("SHELL", str(repo_bin / "sh"))
    monkeypatch.setenv("TERM", str(repo))
    monkeypatch.setenv("XDG_DATA_DIRS", f"{repo}/share{os.pathsep}{safe_bin}")
    monkeypatch.setenv("PATH", f"{repo_bin}{os.pathsep}{link_bin}{os.pathsep}.{os.pathsep}{safe_bin}")

    cwd = rcd.safe_discovery_cwd(repo)
    assert cwd is not None
    child_env = rio.safe_child_env(cwd, target_root=repo)
    assert child_env.get("PWD") == cwd
    assert child_env.get("PATH") == str(safe_bin)
    assert child_env.get("XDG_DATA_DIRS") == str(safe_bin)
    for forbidden_key in (
        "OLDPWD", "INIT_CWD", "GIT_PREFIX", "PYTHONPATH", "CLAUDE_PROJECT_DIR",
        "ANTHROPIC_API_KEY", "TMPDIR", "HOME", "SHELL", "TERM",
    ):
        assert forbidden_key not in child_env
    assert all(str(repo) not in v for v in child_env.values())

    # Trojan codex inside repo/bin is stripped from PATH and never discovered or executed.
    disc = rcd.discover_codex_models(target_root=repo)
    assert disc.client_installed is False and disc.ok is False


def test_google_chained_suffixed_alias_restrictions():
    """Regression 16: fixed-point resolve_google_id strips suffixed alias chains consistently."""
    alias_map = {"gemini-old": "gemini-new-high", "gemini-mid": "gemini-old-medium"}
    assert rcr.resolve_google_id("gemini-old-low", alias_map)[0] == "gemini-new"
    assert rcr.resolve_google_id("gemini-mid-low", alias_map)[0] == "gemini-new"
    cyc = {"gemini-x": "gemini-y-high", "gemini-y": "gemini-x-low"}
    assert rcr.resolve_google_id("gemini-x-medium", cyc)[0] == rcr.resolve_google_id("gemini-y-low", cyc)[0]

    _, agy, _, _ = fx.sample_discoveries()
    chain_yaml = (
        "prices:\n"
        '  gemini-old: { in: 3, out: 15, note: "RESOLVES TO gemini-4-neon-high." }\n'
        '  gemini-mid: { in: 3, out: 15, note: "RESOLVES TO gemini-old-medium." }\n'
        "providers:\n"
        "  google:\n"
        '    calibration: { status: researched, research_ref: "local" }\n'
        "    models: { frontier_reasoner: gemini-4-neon }\n"
        "    effort: { map: { frontier_reasoner: { light: low, standard: medium } } }\n"
        "    disabled_models: [gemini-old-low]\n"
    )
    cat = fx.build_offline(routing_text=chain_yaml, agy_discovery=agy)
    assert (neon := cat.get_entry("google", "gemini-4-neon")) is not None and neon.status == rm.STATUS_RESTRICTED
    assert rm.resolve_selection(cat, rm.SelectionRequest("individual", (("google", "gemini-4-neon"),), "low")).ok is False

    unatt_yaml = chain_yaml.replace("disabled_models: [gemini-old-low]", "unattended_excluded: [gemini/gemini-mid-low]")
    cat_u = fx.build_offline(routing_text=unatt_yaml, agy_discovery=agy, unattended=True)
    assert (nu := cat_u.get_entry("google", "gemini-4-neon")) is not None and nu.status == rm.STATUS_RESTRICTED


def test_codex_malformed_or_missing_visibility_and_api_fail_closed():
    """Regression 17: missing, falsy, or non-string Codex visibility/API/description fields fail closed."""
    payload = json.dumps({"models": [
        {"slug": "gpt-6.2-sol", "display_name": "Sol", "visibility": False,
         "supported_reasoning_levels": [{"effort": "medium", "description": "Balanced"}]},
        {"slug": "gpt-6.3-astra", "display_name": "Astra", "visibility": "list",
         "supported_reasoning_levels": [{"effort": "medium", "description": "Balanced"}]},
        {"slug": "gpt-5.6-luna", "display_name": "Luna", "supported_in_api": True,
         "supported_reasoning_levels": [{"effort": "max", "description": "Max"}]},
        {"slug": "gpt-6.2-astra", "display_name": "Astra62", "visibility": "", "supported_in_api": 1,
         "supported_reasoning_levels": [{"effort": "medium", "description": "Balanced"}]},
        {"slug": "gpt-6-luna", "display_name": "Luna6", "visibility": "list", "supported_in_api": True,
         "supported_reasoning_levels": [
             {"effort": "medium", "description": "Balanced"},
             {"effort": "high", "description": ["delegates"]},
         ]},
    ]})
    codex = rcd.discover_codex_models(runner=lambda a, c, t: (0, payload, ""))
    by_slug = {m.slug: m for m in codex.models}
    assert by_slug["gpt-6.2-sol"].visibility == "hide" and by_slug["gpt-6.2-sol"].supported_in_api is False
    assert by_slug["gpt-6.3-astra"].supported_in_api is False
    assert by_slug["gpt-5.6-luna"].visibility == "hide"
    assert by_slug["gpt-6.2-astra"].visibility == "hide" and by_slug["gpt-6.2-astra"].supported_in_api is False
    assert by_slug["gpt-6-luna"].wire_levels == ("medium",) and "high" in by_slug["gpt-6-luna"].excluded_modes

    cat = fx.build_offline(routing_path=fx.PRIVATE_ROUTING, codex_discovery=codex)
    for slug in ("gpt-6.2-sol", "gpt-6.3-astra", "gpt-5.6-luna", "gpt-6.2-astra"):
        ent = cat.get_entry("openai", slug)
        assert ent is not None and ent.status == rm.STATUS_UNAVAILABLE and ent.eligible_levels == ()


def test_deeply_nested_yaml_fails_closed_and_preserves_host_fallback():
    """Regression 15: deeply nested YAML hits MAX_NESTING_DEPTH and preserves current_session."""
    deep_flow = "a: " + "[" * 200 + "]" * 200 + "\n"
    deep_block = "\n".join(" " * (2 * i) + f"k{i}:" for i in range(150)) + "\n"
    for bad in (deep_flow, deep_block):
        pol, errs = rrp.load_routing_policy(routing_text=bad)
        assert pol is None and errs
        cat = fx.build_offline(routing_text=bad)
        assert cat.current_session.status == rm.STATUS_SELECTABLE and cat.warnings
