"""Shared test fixtures for test_review_models.py (stdlib-only)."""
from __future__ import annotations

import builtins
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import review_cli_discovery as rcd  # noqa: E402
import review_models as rm  # noqa: E402

REPO_ROOT = _SCRIPTS_DIR.parents[2]
PRIVATE_ROUTING = REPO_ROOT / "model-routing.yaml"
# Served id per Claude alias, read from the real routing file: a typed id breaks on every model release.
SERVED = dict(re.findall(r"^  (fable|opus|sonnet|haiku):[^\n]*?RESOLVES TO (claude-[\w-]+)", PRIVATE_ROUTING.read_text(encoding="utf-8"), re.M))
ABSENT_CODEX = rcd.CodexDiscovery(False, False, "missing", ())
ABSENT_AGY = rcd.AgyDiscovery(False, False, False, "missing", ())
ABSENT_CLAUDE = rcd.ClaudeDiscovery(False, False, "missing", ())
ABSENT_GLM = rcd.GlmProfile(False, None, {}, None, "absent")

PUBLIC_ROUTING_FIXTURE = """
# THIS GRID IS AN ILLUSTRATION. IT IS NOT ANY DEPLOYMENT'S REAL POLICY.
version: "2.9.0"
active_provider: anthropic
task_classes:
  mechanical:     { tier: cheap_fast,        effort: light    }
  standard_build: { tier: workhorse,         effort: standard }
  deep_reasoning: { tier: frontier_reasoner, effort: thorough }
codex_peer: { lane: orchestrator_lane }
orchestrator_lane: { vendor: openai, model_example: gpt-6.2-sol, effort: standard }
providers:
  anthropic:
    calibration: { status: researched, research_ref: "ILLUSTRATIVE PROFILE" }
    models: { cheap_fast: claude-haiku-5-5, workhorse: claude-sonnet-5-5, frontier_reasoner: claude-opus-5-5 }
    effort:
      control: effort
      map:
        cheap_fast: { light: low, standard: medium, thorough: high }
        workhorse: { light: low, standard: medium, thorough: high }
        frontier_reasoner: { light: low, standard: medium, thorough: high }
    escalation:
      effort_ladder: { workhorse: [medium, high, xhigh], frontier_reasoner: [low, medium, high, xhigh] }
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
      apex_model: claude-fable-5-2
      apex_effort_ladder: [low, medium, high, xhigh]
  openai:
    calibration: { status: researched, research_ref: "ILLUSTRATIVE PROFILE" }
    models: { cheap_fast: gpt-6-luna, workhorse: gpt-6.2-sol, frontier_reasoner: gpt-6.2-astra }
    effort:
      control: reasoning_effort
      map:
        cheap_fast: { light: low, standard: medium, thorough: high }
        workhorse: { light: low, standard: medium, thorough: high }
        frontier_reasoner: { light: low, standard: medium, thorough: high }
    escalation:
      effort_ladder: { workhorse: [medium, high, xhigh], frontier_reasoner: [medium, high, xhigh] }
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
  gemini:
    calibration: { status: researched, research_ref: "ILLUSTRATIVE PROFILE" }
    models: { cheap_fast: gemini-3.5-flash-lite, workhorse: gemini-4-hydrogen, frontier_reasoner: gemini-4-neon }
    effort:
      control: thinking_level
      map:
        cheap_fast: { light: minimal, standard: low, thorough: medium }
        workhorse: { light: low, standard: medium, thorough: high }
        frontier_reasoner: { light: low, standard: medium, thorough: high }
    escalation:
      effort_ladder: { workhorse: [medium, high], frontier_reasoner: [medium, high] }
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
  zai:
    calibration: { status: researched, research_ref: "ILLUSTRATIVE PROFILE" }
    models: { cheap_fast: glm-5.3-flash, workhorse: glm-5.3-flash, frontier_reasoner: glm-5.4 }
    effort:
      control: reasoning_effort
      map:
        cheap_fast: { light: low, standard: max, thorough: max }
        workhorse: { light: low, standard: max, thorough: max }
        frontier_reasoner: { light: high, standard: max, thorough: max }
    escalation:
      effort_ladder: { cheap_fast: [low, max], workhorse: [low, max], frontier_reasoner: [max] }
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
"""


def codex_item(
    slug: str, name: str, default: str, levels: list[tuple[str, str]], vis: str = "list", prio: int = 1
) -> dict[str, Any]:
    return {
        "slug": slug, "display_name": name, "default_reasoning_level": default,
        "supported_reasoning_levels": [{"effort": e, "description": d} for e, d in levels],
        "visibility": vis, "supported_in_api": True, "priority": prio,
    }


STD5 = [("low", "Light"), ("medium", "Balanced"), ("high", "Deep"), ("xhigh", "Extra"), ("max", "Max")]
SAMPLE_CODEX_JSON = json.dumps({
    "models": [
        codex_item("gpt-6.3-astra", "GPT-6.3-Astra", "medium", [
            *STD5, ("ultra", "Automatic task delegation"), ("persistent", "Keep working on long-running tasks"),
        ], prio=1),
        codex_item("gpt-6.2-astra", "GPT-6.2-Astra", "low", [*STD5, ("ultra", "Automatic task delegation")], prio=2),
        codex_item("gpt-6.2-sol", "GPT-6.2-Sol", "low", [*STD5, ("ultra", "Automatic task delegation")], prio=3),
        codex_item("gpt-reserve", "GPT-Reserve", "medium", [("medium", "Balanced")], vis="hide", prio=4),
        codex_item("gpt-6.1-terra", "GPT-6.1 Terra", "low", [("low", "Light")], prio=5),
        codex_item("gpt-6-luna", "GPT-6-Luna", "medium", STD5, prio=6),
        codex_item("gpt-6-astra", "GPT-6-Astra", "medium", STD5, prio=7),
        codex_item("gpt-5.6-terra", "GPT-5.6-Terra", "medium", [
            ("low", "Light"), ("max", "Max"), ("ultra", "Automatic task delegation"),
        ], vis="hide", prio=11),
        codex_item("gpt-5.6-luna", "GPT-5.6-Luna", "medium", STD5, prio=12),
    ]
})

SAMPLE_AGY_STDOUT = "\n".join([
    "Fetching available models...",
    "gemini-4-neon-low\tGemini 4 Neon (Low)",
    "gemini-4-neon-medium\tGemini 4 Neon (Medium)",
    "gemini-4-neon-high\tGemini 4 Neon (High)",
    "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)",
    "gemini-4-carbon-low\tGemini 4 Carbon (Low)",
    "gemini-4-carbon-high\tGemini 4 Carbon (High)",
    "gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)",
    "gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)",
    "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)",
    "gemini-4-hydrogen-xhigh\tGemini 4 Hydrogen (XHigh)",
    "gemini-pro-orchestrator-neon\tOrchestrator (Neon)",
    "gemini-pro-orchestrator\tOrchestrator (Carbon)",
    "claude-opus-5-5-low\tClaude Opus 5.5 (Low)",
    "claude-opus-5-5-high\tClaude Opus 5.5 (High)",
    "claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)",
])

SAMPLE_CLAUDE_HELP = (
    "Usage: claude [options]\n"
    "  --effort <level>                      Effort level for the current session\n"
    "                                        (low, medium, high, xhigh, max)\n"
    "  --environment <environment_id>        Create a new cloud session\n"
)


def sample_discoveries():
    codex = rcd.discover_codex_models(runner=lambda a, c, t: (0, SAMPLE_CODEX_JSON, ""))
    agy = rcd.discover_agy_models(runner=lambda a, c, t: (0, SAMPLE_AGY_STDOUT, ""))
    claude = rcd.discover_claude_cli(runner=lambda a, c, t: (0, SAMPLE_CLAUDE_HELP, ""))
    glm = rcd.GlmProfile(
        True, "/fake/.claude-glm", {"opus": "glm-5.4", "sonnet": "glm-5.3-flash"},
        "max", "credential_free_glm_profile",
    )
    return codex, agy, claude, glm


def guard_forbidden_opens(monkeypatch: Any, forbidden_names: set[str]) -> None:
    real_os_open = os.open
    real_open = builtins.open

    def guarded_os_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if Path(path).name in forbidden_names:
            raise AssertionError(f"os.open must never be called on {Path(path).name}")
        return real_os_open(path, flags, *args, **kwargs)

    def guarded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, (str, os.PathLike)) and Path(file).name in forbidden_names:
            raise AssertionError(f"open must never be called on {Path(file).name}")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded_os_open)
    monkeypatch.setattr(builtins, "open", guarded_open)


def build_offline(**kwargs: Any) -> rm.ModelCatalog:
    kwargs.setdefault("codex_discovery", ABSENT_CODEX)
    kwargs.setdefault("agy_discovery", ABSENT_AGY)
    kwargs.setdefault("claude_discovery", ABSENT_CLAUDE)
    kwargs.setdefault("glm_profile", ABSENT_GLM)
    if "routing_text" in kwargs:
        kwargs.setdefault("use_external_resolver", False)
    return rm.build_catalog(**kwargs)


BLOCK_CEILING_YAML = """
active_provider: anthropic
task_classes: { deep_reasoning: { tier: frontier_reasoner, effort: standard } }
providers:
  anthropic:
    calibration: { status: researched, research_ref: "local" }
    models: { workhorse: claude-sonnet-5-5, frontier_reasoner: claude-opus-5-5 }
    effort:
      map:
        workhorse: { light: low, standard: medium, thorough: high }
        frontier_reasoner: { light: low, standard: medium, thorough: high }
      native_effort_ceiling:
        workhorse: medium
        frontier_reasoner: high
    escalation:
      effort_ladder:
        workhorse:
          - low
          - medium
          - high
        frontier_reasoner: [low, medium, high, xhigh]

    disabled_models:

      - claude-sonnet-5-5

    unattended_excluded:

      - claude-opus-5-5
"""

ALIAS_DEDUP_YAML = """
active_provider: anthropic
prices:
  opus: { in: 4.00, out: 20.00, note: "the opus alias RESOLVES TO claude-opus-5-5" }
  sol: { in: 2.00, out: 10.00, note: "RESOLVES TO gpt-6.2-sol" }
  my-sol: { in: 2.00, out: 10.00, note: "RESOLVES TO sol" }
  neon: { in: 3.00, out: 15.00, note: "RESOLVES TO gemini-4-neon" }
task_classes: { deep_reasoning: { tier: frontier_reasoner, effort: standard } }
providers:
  anthropic:
    calibration: { status: researched, research_ref: "local" }
    models: { workhorse: claude-opus-5-5, frontier_reasoner: opus }
    effort: { map: { workhorse: { light: low, standard: medium }, frontier_reasoner: { light: low, standard: medium } } }
    disabled_models: [opus]
  openai:
    calibration: { status: researched, research_ref: "local" }
    models: { workhorse: my-sol, frontier_reasoner: gpt-6.2-sol }
    effort: { map: { workhorse: { light: medium, standard: high }, frontier_reasoner: { light: medium, standard: high } } }
    disabled_models: [my-sol]
  google:
    calibration: { status: provisional, research_ref: "local" }
    models: { frontier_reasoner: gemini-4-neon }
    effort: { map: { frontier_reasoner: { light: low, standard: medium } } }
    disabled_models: [neon]
  zai:
    calibration: { status: researched, research_ref: "local" }
    models: { workhorse: sonnet, frontier_reasoner: opus }
    effort: { map: { workhorse: { light: low, standard: max }, frontier_reasoner: { light: high, standard: max } } }
    disabled_models: [opus]
"""
