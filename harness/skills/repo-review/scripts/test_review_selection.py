"""Scripted-responder tests for skills/repo-review/scripts/review_selection.py."""
from __future__ import annotations

import dataclasses
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_models_fixture as fix  # noqa: E402
import review_models as rm  # noqa: E402
import review_selection as rs  # noqa: E402


@pytest.fixture(autouse=True)
def _forbid_provider_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee zero subprocess / provider CLI calls during selection tests."""

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"provider/subprocess call forbidden in selection tests: {args}")

    monkeypatch.setattr(subprocess, "run", _boom)
    monkeypatch.setattr(subprocess, "Popen", _boom)


def _three_provider_catalog(
    current_session_info: dict[str, Any] | None = None,
) -> rm.ModelCatalog:
    """Anthropic + OpenAI + Google (all share low/medium/high), no GLM."""
    codex, agy, claude, _ = fix.sample_discoveries()
    return rm.build_catalog(
        routing_text=fix.PUBLIC_ROUTING_FIXTURE,
        codex_discovery=codex,
        agy_discovery=agy,
        claude_discovery=claude,
        glm_profile=fix.ABSENT_GLM,
        explicit_local_config=True,
        use_external_resolver=False,
        current_session_info=current_session_info,
    )


def _four_provider_catalog(
    current_session_info: dict[str, Any] | None = None,
) -> rm.ModelCatalog:
    """Anthropic (up to max) + OpenAI + Google (up to high) + Z.AI (GLM fixed at max)."""
    codex, agy, claude, glm = fix.sample_discoveries()
    routing_with_max = fix.PUBLIC_ROUTING_FIXTURE.replace(
        "frontier_reasoner: [low, medium, high, xhigh]",
        "frontier_reasoner: [low, medium, high, xhigh, max]",
    )
    return rm.build_catalog(
        routing_text=routing_with_max,
        codex_discovery=codex,
        agy_discovery=agy,
        claude_discovery=claude,
        glm_profile=glm,
        explicit_local_config=True,
        use_external_resolver=False,
        current_session_info=current_session_info,
    )


def test_current_only_with_known_levels_and_fresh_session_disclosure() -> None:
    cat = _three_provider_catalog(
        current_session_info={
            "model_id": "claude-opus-5-5",
            "display_name": "Claude Opus 5.5 (current)",
            "eligible_levels": ["low", "medium", "high"],
            "native_default": "medium",
        }
    )
    responder = rs.ScriptedResponder(["1", "high", "1"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.dispatched is False
    assert out.mode == "current_session"
    assert out.shared_thinking_level == "high"
    assert out.preserves_host_settings is False
    assert out.fresh_session_required is True
    assert out.fresh_session_reason is not None
    assert "fresh session" in out.fresh_session_reason.lower()
    assert len(out.reviewers) == 1
    assert out.reviewers[0].canonical_model_id == "claude-opus-5-5"
    assert out.reviewers[0].thinking_level == "high"
    full_text = "\n".join(out.transcript)
    assert "Fresh session notice:" in full_text
    assert responder.remaining == 0


def test_current_only_without_known_control_preserves_host_settings() -> None:
    cat = _three_provider_catalog(
        current_session_info={
            "model_id": "current-session",
            "display_name": "Current session (keep host settings)",
        }
    )
    responder = rs.ScriptedResponder(["1", "1", "1"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.mode == "current_session"
    assert out.shared_thinking_level is None
    assert out.preserves_host_settings is True
    assert out.fresh_session_required is False
    assert len(out.reviewers) == 1
    assert out.reviewers[0].thinking_level is None
    assert out.reviewers[0].preserves_host_settings is True
    assert "host settings will be preserved" in "\n".join(out.transcript).lower()


def test_custom_ordered_multi_select_names_numbers_and_no_silent_host() -> None:
    cat = _three_provider_catalog()
    selectable = rs.ordered_selectable_models(cat, host_provider="anthropic")
    gpt_sol_idx = next(
        i
        for i, m in enumerate(selectable, start=1)
        if m.destination_provider == "openai" and m.canonical_model_id == "gpt-6.2-sol"
    )
    responder = rs.ScriptedResponder(
        ["2", f"google/gemini-4-neon, {gpt_sol_idx}, gpt-6.2-astra", "medium", "1"]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.mode == "individual"
    assert out.shared_thinking_level == "medium"
    ordered_ids = [(r.destination_provider, r.canonical_model_id) for r in out.reviewers]
    assert ordered_ids == [
        ("google", "gemini-4-neon"),
        ("openai", "gpt-6.2-sol"),
        ("openai", "gpt-6.2-astra"),
    ]
    assert [r.position for r in out.reviewers] == [1, 2, 3]
    assert all(r.destination_provider != "anthropic" for r in out.reviewers)
    assert all(r.destination_provider != "current_session" for r in out.reviewers)


def test_custom_single_non_host_model_does_not_include_host() -> None:
    cat = _three_provider_catalog()
    responder = rs.ScriptedResponder(["2", "gpt-6.2-astra", "high", "1"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert len(out.reviewers) == 1
    assert out.reviewers[0].destination_provider == "openai"
    assert out.reviewers[0].canonical_model_id == "gpt-6.2-astra"
    assert out.reviewers[0].thinking_level == "high"


def test_all_providers_host_first_then_stable_order() -> None:
    cat = _three_provider_catalog()
    responder = rs.ScriptedResponder(["3", "high", "1"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="openai")

    assert out.confirmed is True
    assert out.mode == "all_providers"
    assert out.shared_thinking_level == "high"
    assert [r.destination_provider for r in out.reviewers] == [
        "openai",
        "anthropic",
        "google",
    ]
    assert [r.canonical_model_id for r in out.reviewers] == [
        "gpt-6.2-astra",
        "claude-opus-5-5",
        "gemini-4-neon",
    ]
    q1 = out.transcript[0]
    assert "All providers (3)" in q1
    assert "openai/gpt-6.2-astra" in q1
    assert "anthropic/claude-opus-5-5" in q1
    assert "google/gemini-4-neon" in q1
    assert any("Additional usage may be billed" in u for u in out.usage_implications)


def test_incompatible_intersection_returns_without_dropping_or_lowering() -> None:
    cat = _four_provider_catalog()
    responder = rs.ScriptedResponder(
        [
            "2",
            "google/gemini-4-neon, zai/glm-5.4",
            # Empty intersection asks for one level per model; 'back' returns to Q1 without dropping models.
            "back",
            "2",
            "anthropic/claude-opus-5-5, zai/glm-5.4",
            "max",
            "1",
        ]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.shared_thinking_level == "max"
    assert [(r.destination_provider, r.canonical_model_id) for r in out.reviewers] == [
        ("anthropic", "claude-opus-5-5"),
        ("zai", "glm-5.4"),
    ]
    joined = "\n".join(out.transcript)
    assert "No shared thinking level is supported by all selected models." in joined
    assert "Affected models:" in joined
    assert "Compatible alternatives:" in joined
    assert "without dropping models or changing effort" in joined
    assert "Fixed-level reviewer(s): glm-5.4=max" in joined


def test_fixed_level_participates_only_at_proven_value() -> None:
    cat = _four_provider_catalog()
    responder = rs.ScriptedResponder(
        ["2", "claude-opus-5-5, glm-5.4", "high", "max", "1"]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.shared_thinking_level == "max"
    joined = "\n".join(out.transcript)
    assert "Invalid thinking level: 'high'" in joined


def test_invalid_replies_reprompt_at_every_stage() -> None:
    cat = _three_provider_catalog()
    responder = rs.ScriptedResponder(
        [
            "99",  # invalid Q1
            "2",  # choose models
            "999",  # out-of-range number
            "nonexistent-model",  # unknown model
            "gpt-6.2-astra",  # valid custom model
            "ultra",  # non-thinking delegation mode rejected
            "bogus-level",  # invalid level
            "2",  # valid numbered level (medium)
            "maybe",  # invalid confirm
            "1",  # start
        ]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.shared_thinking_level == "medium"
    assert len(out.reviewers) == 1
    assert out.reviewers[0].canonical_model_id == "gpt-6.2-astra"
    joined = "\n".join(out.transcript)
    assert "Invalid choice: '99'" in joined
    assert "out of range" in joined
    assert "unknown model 'nonexistent-model'" in joined
    assert "delegation/persistent mode" in joined
    assert "Invalid thinking level: 'bogus-level'" in joined
    assert "Invalid choice: 'maybe'" in joined


def test_edit_at_confirmation_allows_changing_choices() -> None:
    cat = _three_provider_catalog(
        current_session_info={
            "model_id": "claude-opus-5-5",
            "display_name": "Claude Opus 5.5",
            "eligible_levels": ["low", "medium", "high"],
            "native_default": "medium",
        }
    )
    responder = rs.ScriptedResponder(
        [
            "1",  # current
            "medium",
            "2",  # edit / change choices
            "3",  # all providers
            "high",
            "1",  # start
        ]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.mode == "all_providers"
    assert out.shared_thinking_level == "high"
    assert len(out.reviewers) == 3
    assert "Returning to model selection to change choices." in "\n".join(out.transcript)


def test_cancel_stops_review_and_returns_empty_reviewers() -> None:
    cat = _three_provider_catalog()
    responder = rs.ScriptedResponder(["3", "high", "3"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.status == "cancelled"
    assert out.confirmed is False
    assert out.dispatched is False
    assert out.reviewers == ()
    assert out.warnings == ()
    assert responder.remaining == 0
    assert "Review cancelled." in "\n".join(out.transcript)


def test_unattended_keeps_current_only_and_discloses_default() -> None:
    cat = _three_provider_catalog()

    def _never_called(prompt: str) -> str:
        raise AssertionError("responder must not be called in non-interactive mode")

    out = rs.run_selection_flow(cat, interactive=False, responder=_never_called)

    assert out.confirmed is True
    assert out.interactive is False
    assert out.dispatched is False
    assert out.mode == "current_session"
    assert out.shared_thinking_level is None
    assert out.preserves_host_settings is True
    assert len(out.reviewers) == 1
    assert out.reviewers[0].destination_provider == "current_session"
    assert "Non-interactive mode: keeping the default current-only review" in out.transcript[0]


def test_frozen_selection_cannot_be_mutated() -> None:
    cat = _three_provider_catalog()
    responder = rs.ScriptedResponder(["3", "low", "1"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert isinstance(out.reviewers, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(out, "shared_thinking_level", "high")
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(out.reviewers[0], "thinking_level", "high")


def test_confirmation_discloses_missing_capabilities_and_excluded_modes() -> None:
    cat = _three_provider_catalog()
    responder = rs.ScriptedResponder(["2", "openai/gpt-6.2-astra", "high", "1"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    joined = "\n".join(out.transcript)
    assert "Missing capabilities / notes:" in joined
    assert "excluded non-thinking modes (ultra)" in joined
    assert "gpt-reserve [unavailable]" in joined


def test_all_providers_empty_intersection_does_not_drop_provider() -> None:
    cat = _four_provider_catalog()
    responder = rs.ScriptedResponder(
        [
            "3",  # All providers (4): anthropic, openai, google, zai -> empty intersection
            "back",  # declines the per-model question
            "2",  # User chooses a compatible subset instead
            "anthropic/claude-opus-5-5, openai/gpt-6.2-astra, google/gemini-4-neon",
            "high",
            "1",
        ]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.mode == "individual"
    assert [r.destination_provider for r in out.reviewers] == [
        "anthropic",
        "openai",
        "google",
    ]
    joined = "\n".join(out.transcript)
    assert "All providers (4)" in joined
    assert "No shared thinking level is supported by all selected models." in joined
    assert "Returning to model selection without dropping models or changing effort." in joined


def _private_routing_catalog() -> rm.ModelCatalog:
    """The repo's own routing file: gpt-6.3-astra is selectable and its client lists persistent."""
    codex, agy, claude, _ = fix.sample_discoveries()
    return rm.build_catalog(
        routing_path=fix.PRIVATE_ROUTING, codex_discovery=codex, agy_discovery=agy,
        claude_discovery=claude, glm_profile=fix.ABSENT_GLM,
    )


def test_per_model_levels_and_operator_elected_persistent() -> None:
    cat = _private_routing_catalog()
    responder = rs.ScriptedResponder(
        [
            "2",
            f"anthropic/{fix.SERVED['opus']}, openai/gpt-6.3-astra, google/gemini-4-neon",
            "high, ultra, high",  # ultra is never electable
            "high, persistent",  # wrong count
            "high, persistent, low",  # one level per model; persistent elected for the codex model
            "1",
        ]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert out.shared_thinking_level is None and out.preserves_host_settings is False
    assert [r.thinking_level for r in out.reviewers] == ["high", "persistent", "low"]
    joined = "\n".join(out.transcript)
    assert "Invalid per-model level: gpt-6.3-astra: 'ultra'" in joined
    assert "Give one level per model (3" in joined
    assert "gpt-6.3-astra · Persistent" in joined


def test_max_out_puts_each_model_at_its_top_level() -> None:
    cat = _private_routing_catalog()
    responder = rs.ScriptedResponder(
        ["2", f"anthropic/{fix.SERVED['fable']}, openai/gpt-6.3-astra, google/gemini-4-neon", "m", "1"]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert [r.thinking_level for r in out.reviewers] == ["xhigh", "persistent", "xhigh"]
    assert "M. Max out (reply 'm')" in "\n".join(out.transcript)


def test_empty_intersection_accepts_one_level_per_model() -> None:
    cat = _four_provider_catalog()
    responder = rs.ScriptedResponder(["2", "google/gemini-4-neon, zai/glm-5.4", "high, max", "1"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")

    assert out.confirmed is True
    assert [r.thinking_level for r in out.reviewers] == ["high", "max"]
    assert "No shared thinking level is supported by all selected models." in "\n".join(out.transcript)


def test_engine_accepts_an_elected_mode_only_where_the_client_lists_it() -> None:
    import review_clients_types as rct
    import review_packet_types as rpt

    cat = _private_routing_catalog()

    def _verdict(model_id: str, level: str) -> str | None:
        e = cat.get_entry("openai", model_id)
        assert e is not None
        rec = rpt.RecipientBinding(
            1, e.destination_provider, e.canonical_model_id, e.display_name,
            e.client, e.account_boundary, level, False,
        )
        return rct.validate_level_eligibility(e, level, rec)

    assert _verdict("gpt-6.3-astra", "persistent") is None
    assert "excluded_mode" in (_verdict("gpt-6.3-astra", "ultra") or "")
    assert "excluded_mode" in (_verdict("gpt-6.2-sol", "persistent") or "")  # its client lists ultra only

    bad = rm.resolve_selection(cat, rm.SelectionRequest(
        "individual", (("openai", "gpt-6.3-astra"),), None, (("openai:gpt-6.3-astra", "ultra"),),
    ))
    assert bad.ok is False


def _check_opening_questions_contract(skill_text: str) -> list[str]:
    """Check that a skill text mandates opening questions with Codex text fallback."""
    missing: list[str] = []
    lower = skill_text.lower()
    if "### 0. opening questions" not in lower:
        missing.append("missing Step 0 opening questions heading")
    if "before step 1" not in lower:
        missing.append("missing run-before-inventory rule")
    if "intersection" not in lower:
        missing.append("missing shared thinking-level intersection rule")
    if "numbered plain-text" not in lower:
        missing.append("missing Codex numbered plain-text fallback")
    if "never skip step 0" not in lower:
        missing.append("missing mandatory non-skip rule")
    if "start review" not in lower or "cancel" not in lower:
        missing.append("missing confirmation/cancel gate")
    return missing


def test_skill_md_codex_opening_questions_and_failing_control() -> None:
    skill_dir = _SCRIPTS_DIR.parent
    skill_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert _check_opening_questions_contract(skill_text) == []
    assert not (skill_dir / "codex").exists()

    # Failing control: a baseline skill without Step 0 fails every opening-question check.
    baseline_without_skill = (
        "# /repo-review\n### 1. Full deterministic inventory\nRun repo_inventory.py.\n"
    )
    control_failures = _check_opening_questions_contract(baseline_without_skill)
    assert len(control_failures) == 6


def test_interactive_prompts_deliver_errors_and_incompatibility_to_responder() -> None:
    cat = _four_provider_catalog()
    responder = rs.ScriptedResponder(
        [
            "99",  # invalid Q1
            "2",
            "google/gemini-4-neon, zai/glm-5.4",  # empty intersection
            "back",
            "2",
            "anthropic/claude-opus-5-5, zai/glm-5.4",
            "ultra",  # non-thinking mode
            "max",
            "maybe",  # invalid confirm
            "1",
        ]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")
    assert out.confirmed is True
    delivered = [p for p, _ in responder.exchanges]
    assert any("Invalid choice: '99'" in p for p in delivered)
    assert any(
        "No shared thinking level is supported by all selected models." in p
        and "Compatible alternatives:" in p
        for p in delivered
    )
    assert any("delegation/persistent mode" in p for p in delivered)
    assert any("Invalid choice: 'maybe'" in p for p in delivered)


def test_non_ascii_digit_replies_reprompt_without_crashing() -> None:
    cat = _three_provider_catalog()
    responder = rs.ScriptedResponder(["2", "²", "gpt-6.2-astra", "²", "high", "1"])
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")
    assert out.confirmed is True
    assert out.shared_thinking_level == "high"
    assert [r.canonical_model_id for r in out.reviewers] == ["gpt-6.2-astra"]
    delivered = [p for p, _ in responder.exchanges]
    assert any("unknown model '²'" in p for p in delivered)
    assert any("Invalid thinking level: '²'" in p for p in delivered)


def test_host_provider_autodetects_from_current_model_and_runtime_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, _ in rs.rsf._HOST_ENV_PROVIDERS:
        monkeypatch.delenv(key, raising=False)

    cat_openai = _three_provider_catalog(
        current_session_info={"model_id": "gpt-6.2-astra", "display_name": "GPT 6.2 Astra"}
    )
    out_model = rs.run_selection_flow(
        cat_openai, responder=rs.ScriptedResponder(["3", "high", "1"])
    )
    assert [r.destination_provider for r in out_model.reviewers] == [
        "openai", "anthropic", "google",
    ]

    monkeypatch.setenv("ANTIGRAVITY_AGENT", "1")
    out_env = rs.run_selection_flow(
        _three_provider_catalog(), responder=rs.ScriptedResponder(["3", "high", "1"])
    )
    assert [r.destination_provider for r in out_env.reviewers] == [
        "google", "anthropic", "openai",
    ]


def test_cli_interactive_json_keeps_stdout_pure_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cat = _three_provider_catalog()
    monkeypatch.setattr(rm, "build_catalog", lambda **kwargs: cat)
    monkeypatch.setattr(sys, "stdin", io.StringIO("3\nhigh\n1\n"))
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-test")

    rc = rs.main(["--format", "json"])
    captured = capsys.readouterr()

    assert rc == 0
    assert captured.out.lstrip().startswith("{")
    payload = json.loads(captured.out)
    assert payload["confirmed"] is True
    assert [r["destination_provider"] for r in payload["reviewers"]] == [
        "openai", "anthropic", "google",
    ]
    assert "Which models should review this repository?" in captured.err


def test_oversized_and_malformed_numeric_replies_reprompt_without_crashing() -> None:
    huge = "9" * 5000
    assert rs.rsf.parse_menu_index(huge, 9) is None
    assert rs.rsf.parse_menu_index("0", 9) is None
    assert rs.rsf.parse_menu_index("01", 9) is None
    assert rs.rsf.parse_menu_index("²", 9) is None
    assert rs.rsf.parse_menu_index("٣", 9) is None
    assert rs.rsf.parse_menu_index("１", 9) is None
    assert rs.rsf.parse_menu_index("-1", 9) is None
    assert rs.rsf.parse_menu_index("+1", 9) is None
    assert rs.rsf.parse_menu_index("1_0", 9) is None
    assert rs.rsf.parse_menu_index("1", 0) is None
    assert rs.rsf.parse_menu_index("3", 3) == 3

    cat = _three_provider_catalog()
    responder = rs.ScriptedResponder(
        [
            huge,  # oversized Q1
            "2",
            huge,  # oversized ASCII int at custom prompt (>4300 digits)
            "0",  # zero out of range
            "01",  # leading-zero rejected
            "٣",  # Arabic-Indic digit
            "-1",  # signed integer
            "1_0",  # underscore integer
            "OpenAI/GPT-6.2-Astra",  # case-insensitive provider/model succeeds
            huge,  # oversized ASCII int at thinking-level prompt
            "٣",  # Arabic-Indic digit at thinking-level prompt
            "01",  # leading-zero at thinking-level prompt
            "-1",  # negative at thinking-level prompt
            "high",
            huge,  # oversized confirm reply
            "1",
        ]
    )
    out = rs.run_selection_flow(cat, responder=responder, host_provider="anthropic")
    assert out.confirmed is True
    assert out.shared_thinking_level == "high"
    assert [r.canonical_model_id for r in out.reviewers] == ["gpt-6.2-astra"]
    assert responder.remaining == 0
    delivered = "\n".join(p for p, _ in responder.exchanges)
    assert "(5000 chars)" in delivered
    assert "out of range" in delivered


def test_closed_input_and_interrupt_cancel_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cat = _three_provider_catalog()
    # Exhausted responder in library call cancels cleanly without raising EOFError.
    out = rs.run_selection_flow(
        cat, responder=rs.ScriptedResponder(["3"]), host_provider="anthropic"
    )
    assert out.status == "cancelled"
    assert out.confirmed is False
    assert out.reviewers == ()
    assert out.dispatched is False
    assert any("Input closed" in w for w in out.warnings)

    monkeypatch.setattr(rm, "build_catalog", lambda **kwargs: cat)
    # Immediate EOF, mid-flow EOF, and already-closed stdin all emit pure cancelled JSON.
    closed_stream = io.StringIO("")
    closed_stream.close()
    for stream in (io.StringIO(""), io.StringIO("3\n"), closed_stream):
        monkeypatch.setattr(sys, "stdin", stream)
        rc = rs.main(["--format", "json"])
        captured = capsys.readouterr()
        assert rc == 1
        payload = json.loads(captured.out)
        assert payload["status"] == "cancelled"
        assert payload["confirmed"] is False
        assert payload["reviewers"] == []
        assert payload["dispatched"] is False
        assert any("Input closed" in w for w in payload["warnings"])

    # KeyboardInterrupt in CLI cancels cleanly with pure JSON output.
    def _interrupt(_prompt: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(rs, "_stderr_responder", _interrupt)
    rc_int = rs.main(["--format", "json"])
    cap_int = capsys.readouterr()
    assert rc_int == 1
    payload_int = json.loads(cap_int.out)
    assert payload_int["status"] == "cancelled"
    assert payload_int["confirmed"] is False
    assert any("interrupted" in w.lower() for w in payload_int["warnings"])


def test_one_model_only_catalog_and_custom_current_without_control() -> None:
    cat_one = rm.build_catalog(
        routing_text=fix.PUBLIC_ROUTING_FIXTURE,
        codex_discovery=fix.ABSENT_CODEX,
        agy_discovery=fix.ABSENT_AGY,
        claude_discovery=fix.ABSENT_CLAUDE,
        glm_profile=fix.ABSENT_GLM,
        explicit_local_config=False,
        use_external_resolver=False,
        current_session_info={
            "model_id": "claude-opus-5-5",
            "display_name": "Claude Opus 5.5 (solo)",
            "eligible_levels": ["low", "medium", "high"],
            "native_default": "medium",
        },
    )
    out = rs.run_selection_flow(
        cat_one, responder=rs.ScriptedResponder(["3", "1", "medium", "1"])
    )
    assert out.confirmed is True
    assert out.mode == "current_session"
    assert out.shared_thinking_level == "medium"
    assert len(out.reviewers) == 1
    assert "All providers (0)" in out.transcript[0]

    out_unatt = rs.run_selection_flow(cat_one, interactive=False)
    assert out_unatt.confirmed is True
    assert out_unatt.preserves_host_settings is True
    assert len(out_unatt.reviewers) == 1

    # Selecting 'current' inside Choose models with no known control preserves host settings.
    cat_no_ctrl = _three_provider_catalog(
        current_session_info={"model_id": "current-session", "display_name": "Current"}
    )
    out_custom_cur = rs.run_selection_flow(
        cat_no_ctrl,
        responder=rs.ScriptedResponder(["2", "current", "1", "1"]),
        host_provider="anthropic",
    )
    assert out_custom_cur.confirmed is True
    assert out_custom_cur.preserves_host_settings is True
    assert out_custom_cur.shared_thinking_level is None
    assert len(out_custom_cur.reviewers) == 1


if not fix.SERVED:  # these tests read a four-tier policy with fable, opus, sonnet and haiku rows; the example policy has three tiers
    for _name in ('test_per_model_levels_and_operator_elected_persistent', 'test_max_out_puts_each_model_at_its_top_level'):
        globals()[_name] = pytest.mark.skip(reason="needs a four-tier model-routing.yaml")(globals()[_name])
