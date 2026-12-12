"""Codex research signals must come from the authoring client."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_plan  # noqa: E402


@pytest.mark.parametrize("config,expected", [
    ('web_search = "disabled"\n[mcp_servers.exa]\nenabled = false', []),
    ('web_search = "disabled"\n[mcp_servers.ref]\ncommand = "provider-command-fixture"', ["mcp:ref"]),
    ('web_search = "cached"', ["builtin:web_search"]),
    ('', ["builtin:web_search"]),
])
def test_codex_probe_uses_its_own_settings(tmp_path, monkeypatch, config, expected):
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(config)
    (tmp_path / ".claude.json").write_text('{"mcpServers":{"perplexity":{}}}')
    record = build_plan.probe_research_tools(project_root=tmp_path)
    assert record["signals"] == expected
    assert record["available"] == bool(expected)
    assert "provider-command-fixture" not in json.dumps(record)


def test_malformed_codex_config_does_not_prove_absence(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text("bad = [")
    with pytest.raises(ValueError, match="configuration is unknown"):
        build_plan._validate_research_status("unavailable", {"id": "test"})
    build_plan._validate_research_status("skipped", {"id": "test", "research_reason": "provider timed out"})
